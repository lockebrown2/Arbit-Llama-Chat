"""Server voice for the page: speech to text and text to speech from the voice server on the chat model's GPU
(runpod-serverless gateway, /v1/voice/*). Free for any Arbit key (the message itself costs the usual 0.1
credit). When it is unavailable the page uses the browser's own speech, as before.

  GET  /api/voice         {"available": bool}
  POST /api/voice/tts     {"text", "voice"?, "speed"?} with x-api-market-key -> audio/wav
  WS   /api/voice/stt     first message {"type":"auth","key":...}, then 16 kHz PCM16 frames and control
                          messages; JSON events back (see the gateway's voice/server.py)
"""
import asyncio
import hashlib
import json
import os
import time

import httpx
import websockets
from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response

router = APIRouter()
BASE = ""                    # set by app.py: the gateway's /v1 address (TRIAL_BASE_URL), or VOICE_BASE_URL
HEADERS: dict = {}           # set by app.py: the gateway's shared-secret header
USER_HEADER = "x-rapidapi-user"
_check = None                # set by app.py: async (key) -> bool, the same check as saved history
MAX_TTS_CHARS = 1000
STT_MAX_SECONDS = 15 * 60    # one listening session; the page opens a new one when needed
_ok: dict[str, float] = {}
_status = {"at": 0.0, "available": False}


def _err(status, message):
  return JSONResponse({"error": {"message": message}}, status_code=status)


async def key_ok(key: str) -> bool:
  if not key or not _check:
    return False
  h = hashlib.sha256(key.encode()).hexdigest()
  if time.time() - _ok.get(h, 0) < 600:
    return True
  if await _check(key):
    _ok[h] = time.time()
    return True
  return False


def _hdr(key):
  return {**HEADERS, USER_HEADER: "chat-voice-" + key[-8:]}


@router.get("/api/voice")
async def status():
  if not BASE:
    return {"available": False}
  now = time.time()
  if now - _status["at"] > 15:
    _status["at"] = now
    try:
      async with httpx.AsyncClient(timeout=6) as c:
        r = await c.get(f"{BASE}/voice/status", headers=_hdr("status00"))
      _status["available"] = r.status_code == 200 and bool(r.json().get("available"))
    except (httpx.HTTPError, ValueError):
      _status["available"] = False
  return {"available": _status["available"]}


@router.post("/api/voice/tts")
async def tts(request: Request):
  key = (request.headers.get("x-api-market-key") or "").strip()
  if not BASE:
    return _err(503, "Voice is off on this server.")
  if not await key_ok(key):
    return _err(401, "Log in with an Arbit key to use voice.")
  try:
    body = await request.json()
  except ValueError:
    return _err(400, "Invalid request body.")
  text = str(body.get("text") or "").strip()[:MAX_TTS_CHARS]
  if not text:
    return _err(400, "No text.")
  payload = {"text": text, "voice": str(body.get("voice") or "af_heart"), "speed": body.get("speed") or 1.0}
  try:
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=8)) as c:
      r = await c.post(f"{BASE}/voice/tts", json=payload, headers=_hdr(key))
  except httpx.HTTPError:
    _status["at"] = 0
    return _err(502, "Could not reach the voice server.")
  if r.status_code != 200:
    _status["at"] = 0
    return _err(r.status_code if r.status_code < 500 else 502, "Voice is not available right now.")
  return Response(r.content, media_type="audio/wav", headers={"Cache-Control": "no-store"})


@router.websocket("/api/voice/stt")
async def stt(ws: WebSocket):
  await ws.accept()
  try:
    first = json.loads(await asyncio.wait_for(ws.receive_text(), 10))
  except (asyncio.TimeoutError, ValueError, WebSocketDisconnect, RuntimeError, KeyError):
    await _close(ws, 4400)
    return
  key = str(first.get("key") or "").strip() if first.get("type") == "auth" else ""
  if not BASE or not await key_ok(key):
    await _send(ws, {"type": "error", "message": "Log in with an Arbit key to use voice."})
    await _close(ws, 4401)
    return
  url = BASE.replace("https://", "wss://", 1).replace("http://", "ws://", 1) + "/voice/stt"
  try:
    async with websockets.connect(url, additional_headers=_hdr(key), max_size=1 << 20, open_timeout=10) as up:
      async def down():
        try:
          async for m in up:
            await (ws.send_text(m) if isinstance(m, str) else ws.send_bytes(m))
        except (WebSocketDisconnect, RuntimeError, websockets.exceptions.WebSocketException):
          pass

      async def upward():
        try:
          while True:
            m = await ws.receive()
            if m["type"] == "websocket.disconnect":
              return
            if m.get("bytes") is not None:
              await up.send(m["bytes"])
            elif m.get("text") is not None:
              await up.send(m["text"])
        except (WebSocketDisconnect, RuntimeError, websockets.exceptions.WebSocketException):
          pass

      tasks = [asyncio.create_task(down()), asyncio.create_task(upward())]
      await asyncio.wait(tasks, timeout=STT_MAX_SECONDS, return_when=asyncio.FIRST_COMPLETED)
      for t in tasks:
        t.cancel()
  except (OSError, websockets.exceptions.WebSocketException) as e:
    _status["at"] = 0
    print(f"voice: stt relay failed: {type(e).__name__}: {e}")
    await _send(ws, {"type": "error", "message": "Voice is not available right now."})
  await _close(ws, 1000)


async def _send(ws, obj):
  try:
    await ws.send_text(json.dumps(obj))
  except (RuntimeError, WebSocketDisconnect):
    pass


async def _close(ws, code):
  try:
    await ws.close(code=code)
  except (RuntimeError, WebSocketDisconnect):
    pass
