"""luna-voice server: static web app + three thin API routes.

  POST /api/stt    audio (wav)         -> {"text", "ms"}            OpenAI gpt-4o-mini-transcribe
  POST /api/agent  {"session","text"}  -> {"reply", "ms"}           Agentplace published agent (MCP askAgent, Luna model)
  POST /api/tts    {"text","mode"}     -> audio                     OpenAI gpt-4o-mini-tts
       mode=file   -> whole mp3, sent when synthesis is finished (baseline)
       mode=stream -> raw 24 kHz 16-bit PCM, chunked as it is synthesised (the fix)

The browser does VAD, barge-in, turn-taking and all latency timing.
No state is kept server side except the MCP session handshake.
"""
import asyncio
import math
import re
import json
import os
import time
import uuid
from pathlib import Path

import aiohttp
from aiohttp import web

OPENAI_KEY = os.environ["OPENAI_API_KEY"]
AGENT_MCP = os.environ.get("AGENT_MCP_URL", "https://2ddxoiq0aop6.run.agentplace.io/mcp")
STT_MODEL = os.environ.get("STT_MODEL", "gpt-4o-mini-transcribe")
TTS_MODEL = os.environ.get("TTS_MODEL", "gpt-4o-mini-tts")
AGENT_VOICE = os.environ.get("AGENT_VOICE", "coral")
WEB_DIR = Path(os.environ.get("WEB_DIR", Path(__file__).resolve().parent.parent / "web"))
MAX_AUDIO = 4 * 1024 * 1024

# per-IP limits on the OpenAI/agent-backed routes so a public demo cannot drain the key
RATE_WINDOW_S = 600
RATE_LIMITS = {"agent": int(os.environ.get("RATE_AGENT", "30")),  # customer turns per 10 min
               "stt": int(os.environ.get("RATE_STT", "60")),
               "tts": int(os.environ.get("RATE_TTS", "60"))}
RATE_EXEMPT = {x.strip() for x in os.environ.get("RATE_EXEMPT", "").split(",") if x.strip()}
_hits: dict = {}


def client_ip(request: web.Request) -> str:
    # behind the nginx proxy the client address arrives in X-Real-IP
    return request.headers.get("X-Real-IP") or request.remote or "?"


def rate_check(request: web.Request, bucket: str):
    ip = client_ip(request)
    if ip in RATE_EXEMPT:
        return
    now = time.monotonic()
    q = [t for t in _hits.get((ip, bucket), []) if now - t < RATE_WINDOW_S]
    if len(q) >= RATE_LIMITS[bucket]:
        retry = int(RATE_WINDOW_S - (now - q[0])) + 1
        raise web.HTTPTooManyRequests(text=f"rate limit: {RATE_LIMITS[bucket]} {bucket} calls per 10 minutes, retry in {retry} s",
                                      headers={"Retry-After": str(retry)})
    q.append(now)
    _hits[(ip, bucket)] = q
    if len(_hits) > 5000:  # forget idle clients
        for k in [k for k, v in _hits.items() if not v or now - v[-1] > RATE_WINDOW_S]:
            _hits.pop(k, None)

TTS_STYLE = ("Friendly, efficient phone receptionist for a home-services company. "
             "Natural pace, clear diction. Read letters of spelled names one by one.")

MCP_HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}


TOOL_LEAK = re.compile(r"\s*\[Tool Result:[^\]]*\][\s\S]*$")


def clean_reply(text: str) -> str:
    """askAgent sometimes appends internal tool output ("[Tool Result: persistToMemoryBank] ...",
    "[Tool Result: SetSessionLocale] {...}") after the spoken answer. Never read that aloud."""
    return TOOL_LEAK.sub("", text).strip()


class Mcp:
    """Minimal streamable-HTTP MCP client for the published Agentplace agent."""

    def __init__(self, http: aiohttp.ClientSession):
        self.http = http
        self.sid = None
        self.lock = asyncio.Lock()
        self.n = 1

    async def _post(self, body, sid=None):
        h = dict(MCP_HEADERS)
        if sid:
            h["mcp-session-id"] = sid
        async with self.http.post(AGENT_MCP, json=body, headers=h,
                                  timeout=aiohttp.ClientTimeout(total=90)) as r:
            text = await r.text()
            new_sid = r.headers.get("mcp-session-id")
            if r.status >= 400:
                raise web.HTTPBadGateway(text=f"agent mcp {r.status}: {text[:300]}")
        msg = None
        for line in text.splitlines():
            if line.startswith("data:"):
                msg = json.loads(line[5:].strip())
        if msg is None and text.strip().startswith("{"):
            msg = json.loads(text)
        return msg, new_sid

    async def ensure(self):
        async with self.lock:
            if self.sid:
                return
            init = {"jsonrpc": "2.0", "id": 0, "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                               "clientInfo": {"name": "luna-voice", "version": "1.0"}}}
            _, sid = await self._post(init)
            await self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, sid)
            self.sid = sid

    async def ask(self, session: str, message: str) -> str:
        for attempt in range(2):
            await self.ensure()
            self.n += 1
            body = {"jsonrpc": "2.0", "id": self.n, "method": "tools/call",
                    "params": {"name": "askAgent",
                               "arguments": {"message": message, "sessionId": session}}}
            try:
                msg, _ = await self._post(body, self.sid)
            except web.HTTPBadGateway:
                if attempt == 0:
                    self.sid = None  # MCP session expired: re-handshake once
                    continue
                raise
            if msg and "result" in msg:
                parts = [c.get("text", "") for c in msg["result"].get("content", []) if c.get("type") == "text"]
                # the endpoint currently repeats the same text block twice; keep unique blocks in order
                seen, out = set(), []
                for p in parts:
                    if p and p not in seen:
                        seen.add(p)
                        out.append(p)
                return clean_reply(" ".join(out))
            if attempt == 0:
                self.sid = None
                continue
            raise web.HTTPBadGateway(text=f"agent error: {json.dumps(msg)[:300]}")
        return ""


async def stt(request: web.Request):
    rate_check(request, "stt")
    data = await request.read()
    if not data or len(data) > MAX_AUDIO:
        raise web.HTTPBadRequest(text="audio missing or too large")
    prompt = request.query.get("prompt", "")[:400]
    form = aiohttp.FormData()
    form.add_field("file", data, filename="speech.wav", content_type="audio/wav")
    form.add_field("model", STT_MODEL)
    form.add_field("language", "en")
    form.add_field("response_format", "json")
    form.add_field("include[]", "logprobs")
    if prompt:
        form.add_field("prompt", prompt)
    t0 = time.perf_counter()
    async with request.app["http"].post("https://api.openai.com/v1/audio/transcriptions", data=form,
                                        headers={"Authorization": f"Bearer {OPENAI_KEY}"},
                                        timeout=aiohttp.ClientTimeout(total=60)) as r:
        js = await r.json()
    ms = round((time.perf_counter() - t0) * 1000)
    if "text" not in js:
        raise web.HTTPBadGateway(text=json.dumps(js)[:300])
    lps = [t.get("logprob", 0.0) for t in js.get("logprobs") or []]
    # per-token confidence: lets the client flag a transcript the recogniser was unsure about
    conf = None
    low = []
    if lps:
        probs = [math.exp(x) for x in lps]
        conf = round(sum(probs) / len(probs), 3)
        low = [t.get("token", "") for t in js["logprobs"] if math.exp(t.get("logprob", 0.0)) < 0.5]
    return web.json_response({"text": js["text"].strip(), "ms": ms, "conf": conf,
                              "min_conf": round(min(math.exp(x) for x in lps), 3) if lps else None,
                              "low_tokens": low[:20]})


async def agent(request: web.Request):
    rate_check(request, "agent")
    body = await request.json()
    session = str(body.get("session") or "")[:64] or str(uuid.uuid4())
    text = str(body.get("text") or "").strip()[:1000]
    if not text:
        raise web.HTTPBadRequest(text="empty text")
    t0 = time.perf_counter()
    reply = await request.app["mcp"].ask(session, text)
    ms = round((time.perf_counter() - t0) * 1000)
    return web.json_response({"reply": reply, "ms": ms, "session": session})


async def tts(request: web.Request):
    rate_check(request, "tts")
    body = await request.json()
    text = str(body.get("text") or "").strip()[:1500]
    mode = body.get("mode", "file")
    voice = str(body.get("voice") or AGENT_VOICE)[:20]
    if not text:
        raise web.HTTPBadRequest(text="empty text")
    payload = {"model": TTS_MODEL, "voice": voice, "input": text, "instructions": TTS_STYLE,
               "response_format": "pcm" if mode == "stream" else "mp3"}
    http = request.app["http"]
    t0 = time.perf_counter()
    r = await http.post("https://api.openai.com/v1/audio/speech", json=payload,
                        headers={"Authorization": f"Bearer {OPENAI_KEY}"},
                        timeout=aiohttp.ClientTimeout(total=90))
    if r.status != 200:
        err = await r.text()
        r.release()
        raise web.HTTPBadGateway(text=err[:300])
    if mode != "stream":
        audio = await r.read()
        ms = round((time.perf_counter() - t0) * 1000)
        return web.Response(body=audio, content_type="audio/mpeg",
                            headers={"X-TTS-ms": str(ms), "Cache-Control": "no-store"})
    resp = web.StreamResponse(headers={"Content-Type": "application/octet-stream",
                                       "X-Audio-Format": "pcm_s16le;rate=24000;channels=1",
                                       "Cache-Control": "no-store", "X-Accel-Buffering": "no"})
    await resp.prepare(request)
    try:
        async for chunk in r.content.iter_any():
            await resp.write(chunk)
    except (ConnectionResetError, asyncio.CancelledError):
        pass  # barge-in: browser aborted the stream
    finally:
        r.release()
    return resp


@web.middleware
async def headers_mw(request, handler):
    resp = await handler(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    if request.path in ("/", "/index.html") or request.path.endswith((".js", ".css", ".html")):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


async def index(request):
    return web.FileResponse(WEB_DIR / "index.html")


async def on_start(app):
    app["http"] = aiohttp.ClientSession()
    app["mcp"] = Mcp(app["http"])


async def on_stop(app):
    await app["http"].close()


def make_app():
    app = web.Application(client_max_size=MAX_AUDIO + 1024, middlewares=[headers_mw])
    app.on_startup.append(on_start)
    app.on_cleanup.append(on_stop)
    app.router.add_post("/api/stt", stt)
    app.router.add_post("/api/agent", agent)
    app.router.add_post("/api/tts", tts)
    app.router.add_get("/api/health", lambda r: web.json_response({"ok": True}))
    app.router.add_get("/", index)
    app.router.add_static("/", WEB_DIR, show_index=False)
    return app


if __name__ == "__main__":
    web.run_app(make_app(), host=os.environ.get("HOST", "0.0.0.0"), port=int(os.environ.get("PORT", "8171")))
