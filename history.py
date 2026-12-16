"""Chat history saved on the server per key, so a logged-in visitor sees the same chats on any browser.

Rows are keyed by sha256(key), never the key itself. Only real Arbit keys get server history: a credits key the
agent accepts (checked once and remembered for 10 minutes) or this site's own trial key. API.market keys and
logged-out visitors keep history in their browser. Uses trial.pool, the same Postgres as the trial keys."""
import hashlib
import json
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

import trial

MAX_CHATS = 200          # per key; the oldest are dropped
MAX_BYTES = 1_000_000    # one chat's JSON

router = APIRouter()
_ok: dict[str, float] = {}  # key hash -> when the agent last accepted it
_check = None               # set by app.py: async (key) -> bool


def _h(key: str) -> str:
  return hashlib.sha256(key.encode()).hexdigest()


def _err(status: int, msg: str):
  return JSONResponse({"detail": {"message": msg, "code": "history"}}, status_code=status)


async def start():
  if trial.pool:
    await trial.pool.execute("""CREATE TABLE IF NOT EXISTS chat_history (
        key_hash text NOT NULL, id text NOT NULL, title text NOT NULL DEFAULT '', role text, system text,
        messages jsonb NOT NULL DEFAULT '[]', updated bigint NOT NULL, PRIMARY KEY (key_hash, id))""")


async def _owner(request: Request):
  """The key's hash, or an error response."""
  if not trial.pool:
    return _err(503, "Saved history is off on this server.")
  key = (request.headers.get("x-api-market-key") or "").strip()
  if not key or not (key.startswith("akc-") or trial.is_trial(key)):
    return _err(401, "Log in with an Arbit key to save history.")
  h = _h(key)
  if time.time() - _ok.get(h, 0) > 600:
    if not await _check(key):
      return _err(401, "That key was not accepted.")
    _ok[h] = time.time()
  return h


@router.get("/api/history")
async def list_chats(request: Request):
  h = await _owner(request)
  if not isinstance(h, str):
    return h
  rows = await trial.pool.fetch(
    "SELECT id, title, updated FROM chat_history WHERE key_hash=$1 ORDER BY updated DESC LIMIT $2", h, MAX_CHATS)
  return {"chats": [dict(r) for r in rows]}


@router.get("/api/history/{cid}")
async def get_chat(cid: str, request: Request):
  h = await _owner(request)
  if not isinstance(h, str):
    return h
  r = await trial.pool.fetchrow(
    "SELECT id, title, role, system, messages, updated FROM chat_history WHERE key_hash=$1 AND id=$2", h, cid)
  if not r:
    return _err(404, "That chat was deleted.")
  d = dict(r)
  d["messages"] = json.loads(d["messages"])
  return d


@router.put("/api/history/{cid}")
async def put_chat(cid: str, request: Request):
  h = await _owner(request)
  if not isinstance(h, str):
    return h
  raw = await request.body()
  if len(raw) > MAX_BYTES or len(cid) > 40:
    return _err(413, "This chat is too long to save.")
  try:
    b = json.loads(raw)
    msgs = [{"role": str(m["role"]), "content": str(m["content"])} for m in b.get("messages") or []]
  except (ValueError, KeyError, TypeError, AttributeError):
    return _err(400, "Not a chat.")
  updated = int(b.get("updated") or time.time() * 1000)
  await trial.pool.execute(
    """INSERT INTO chat_history (key_hash, id, title, role, system, messages, updated) VALUES ($1,$2,$3,$4,$5,$6,$7)
       ON CONFLICT (key_hash, id) DO UPDATE SET title=$3, role=$4, system=$5, messages=$6, updated=$7""",
    h, cid, str(b.get("title") or "Chat")[:80], str(b.get("role") or "")[:40] or None,
    (b.get("system") if isinstance(b.get("system"), str) else None), json.dumps(msgs), updated)
  await trial.pool.execute(
    """DELETE FROM chat_history WHERE key_hash=$1 AND id IN (
         SELECT id FROM chat_history WHERE key_hash=$1 ORDER BY updated DESC OFFSET $2)""", h, MAX_CHATS)
  return {"ok": True}


@router.delete("/api/history/{cid}")
async def delete_chat(cid: str, request: Request):
  h = await _owner(request)
  if not isinstance(h, str):
    return h
  await trial.pool.execute("DELETE FROM chat_history WHERE key_hash=$1 AND id=$2", h, cid)
  return {"ok": True}


@router.delete("/api/history")
async def clear_chats(request: Request):
  h = await _owner(request)
  if not isinstance(h, str):
    return h
  await trial.pool.execute("DELETE FROM chat_history WHERE key_hash=$1", h)
  return {"ok": True}
