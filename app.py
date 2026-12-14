import json
import os
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

API_BASE_URL = (os.environ.get("API_BASE_URL") or "https://api.market").strip()
MODEL_NAME = (os.environ.get("MODEL_NAME") or "llama-3.1-8b").strip()
INDEX = Path(__file__).parent / "static" / "index.html"

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/")
def index():
  return FileResponse(INDEX, headers={"Cache-Control": "no-cache"})


@app.get("/health")
def health():
  return {"ok": True}


@app.get("/api/config")
def config():
  return {"model": MODEL_NAME}


def _error(status, message):
  return JSONResponse({"error": message}, status_code=status)


@app.post("/api/chat")
async def chat(request: Request):
  try:
    body = await request.json()
  except ValueError:
    return _error(400, "Invalid request body.")

  api_key = (request.headers.get("x-api-market-key") or "").strip()
  if not api_key:
    return _error(401, "Enter your API.market key in Settings first.")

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
    return _error(502, f"Could not reach the model API: {e}")

  if upstream.status_code >= 400:
    text = (await upstream.aread()).decode(errors="replace")
    await upstream.aclose()
    await client.aclose()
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
      headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
  )


if __name__ == "__main__":
  port = int(os.environ.get("PORT", 7860))
  uvicorn.run(app, host="0.0.0.0", port=port)
