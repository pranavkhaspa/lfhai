"""CLI tool for managing lfhai cluster."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import click
import httpx


def _default_db_path() -> str:
    from lfhai.config import controller_db_path

    return controller_db_path()


@click.group()
@click.option("--controller", "-c", default="http://localhost:8001", help="Controller URL")
@click.option("--gateway", "-g", default="http://localhost:8000", help="Gateway URL")
@click.pass_context
def main(ctx, controller, gateway):
    """lfh - Local-First Heterogeneous AI Runtime CLI"""
    ctx.ensure_object(dict)
    ctx.obj["controller"] = controller
    ctx.obj["gateway"] = gateway


@main.command()
@click.pass_context
def status(ctx):
    """Show cluster status."""
    ctrl = ctx.obj["controller"]
    gw = ctx.obj["gateway"]

    # Check gateway
    try:
        with httpx.Client(timeout=5) as client:
            resp = client.get(f"{gw}/health")
            gw_data = resp.json()
            click.echo(f"Gateway:     {click.style(gw_data['status'], fg='green')}")
            click.echo(f"  Controller: {gw_data.get('controller', 'unknown')}")
    except Exception:
        click.echo(f"Gateway:     {click.style('unreachable', fg='red')}")

    # Check controller
    try:
        with httpx.Client(timeout=5) as client:
            resp = client.get(f"{ctrl}/health")
            click.echo(f"Controller:  {click.style('ok', fg='green')}")
    except Exception:
        click.echo(f"Controller:  {click.style('unreachable', fg='red')}")
        return

    # List nodes
    try:
        with httpx.Client(timeout=5) as client:
            resp = client.get(f"{ctrl}/api/v1/nodes")
            nodes = resp.json()
            click.echo(f"\nNodes ({len(nodes)}):")
            for n in nodes:
                status_color = "green" if n["status"] == "online" else "red"
                hostname = n.get("hostname", "unknown")
                gpu = n.get("resources", {}).get("gpu")
                gpu_info = f" [{gpu.get('model', '')}]" if gpu and gpu.get("model") else ""
                caps = n.get("capabilities", {}).get("models", [])
                models_info = f" models={caps}" if caps else ""
                click.echo(
                    f"  {n['node_id'][:12]}  "
                    f"{click.style(n['status'], fg=status_color)}  "
                    f"{hostname}{gpu_info}{models_info}"
                )
    except Exception as e:
        click.echo(f"Error listing nodes: {e}")


@main.command()
@click.pass_context
def nodes(ctx):
    """List all registered nodes."""
    ctrl = ctx.obj["controller"]
    try:
        with httpx.Client(timeout=5) as client:
            resp = client.get(f"{ctrl}/api/v1/nodes")
            nodes = resp.json()
            if not nodes:
                click.echo("No nodes registered.")
                return
            click.echo(json.dumps(nodes, indent=2))
    except Exception as e:
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)


@main.command()
@click.argument("model", default="llama3")
@click.argument("prompt")
@click.option("--stream", is_flag=True, help="Stream the response")
@click.pass_context
def chat(ctx, model, prompt, stream):
    """Submit a chat request to the cluster.

    Example: lfh chat llama3 "What is the capital of France?"
    """
    gw = ctx.obj["gateway"]

    messages = [{"role": "user", "content": prompt}]
    payload = {
        "model": model,
        "messages": messages,
        "stream": stream,
    }

    try:
        with httpx.Client(timeout=300) as client:
            if stream:
                with client.stream("POST", f"{gw}/v1/chat/completions", json=payload) as resp:
                    if resp.status_code != 200:
                        click.echo(f"Error: {resp.text}", err=True)
                        sys.exit(1)
                    for line in resp.iter_lines():
                        if line.startswith("data: "):
                            data = line[6:]
                            if data == "[DONE]":
                                click.echo()
                                break
                            chunk = json.loads(data)
                            delta = chunk.get("choices", [{}])[0].get("delta", {})
                            content = delta.get("content", "")
                            click.echo(content, nl=False)
            else:
                resp = client.post(f"{gw}/v1/chat/completions", json=payload)
                if resp.status_code != 200:
                    click.echo(f"Error: {resp.text}", err=True)
                    sys.exit(1)
                result = resp.json()
                content = result.get("choices", [{}])[0].get("message", {}).get("content", "")
                click.echo(content)
    except Exception as e:
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)


@main.command()
@click.pass_context
def models(ctx):
    """List all available models across the cluster."""
    gw = ctx.obj["gateway"]
    try:
        with httpx.Client(timeout=5) as client:
            resp = client.get(f"{gw}/v1/models")
            data = resp.json()
            model_list = data.get("data", [])
            if not model_list:
                click.echo("No models available. Start a worker with Ollama models.")
                return
            for m in model_list:
                click.echo(f"  {m['id']}")
    except Exception as e:
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)


@main.command()
@click.argument("model")
@click.option("--context-size", default=4096, show_default=True)
@click.pass_context
def plan(ctx, model, context_size):
    """Show how the cluster would place MODEL (including RPC shards)."""
    ctrl = ctx.obj["controller"]
    try:
        with httpx.Client(timeout=10) as client:
            resp = client.post(
                f"{ctrl}/api/v1/plan",
                json={"model": model, "context_size": context_size},
            )
            if resp.status_code != 200:
                click.echo(f"Error: {resp.json().get('detail', resp.text)}", err=True)
                sys.exit(1)
            data = resp.json()
            click.echo(data["message"])
            click.echo(json.dumps(data["plan"], indent=2))
    except Exception as e:
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)


@main.command("discover")
@click.option("--timeout", default=3.0, show_default=True, help="Discovery listen time in seconds")
def discover_cmd(timeout):
    """Find lfhai workers on the local network."""
    from lfhai.discovery import discover_nodes

    beacons = discover_nodes(timeout)
    if not beacons:
        click.echo("No workers discovered.")
        return
    for beacon in beacons:
        endpoints = ", ".join(endpoint.endpoint for endpoint in beacon.rpc_endpoints)
        click.echo(
            f"{beacon.node_id[:12]}  {beacon.hostname}  "
            f"{beacon.address}:{beacon.api_port}  rpc={endpoints or 'none'}"
        )


@main.group()
def worker():
    """Worker management commands."""
    pass


@worker.command("start")
@click.option("--controller-url", "-c", default=None,
              help="Controller URL (default: from join credentials, then localhost:8001)")
@click.option("--port", "-p", default=8002, help="Worker HTTP port")
@click.option("--ollama-url", "-o", default="http://localhost:11434", help="Ollama API URL")
@click.option("--credentials", "-cr", default=None, help="Credential file path")
@click.option("--advertise-ip", default=None,
              help="IP advertised to the controller (useful behind NAT/multi-homed)")
@click.option("--rpc", "enable_rpc", is_flag=True,
              help="Expose local memory to the cluster via llama.cpp RPC")
@click.option("--rpc-memory-mb", default=0, show_default=True,
              help="MiB to expose via RPC (default: 70% of free RAM with --rpc)")
@click.option("--rpc-bind", default="127.0.0.1", show_default=True,
              help="RPC bind address; use a trusted LAN IP or 0.0.0.0 on a private network")
@click.option("--rpc-port", default=50052, show_default=True, help="llama.cpp RPC port")
@click.option("--rpc-cpu", "enable_rpc_cpu", is_flag=True, help="Expose a CPU RPC endpoint")
@click.option("--rpc-cpu-memory-mb", default=0, show_default=True)
@click.option("--rpc-cpu-port", default=50053, show_default=True)
@click.option("--rpc-gpu", "enable_rpc_gpu", is_flag=True, help="Expose a GPU RPC endpoint")
@click.option("--rpc-gpu-memory-mb", default=0, show_default=True)
@click.option("--rpc-gpu-port", default=50052, show_default=True)
@click.option("--fit-target-mib", default=0, show_default=True,
              help="llama-server RPC fit target in MiB")
@click.option("--allow-rpc-comm", is_flag=True,
              help="Allow RPC peer chatter; disabled by default")
@click.option("--model-dir", default="", help="Directory containing GGUF model files")
@click.option("--llamacpp-bin", default="llama-server", show_default=True)
@click.option("--rpc-bin", default="ggml-rpc-server", show_default=True)
@click.option("--threads", default=0, show_default=True, help="CPU threads for RPC/llama-server")
def worker_start(
    controller_url, port, ollama_url, credentials, advertise_ip, enable_rpc,
    rpc_memory_mb, rpc_bind, rpc_port, enable_rpc_cpu, rpc_cpu_memory_mb, rpc_cpu_port,
    enable_rpc_gpu, rpc_gpu_memory_mb, rpc_gpu_port, fit_target_mib, allow_rpc_comm,
    model_dir, llamacpp_bin, rpc_bin, threads,
):
    """Start a worker daemon on this machine."""
    from lfhai.worker import run_worker
    run_worker(
        ctrl_url=controller_url,
        worker_port=port,
        ollama=ollama_url,
        credentials=credentials,
        advertise_ip=advertise_ip,
        enable_rpc=enable_rpc,
        rpc_memory=rpc_memory_mb,
        rpc_bind=rpc_bind,
        rpc_listen_port=rpc_port,
        models_path=model_dir,
        server_binary=llamacpp_bin,
        rpc_binary=rpc_bin,
        threads=threads,
        rpc_cpu=enable_rpc_cpu,
        rpc_cpu_memory=rpc_cpu_memory_mb,
        rpc_cpu_listen_port=rpc_cpu_port,
        rpc_gpu=enable_rpc_gpu,
        rpc_gpu_memory=rpc_gpu_memory_mb,
        rpc_gpu_listen_port=rpc_gpu_port,
        fit_target=fit_target_mib,
        allow_rpc_comm=allow_rpc_comm,
    )


@worker.command("status")
@click.option("--url", "-u", default="http://localhost:8002", help="Worker URL")
def worker_status(url):
    """Check worker status."""
    try:
        with httpx.Client(timeout=5) as client:
            resp = client.get(f"{url}/worker/status")
            data = resp.json()
            click.echo(f"Node ID:  {data.get('node_id', 'unknown')}")
            click.echo(f"Status:   {data.get('status', 'unknown')}")
            click.echo(f"Ollama:   {data.get('ollama_url', 'unknown')}")
            models = data.get("models", [])
            click.echo(f"Models:   {', '.join(models) if models else 'none detected'}")
            endpoints = data.get("rpc_endpoints", [])
            if endpoints:
                for endpoint in endpoints:
                    click.echo(
                        f"RPC:      {endpoint.get('endpoint')} "
                        f"({endpoint.get('backend')}, {endpoint.get('memory_mb')} MiB)"
                    )
    except Exception as e:
        click.echo(f"Worker unreachable: {e}", err=True)
        sys.exit(1)


@main.command()
@click.option("--db", default=None, help="Controller DB (default: ~/.lfhai/controller.db)")
@click.pass_context
def controller_cmd(ctx, db):
    """Start the controller."""
    from lfhai.controller import run_controller
    run_controller(db_path=db or _default_db_path())


@main.command()
@click.pass_context
def gateway_cmd(ctx):
    """Start the gateway."""
    from lfhai.gateway import run_gateway
    run_gateway()


@main.group()
def node():
    """Node management commands."""
    pass


def _default_gateway() -> str:
    """Return the Linux default-route gateway IPv4 address, if any."""
    try:
        with open("/proc/net/route") as fh:
            for line in fh.readlines()[1:]:
                fields = line.split()
                if len(fields) >= 3 and fields[1] == "00000000":
                    raw = fields[2]
                    if len(raw) == 8:
                        return ".".join(
                            str(int(raw[i : i + 2], 16)) for i in (6, 4, 2, 0)
                        )
    except OSError:
        pass
    return ""


def _auto_controller_candidates() -> list[str]:
    """Controller URLs to try for tokenless auto-join, best first."""
    hosts: list[str] = []
    gateway = _default_gateway()
    if gateway:
        hosts.append(gateway)
    for host in ("10.42.0.1", "127.0.0.1", "localhost"):
        if host not in hosts:
            hosts.append(host)
    return [f"http://{host}:8001" for host in hosts]


def _normalize_controller(value: str) -> str:
    """Turn '10.42.0.1', 'host:8001' or 'http://host' into a base URL."""
    from urllib.parse import urlparse

    raw = value.strip().rstrip("/")
    if not raw.startswith("http://") and not raw.startswith("https://"):
        raw = "http://" + raw
    parsed = urlparse(raw)
    if not parsed.hostname:
        return raw
    if parsed.port is None:
        return f"{parsed.scheme}://{parsed.hostname}:8001"
    return raw


@node.command("join")
@click.argument("token", required=False)
@click.option("--auto", is_flag=True, help="Auto-join from the hub network (no token)")
@click.option("--controller", "-c", default=None, help="Controller URL for --auto")
@click.option("--credentials", "-cr", default=None, help="Credential file path")
@click.option("--ollama-url", "-o", default="http://localhost:11434", help="Ollama API URL")
def node_join(token, auto, controller, credentials, ollama_url):
    """Join this machine to a cluster using a token, or --auto from the hub AP.

    A token (HOST:PORT:SECRET) carries the controller address and secret. With
    --auto, this machine self-registers when it is on the hub's trusted Wi-Fi
    network (e.g. the "lfhai" access point), so no token is needed.
    """
    from lfhai.credentials import save_credentials
    from lfhai.models import NodeCapabilities, NodeInfo
    from lfhai.worker import _get_system_resources

    resources = _get_system_resources()
    models = _detect_models_sync(ollama_url)
    capabilities = NodeCapabilities(
        models=models,
        has_gpu=resources.gpu is not None,
    )
    node = NodeInfo(
        hostname=resources.hostname,
        resources=resources,
        capabilities=capabilities,
    )

    if auto or not token:
        candidates = (
            [_normalize_controller(controller)]
            if controller
            else _auto_controller_candidates()
        )
        payload = {"node": node.model_dump(), "client_version": "cli-0.1.7"}
        data = None
        controller_url = ""
        errors: list[str] = []
        for base in candidates:
            try:
                with httpx.Client(timeout=6) as client:
                    resp = client.post(f"{base}/api/v1/nodes/autojoin", json=payload)
                if resp.status_code == 200:
                    data = resp.json()
                    controller_url = base
                    break
                errors.append(f"{base} -> {resp.status_code} {resp.text[:160]}")
            except httpx.HTTPError as e:
                errors.append(f"{base} -> {e}")
        if data is None:
            click.echo("Auto-join failed from this network.", err=True)
            for line in errors:
                click.echo(f"  {line}", err=True)
            click.echo(
                "Connect to the hub's 'lfhai' Wi-Fi, or pass --controller URL.",
                err=True,
            )
            sys.exit(1)
    else:
        host, port, secret = _parse_join_token(token)
        if not host:
            click.echo("Invalid token. Expected format: HOST:PORT:SECRET", err=True)
            sys.exit(1)
        controller_url = f"http://{host}:{port}"
        payload = {"token": secret, "node": node.model_dump()}
        try:
            with httpx.Client(timeout=15) as client:
                resp = client.post(
                    f"{controller_url}/api/v1/nodes/join", json=payload
                )
                if resp.status_code != 200:
                    click.echo(
                        f"Join failed ({resp.status_code}): "
                        f"{resp.json().get('detail', resp.text)}",
                        err=True,
                    )
                    sys.exit(1)
                data = resp.json()
        except httpx.HTTPError as e:
            click.echo(
                f"Could not reach controller at {controller_url}: {e}", err=True
            )
            sys.exit(1)

    creds_path = Path(credentials) if credentials else None
    path = save_credentials(
        controller_url, data["node_id"], data["node_secret"], creds_path
    )
    click.echo(click.style("Joined cluster.", fg="green"))
    click.echo(f"  Node ID:     {data['node_id']}")
    click.echo(f"  Controller:  {controller_url}")
    click.echo(f"  Credentials: {path}")
    click.echo("Start the worker with: lfh worker start")


@main.group()
@click.option("--db", default=None, help="Controller DB (default: ~/.lfhai/controller.db)")
@click.pass_context
def token(ctx, db):
    """Manage cluster join tokens (run on the controller machine)."""
    ctx.ensure_object(dict)
    ctx.obj["db"] = db or _default_db_path()


@token.command("create")
@click.option("--ttl-hours", default=1.0, show_default=True, help="Token lifetime in hours")
@click.option("--host", "advertise_host", default=None, help="Advertised controller address")
@click.pass_context
def token_create(ctx, ttl_hours, advertise_host):
    """Mint a join token and print the command to run on a new machine."""
    import asyncio as _asyncio

    from lfhai.registry import NodeRegistry

    async def _create():
        reg = NodeRegistry(ctx.obj["db"])
        await reg.init()
        try:
            token_id, raw_secret, _ = await reg.create_join_token(ttl_hours * 3600)
            return token_id, raw_secret
        finally:
            await reg.close()

    token_id, raw_secret = _asyncio.run(_create())

    host = advertise_host or _detect_advertised_host()
    click.echo(f"Join token {click.style(token_id, bold=True)} created "
               f"(expires in {ttl_hours:g} hour(s))")
    click.echo()
    click.echo("On each machine that should join, run:")
    click.echo()
    click.echo(click.style(f"  lfh node join {host}:8001:{raw_secret}", fg="green", bold=True))
    click.echo()


@token.command("list")
@click.pass_context
def token_list(ctx):
    """List all join tokens and their status."""
    import asyncio as _asyncio

    from lfhai.registry import NodeRegistry

    async def _list():
        reg = NodeRegistry(ctx.obj["db"])
        await reg.init()
        try:
            return await reg.list_join_tokens()
        finally:
            await reg.close()

    tokens = _asyncio.run(_list())
    if not tokens:
        click.echo("No join tokens. Create one with: lfh token create")
        return

    click.echo(f"{'ID':<12} {'Status':<10} {'Node':<28} Expires")
    for t in tokens:
        if t["used_at"]:
            status = "used"
        elif t["expires_at"] < _now():
            status = "expired"
        else:
            status = "active"
        node = t["node_hostname"] or t["node_id"]
        expires = _fmt_time(t["expires_at"])
        click.echo(f"{t['token_id']:<12} {status:<10} {node:<28} {expires}")


@token.command("revoke")
@click.argument("token_id")
@click.pass_context
def token_revoke(ctx, token_id):
    """Revoke a join token."""
    import asyncio as _asyncio

    from lfhai.registry import NodeRegistry

    async def _revoke():
        reg = NodeRegistry(ctx.obj["db"])
        await reg.init()
        try:
            return await reg.revoke_join_token(token_id)
        finally:
            await reg.close()

    ok = _asyncio.run(_revoke())
    if ok:
        click.echo(f"Revoked token {token_id}")
    else:
        click.echo(f"Token {token_id} not found", err=True)
        sys.exit(1)


def _parse_join_token(token: str) -> tuple[str | None, str | None, str | None]:
    """Split TOKEN into (host, port, secret). Accepts an optional scheme prefix."""
    token = token.strip()
    if "://" in token:
        token = token.split("://", 1)[1]
    parts = token.rsplit(":", 2)
    if len(parts) != 3:
        return None, None, None
    host, port, secret = parts
    if not host or not port.isdigit() or not secret:
        return None, None, None
    return host, port, secret


def _detect_models_sync(ollama_url: str) -> list[str]:
    """Best-effort model list from Ollama (worker re-detects on start)."""
    try:
        with httpx.Client(timeout=3) as client:
            resp = client.get(f"{ollama_url}/api/tags")
            if resp.status_code == 200:
                return [m["name"] for m in resp.json().get("models", [])]
    except Exception:
        pass
    return []


def _detect_advertised_host() -> str:
    """Best-effort local IP so the token carries the reachable controller address."""
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "localhost"


def _now() -> float:
    import time
    return time.time()


def _fmt_time(ts: float) -> str:
    import datetime
    return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


# Aliases for the group commands
main.add_command(controller_cmd, name="controller")
main.add_command(gateway_cmd, name="gateway")


if __name__ == "__main__":
    main()
