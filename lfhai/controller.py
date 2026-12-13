"""Controller - the central coordinator for lfhai cluster."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import secrets
import time
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import StreamingResponse

from lfhai.models import (
    AutoJoinRequest,
    ExecutionPlan,
    Heartbeat,
    JoinRequest,
    JoinResponse,
    NodeInfo,
    NodeStatus,
    SubmitTaskRequest,
)
from lfhai.planner import PlanningError, make_plan
from lfhai.registry import NodeRegistry, TaskStore
from lfhai.router import TaskRouter

logger = logging.getLogger("lfhai.controller")

# Global state
registry: NodeRegistry | None = None
task_store: TaskStore | None = None
router: TaskRouter | None = None
controller_db_path: str = "lfhai.db"
JOIN_GUIDANCE = "Run: lfh node join <token> (get a token with: lfh token create)"

# Plaintext per-node secrets kept in MEMORY ONLY (never written to disk).
# Recovered from the Authorization header on each register/heartbeat, so a
# controller restart needs no persisted plaintext. Used to authenticate
# controller -> worker task dispatch.
_node_secrets: dict[str, str] = {}

# Source subnets allowed to auto-join without a token. On the UNO Q hub the
# The Wi-Fi AP hands out 10.42.0.0/24 and the WPA2 password is the trust
# boundary. 100.64.0.0/10 is Tailscale's CGNAT range: devices already
# authenticated to the tailnet can auto-join without a token. RFC1918 LAN
# ranges (10/8, 172.16/12, 192.168/16) are also trusted so a phone on the home
# Wi-Fi can discover and join the hub without typing an address. Override with
# LFHAI_AUTOJOIN_CIDRS="10.42.0.0/24,192.168.1.0/24".
AUTOJOIN_CIDRS: tuple[str, ...] = tuple(
    cidr.strip()
    for cidr in os.environ.get(
        "LFHAI_AUTOJOIN_CIDRS",
        "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10,127.0.0.1/32,::1/128",
    ).split(",")
    if cidr.strip()
)


def ip_allowed_for_autojoin(host: str | None) -> bool:
    """True if a client address falls inside a trusted auto-join subnet."""
    if not host:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    for cidr in AUTOJOIN_CIDRS:
        try:
            if address in ipaddress.ip_network(cidr, strict=False):
                return True
        except ValueError:
            logger.warning("Ignoring invalid auto-join CIDR: %s", cidr)
    return False


def _bearer_secret(authorization: str | None) -> str | None:
    """Extract the raw secret from an Authorization: Bearer header."""
    if not authorization:
        return None
    scheme, _, rest = authorization.partition(" ")
    if scheme.lower() != "bearer" or not rest:
        return None
    return rest.strip()


async def heartbeat_checker():
    """Background task that marks stale nodes offline."""
    while True:
        if registry:
            stale = await registry.mark_offline_stale_nodes()
            if stale:
                logger.warning("Nodes went offline: %s", stale)
        await asyncio.sleep(5)


async def init_controller(db_path: str = "lfhai.db"):
    """Initialize the controller's global state."""
    global registry, task_store, router
    registry = NodeRegistry(db_path)
    await registry.init()
    router = TaskRouter(registry)
    task_store = TaskStore(registry._db)
    asyncio.create_task(heartbeat_checker())
    logger.info("Controller initialized")


async def shutdown_controller():
    """Clean up the controller's global state."""
    global registry
    if registry:
        await registry.close()
        registry = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_controller(controller_db_path)
    yield
    await shutdown_controller()


app = FastAPI(title="lfhai Controller", version="0.1.0", lifespan=lifespan)


# --- Node Management ---


async def _admit_node(node_info: NodeInfo, reuse_existing: bool = False) -> JoinResponse:
    """Register a node, mint its secret, and leave it PENDING until heartbeat.

    When reuse_existing is set (auto-join), a node that matches on hostname and
    IP reuses its node_id instead of creating a duplicate. This keeps re-pairs
    idempotent when the app restarts or its credentials are lost.
    """
    node_id = f"worker-{node_info.hostname or 'node'}-{secrets.token_urlsafe(4)}"
    if reuse_existing and node_info.hostname and node_info.resources.ip:
        for existing in await registry.list_nodes(include_offline=True):
            if (
                existing.hostname == node_info.hostname
                and existing.resources.ip == node_info.resources.ip
            ):
                node_id = existing.node_id
                break
    node = node_info.model_copy(update={"node_id": node_id})
    registered = await registry.register(node)

    node_secret = secrets.token_urlsafe(24)
    await registry.set_node_secret(registered.node_id, node_secret)
    _node_secrets[registered.node_id] = node_secret
    # Joined nodes are placeholders until the worker registers/heartbeats;
    # keep them out of routing in the meantime.
    await registry.set_node_status(registered.node_id, NodeStatus.PENDING.value)
    return JoinResponse(node_id=registered.node_id, node_secret=node_secret)


@app.post("/api/v1/nodes/join")
async def join_cluster(req: JoinRequest) -> JoinResponse:
    """Admit a new node using a controller-issued join token.

    Validates the one-time token, assigns a server-side node ID, and hands
    back a per-node secret used to authenticate register/heartbeat calls.
    """
    token_id = await registry.consume_join_token(req.token)
    if not token_id:
        raise HTTPException(
            status_code=401, detail=f"Invalid, expired, or used join token. {JOIN_GUIDANCE}"
        )

    result = await _admit_node(req.node)
    await registry.mark_join_token_used(token_id, result.node_id, req.node.hostname)
    logger.info("Node joined cluster: %s (%s)", req.node.hostname, result.node_id)
    return result


@app.post("/api/v1/nodes/autojoin")
async def autojoin_cluster(req: AutoJoinRequest, request: Request) -> JoinResponse:
    """Admit a node without a token when it comes from a trusted subnet.

    Intended for devices already on the hub's Wi-Fi AP, where possession of the
    network (WPA2 password) is the trust boundary. Requests from any other
    source are rejected and must use the token flow.
    """
    client_host = request.client.host if request.client else None
    if not ip_allowed_for_autojoin(client_host):
        raise HTTPException(
            status_code=403,
            detail=f"Auto-join is only allowed from the hub network. {JOIN_GUIDANCE}",
        )
    logger.info("Auto-joining node from trusted subnet %s: %s", client_host, req.node.hostname)
    return await _admit_node(req.node, reuse_existing=True)


@app.post("/api/v1/nodes/register")
async def register_node(
    node: NodeInfo,
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict:
    secret = _bearer_secret(authorization)
    if not await registry.verify_node(node.node_id, secret or ""):
        existing = await registry.get_node(node.node_id)
        client_host = request.client.host if request.client else None
        # A worker keeps its node_id + secret across restarts, but a DB reset or
        # prune can delete its row. Re-admit it (same identity) from the trusted
        # hub/tailnet subnets instead of stranding the lane on 401/404 forever.
        if existing is None and secret and ip_allowed_for_autojoin(client_host):
            await registry.register(node)
            await registry.set_node_secret(node.node_id, secret)
            _node_secrets[node.node_id] = secret
            logger.warning(
                "Re-admitted node with lost registry row from trusted subnet %s: %s",
                client_host,
                node.node_id,
            )
            return {"status": "ok", "node_id": node.node_id, "recovered": True}
        raise HTTPException(status_code=401, detail=f"Not authorized. {JOIN_GUIDANCE}")
    if secret:
        _node_secrets[node.node_id] = secret
    registered = await registry.register(node)
    logger.info("Node registered: %s (%s)", registered.hostname, registered.node_id)
    return {"status": "ok", "node_id": registered.node_id}


@app.post("/api/v1/nodes/heartbeat")
async def node_heartbeat(hb: Heartbeat, authorization: str | None = Header(default=None)) -> dict:
    existing = await registry.get_node(hb.node_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Node not registered")
    secret = _bearer_secret(authorization)
    if not await registry.verify_node(hb.node_id, secret or ""):
        raise HTTPException(status_code=401, detail=f"Not authorized. {JOIN_GUIDANCE}")
    if secret:
        _node_secrets[hb.node_id] = secret
    ok = await registry.heartbeat(hb)
    if not ok:
        raise HTTPException(status_code=404, detail="Node not registered")
    return {"status": "ok"}


@app.get("/api/v1/nodes")
async def list_nodes() -> list[dict]:
    nodes = await registry.list_nodes(include_offline=True)
    return [n.model_dump() for n in nodes]


@app.get("/api/v1/nodes/{node_id}")
async def get_node(node_id: str) -> dict:
    node = await registry.get_node(node_id)
    if not node:
        raise HTTPException(status_code=404, detail="Node not found")
    return node.model_dump()


@app.delete("/api/v1/nodes/{node_id}")
async def remove_node(node_id: str) -> dict:
    ok = await registry.remove_node(node_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Node not found")
    return {"status": "removed"}


# --- Task Management ---


async def _dispatch_to_worker(
    worker_url: str,
    payload: dict,
    auth: str | None = None,
    transport=None,
) -> dict:
    """Send a (non-streaming) inference task to a worker and return the parsed JSON.

    Streaming requests are proxied separately in chat_completions. Both use
    the node secret as an Authorization: Bearer credential so only the
    controller can dispatch work to a node.
    """
    import httpx as _httpx

    headers = {"Authorization": f"Bearer {auth}"} if auth else None
    async with _httpx.AsyncClient(timeout=None, transport=transport) as hc:
        resp = await hc.post(f"{worker_url}/worker/task", json=payload, headers=headers)
        resp.raise_for_status()
        return resp.json()


async def _plan_request(model: str, context_size: int):
    """Plan placement from the current node registry snapshot."""
    if registry is None:
        raise PlanningError("Controller registry is not initialized")
    await registry.mark_offline_stale_nodes()
    nodes = await registry.list_nodes()
    return make_plan(model, nodes, context_size=context_size)


@app.post("/api/v1/plan")
async def create_plan(payload: dict) -> dict:
    """Show how a model would be placed without dispatching a task."""
    model = str(payload.get("model", "llama3"))
    context_size = int(payload.get("context_size", 4096))
    try:
        placement = await _plan_request(model, context_size)
    except PlanningError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {
        "plan": placement.plan.model_dump(mode="json"),
        "message": placement.message,
    }


@app.post("/v1/chat/completions")
async def chat_completions(req: SubmitTaskRequest):
    """OpenAI-compatible chat completions endpoint."""
    import httpx as _httpx

    try:
        placement = await _plan_request(req.model, req.max_tokens + 1024)
    except PlanningError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    plan: ExecutionPlan = placement.plan
    node = await registry.get_node(plan.coordinator_node_id)
    if not node:
        raise HTTPException(status_code=503, detail="Planned worker disappeared")

    messages = [m.model_dump() for m in req.messages]
    node_secret = _node_secrets.get(node.node_id)
    if not node_secret:
        raise HTTPException(
            status_code=503,
            detail=f"No dispatch credential for node '{node.node_id}'. "
            "Node must complete register before dispatch.",
        )

    await task_store.create_task(req.task_id, req.model, messages)
    await task_store.update_task(req.task_id, status="dispatched", assigned_node=node.node_id)

    worker_port = node.api_port or 8002
    worker_url = f"http://{node.resources.ip}:{worker_port}"
    payload = {
        "model": req.model,
        "messages": messages,
        "temperature": req.temperature,
        "max_tokens": req.max_tokens,
        "stream": req.stream,
        "task_id": req.task_id,
        "shard_plan": plan.model_dump(mode="json"),
    }

    try:
        await task_store.update_task(req.task_id, status="running", started_at=time.time())

        if req.stream:

            async def proxy_sse():
                headers = {"Authorization": f"Bearer {node_secret}"}
                async with _httpx.AsyncClient(timeout=None) as pc:
                    endpoint = f"{worker_url}/worker/task"
                    async with pc.stream("POST", endpoint, json=payload, headers=headers) as stream:
                        if stream.status_code != 200:
                            body = await stream.aread()
                            error = {"error": {"message": body.decode(errors="replace")}}
                            yield f"data: {json.dumps(error)}\n\n"
                            yield "data: [DONE]\n\n"
                            return
                        async for chunk in stream.aiter_bytes():
                            yield chunk

            return StreamingResponse(proxy_sse(), media_type="text/event-stream")

        result = await _dispatch_to_worker(worker_url, payload, auth=node_secret)
        await task_store.update_task(
            req.task_id, status="completed", result=str(result), completed_at=time.time()
        )
        choices = result.get("choices") or []
        if choices:
            content = choices[0].get("message", {}).get("content", "")
        else:
            content = result.get("message", {}).get("content", "")
        return {
            "id": result.get("id") or f"chatcmpl-{req.task_id[:8]}",
            "object": "chat.completion",
            "model": req.model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
            "usage": result.get("usage") or {"completion_tokens": result.get("eval_count", 0)},
        }
    except Exception as e:
        await task_store.update_task(
            req.task_id, status="failed", error=str(e), completed_at=time.time()
        )
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/v1/models")
async def list_models() -> dict:
    """List models that an online worker can actually serve right now.

    Pending (joined but not registered), stale and offline nodes are skipped so
    clients never see models that would only fail to dispatch (e.g. a 503 "No
    worker has a GGUF file").
    """
    await registry.mark_offline_stale_nodes()
    nodes = await registry.list_nodes()
    models = set()
    for node in nodes:
        if node.status not in (NodeStatus.ONLINE, NodeStatus.BUSY):
            continue
        models.update(node.capabilities.models)
    return {
        "object": "list",
        "data": [{"id": m, "object": "model", "owned_by": "lfhai"} for m in sorted(models)],
    }


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "component": "controller"}


@app.get("/api/v1/hub")
async def hub_status() -> dict:
    """Live stats for the machine acting as the hub (the controller host).

    The UNO Q / hub is not a worker, so it never appears in /api/v1/nodes.
    This exposes its CPU/RAM/disk so apps can show hub telemetry directly.
    """
    import platform as _platform

    import psutil

    memory = psutil.virtual_memory()
    load = None
    if hasattr(os, "getloadavg"):
        try:
            load = list(os.getloadavg())
        except OSError:
            load = None
    return {
        "hostname": _platform.node(),
        "platform": _platform.platform(),
        "machine": _platform.machine(),
        "cores": psutil.cpu_count() or 1,
        "cpu_usage_pct": psutil.cpu_percent(interval=0.1),
        "memory_total_bytes": memory.total,
        "memory_used_bytes": memory.used,
        "memory_available_bytes": memory.available,
        "disk_free_bytes": psutil.disk_usage("/").free,
        "load_avg": load,
        "autojoin_cidrs": list(AUTOJOIN_CIDRS),
    }


@app.get("/api/v1/tasks/{task_id}")
async def get_task(task_id: str) -> dict:
    task = await task_store.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


def run_controller(host: str = "0.0.0.0", port: int = 8001, db_path: str | None = None):
    global controller_db_path
    if db_path is None:
        from lfhai.config import controller_db_path as _default_db_path

        db_path = _default_db_path()
    controller_db_path = db_path
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
    logger.info("Starting controller on %s:%d", host, port)
    uvicorn.run(app, host=host, port=port, log_level="info")
