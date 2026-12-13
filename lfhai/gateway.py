"""Gateway - user-facing HTTP API that proxies to the controller."""

from __future__ import annotations

import json
import logging
import os
import secrets
import time
from contextlib import asynccontextmanager

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse

from lfhai.models import SubmitTaskRequest

logger = logging.getLogger("lfhai.gateway")

controller_url: str = "http://localhost:8001"


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Gateway started, controller at %s", controller_url)
    yield


app = FastAPI(title="lfhai Gateway", version="0.1.0", lifespan=lifespan)

_model_cache: dict = {"models": [], "ts": 0.0}


async def _pool_models(ttl: float = 20.0) -> list[str]:
    """Return the model ids the pool currently serves (cached)."""
    now = time.monotonic()
    if _model_cache["models"] and now - _model_cache["ts"] < ttl:
        return _model_cache["models"]
    models: list[str] = []
    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            resp = (await client.get(f"{controller_url}/v1/models")).json()
        items = resp.get("data", resp) if isinstance(resp, dict) else resp
        for item in items or []:
            if isinstance(item, dict):
                mid = item.get("id") or item.get("name")
                if mid:
                    models.append(str(mid))
            elif isinstance(item, str):
                models.append(item)
    except Exception:
        pass
    if models:
        _model_cache["models"] = models
        _model_cache["ts"] = now
    return _model_cache["models"]


async def _resolve_model(requested: str | None) -> str:
    """Map any harness-supplied model id onto a model the pool can serve.

    Harnesses use a stable alias (``lfhai-default``) and rely on the gateway to
    pick a model that actually fits the pool. Preference order:
      1. an explicit, real model the caller asked for
      2. LFHAI_DEFAULT_MODEL (exact id)
      3. first model matching one of LFHAI_MODEL_PREFER (comma list of substrings)
      4. the pool's first model
    """
    models = await _pool_models()
    if not models:
        raise HTTPException(
            status_code=503,
            detail=(
                "No models are available in the pool yet. Start a worker that serves a "
                "model (or pull one into its Ollama), then retry."
            ),
        )
    if requested and requested in models:
        return requested
    default = os.environ.get("LFHAI_DEFAULT_MODEL", "").strip()
    if default and default in models:
        return default
    needles = [
        s.strip().lower()
        for s in os.environ.get("LFHAI_MODEL_PREFER", "").split(",")
        if s.strip()
    ]
    for needle in needles:
        for mid in models:
            if needle in mid.lower():
                return mid
    if models:
        return models[0]
    return requested or "lfhai"


def _sse(event: str, obj: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(obj)}\n\n"


def _anthropic_to_openai(body: dict) -> dict:
    """Translate an Anthropic Messages request into an OpenAI chat request."""
    messages: list[dict] = []
    system = body.get("system")
    if isinstance(system, str) and system:
        messages.append({"role": "system", "content": system})
    elif isinstance(system, list):
        text = "".join(
            b.get("text", "") for b in system
            if isinstance(b, dict) and b.get("type") == "text"
        )
        if text:
            messages.append({"role": "system", "content": text})

    for msg in body.get("messages", []):
        if not isinstance(msg, dict):
            continue
        role = msg.get("role", "user")
        content = msg.get("content")
        if isinstance(content, str):
            messages.append({"role": role, "content": content})
        elif isinstance(content, list):
            parts: list[str] = []
            for block in content:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "text":
                    parts.append(block.get("text", ""))
                elif btype == "tool_use":
                    tool = f"[tool_use {block.get('name')}: {json.dumps(block.get('input'))}]"
                    parts.append(tool)
                elif btype == "tool_result":
                    inner = block.get("content")
                    if isinstance(inner, str):
                        parts.append(inner)
                    elif isinstance(inner, list):
                        parts.extend(
                            b.get("text", "") for b in inner
                            if isinstance(b, dict) and b.get("type") == "text"
                        )
            messages.append({"role": role, "content": "\n".join(p for p in parts if p)})

    return {
        "model": body.get("model", ""),
        "messages": messages,
        "max_tokens": int(body.get("max_tokens") or 1024),
        "temperature": body.get("temperature", 0.7),
        "stream": False,
    }


def _openai_to_anthropic(oai: dict, model: str) -> dict:
    text = ""
    try:
        text = oai["choices"][0]["message"].get("content") or ""
    except Exception:
        pass
    usage = oai.get("usage", {}) if isinstance(oai, dict) else {}
    return {
        "id": "msg_" + secrets.token_hex(12),
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {
            "input_tokens": int(usage.get("prompt_tokens", 0)),
            "output_tokens": int(usage.get("completion_tokens", 0)),
        },
    }


@app.post("/v1/chat/completions")
async def chat_completions(req: SubmitTaskRequest):
    """OpenAI-compatible chat completions endpoint.

    Supports both non-streaming (returns JSON) and streaming (proxies the
    downstream SSE stream) requests on the same endpoint.
    """
    payload = req.model_dump()
    payload["model"] = await _resolve_model(payload.get("model"))

    if req.stream:
        async def proxy_stream():
            try:
                async with httpx.AsyncClient(timeout=300.0) as client:
                    async with client.stream(
                        "POST",
                        f"{controller_url}/v1/chat/completions",
                        json=payload,
                    ) as resp:
                        async for chunk in resp.aiter_bytes():
                            yield chunk
            except httpx.ConnectError:
                pass

        return StreamingResponse(proxy_stream(), media_type="text/event-stream")

    try:
        async with httpx.AsyncClient(timeout=300.0) as client:
            resp = await client.post(
                f"{controller_url}/v1/chat/completions",
                json=payload,
            )
            if resp.status_code != 200:
                raise HTTPException(status_code=resp.status_code, detail=resp.text)
            return resp.json()
    except httpx.ConnectError:
        raise HTTPException(status_code=503, detail="Controller is unreachable")


@app.post("/v1/chat/completions/stream")
async def chat_completions_stream(req: SubmitTaskRequest):
    """Streaming chat completions endpoint."""
    req.stream = True
    req.model = await _resolve_model(req.model)
    try:
        async with httpx.AsyncClient(timeout=300.0) as client:
            async with client.stream(
                "POST",
                f"{controller_url}/v1/chat/completions",
                json=req.model_dump(),
            ) as resp:
                if resp.status_code != 200:
                    body = await resp.aread()
                    raise HTTPException(status_code=resp.status_code, detail=body.decode())

                async def proxy_stream():
                    async for chunk in resp.aiter_bytes():
                        yield chunk

                return StreamingResponse(proxy_stream(), media_type="text/event-stream")
    except httpx.ConnectError:
        raise HTTPException(status_code=503, detail="Controller is unreachable")


@app.get("/v1/models")
async def list_models() -> dict:
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(f"{controller_url}/v1/models")
            return resp.json()
    except httpx.ConnectError:
        raise HTTPException(status_code=503, detail="Controller is unreachable")


@app.get("/v1/nodes")
async def list_nodes() -> list[dict]:
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(f"{controller_url}/api/v1/nodes")
            return resp.json()
    except httpx.ConnectError:
        raise HTTPException(status_code=503, detail="Controller is unreachable")


@app.get("/health")
async def health() -> dict:
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.get(f"{controller_url}/health")
            ctrl_ok = resp.status_code == 200
    except Exception:
        ctrl_ok = False
    return {
        "status": "ok" if ctrl_ok else "degraded",
        "controller": "connected" if ctrl_ok else "disconnected",
    }


@app.post("/v1/messages")
async def anthropic_messages(request: Request):
    """Anthropic-compatible Messages API bridge (for Claude Code).

    Translates to the controller's OpenAI chat endpoint and, when streaming,
    re-emits the deltas as Anthropic SSE events.
    """
    body = await request.json()
    openai_payload = _anthropic_to_openai(body)
    openai_payload["model"] = await _resolve_model(openai_payload.get("model"))

    if not body.get("stream"):
        try:
            async with httpx.AsyncClient(timeout=300.0) as client:
                resp = await client.post(
                    f"{controller_url}/v1/chat/completions", json=openai_payload
                )
                if resp.status_code != 200:
                    raise HTTPException(status_code=resp.status_code, detail=resp.text)
                return _openai_to_anthropic(resp.json(), openai_payload["model"])
        except httpx.ConnectError:
            raise HTTPException(status_code=503, detail="Controller is unreachable")

    openai_payload["stream"] = True

    async def gen():
        msg_id = "msg_" + secrets.token_hex(12)
        yield _sse("message_start", {
            "type": "message_start",
            "message": {
                "id": msg_id, "type": "message", "role": "assistant",
                "model": openai_payload["model"], "content": [],
                "stop_reason": None, "stop_sequence": None,
                "usage": {"input_tokens": 0, "output_tokens": 0},
            },
        })
        yield _sse("content_block_start", {
            "type": "content_block_start", "index": 0,
            "content_block": {"type": "text", "text": ""},
        })
        out_chars = 0
        try:
            async with httpx.AsyncClient(timeout=300.0) as client:
                async with client.stream(
                    "POST", f"{controller_url}/v1/chat/completions", json=openai_payload
                ) as resp:
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        try:
                            delta = chunk["choices"][0].get("delta", {})
                        except (KeyError, IndexError):
                            continue
                        text = delta.get("content")
                        if text:
                            out_chars += len(text)
                            yield _sse("content_block_delta", {
                                "type": "content_block_delta", "index": 0,
                                "delta": {"type": "text_delta", "text": text},
                            })
        except httpx.ConnectError:
            pass
        yield _sse("content_block_stop", {"type": "content_block_stop", "index": 0})
        yield _sse("message_delta", {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn", "stop_sequence": None},
            "usage": {"output_tokens": max(1, out_chars // 4)},
        })
        yield _sse("message_stop", {"type": "message_stop"})

    return StreamingResponse(
        gen(), media_type="text/event-stream", headers={"cache-control": "no-cache"}
    )


@app.post("/v1/messages/count_tokens")
async def anthropic_count_tokens(request: Request) -> dict:
    """Cheap token estimate so Claude Code's pre-flight call succeeds."""
    try:
        body = await request.json()
    except Exception:
        body = {}
    text = json.dumps(body)
    return {"input_tokens": max(1, len(text) // 4)}


def run_gateway(host: str = "0.0.0.0", port: int = 8000, ctrl_url: str = "http://localhost:8001"):
    global controller_url
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
    controller_url = ctrl_url
    logger.info("Starting gateway on %s:%d", host, port)
    uvicorn.run(app, host=host, port=port, log_level="info")
