import json
import os
import re
from urllib.parse import quote
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse

import agentchat
import history
import trial
import voice

API_BASE_URL = (os.environ.get("API_BASE_URL") or "https://api.market").strip()
MODEL_NAME = (os.environ.get("MODEL_NAME") or "llama-3.1-8b").strip()
# Input limits, in characters (about 4 per token). A message over MAX_INPUT_CHARS is refused before it costs a
# credit; older turns are left out once the conversation passes MAX_CONTEXT_CHARS.
MAX_INPUT_CHARS = int(os.environ.get("MAX_INPUT_CHARS") or 4000)
MAX_SYSTEM_CHARS = int(os.environ.get("MAX_SYSTEM_CHARS") or 2000)
MAX_CONTEXT_CHARS = int(os.environ.get("MAX_CONTEXT_CHARS") or 16000)
INDEX = Path(__file__).parent / "static" / "index.html"

# 5 Credit Trial messages skip API.market and go straight to the runpod-serverless service, which accepts
# API.market's shared secret (TRIAL_SECRET in header TRIAL_SECRET_HEADER) and meters the caller named in TRIAL_USER_HEADER.
TRIAL_BASE_URL = (os.environ.get("TRIAL_BASE_URL") or "").strip().rstrip("/")
TRIAL_SECRET = (os.environ.get("TRIAL_SECRET") or "").strip()
TRIAL_SECRET_HEADER = (os.environ.get("TRIAL_SECRET_HEADER") or "x-rapidapi-proxy-secret").strip()
TRIAL_USER_HEADER = (os.environ.get("TRIAL_USER_HEADER") or "x-rapidapi-user").strip()

# Arbit credits: keys from the Arbit agent (akc-..., and its trial-... keys) share one balance with the agent, which
# keeps it. A message costs 0.1 credit (POST {AGENT_URL}/api/credits/charge with the user's key), given back if the model
# call fails; the model call goes the trial route (our gateway, TRIAL_SECRET). Buying credits is proxied to the agent,
# which runs the Stripe checkout and sends the buyer back here.
AGENT_URL = (os.environ.get("AGENT_URL") or "https://agent.arbitapi.com").strip().rstrip("/")
# The free trial is the agent's (TRIAL_CREDITS credits, shared with the agent): the page gets it from the agent's public
# address directly, so the one-trial-per-network limit sees the visitor's IP.
AGENT_PUBLIC_URL = (os.environ.get("AGENT_PUBLIC_URL") or "https://agent.arbitapi.com").strip().rstrip("/")
_plans = {"at": 0.0, "data": None}


async def key_kind(key: str) -> str:
  """agent: an Arbit credits key; chat_trial: this site's own 5 Credit Trial; market: an API.market key."""
  if key.startswith("akc-"):
    return "agent"
  if trial.is_trial(key):
    return "chat_trial" if await trial.credits_left(key) is not None else "agent"
  return "market"


async def agent_call(method: str, path: str, key: str | None = None, **kw) -> httpx.Response:
  headers = {"Authorization": f"Bearer {key}"} if key else {}
  async with httpx.AsyncClient(timeout=20) as c:
    return await c.request(method, AGENT_URL + path, headers=headers, **kw)


def _agent_error(r: httpx.Response):
  try:
    d = r.json().get("detail")
  except ValueError:
    d = None
  msg = (d.get("message") if isinstance(d, dict) else d) or f"The Arbit agent answered {r.status_code}."
  code = d.get("code") if isinstance(d, dict) else None
  if r.status_code == 401:
    code = code or "key_invalid"
  return _error(r.status_code if r.status_code < 500 else 502, msg, code)


@asynccontextmanager
async def lifespan(_app):
  if TRIAL_BASE_URL and TRIAL_SECRET:
    await trial.start()
    try:
      await history.start()
    except Exception as e:  # noqa: BLE001
      print(f"history: off, {type(e).__name__}: {e}")
  else:
    print("trial: off (no TRIAL_BASE_URL or TRIAL_SECRET)")
  yield
  await trial.stop()


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


async def _history_key_ok(key: str) -> bool:
  if await key_kind(key) == "chat_trial":
    return True
  try:
    return (await agent_call("GET", "/api/trial", key)).status_code == 200
  except httpx.HTTPError:
    return False


history._check = _history_key_ok
app.include_router(history.router)
# Server voice runs on the chat model's GPU, reached through the same gateway as trial messages (VOICE_BASE_URL overrides)
voice.BASE = (os.environ.get("VOICE_BASE_URL") or (TRIAL_BASE_URL if TRIAL_SECRET else "")).strip().rstrip("/")
voice.HEADERS = {TRIAL_SECRET_HEADER: TRIAL_SECRET} if TRIAL_SECRET else {}
voice.USER_HEADER = TRIAL_USER_HEADER
voice._check = _history_key_ok
app.include_router(voice.router)


@app.post("/api/vlog")
async def _vlog(request: Request):
  """Voice events from a page opened with ?vlog=1, to debug hands-free on phones and tablets (one log line each)."""
  print("VLOG", (await request.body())[:300].decode(errors="replace").replace("\n", " "), flush=True)
  return {"ok": True}


# Arbit Chat is no longer a product of its own: the chat page lives on as the Arbit Live Demo Sandbox at
# arbitapi.com/demo-bot (arbit-landing proxies that path to GET /demo-bot here), the target Arbit Agent registers on,
# starts a trial on and chats with. On chat.arbitapi.com the page redirects there; the API stays on this host, and
# Arbit Agent's Chat mode keeps loading /?embed=agent in its frame.
SITE_URL = (os.environ.get("SITE_URL") or "https://arbitapi.com").strip().rstrip("/")
CHAT_PUBLIC_URL = (os.environ.get("CHAT_PUBLIC_URL") or "https://chat.arbitapi.com").strip().rstrip("/")
REDIRECT_HOSTS = {h.strip().lower() for h in (os.environ.get("CHAT_REDIRECT_HOSTS") or "chat.arbitapi.com").split(",") if h.strip()}
SITE_ORIGINS = [o.strip() for o in (os.environ.get("SITE_ORIGINS") or "https://arbitapi.com,https://www.arbitapi.com").split(",") if o.strip()]
# the sandbox page on arbitapi.com calls this API from the browser, so trial limits still see the visitor's own IP
app.add_middleware(CORSMiddleware, allow_origins=SITE_ORIGINS, allow_methods=["GET", "POST", "DELETE", "PUT", "PATCH"],
                   allow_headers=["*"], expose_headers=["X-Credits-Left", "X-Trial-Left", "X-Frame-N"], max_age=600)
SANDBOX_HEAD = ('<meta name="robots" content="noindex"><script>window.ARBIT_CHAT_API = %s;</script>'
                '<style>.sandbox-banner{display:block!important}</style>')


@app.get("/")
def index(request: Request):
  if (request.url.hostname or "").lower() in REDIRECT_HOSTS and request.query_params.get("embed") != "agent":
    q = request.url.query
    return RedirectResponse(f"{SITE_URL}/demo-bot" + ("?" + q if q else ""), status_code=301)
  return FileResponse(INDEX, headers={"Cache-Control": "no-cache"})


@app.get("/demo-bot")
def demo_bot():
  """The sandbox page: this chat with its banner, calling this API at CHAT_PUBLIC_URL."""
  html = INDEX.read_text().replace("</head>", SANDBOX_HEAD % json.dumps(CHAT_PUBLIC_URL) + "</head>", 1)
  return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


_ICONS = {"favicon.ico": "image/x-icon", "favicon.svg": "image/svg+xml", "apple-touch-icon.png": "image/png"}


def _icon(name: str):
  return FileResponse(INDEX.parent / name, media_type=_ICONS[name], headers={"Cache-Control": "public, max-age=86400"})


for _n in _ICONS:  # favicons at the site root, where browsers and link previews look for them
  app.add_api_route("/" + _n, (lambda n=_n: _icon(n)), methods=["GET"], include_in_schema=False)


@app.get("/health")
def health():
  return {"ok": True}


async def agent_plans() -> dict | None:
  """The agent's packs and free trial, kept a minute."""
  import time
  if _plans["data"] is None or time.time() - _plans["at"] > 60:
    try:
      r = await agent_call("GET", "/api/billing/plans")
      if r.status_code == 200:
        _plans.update(at=time.time(), data=r.json())
    except (httpx.HTTPError, ValueError):
      pass
  return _plans["data"]


@app.get("/api/config")
async def config():
  p = await agent_plans() or {}
  t = p.get("trial") or {}
  return {"model": MODEL_NAME, "limits": {"input": MAX_INPUT_CHARS, "system": MAX_SYSTEM_CHARS,
                                          "context": MAX_CONTEXT_CHARS},
          "trial": {"enabled": bool(t.get("enabled")), "credits": t.get("credits"),
                    "hours": t.get("hours") or 72, "agent_url": AGENT_PUBLIC_URL}}


def _error(status, message, code=None):
  return JSONResponse({"error": message, **({"code": code} if code else {})}, status_code=status)


@app.post("/api/trial")
async def new_trial(request: Request):
  try:
    return await trial.mint(request)
  except trial.TrialError as e:
    return _error(e.status, e.message, e.code)


@app.post("/api/agent-ip")
async def agent_ip(request: Request):
  """The Arbit browser agent reports its address so its Standard browser can start more than one trial."""
  if not trial.agent_report(request, request.headers.get("x-agent-secret", "")):
    return _error(401, "Wrong or missing secret.")
  return {"ok": True, "minutes": trial.AGENT_EXEMPT_MINUTES}


@app.get("/api/trial")
async def trial_status(request: Request):
  """Credits left: on this site's 5 Credit Trial (kind chat_trial) or an Arbit credits key (kind trial or credits)."""
  key = (request.headers.get("x-api-market-key") or "").strip()
  kind = await key_kind(key) if key else "market"
  if kind == "agent":
    try:
      r = await agent_call("GET", "/api/trial", key)
    except httpx.HTTPError:
      return _error(502, "Could not reach the Arbit agent for your balance.")
    if r.status_code != 200:
      return _agent_error(r)
    a = r.json()
    if a.get("credits") is None:
      return _error(404, "This key has no credit balance.", "no_credits")
    return {"kind": a["kind"], "credits_left": a["credits"], "used": a.get("used"), "concurrent": a.get("concurrent"),
            "tier": a.get("tier"), "buy": True, "overage": a.get("overage")}
  left = await trial.credits_left(key) if kind == "chat_trial" else None
  if left is None:
    return _error(404, "Not a trial key.", "trial_unknown")
  return {"kind": "chat_trial", "credits_left": left, "credits": trial.TRIAL_CREDITS}


@app.get("/api/billing/plans")
async def billing_plans():
  return await agent_plans() or {"enabled": False, "plans": []}


@app.post("/api/billing/checkout")
async def billing_checkout(request: Request):
  """A Stripe checkout for a credit pack, for the key you are logged in with if it is an Arbit key, else a new key."""
  try:
    body = await request.json()
  except ValueError:
    return _error(400, "Invalid request body.")
  key = (request.headers.get("x-api-market-key") or "").strip()
  own = key if key and await key_kind(key) == "agent" else None
  scheme = "http" if request.url.hostname in ("localhost", "127.0.0.1") else "https"
  port = f":{request.url.port}" if scheme == "http" and request.url.port else ""
  try:
    r = await agent_call("POST", "/api/billing/checkout", own,
                         json={"plan": body.get("plan"), "return_to": f"{scheme}://{request.url.hostname}{port}/"})
  except httpx.HTTPError:
    return _error(502, "Could not reach the checkout. Try again shortly.")
  return r.json() if r.status_code == 200 else _agent_error(r)


@app.post("/api/billing/confirm/{session_id}")
async def billing_confirm(session_id: str, request: Request):
  key = (request.headers.get("x-api-market-key") or "").strip()
  own = key if key and await key_kind(key) == "agent" else None
  try:
    r = await agent_call("POST", f"/api/billing/confirm/{session_id}", own)
  except httpx.HTTPError:
    return _error(502, "Could not reach the checkout. Try again shortly.")
  return r.json() if r.status_code == 200 else _agent_error(r)


async def give_back(api_key: str, is_trial: bool, refund_token: str | None):
  """The message failed before the model answered: its credit comes back."""
  if is_trial:
    await trial.refund(api_key)
  elif refund_token:
    try:
      await agent_call("POST", "/api/credits/refund", json={"refund_token": refund_token})
    except httpx.HTTPError as e:
      print(f"credits: refund failed: {e}")


@app.post("/api/chat")
async def chat(request: Request):
  try:
    body = await request.json()
  except ValueError:
    return _error(400, "Invalid request body.")

  api_key = (request.headers.get("x-api-market-key") or "").strip()
  if not api_key:
    return _error(401, "Log in with your API.market key first.")

  messages = []
  system_prompt = (body.get("system") or "").strip()
  if len(system_prompt) > MAX_SYSTEM_CHARS:
    return _error(400, f"Instructions are too long: {len(system_prompt):,} characters, the limit is "
                       f"{MAX_SYSTEM_CHARS:,}.", "input_too_long")
  for m in body.get("messages") or []:
    role, content = m.get("role"), m.get("content")
    if role in ("user", "assistant") and isinstance(content, str) and content:
      messages.append({"role": role, "content": content})
  if not messages or messages[-1]["role"] != "user":
    return _error(400, "Send a message first.")
  if len(messages[-1]["content"]) > MAX_INPUT_CHARS:
    return _error(400, f"Message is too long: {len(messages[-1]['content']):,} characters, the limit is "
                       f"{MAX_INPUT_CHARS:,}. Shorten it or split it up.", "input_too_long")
  # keep the newest turns that fit; the oldest go first (the new message always stays)
  budget = MAX_CONTEXT_CHARS - len(system_prompt) - len(messages[-1]["content"])
  keep = [messages[-1]]
  for m in reversed(messages[:-1]):
    budget -= len(m["content"])
    if budget < 0:
      break
    keep.append(m)
  messages = list(reversed(keep))
  while messages[0]["role"] != "user":  # a trimmed history starts on a user turn
    messages.pop(0)
  during = body.get("during") if isinstance(body.get("during"), dict) else None
  if during:  # a message sent while a browser task runs: Llama answers now, from what the task has shown so far
    messages.insert(0, {"role": "system", "content": agentchat.during_prompt(during)})
  if system_prompt:
    messages.insert(0, {"role": "system", "content": system_prompt})

  kind = await key_kind(api_key)
  is_trial = kind == "chat_trial"
  use_agent = body.get("agent") is True and not during
  web = use_agent and body.get("web") is True  # the chat page's "Enable web agent" (flat 3 credits a task)
  if web and not trial.AGENT_EXEMPT_SECRET:
    return _error(503, "The web agent is not set up on this site yet.")
  if use_agent and kind != "agent":
    return _error(403, "The browser agent needs an Arbit key: it runs on your Arbit credits. Get one free at "
                       "agent.arbitapi.com.", "agent_key")
  extra = {}
  refund_token = None
  # Arbit Agent's Chat mode (the page in its frame) orchestrates the agent: those messages and voice are free, the
  # agent's steps are what cost credits. The key is still checked with the agent before the model is called.
  orchestrate = body.get("orchestrate") is True and not web
  if kind == "agent":
    if not (TRIAL_BASE_URL and TRIAL_SECRET):
      return _error(503, "Arbit credits are not set up on this site yet.")
    try:
      r = await (agent_call("GET", "/api/trial", api_key) if orchestrate
                 else agent_call("POST", "/api/credits/charge", api_key, json={"n": 1}))
    except httpx.HTTPError:
      return _error(502, "Could not reach the Arbit agent to check your key. Try again shortly.")
    if r.status_code != 200:
      return _agent_error(r)
    paid = r.json()
    if orchestrate:
      extra["X-Credits-Left"] = str(paid.get("credits"))
    else:
      refund_token = paid["refund_token"]
      extra["X-Credits-Left"] = str(paid["credits_left"])
    endpoint_url = f"{TRIAL_BASE_URL}/chat/completions"
    headers = {"Content-Type": "application/json", TRIAL_SECRET_HEADER: TRIAL_SECRET,
               TRIAL_USER_HEADER: "chat-akc-" + api_key[-8:]}
  elif is_trial:
    try:
      extra["X-Trial-Left"] = str(await trial.use_credit(api_key))
    except trial.TrialError as e:
      return _error(e.status, e.message, e.code)
    endpoint_url = f"{TRIAL_BASE_URL}/chat/completions"
    headers = {"Content-Type": "application/json", TRIAL_SECRET_HEADER: TRIAL_SECRET,
               TRIAL_USER_HEADER: "chat-trial-" + api_key[-8:]}  # its own rate limit per trial
  else:
    endpoint_url = f"{API_BASE_URL.rstrip('/')}/chat/completions"
    headers = {"Content-Type": "application/json", "x-api-market-key": api_key}
  if use_agent:
    return _agent_turn(request, api_key, headers, messages, body.get("session_id"), refund_token, extra,
                       body.get("stealth") is True and not web, web, {} if web else _task_opts(body))
  payload = {"model": MODEL_NAME, "messages": messages, "stream": True}

  client = httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0))
  try:
    upstream = await client.send(
        client.build_request("POST", endpoint_url, headers=headers, json=payload),
        stream=True,
    )
  except httpx.HTTPError as e:
    await client.aclose()
    await give_back(api_key, is_trial, refund_token)
    return _error(502, f"Could not reach the model API: {e}")

  if upstream.status_code >= 400:
    text = (await upstream.aread()).decode(errors="replace")
    await upstream.aclose()
    await client.aclose()
    await give_back(api_key, is_trial, refund_token)
    if is_trial or refund_token:
      # the trial's own credentials failing is our problem, not the visitor's key
      status = 502 if upstream.status_code in (401, 403) else upstream.status_code
      return _error(status, f"The model service returned an error ({upstream.status_code}). Try again shortly.")
    return _error(upstream.status_code, f"API error ({upstream.status_code}): {text[:500]}")

  async def relay():
    try:
      async for line in upstream.aiter_lines():
        if not line.startswith("data:"):
          continue
        data = line[5:].strip()
        if data == "[DONE]":
          break
        try:
          delta = json.loads(data)["choices"][0].get("delta", {}).get("content")
        except (ValueError, KeyError, IndexError, TypeError):
          continue
        if delta:
          yield delta
    except httpx.HTTPError as e:
      yield f"\n\n[Connection to the model API was interrupted: {e}]"
    finally:
      await upstream.aclose()
      await client.aclose()

  return StreamingResponse(
      relay(),
      media_type="text/plain; charset=utf-8",
      headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", **extra},
  )


def _task_opts(body: dict) -> dict:
  """Arbit Agent's Chat mode sends its task settings (max steps, search first, follow-ups) and files from Upload."""
  opts = {}
  n = body.get("max_steps")
  if isinstance(n, int) and not isinstance(n, bool):
    opts["max_steps"] = max(1, min(100, n))
  if body.get("search") in ("auto", "off"):
    opts["search"] = body["search"]
  if body.get("keep") is False:
    opts["keep"] = False
  files = body.get("files")
  if isinstance(files, list):
    ok = [{"name": str(f["name"])[:200], "data": f["data"]} for f in files[:5]
          if isinstance(f, dict) and isinstance(f.get("name"), str) and f["name"].strip()
          and isinstance(f.get("data"), str) and 0 < len(f["data"]) <= 21_000_000]
    if ok:
      opts["files"] = ok
  return opts


def _agent_turn(request: Request, api_key: str, headers: dict, messages: list[dict], sid, refund_token, extra: dict,
                stealth: bool = False, web: bool = False, opts: dict | None = None):
  """Browser agent on: the model may run an agent task with the user's key (agentchat.py). The reply is NDJSON events;
  the message costs its usual 0.1 credit and the agent charges its steps on the same balance."""
  style = messages.pop(0)["content"] if messages[0]["role"] == "system" else ""
  sid = sid if isinstance(sid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,40}", sid) else None
  client = httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0))
  agent_client = httpx.AsyncClient(timeout=20, headers={"Authorization": f"Bearer {api_key}"})
  state = {"spoke": False}

  async def complete(msgs, max_tokens):
    payload = {"model": MODEL_NAME, "messages": msgs, "stream": True, "max_tokens": max_tokens, "temperature": 0.3}
    async with client.stream("POST", f"{TRIAL_BASE_URL}/chat/completions", headers=headers, json=payload) as up:
      if up.status_code >= 400:
        raise RuntimeError(f"model service error {up.status_code}")
      async for line in up.aiter_lines():
        if not line.startswith("data:"):
          continue
        data = line[5:].strip()
        if data == "[DONE]":
          break
        try:
          delta = json.loads(data)["choices"][0].get("delta", {}).get("content")
        except (ValueError, KeyError, IndexError, TypeError):
          continue
        if delta:
          state["spoke"] = True
          yield delta

  async def agent(method, path, **kw):
    if web and path == "/run":  # flat-priced task: the agent trusts it only with the shared secret
      kw["headers"] = {"x-agent-secret": trial.AGENT_EXEMPT_SECRET}
    return await agent_client.request(method, AGENT_URL + path, **kw)

  async def charge():
    """The web agent's extra 2.9 credits (the message paid 0.1): a refund token, or None when the key can't pay."""
    try:
      r = await agent_call("POST", "/api/credits/charge", api_key, json={"n": agentchat.WEB_EXTRA_TENTHS})
    except httpx.HTTPError:
      return None
    if r.status_code != 200:
      return None
    return r.json()["refund_token"]

  async def refund(token):
    await give_back(api_key, False, token)

  turn = agentchat.Turn(complete, agent, sid, style, stealth, web, charge, refund, opts or {})

  async def relay():
    try:
      async for e in turn.run(messages, request):
        yield e
    except (httpx.HTTPError, RuntimeError) as e:
      if not state["spoke"]:
        await give_back(api_key, False, refund_token)
      print(f"chat agent: turn failed: {type(e).__name__}: {e}")
      msg = "Sorry, I couldn't reach the model just now. Try again in a moment."
      yield agentchat.ev(type="error", message=msg)
    finally:
      await client.aclose()
      await agent_client.aclose()

  return StreamingResponse(relay(), media_type="application/x-ndjson",
                           headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", **extra})


def _tid_ok(tid: str) -> bool:
  return bool(re.fullmatch(r"[A-Za-z0-9_-]{1,40}", tid))


@app.get("/api/agent/frame/{tid}")
async def agent_frame(tid: str, request: Request):
  """The agent's live browser view for an agent card (an <img> can't send the key header)."""
  key = (request.headers.get("x-api-market-key") or "").strip()
  if not key or not _tid_ok(tid):
    return _error(400, "Bad request.")
  try:
    r = await agent_call("GET", f"/api/tasks/{tid}/frame", key)
  except httpx.HTTPError:
    return _error(502, "Could not reach the Arbit agent.")
  if r.status_code != 200:
    return Response(status_code=r.status_code)
  return Response(r.content, media_type=r.headers.get("content-type", "image/jpeg"), headers={"Cache-Control": "no-store"})


@app.get("/api/agent/file/{tid}/{name:path}")
async def agent_file(tid: str, name: str, request: Request):
  """A file the agent made during a task, for the agent card's download buttons."""
  key = (request.headers.get("x-api-market-key") or "").strip()
  if not key or not _tid_ok(tid) or not name or ".." in name.split("/"):
    return _error(400, "Bad request.")
  try:
    r = await agent_call("GET", f"/api/tasks/{tid}/files/{quote(name)}", key)
  except httpx.HTTPError:
    return _error(502, "Could not reach the Arbit agent.")
  if r.status_code != 200:
    return _error(r.status_code, "That file is not available.")
  fn = name.split("/")[-1]
  return Response(r.content, media_type=r.headers.get("content-type", "application/octet-stream"),
                  headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fn)}", "Cache-Control": "no-store"})


@app.post("/api/agent/stop/{tid}")
async def agent_stop(tid: str, request: Request):
  key = (request.headers.get("x-api-market-key") or "").strip()
  if not key or not _tid_ok(tid):
    return _error(400, "Bad request.")
  try:
    r = await agent_call("POST", f"/api/tasks/{tid}/stop", key)
  except httpx.HTTPError:
    return _error(502, "Could not reach the Arbit agent.")
  return JSONResponse({"ok": r.status_code < 400}, status_code=200 if r.status_code < 400 else r.status_code)


if __name__ == "__main__":
  port = int(os.environ.get("PORT", 7860))
  uvicorn.run(app, host="0.0.0.0", port=port)
