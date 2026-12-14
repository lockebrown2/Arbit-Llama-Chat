import json
import os
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

import trial

API_BASE_URL = (os.environ.get("API_BASE_URL") or "https://api.market").strip()
MODEL_NAME = (os.environ.get("MODEL_NAME") or "llama-3.1-8b").strip()
INDEX = Path(__file__).parent / "static" / "index.html"

# 5 Credit Trial messages skip API.market and go straight to the runpod-serverless service, which accepts
# API.market's shared secret (TRIAL_SECRET in header TRIAL_SECRET_HEADER) and meters the caller named in TRIAL_USER_HEADER.
TRIAL_BASE_URL = (os.environ.get("TRIAL_BASE_URL") or "").strip().rstrip("/")
TRIAL_SECRET = (os.environ.get("TRIAL_SECRET") or "").strip()
TRIAL_SECRET_HEADER = (os.environ.get("TRIAL_SECRET_HEADER") or "x-rapidapi-proxy-secret").strip()
TRIAL_USER_HEADER = (os.environ.get("TRIAL_USER_HEADER") or "x-rapidapi-user").strip()


@asynccontextmanager
async def lifespan(_app):
  if TRIAL_BASE_URL and TRIAL_SECRET:
    await trial.start()
  else:
    print("trial: off (no TRIAL_BASE_URL or TRIAL_SECRET)")
  yield
  await trial.stop()


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


@app.get("/")
def index():
  return FileResponse(INDEX, headers={"Cache-Control": "no-cache"})


@app.get("/health")
def health():
  return {"ok": True}


@app.get("/api/config")
def config():
  return {"model": MODEL_NAME, "trial": {"enabled": trial.enabled(), "credits": trial.TRIAL_CREDITS,
                                         "hours": trial.TRIAL_HOURS}}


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
  key = (request.headers.get("x-api-market-key") or "").strip()
  left = await trial.credits_left(key) if trial.is_trial(key) else None
  if left is None:
    return _error(404, "Not a trial key.", "trial_unknown")
  return {"credits_left": left, "credits": trial.TRIAL_CREDITS}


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
  if system_prompt:
    messages.append({"role": "system", "content": system_prompt})
  for m in body.get("messages") or []:
    role, content = m.get("role"), m.get("content")
    if role in ("user", "assistant") and isinstance(content, str) and content:
      messages.append({"role": role, "content": content})
  if not messages or messages[-1]["role"] != "user":
    return _error(400, "Send a message first.")

  is_trial = trial.is_trial(api_key)
  extra = {}
  if is_trial:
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
  payload = {"model": MODEL_NAME, "messages": messages, "stream": True}

  client = httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0))
  try:
    upstream = await client.send(
        client.build_request("POST", endpoint_url, headers=headers, json=payload),
        stream=True,
    )
  except httpx.HTTPError as e:
    await client.aclose()
    if is_trial:
      await trial.refund(api_key)
    return _error(502, f"Could not reach the model API: {e}")

  if upstream.status_code >= 400:
    text = (await upstream.aread()).decode(errors="replace")
    await upstream.aclose()
    await client.aclose()
    if is_trial:
      await trial.refund(api_key)
      # the trial's own credentials failing is our problem, not the visitor's key
      status = 502 if upstream.status_code in (401, 403) else upstream.status_code
      return _error(status, f"The trial service returned an error ({upstream.status_code}). Try again shortly.")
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


if __name__ == "__main__":
  port = int(os.environ.get("PORT", 7860))
  uvicorn.run(app, host="0.0.0.0", port=port)
