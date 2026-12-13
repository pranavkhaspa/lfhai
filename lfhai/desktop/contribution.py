"""Contribution supervisor: join the pool and run a worker as a subprocess."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field

from lfhai.config import lfhai_home
from lfhai.credentials import load_credentials, save_credentials
from lfhai.desktop.client import HubClient, HubError
from lfhai.desktop.discovery import advertise_ipv4, local_ipv4
from lfhai.models import NodeCapabilities, NodeInfo

CREDENTIALS_NAME = "desktop-credentials.json"


@dataclass
class ContributionConfig:
    controller_url: str
    worker_port: int = 8002
    enable_gpu: bool = True
    gpu_mb: int = 0
    gpu_port: int = 50052
    enable_cpu: bool = False
    cpu_mb: int = 0
    cpu_port: int = 50053
    bind_lan: bool = True
    advertise_ip: str | None = None
    model_dir: str = ""
    llamacpp_bin: str = "llama-server"
    rpc_bin: str = "ggml-rpc-server"
    threads: int = 0
    join_token: str = ""
    extra_env: dict[str, str] = field(default_factory=dict)


def _credentials_path():
    return lfhai_home() / CREDENTIALS_NAME


class Contribution:
    """Owns the lifecycle of a single worker subprocess."""

    def __init__(self, on_log=None) -> None:
        self._proc: subprocess.Popen | None = None
        self._reader: threading.Thread | None = None
        self.logs: deque[str] = deque(maxlen=2000)
        self.on_log = on_log
        self.node_id: str = ""
        self.last_error: str = ""

    # ------------------------------------------------------------------ state
    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def tail(self, n: int = 40) -> list[str]:
        return list(self.logs)[-n:]

    def _log(self, line: str) -> None:
        self.logs.append(line)
        if self.on_log:
            try:
                self.on_log(line)
            except Exception:
                pass

    # ------------------------------------------------------------- credentials
    def _join(self, cfg: ContributionConfig) -> dict:
        path = _credentials_path()
        creds = load_credentials(path)
        if creds and creds.get("controller", "").rstrip("/") == cfg.controller_url.rstrip("/"):
            return creds
        client = HubClient(cfg.controller_url)
        resources = _safe_resources(cfg)
        node = NodeInfo(
            hostname=resources.hostname,
            resources=resources,
            capabilities=NodeCapabilities(backends=_safe_backends()),
            api_port=cfg.worker_port,
        )
        if cfg.join_token:
            node_id, secret = client.join(cfg.join_token, node)
        else:
            node_id, secret = client.autojoin(node)
        save_credentials(cfg.controller_url, node_id, secret, path=path)
        return {"controller": cfg.controller_url, "node_id": node_id, "node_secret": secret}

    # --------------------------------------------------------------- lifecycle
    def _argv(self, cfg: ContributionConfig, advert: str) -> list[str]:
        if getattr(sys, "frozen", False):
            base = [sys.executable]
        else:
            base = [sys.executable, "-m", "lfhai"]
        args = base + [
            "worker", "start",
            "-c", cfg.controller_url,
            "-p", str(cfg.worker_port),
            "-cr", str(_credentials_path()),
            "--advertise-ip", advert,
            "--rpc-bind", "0.0.0.0" if cfg.bind_lan else "127.0.0.1",
        ]
        if cfg.enable_gpu:
            args += ["--rpc-gpu", "--rpc-gpu-memory-mb", str(cfg.gpu_mb),
                     "--rpc-gpu-port", str(cfg.gpu_port)]
        if cfg.enable_cpu:
            args += ["--rpc-cpu", "--rpc-cpu-memory-mb", str(cfg.cpu_mb),
                     "--rpc-cpu-port", str(cfg.cpu_port)]
        if cfg.model_dir:
            args += ["--model-dir", cfg.model_dir]
        if cfg.llamacpp_bin:
            args += ["--llamacpp-bin", cfg.llamacpp_bin]
        if cfg.rpc_bin:
            args += ["--rpc-bin", cfg.rpc_bin]
        if cfg.threads:
            args += ["--threads", str(cfg.threads)]
        return args

    def start(self, cfg: ContributionConfig) -> None:
        if self.running:
            return
        self.last_error = ""
        creds = self._join(cfg)
        self.node_id = creds["node_id"]
        advert = cfg.advertise_ip or advertise_ipv4(cfg.controller_url)

        env = dict(os.environ)
        env.update(cfg.extra_env)
        # CPU lanes must not grab the GPU.
        if cfg.enable_cpu and not cfg.enable_gpu:
            env["CUDA_VISIBLE_DEVICES"] = ""

        argv = self._argv(cfg, advert)
        self._log(f"$ {' '.join(argv)}")
        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True
        self._proc = subprocess.Popen(
            argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1, env=env, **kwargs,
        )
        self._reader = threading.Thread(target=self._pump, daemon=True)
        self._reader.start()

    def _pump(self) -> None:
        proc = self._proc
        if not proc or not proc.stdout:
            return
        for line in proc.stdout:
            self._log(line.rstrip("\n"))
        code = proc.wait()
        if code not in (0, None) and not self.last_error:
            self.last_error = f"worker exited with code {code}"
        self._log(f"[worker exited: {code}]")

    def stop(self, timeout: float = 8.0) -> None:
        proc = self._proc
        self._proc = None
        if not proc or proc.poll() is not None:
            return
        try:
            if os.name == "nt":
                proc.terminate()
            else:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                if os.name == "nt":
                    proc.kill()
                else:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except Exception:
                pass


# ------------------------------------------------------------------ helpers
def _safe_resources():
    from lfhai.models import NodeResources
    try:
        from lfhai.worker import _get_system_resources
        return _get_system_resources()
    except Exception:
        return NodeResources(hostname=os.environ.get("COMPUTERNAME", "desktop"), ip=local_ipv4())


def _safe_backends() -> list[str]:
    try:
        from lfhai.worker import detect_backends
        return detect_backends()
    except Exception:
        return ["cpu"]


def wait_until_online(controller_url: str, node_id: str, timeout: float = 25.0) -> bool:
    """Poll the controller until ``node_id`` reports online."""
    client = HubClient(controller_url)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            for node in client.nodes():
                if node.get("node_id") == node_id and node.get("status") == "online":
                    return True
        except Exception:
            pass
        time.sleep(1.5)
    return False
