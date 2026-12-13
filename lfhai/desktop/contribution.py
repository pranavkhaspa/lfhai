"""Contribution supervisor: join the pool and run a worker as a subprocess."""

from __future__ import annotations

import logging
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from collections import deque
from dataclasses import dataclass, field

import httpx

from lfhai.config import lfhai_home
from lfhai.credentials import load_credentials, save_credentials
from lfhai.desktop.client import HubClient
from lfhai.desktop.discovery import advertise_ipv4, local_ipv4
from lfhai.models import NodeCapabilities, NodeInfo

CREDENTIALS_NAME = "desktop-credentials.json"
log = logging.getLogger("lfhai.desktop.contribution")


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
    ollama_url: str = "http://localhost:11434"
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
    def _stored_identity_ok(self, cfg: ContributionConfig, creds: dict) -> bool:
        """Confirm a saved node identity still exists on the controller.

        Nodes can be removed from the hub (or the controller database reset)
        while the desktop still holds the old secret. Reusing such an identity
        makes the worker fail registration with ``401 Not authorized``, so we
        verify before trusting the cache.
        """
        node_id = creds.get("node_id")
        if not node_id:
            return False
        try:
            nodes = HubClient(cfg.controller_url).nodes()
        except Exception as exc:  # noqa: BLE001
            log.debug("could not verify stored identity (%s); reusing it", exc)
            return True
        return any(n.get("node_id") == node_id for n in nodes)

    def _join(self, cfg: ContributionConfig) -> dict:
        path = _credentials_path()
        creds = load_credentials(path)
        if creds and creds.get("controller", "").rstrip("/") == cfg.controller_url.rstrip("/"):
            if self._stored_identity_ok(cfg, creds):
                log.info("Reusing existing node identity %s", creds.get("node_id"))
                return creds
            log.info(
                "Stored node identity %s is no longer registered; re-joining",
                creds.get("node_id"),
            )
        client = HubClient(cfg.controller_url)
        resources = _safe_resources(cfg)
        node = NodeInfo(
            hostname=resources.hostname,
            resources=resources,
            capabilities=NodeCapabilities(backends=_safe_backends()),
            api_port=cfg.worker_port,
        )
        if cfg.join_token:
            log.info("Joining %s with a one-time token", cfg.controller_url)
            node_id, secret = client.join(cfg.join_token, node)
        else:
            log.info("Auto-joining %s from trusted network", cfg.controller_url)
            node_id, secret = client.autojoin(node)
        save_credentials(cfg.controller_url, node_id, secret, path=path)
        log.info("Joined as %s", node_id)
        return {"controller": cfg.controller_url, "node_id": node_id, "node_secret": secret}

    # --------------------------------------------------------------- lifecycle
    def _argv(self, cfg: ContributionConfig, advert: str) -> list[str]:
        if getattr(sys, "frozen", False):
            base = [sys.executable]
        else:
            base = [sys.executable, "-m", "lfhai"]
        args = base + [
            "worker",
            "start",
            "-c",
            cfg.controller_url,
            "-p",
            str(cfg.worker_port),
            "-cr",
            str(_credentials_path()),
            "-o",
            cfg.ollama_url or "http://localhost:11434",
            "--advertise-ip",
            advert,
            "--rpc-bind",
            "0.0.0.0" if cfg.bind_lan else "127.0.0.1",
        ]
        if cfg.enable_gpu:
            args += [
                "--rpc-gpu",
                "--rpc-gpu-memory-mb",
                str(cfg.gpu_mb),
                "--rpc-gpu-port",
                str(cfg.gpu_port),
            ]
        if cfg.enable_cpu:
            args += [
                "--rpc-cpu",
                "--rpc-cpu-memory-mb",
                str(cfg.cpu_mb),
                "--rpc-cpu-port",
                str(cfg.cpu_port),
            ]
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
        self._log(f"Starting worker: {' '.join(argv)}")
        log.info("Starting worker on port %s (advertise %s)", cfg.worker_port, advert)
        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True
        self._proc = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=env,
            **kwargs,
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
        log.info("worker process exited (code=%s)", code)
        self._log(f"[worker exited: {code}]")

    def stop(self, timeout: float = 8.0) -> None:
        proc = self._proc
        self._proc = None
        if not proc or proc.poll() is not None:
            return
        log.info("Stopping worker process")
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
def _safe_resources(cfg: ContributionConfig | None = None):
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


@dataclass
class Hardware:
    """Auto-detected hardware this machine can contribute."""

    hostname: str = "desktop"
    cores: int = 1
    ram_total_gb: float = 0.0
    ram_available_gb: float = 0.0
    gpu: str = ""
    vram_free_gb: float = 0.0
    backends: list[str] = field(default_factory=list)
    has_rpc: bool = False
    ollama: bool = False

    @property
    def has_gpu(self) -> bool:
        return bool(self.gpu)

    def summary(self) -> str:
        bits = [f"{self.cores} cores"]
        if self.ram_total_gb:
            bits.append(f"{self.ram_total_gb:.0f} GB RAM")
        if self.has_gpu:
            bits.append(f"{self.gpu} · {self.vram_free_gb:.1f} GB free")
        else:
            bits.append("CPU-only")
        bits.append("Ollama" if self.ollama else "no Ollama")
        bits.append("RPC ready" if self.has_rpc else "Ollama lane only")
        return " · ".join(bits)


def detect_hardware() -> Hardware:
    """Best-effort local capability probe used to auto-configure contribution."""
    res = _safe_resources()
    try:
        from lfhai.worker import _resolve_binary
    except Exception:  # noqa: BLE001
        _resolve_binary = lambda name: shutil.which(name)  # noqa: E731
    backends = _safe_backends()
    gpu = res.gpu.model if getattr(res, "gpu", None) else ""
    vram_free = getattr(res, "vram_free_bytes", 0) or 0
    ollama_present = "ollama" in backends or bool(shutil.which("ollama"))
    return Hardware(
        hostname=res.hostname or "desktop",
        cores=res.cores or 1,
        ram_total_gb=res.memory_total_bytes / (1024**3),
        ram_available_gb=res.memory_available_bytes / (1024**3),
        gpu=gpu,
        vram_free_gb=vram_free / (1024**3),
        backends=backends,
        has_rpc=bool(_resolve_binary("ggml-rpc-server") or _resolve_binary("rpc-server")),
        ollama=ollama_present,
    )


def _free_worker_port(preferred: int = 8002) -> int:
    """Return ``preferred`` if free, else the next free port near it."""
    for port in range(preferred, preferred + 12):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("0.0.0.0", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _bundled_bin(name: str) -> str:
    """Prefer a sibling ``bin/`` dir shipped with a portable/frozen build."""
    candidate = os.path.join(os.path.dirname(sys.executable), "bin", name)
    if os.path.isfile(candidate):
        return candidate
    return name


def ensure_ollama(ollama_url: str = "http://localhost:11434", timeout: float = 8.0) -> bool:
    """Start a local Ollama server if it is installed but not running.

    A Linux node is expected to contribute a usable inference backend, so we
    bring Ollama up automatically rather than silently registering an empty
    worker.
    """

    def _up() -> bool:
        try:
            return httpx.get(f"{ollama_url}/api/tags", timeout=1.5).status_code < 500
        except Exception:  # noqa: BLE001
            return False

    if _up():
        return True
    host = urllib.parse.urlparse(ollama_url).hostname or ""
    if host not in ("", "localhost", "127.0.0.1", "::1"):
        log.warning("remote Ollama at %s is unreachable", ollama_url)
        return False
    exe = shutil.which("ollama") or shutil.which("ollama.exe")
    if not exe:
        log.warning("Ollama is not installed; contributing without a local model backend")
        return False
    log.info("starting Ollama (%s serve)", exe)
    try:
        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen(
            [exe, "serve"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **kwargs,
        )
    except OSError as exc:
        log.warning("could not start Ollama: %s", exc)
        return False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _up():
            log.info("Ollama is up")
            return True
        time.sleep(0.5)
    log.warning("Ollama did not come up within %.0fs", timeout)
    return False


def auto_config(controller_url: str, join_token: str = "") -> ContributionConfig:
    """Build a sensible contribution config with no user input required.

    Shares 80% of free VRAM (if a GPU exists) and half of available RAM, which
    is enough to be useful while leaving the machine responsive.
    """
    hw = detect_hardware()
    gpu_mb = int(hw.vram_free_gb * 1024 * 0.8) if hw.has_gpu else 0
    cpu_mb = int(hw.ram_available_gb * 1024 * 0.5) if hw.ram_available_gb else 0
    cpu_mb = max(512, cpu_mb) if cpu_mb else 0
    model_dir = os.environ.get("LFHAI_MODEL_DIR", "")
    return ContributionConfig(
        controller_url=controller_url,
        worker_port=_free_worker_port(),
        enable_gpu=bool(gpu_mb),
        gpu_mb=gpu_mb,
        enable_cpu=bool(cpu_mb),
        cpu_mb=cpu_mb,
        bind_lan=True,
        advertise_ip=None,
        model_dir=model_dir,
        ollama_url=os.environ.get("LFHAI_OLLAMA_URL", "http://localhost:11434"),
        llamacpp_bin=_bundled_bin(os.environ.get("LFHAI_LLAMACPP_BIN", "llama-server")),
        rpc_bin=_bundled_bin(os.environ.get("LFHAI_RPC_BIN", "ggml-rpc-server")),
        join_token=join_token.strip(),
    )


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
