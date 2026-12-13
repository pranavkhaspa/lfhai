"""Thin HTTP client for the lfhai controller / gateway (desktop side)."""

from __future__ import annotations

import time

import httpx

from lfhai.models import NodeInfo

GATEWAY_PORT = 8000


class HubError(RuntimeError):
    pass


class HubClient:
    def __init__(self, base_url: str, timeout: float = 4.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    @property
    def gateway_url(self) -> str:
        host = self.base_url.split("://", 1)[-1].rsplit(":", 1)[0]
        return f"http://{host}:{GATEWAY_PORT}"

    @property
    def openai_base(self) -> str:
        return f"{self.gateway_url}/v1"

    def _get(self, path: str) -> httpx.Response:
        return httpx.get(f"{self.base_url}{path}", timeout=self.timeout)

    def health(self) -> bool:
        try:
            return self._get("/health").status_code < 500
        except Exception:
            return False

    def hub(self) -> dict:
        return self._get("/api/v1/hub").json()

    def nodes(self) -> list[dict]:
        return self._get("/api/v1/nodes").json()

    def remove_node(self, node_id: str) -> bool:
        try:
            resp = httpx.delete(f"{self.base_url}/api/v1/nodes/{node_id}", timeout=self.timeout)
            return resp.status_code < 400
        except Exception:
            return False

    def _models_from_nodes(self, nodes: list[dict], timeout: float = 35.0) -> list[str]:
        """Models an online, recently-heartbeated worker can actually serve.

        Filters out pending/offline nodes and nodes whose heartbeat has lapsed
        but which the controller has not reaped yet, so the UI never offers a
        model that would fail to dispatch.
        """
        now = time.time()
        models: set[str] = set()
        for node in nodes:
            if node.get("status") not in ("online", "busy"):
                continue
            heartbeat = float(node.get("last_heartbeat") or 0)
            if heartbeat and now - heartbeat > timeout:
                continue
            caps = node.get("capabilities") or {}
            for mid in caps.get("models") or []:
                if mid:
                    models.add(str(mid))
        return sorted(models)

    def models(self) -> list[str]:
        """Runnable models across the pool (online workers with the artifact)."""
        try:
            runnable = self._models_from_nodes(self.nodes())
        except Exception:
            runnable = []
        if runnable:
            return runnable
        try:
            data = self._get("/v1/models").json()
        except Exception:
            return []
        items = data.get("data", data if isinstance(data, list) else [])
        out = []
        for item in items:
            if isinstance(item, dict):
                mid = item.get("id") or item.get("name")
                if mid:
                    out.append(str(mid))
            elif isinstance(item, str):
                out.append(item)
        return out

    def autojoin(self, node: NodeInfo) -> tuple[str, str]:
        """Join via the trusted-subnet auto-join path. Returns (node_id, secret)."""
        resp = httpx.post(
            f"{self.base_url}/api/v1/nodes/autojoin",
            json={"node": node.model_dump(mode="json"), "client_version": "desktop"},
            timeout=self.timeout,
        )
        if resp.status_code == 403:
            raise HubError(
                "Auto-join refused: this machine is not on the hub's trusted network. "
                "Use a join token from `lfh token create`."
            )
        if resp.status_code != 200:
            raise HubError(f"auto-join failed ({resp.status_code}): {resp.text}")
        data = resp.json()
        return data["node_id"], data["node_secret"]

    def join(self, token: str, node: NodeInfo) -> tuple[str, str]:
        """Join using a one-time controller token."""
        resp = httpx.post(
            f"{self.base_url}/api/v1/nodes/join",
            json={"token": token, "node": node.model_dump(mode="json")},
            timeout=self.timeout,
        )
        if resp.status_code != 200:
            raise HubError(f"join failed ({resp.status_code}): {resp.text}")
        data = resp.json()
        return data["node_id"], data["node_secret"]
