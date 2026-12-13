"""lfhai desktop GUI (Tkinter) - Cluster / Contribute / Harnesses / Logs.

Shares one codebase between the Linux and Windows builds. All network and
process work happens on background threads; widgets are only touched from the
Tk main loop via a queue.
"""

from __future__ import annotations

import os
import queue
import threading

import tkinter as tk
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

from lfhai.desktop import harness
from lfhai.desktop.client import HubClient
from lfhai.desktop.contribution import Contribution, ContributionConfig, wait_until_online
from lfhai.desktop.discovery import HubDiscovery, discover_hub, local_ipv4, probe_base

BG = "#0b0b0c"
CARD = "#141417"
CARD2 = "#1b1b1f"
FG = "#e8e8ea"
MUTED = "#8a8a93"
ACCENT = "#d6f36b"
OK = "#5fe08a"
BAD = "#ff6b6b"


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("lfhai node")
        self.geometry("980x720")
        self.minsize(820, 620)
        self.configure(bg=BG)

        self.q: queue.Queue = queue.Queue()
        self._discovering = False
        self.discovery: HubDiscovery | None = None
        self.client: HubClient | None = None
        self.models: list[str] = []
        self.contribution = Contribution(on_log=lambda line: self.q.put(("log", line)))
        self._style()
        self._build()
        self.after(120, self._drain)
        self.after(150, self.discover_async)
        self.after(4000, self._tick)

    # ---------------------------------------------------------------- styling
    def _style(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", background=BG, foreground=FG, fieldbackground=CARD2, font=("Sans", 10))
        style.configure("TFrame", background=BG)
        style.configure("Card.TFrame", background=CARD)
        style.configure("TLabel", background=BG, foreground=FG)
        style.configure("Card.TLabel", background=CARD, foreground=FG)
        style.configure("Muted.TLabel", background=BG, foreground=MUTED)
        style.configure("CardMuted.TLabel", background=CARD, foreground=MUTED)
        style.configure("Title.TLabel", background=BG, foreground=FG, font=("Sans", 22, "bold"))
        style.configure("Pill.TLabel", background=CARD2, foreground=OK, font=("Sans", 10, "bold"), padding=(10, 4))
        style.configure("TButton", background=CARD2, foreground=FG, borderwidth=0, padding=(12, 7))
        style.map("TButton", background=[("active", "#2a2a30")])
        style.configure("Accent.TButton", background=ACCENT, foreground="#0b0b0c", font=("Sans", 10, "bold"))
        style.map("Accent.TButton", background=[("active", "#c7e85f")])
        style.configure("TNotebook", background=BG, borderwidth=0)
        style.configure("TNotebook.Tab", background=CARD, foreground=MUTED, padding=(16, 9))
        style.map("TNotebook.Tab", background=[("selected", CARD2)], foreground=[("selected", FG)])
        style.configure("TCheckbutton", background=BG, foreground=FG)
        style.configure("Horizontal.TScale", background=BG, troughcolor=CARD2)

    def _card(self, parent) -> tk.Frame:
        frame = ttk.Frame(parent, style="Card.TFrame", padding=14)
        return frame

    # ------------------------------------------------------------------- build
    def _build(self) -> None:
        header = ttk.Frame(self, padding=(18, 16, 18, 6))
        header.pack(fill="x")
        ttk.Label(header, text="lfhai", style="Title.TLabel").pack(side="left")
        ttk.Label(header, text="node", style="Title.TLabel", foreground=MUTED).pack(side="left", padx=(6, 0))
        self.pill = ttk.Label(header, text="SEARCHING", style="Pill.TLabel")
        self.pill.pack(side="right")
        self.via = ttk.Label(header, text="discovering hub…", style="Muted.TLabel")
        self.via.pack(side="right", padx=(0, 12))

        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=14, pady=(4, 14))
        self.nb = nb
        self.tab_cluster = ttk.Frame(nb, padding=14)
        self.tab_contribute = ttk.Frame(nb, padding=14)
        self.tab_harness = ttk.Frame(nb, padding=14)
        self.tab_logs = ttk.Frame(nb, padding=14)
        nb.add(self.tab_cluster, text="CLUSTER")
        nb.add(self.tab_contribute, text="CONTRIBUTE")
        nb.add(self.tab_harness, text="HARNESSES")
        nb.add(self.tab_logs, text="LOGS")

        self._build_cluster()
        self._build_contribute()
        self._build_harness()
        self._build_logs()

    def _build_cluster(self) -> None:
        bar = ttk.Frame(self.tab_cluster)
        bar.pack(fill="x", pady=(0, 10))
        ttk.Button(bar, text="RESCAN", style="Accent.TButton", command=self.discover_async).pack(side="left")
        ttk.Button(bar, text="REFRESH", command=self.refresh_async).pack(side="left", padx=8)

        self.hub_card = self._card(self.tab_cluster)
        self.hub_card.pack(fill="x", pady=(0, 10))
        self.hub_host = ttk.Label(self.hub_card, text="Hub —", style="Card.TLabel", font=("Sans", 13, "bold"))
        self.hub_host.pack(anchor="w")
        self.hub_meta = ttk.Label(self.hub_card, text="—", style="CardMuted.TLabel")
        self.hub_meta.pack(anchor="w", pady=(4, 0))

        ttk.Label(self.tab_cluster, text="NODES", style="Muted.TLabel").pack(anchor="w", pady=(6, 4))
        self.nodes_wrap = ttk.Frame(self.tab_cluster)
        self.nodes_wrap.pack(fill="both", expand=True)
        self.nodes_canvas = tk.Canvas(self.nodes_wrap, bg=BG, highlightthickness=0)
        self.nodes_canvas.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(self.nodes_wrap, orient="vertical", command=self.nodes_canvas.yview)
        sb.pack(side="right", fill="y")
        self.nodes_canvas.configure(yscrollcommand=sb.set)
        self.nodes_inner = tk.Frame(self.nodes_canvas, bg=BG)
        self.nodes_canvas.create_window((0, 0), window=self.nodes_inner, anchor="nw")
        self.nodes_inner.bind(
            "<Configure>",
            lambda e: self.nodes_canvas.configure(scrollregion=self.nodes_canvas.bbox("all")),
        )

    def _build_contribute(self) -> None:
        card = self._card(self.tab_contribute)
        card.pack(fill="x", pady=(0, 10))
        self.enable_var = tk.BooleanVar(value=False)
        row = ttk.Frame(card, style="Card.TFrame")
        row.pack(fill="x")
        ttk.Checkbutton(
            row, text="Contribute this machine to the pool", variable=self.enable_var,
            style="TCheckbutton", command=self._toggle_preview,
        ).pack(side="left")

        self.gpu_var = tk.BooleanVar(value=True)
        self.gpu_mb = tk.IntVar(value=4096)
        self.cpu_var = tk.BooleanVar(value=False)
        self.cpu_mb = tk.IntVar(value=4096)
        self.bind_lan = tk.BooleanVar(value=True)

        self._slider(card, "GPU / VRAM to share (MiB)", self.gpu_var, self.gpu_mb, 0, 24576)
        self._slider(card, "CPU RAM to share (MiB)", self.cpu_var, self.cpu_mb, 512, 65536)

        opts = ttk.Frame(card, style="Card.TFrame")
        opts.pack(fill="x", pady=(6, 0))
        ttk.Checkbutton(opts, text="LAN reachable (bind 0.0.0.0)", variable=self.bind_lan,
                        style="TCheckbutton").pack(side="left")
        ttk.Label(opts, text="  Advertise IP:", style="CardMuted.TLabel").pack(side="left")
        self.advertise = ttk.Entry(opts, width=16)
        self.advertise.insert(0, local_ipv4())
        self.advertise.pack(side="left", padx=6)

        tok = ttk.Frame(card, style="Card.TFrame")
        tok.pack(fill="x", pady=(6, 0))
        ttk.Label(tok, text="Join token (only if off-LAN):", style="CardMuted.TLabel").pack(side="left")
        self.token = ttk.Entry(tok, width=30, show="•")
        self.token.pack(side="left", padx=6)

        btns = ttk.Frame(self.tab_contribute)
        btns.pack(fill="x")
        self.apply_btn = ttk.Button(btns, text="START CONTRIBUTING", style="Accent.TButton",
                                    command=self.apply_contribution)
        self.apply_btn.pack(side="left")
        ttk.Button(btns, text="STOP", command=self.stop_contribution).pack(side="left", padx=8)
        self.contrib_status = ttk.Label(btns, text="idle", style="Muted.TLabel")
        self.contrib_status.pack(side="left", padx=12)

        ttk.Label(self.tab_contribute, text="WORKER PREVIEW", style="Muted.TLabel").pack(anchor="w", pady=(16, 4))
        self.preview = tk.Text(self.tab_contribute, height=8, bg=CARD, fg=MUTED, bd=0,
                               font=("Monospace", 9), wrap="word")
        self.preview.pack(fill="x")
        self._toggle_preview()

    def _slider(self, parent, label, enabled_var, val_var, lo, hi) -> None:
        wrap = ttk.Frame(parent, style="Card.TFrame")
        wrap.pack(fill="x", pady=(10, 0))
        top = ttk.Frame(wrap, style="Card.TFrame")
        top.pack(fill="x")
        ttk.Checkbutton(top, text=label, variable=enabled_var, style="TCheckbutton",
                        command=self._toggle_preview).pack(side="left")
        val_lbl = ttk.Label(top, text=f"{val_var.get()} MiB", style="CardMuted.TLabel")
        val_lbl.pack(side="right")

        def on_move(v):
            val_var.set(int(float(v)))
            val_lbl.configure(text=f"{val_var.get()} MiB")

        ttk.Scale(wrap, from_=lo, to=hi, variable=val_var, command=on_move).pack(fill="x", pady=(4, 0))
        presets = ttk.Frame(wrap, style="Card.TFrame")
        presets.pack(fill="x", pady=(4, 0))
        for gb in (2, 4, 6, 8, 12, 16):
            ttk.Button(presets, text=f"{gb}G", width=4,
                       command=lambda g=gb: (val_var.set(g * 1024), on_move(g * 1024))).pack(side="left", padx=(0, 4))

    def _build_harness(self) -> None:
        intro = ttk.Label(
            self.tab_harness,
            text="Connect an agentic harness to this cluster's OpenAI-compatible gateway.",
            style="Muted.TLabel",
        )
        intro.pack(anchor="w", pady=(0, 12))
        self.harness_rows = {}
        for key in ("claude", "opencode", "pi"):
            card = self._card(self.tab_harness)
            card.pack(fill="x", pady=(0, 10))
            top = ttk.Frame(card, style="Card.TFrame")
            top.pack(fill="x")
            title = ttk.Label(top, text=key, style="Card.TLabel", font=("Sans", 13, "bold"))
            title.pack(side="left")
            status = ttk.Label(top, text="checking…", style="CardMuted.TLabel")
            status.pack(side="left", padx=10)
            connect = ttk.Button(top, text="CONNECT", style="Accent.TButton",
                                 command=lambda k=key: self.connect_harness(k))
            connect.pack(side="right")
            cmd = tk.Text(card, height=2, bg=CARD2, fg=OK, bd=0, font=("Monospace", 9), wrap="word")
            cmd.pack(fill="x", pady=(8, 0))
            self.harness_rows[key] = {"status": status, "cmd": cmd, "connect": connect}

    def _build_logs(self) -> None:
        self.log = ScrolledText(self.tab_logs, bg=CARD, fg="#cfcfd6", bd=0,
                                font=("Monospace", 9), state="disabled")
        self.log.pack(fill="both", expand=True)
        bar = ttk.Frame(self.tab_logs)
        bar.pack(fill="x", pady=(8, 0))
        ttk.Button(bar, text="CLEAR", command=self._clear_log).pack(side="left")

    # ---------------------------------------------------------------- helpers
    def _toggle_preview(self, *_):
        if not hasattr(self, "preview"):
            return
        cfg = self._config()
        argv = ["lfh", "worker", "start", "-c", cfg.controller_url,
                "-p", str(cfg.worker_port)]
        if cfg.enable_gpu:
            argv += ["--rpc-gpu", "--rpc-gpu-memory-mb", str(cfg.gpu_mb)]
        if cfg.enable_cpu:
            argv += ["--rpc-cpu", "--rpc-cpu-memory-mb", str(cfg.cpu_mb)]
        argv += ["--rpc-bind", "0.0.0.0" if cfg.bind_lan else "127.0.0.1",
                 "--advertise-ip", cfg.advertise_ip or local_ipv4()]
        self.preview.configure(state="normal")
        self.preview.delete("1.0", "end")
        self.preview.insert("1.0", " \\\n  ".join(argv))
        self.preview.configure(state="disabled")

    def _config(self) -> ContributionConfig:
        return ContributionConfig(
            controller_url=self.discovery.base_url if self.discovery else "http://127.0.0.1:8001",
            enable_gpu=self.gpu_var.get(),
            gpu_mb=self.gpu_mb.get(),
            enable_cpu=self.cpu_var.get(),
            cpu_mb=self.cpu_mb.get(),
            bind_lan=self.bind_lan.get(),
            advertise_ip=self.advertise.get().strip() or None,
            model_dir=os.environ.get("LFHAI_MODEL_DIR", ""),
            llamacpp_bin=os.environ.get("LFHAI_LLAMACPP_BIN", "llama-server"),
            rpc_bin=os.environ.get("LFHAI_RPC_BIN", "ggml-rpc-server"),
            join_token=self.token.get().strip(),
        )

    def _set_pill(self, text: str, color: str) -> None:
        self.pill.configure(text=text, foreground=color)

    def _clear_log(self) -> None:
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def _append_log(self, line: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", line + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    # --------------------------------------------------------------- discovery
    def discover_async(self) -> None:
        if getattr(self, "_discovering", False):
            return
        self._discovering = True
        self._set_pill("SEARCHING", MUTED)
        self.via.configure(text="discovering hub…")
        threading.Thread(target=self._discover_worker, daemon=True).start()

    def _discover_worker(self) -> None:
        found = discover_hub(scan=True)
        if found:
            client = HubClient(found.base_url)
            models = client.models()
        else:
            client, models = None, []
        self.q.put(("discovered", (found, client, models)))

    def _handle_discovered(self, found, client, models) -> None:
        self._discovering = False
        if not found:
            self._set_pill("OFFLINE", BAD)
            self.via.configure(text="no hub found — retrying / RESCAN")
            return
        self.discovery = found
        self.client = client
        self.models = models
        self._set_pill("ONLINE", OK)
        self.via.configure(text=f"connected · {found.via} · {found.host}")
        self._render_hub(found.hub or {}, found)
        self.refresh_async()
        self._update_harness_status()

    def refresh_async(self) -> None:
        if not self.discovery:
            return
        threading.Thread(target=self._refresh_worker, daemon=True).start()

    def _refresh_worker(self) -> None:
        if not self.discovery:
            return
        base = self.discovery.base_url
        if not probe_base(base):
            self.q.put(("lost", None))
            return
        client = self.client or HubClient(base)
        try:
            hub = client.hub()
        except Exception:
            hub = {}
        try:
            nodes = client.nodes()
        except Exception:
            nodes = []
        self.q.put(("refreshed", (hub, nodes)))

    def _tick(self) -> None:
        if self.discovery is None:
            self.discover_async()
        else:
            self.refresh_async()
        self.after(4000, self._tick)

    # -------------------------------------------------------------- rendering
    def _render_hub(self, hub: dict, found: HubDiscovery) -> None:
        host = hub.get("hostname") or found.host
        self.hub_host.configure(text=f"{host}  ·  {found.host}")
        cores = hub.get("cores", "?")
        total = hub.get("memory_total_bytes", 0) / (1024 ** 3)
        avail = hub.get("memory_available_bytes", 0) / (1024 ** 3)
        cpu = hub.get("cpu_usage_pct", 0)
        self.hub_meta.configure(
            text=f"{cores} cores · {total:.1f} GiB RAM ({avail:.1f} GiB free) · cpu {cpu:.0f}%"
        )

    def _render_nodes(self, nodes: list[dict]) -> None:
        for child in self.nodes_inner.winfo_children():
            child.destroy()
        online = 0
        for n in nodes:
            if n.get("status") == "online":
                online += 1
            self._node_card(n)
        if not nodes:
            tk.Label(self.nodes_inner, text="No nodes yet.", bg=BG, fg=MUTED).pack(anchor="w")
        self._set_pill(f"ONLINE · {online}", OK)

    def _node_card(self, n: dict) -> None:
        card = tk.Frame(self.nodes_inner, bg=CARD, padx=12, pady=10)
        card.pack(fill="x", pady=3)
        is_up = n.get("status") == "online"
        dot = "●"
        tk.Label(card, text=dot, bg=CARD, fg=OK if is_up else BAD, font=("Sans", 12)).pack(side="left")
        text = tk.Frame(card, bg=CARD)
        text.pack(side="left", fill="x", expand=True, padx=8)
        host = n.get("hostname") or n.get("node_id", "?")
        tk.Label(text, text=host, bg=CARD, fg=FG, font=("Sans", 11, "bold")).pack(anchor="w")
        res = n.get("resources", {})
        caps = n.get("capabilities", {})
        mem = (n.get("metrics", {}) or {})
        mem_gb = res.get("memory_total_bytes", 0) / (1024 ** 3)
        rpc = caps.get("rpc_memory_mb", 0)
        gpu = res.get("gpu") or {}
        bits = [n.get("status", "")]
        if gpu.get("model"):
            bits.append(gpu["model"])
        if mem_gb:
            bits.append(f"{mem_gb:.0f}G")
        if rpc:
            bits.append(f"rpc {rpc} MiB")
        tk.Label(text, text=" · ".join(bits), bg=CARD, fg=MUTED, font=("Sans", 9)).pack(anchor="w")

    # -------------------------------------------------------------- contribute
    def apply_contribution(self) -> None:
        if self.contribution.running:
            return
        cfg = self._config()
        if not (cfg.enable_gpu or cfg.enable_cpu):
            self.contrib_status.configure(text="pick GPU and/or CPU to share")
            return
        self.apply_btn.configure(state="disabled")
        self.contrib_status.configure(text="joining pool…")
        threading.Thread(target=self._start_contribution, args=(cfg,), daemon=True).start()

    def _start_contribution(self, cfg: ContributionConfig) -> None:
        try:
            self.contribution.start(cfg)
            ok = wait_until_online(cfg.controller_url, self.contribution.node_id, timeout=30)
            self.q.put(("contrib", ("online" if ok else "starting", self.contribution.node_id)))
        except Exception as exc:  # noqa: BLE001
            self.q.put(("contrib", ("error", str(exc))))

    def stop_contribution(self) -> None:
        self.contribution.stop()
        self.contrib_status.configure(text="stopped")
        self.apply_btn.configure(state="normal")

    # ----------------------------------------------------------------- harness
    def _update_harness_status(self) -> None:
        statuses = harness.detect_all()
        for key, row in self.harness_rows.items():
            st = statuses.get(key)
            if st and st.installed:
                row["status"].configure(text=f"detected · {st.path}", foreground=OK)
            else:
                row["status"].configure(text="not installed", foreground=MUTED)

    def connect_harness(self, key: str) -> None:
        if not self.discovery:
            self.harness_rows[key]["cmd"].delete("1.0", "end")
            self.harness_rows[key]["cmd"].insert("1.0", "no hub connected yet — RESCAN first")
            return
        model = self.models[0] if self.models else "pool-model"
        try:
            result = harness.configure(
                key,
                gateway_url=self.discovery.gateway_url,
                openai_base=self.discovery.openai_base,
                model=model,
            )
        except Exception as exc:  # noqa: BLE001
            self.harness_rows[key]["cmd"].delete("1.0", "end")
            self.harness_rows[key]["cmd"].insert("1.0", f"error: {exc}")
            return
        box = self.harness_rows[key]["cmd"]
        box.delete("1.0", "end")
        lines = [f"run: {result.run_command}"]
        for f in result.files:
            lines.append(f"wrote: {f}")
        lines += result.notes
        box.insert("1.0", "\n".join(lines))
        self.clipboard_clear()
        self.clipboard_append(result.run_command)
        self.nb.select(self.tab_harness)

    # -------------------------------------------------------------------- loop
    def _drain(self) -> None:
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self._append_log(payload)
                elif kind == "discovered":
                    self._handle_discovered(*payload)
                elif kind == "lost":
                    self._set_pill("OFFLINE", BAD)
                    self.via.configure(text="hub unreachable — rediscovering…")
                    self.discovery = None
                    self.client = None
                    self.discover_async()
                elif kind == "refreshed":
                    hub, nodes = payload
                    if self.discovery:
                        self._render_hub(hub, self.discovery)
                    self._render_nodes(nodes)
                elif kind == "contrib":
                    state, info = payload
                    if state == "online":
                        self.contrib_status.configure(text=f"contributing · {info}")
                        self.apply_btn.configure(state="disabled")
                    elif state == "error":
                        self.contrib_status.configure(text=f"error: {info}")
                        self.apply_btn.configure(state="normal")
                        self.contribution.stop()
                    else:
                        self.contrib_status.configure(text=f"{state} · {info}")
        except queue.Empty:
            pass
        self.after(120, self._drain)


def main() -> None:
    App().mainloop()


if __name__ == "__main__":
    main()
