"""5 Credit Trial: a visitor without an API key gets a trial key worth TRIAL_CREDITS messages, one key per network
(client IP) per TRIAL_HOURS. Keys and their counts live in Postgres (DATABASE_URL), so a redeploy does not hand out
fresh trials; without DATABASE_URL, or without TRIAL_BASE_URL, there are no trials. Trial records (a hashed IP and a
usage count) are deleted TRIAL_RETENTION_DAYS after they were created."""
import asyncio
import hashlib
import os
import secrets

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
TRIAL_CREDITS = max(1, int(os.getenv("TRIAL_CREDITS", "5")))
TRIAL_HOURS = max(1, int(os.getenv("TRIAL_HOURS", "72")))
TRIALS_PER_IP = max(1, int(os.getenv("TRIALS_PER_IP", "1")))
TRIAL_RETENTION_DAYS = max(1, int(os.getenv("TRIAL_RETENTION_DAYS", "30")))
PREFIX = "trial-"

pool = None
_purger = None


class TrialError(Exception):
  def __init__(self, status, code, message):
    super().__init__(message)
    self.status, self.code, self.message = status, code, message


def enabled() -> bool:
  return pool is not None


def is_trial(key: str) -> bool:
  return key.startswith(PREFIX)


def _h(s: str) -> str:
  return hashlib.sha256(s.encode()).hexdigest()


async def start():
  global pool
  if not DATABASE_URL:
    print("trial: off (no DATABASE_URL)")
    return
  import asyncpg
  try:
    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=4)
    await pool.execute("""CREATE TABLE IF NOT EXISTS chat_trial_keys (
        key_hash text PRIMARY KEY, ip_hash text NOT NULL, created timestamptz NOT NULL DEFAULT now(),
        used int NOT NULL DEFAULT 0)""")
    await pool.execute("CREATE INDEX IF NOT EXISTS chat_trial_keys_ip ON chat_trial_keys (ip_hash, created)")
    print(f"trial: on ({TRIAL_CREDITS} credits, {TRIALS_PER_IP} per IP per {TRIAL_HOURS}h, "
          f"records kept {TRIAL_RETENTION_DAYS} days)", flush=True)
    global _purger
    _purger = asyncio.create_task(_purge_loop())
  except Exception as e:  # noqa: BLE001
    pool = None
    print(f"trial: off, could not use the database: {type(e).__name__}: {e}")


async def purge() -> int:
  """Delete trial records older than TRIAL_RETENTION_DAYS; how many went."""
  if pool is None:
    return 0
  done = await pool.execute("DELETE FROM chat_trial_keys WHERE created < now() - make_interval(days => $1)",
                            TRIAL_RETENTION_DAYS)
  return int(done.split()[-1])


async def _purge_loop():
  while True:
    try:
      n = await purge()
      if n:
        print(f"trial: deleted {n} records older than {TRIAL_RETENTION_DAYS} days", flush=True)
    except Exception as e:  # noqa: BLE001 - try again next round
      print(f"trial: purge failed: {type(e).__name__}: {e}", flush=True)
    await asyncio.sleep(6 * 3600)


async def stop():
  if _purger is not None:
    _purger.cancel()
  if pool is not None:
    await pool.close()


def client_ip(request) -> str:
  # Railway's edge sets X-Real-IP to the caller's address; X-Forwarded-For's first hop is the fallback
  ip = request.headers.get("x-real-ip") or request.headers.get("x-forwarded-for", "").split(",")[0]
  return ip.strip() or (request.client.host if request.client else "")


async def mint(request) -> dict:
  if pool is None:
    raise TrialError(503, "trial_off", "The 5 Credit Trial is not available right now.")
  ip = _h("ip:" + client_ip(request))
  key = PREFIX + secrets.token_urlsafe(24)
  async with pool.acquire() as c, c.transaction():
    await c.execute("SELECT pg_advisory_xact_lock(hashtext($1))", ip)  # two clicks at once still get one key
    used = await c.fetchval(
        "SELECT count(*) FROM chat_trial_keys WHERE ip_hash = $1 AND created > now() - make_interval(hours => $2)",
        ip, TRIAL_HOURS)
    if used >= TRIALS_PER_IP:
      raise TrialError(429, "trial_ip_used",
                       f"A 5 Credit Trial was already used on this network in the last {TRIAL_HOURS} hours.")
    await c.execute("INSERT INTO chat_trial_keys (key_hash, ip_hash) VALUES ($1, $2)", _h(key), ip)
  return {"key": key, "credits_left": TRIAL_CREDITS, "credits": TRIAL_CREDITS}


async def credits_left(key: str):
  """Credits left on a trial key, or None when the key is unknown."""
  if pool is None:
    return None
  used = await pool.fetchval("SELECT used FROM chat_trial_keys WHERE key_hash = $1", _h(key))
  return None if used is None else max(0, TRIAL_CREDITS - used)


async def use_credit(key: str) -> int:
  """Count one message; the credits left after it. Raises when the key is unknown or used up."""
  if pool is None:
    raise TrialError(503, "trial_off", "The 5 Credit Trial is not available right now.")
  row = await pool.fetchrow(
      "UPDATE chat_trial_keys SET used = used + 1 WHERE key_hash = $1 AND used < $2 RETURNING used",
      _h(key), TRIAL_CREDITS)
  if row is None:
    if await credits_left(key) is None:
      raise TrialError(401, "trial_unknown", "This trial key is not valid.")
    raise TrialError(402, "trial_used_up", "You've used your 5 Credit Trial.")
  return TRIAL_CREDITS - row["used"]


async def refund(key: str):
  if pool is not None:
    await pool.execute("UPDATE chat_trial_keys SET used = greatest(0, used - 1) WHERE key_hash = $1", _h(key))
