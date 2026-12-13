"""lfhai desktop GUI (Tkinter).

Tabs: Cluster / Contribute / Chat / Harnesses / Logs.

The app is designed to be zero-config on Linux: it finds the hub, shows a
de-duplicated cluster view, auto-detects local hardware, contributes this
machine with one click (or automatically), wires up every installed agentic
harness, and lets you chat against the pool with persistent history. Everything
is written to ``~/.lfhai/logs/desktop.log`` and the Logs tab.
"""

from __future__ import annotations

import json
import os
import queue
import threading
import tkinter as tk
import traceback
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

import httpx

from lfhai.config import lfhai_home
from lfhai.desktop import harness, logsetup
from lfhai.desktop.client import HubClient
from lfhai.desktop.contribution import (
    Contribution,
    ContributionConfig,
    auto_config,
    detect_hardware,
    ensure_ollama,
    wait_until_online,
)
from lfhai.desktop.discovery import HubDiscovery, discover_hub, probe_base

BG = "#0b0b0c"
CARD = "#141417"
CARD2 = "#1b1b1f"
FG = "#e8e8ea"
MUTED = "#8a8a93"
ACCENT = "#d6f36b"
OK = "#5fe08a"
BAD = "#ff6b6b"
WARN = "#f3c969"

log = logsetup.get()

_STATUS_RANK = {"online": 4, "busy": 3, "pending": 2, "offline": 1}


def _desktop_dir() -> "os.PathLike[str]":
    d = lfhai_home() / "desktop"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:  # noqa: BLE001
        return default


def _save_json(path, data) -> None:
    try:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
    except Exception as exc:  # noqa: BLE001
        log.warning("could not write %s: %s", path, exc)


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("lfhai node")
        self.geometry("1040x760")
        self.minsize(860, 640)
        self.configure(bg=BG)

        self.q: queue.Queue = queue.Queue()
        logsetup.add_sink(lambda line: self.q.put(("log", line)))
        self._discovering = False
        self.discovery: HubDiscovery | None = None
        self.client: HubClient | None = None
        self.models: list[str] = []
        self.hw = detect_hardware()
        self.contribution = Contribution(on_log=lambda line: self.q.put(("log", line)))
        self._user_stopped = False
        self._auto_started = False
        self._pending_start = False
        self._configured_models: set[str] = set()
        self._chat_streaming = False
        self._chat_stream_text = ""
        self._chat_header_done = False

        self.settings_path = _desktop_dir() / "settings.json"
        self.chat_path = _desktop_dir() / "chat.json"
        self.settings = _load_json(self.settings_path, {"auto_contribute": True})
        chat = _load_json(self.chat_path, {"messages": [], "model": ""})
        self.chat_messages: list[dict] = list(chat.get("messages") or [])
        self._chat_model_saved = chat.get("model") or ""

        self._style()
        self._build()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        log.info("hardware: %s", self.hw.summary())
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
        style.configure(
            "Pill.TLabel",
            background=CARD2,
            foreground=OK,
            font=("Sans", 10, "bold"),
            padding=(10, 4),
        )
        style.configure("TButton", background=CARD2, foreground=FG, borderwidth=0, padding=(12, 7))
        style.map("TButton", background=[("active", "#2a2a30")])
        style.configure(
            "Accent.TButton", background=ACCENT, foreground="#0b0b0c", font=("Sans", 10, "bold")
        )
        style.map("Accent.TButton", background=[("active", "#c7e85f")])
        style.configure(
            "Danger.TButton", background="#3a1f1f", foreground=BAD, font=("Sans", 10, "bold")
        )
        style.map("Danger.TButton", background=[("active", "#4a2626")])
        style.configure("TNotebook", background=BG, borderwidth=0)
        style.configure("TNotebook.Tab", background=CARD, foreground=MUTED, padding=(16, 9))
        style.map("TNotebook.Tab", background=[("selected", CARD2)], foreground=[("selected", FG)])
        style.configure("TCheckbutton", background=BG, foreground=FG)
        style.map("TCheckbutton", background=[("active", BG)])
        style.configure("Card.TCheckbutton", background=CARD, foreground=FG)
        style.map("Card.TCheckbutton", background=[("active", CARD)])
        style.configure("Horizontal.TScale", background=CARD, troughcolor=CARD2)
        style.configure("TCombobox", fieldbackground=CARD2, background=CARD2, foreground=FG)

    def _card(self, parent) -> tk.Frame:
        return ttk.Frame(parent, style="Card.TFrame", padding=14)

    # ------------------------------------------------------------------- build
    def _build(self) -> None:
        header = ttk.Frame(self, padding=(18, 16, 18, 6))
        header.pack(fill="x")
        ttk.Label(header, text="lfhai", style="Title.TLabel").pack(side="left")
        ttk.Label(header, text="node", style="Title.TLabel", foreground=MUTED).pack(
            side="left", padx=(6, 0)
        )
        self.pill = ttk.Label(header, text="SEARCHING", style="Pill.TLabel")
        self.pill.pack(side="right")
        self.via = ttk.Label(header, text="discovering hub…", style="Muted.TLabel")
        self.via.pack(side="right", padx=(0, 12))

        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=14, pady=(4, 14))
        self.nb = nb
        self.tab_cluster = ttk.Frame(nb, padding=14)
        self.tab_contribute = ttk.Frame(nb, padding=14)
        self.tab_chat = ttk.Frame(nb, padding=14)
        self.tab_harness = ttk.Frame(nb, padding=14)
        self.tab_logs = ttk.Frame(nb, padding=14)
        nb.add(self.tab_cluster, text="CLUSTER")
        nb.add(self.tab_contribute, text="CONTRIBUTE")
        nb.add(self.tab_chat, text="CHAT")
        nb.add(self.tab_harness, text="HARNESSES")
        nb.add(self.tab_logs, text="LOGS")

        self._build_cluster()
        self._build_contribute()
        self._build_chat()
        self._build_harness()
        self._build_logs()

    def _build_cluster(self) -> None:
        bar = ttk.Frame(self.tab_cluster)
        bar.pack(fill="x", pady=(0, 10))
        ttk.Button(bar, text="RESCAN", style="Accent.TButton", command=self.discover_async).pack(
            side="left"
        )
        ttk.Button(bar, text="REFRESH", command=self.refresh_async).pack(side="left", padx=8)
        ttk.Button(bar, text="CLEAN STALE", command=self.clean_stale_async).pack(side="left")
        self.cluster_note = ttk.Label(bar, text="", style="Muted.TLabel")
        self.cluster_note.pack(side="right")

        self.hub_card = self._card(self.tab_cluster)
        self.hub_card.pack(fill="x", pady=(0, 10))
        self.hub_host = ttk.Label(
            self.hub_card, text="Hub —", style="Card.TLabel", font=("Sans", 13, "bold")
        )
        self.hub_host.pack(anchor="w")
        self.hub_meta = ttk.Label(self.hub_card, text="—", style="CardMuted.TLabel")
        self.hub_meta.pack(anchor="w", pady=(4, 0))

        ttk.Label(self.tab_cluster, text="NODES", style="Muted.TLabel").pack(
            anchor="w", pady=(6, 4)
        )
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
        intro = ttk.Label(
            self.tab_contribute,
            text="Share this machine with the pool. Hardware is detected automatically — "
            "one click is all it takes.",
            style="Muted.TLabel",
        )
        intro.pack(anchor="w", pady=(0, 10))

        card = self._card(self.tab_contribute)
        card.pack(fill="x", pady=(0, 10))
        ttk.Label(card, text="THIS MACHINE", style="CardMuted.TLabel").pack(anchor="w")
        self.hw_label = ttk.Label(
            card, text=self.hw.summary(), style="Card.TLabel", font=("Sans", 11, "bold")
        )
        self.hw_label.pack(anchor="w", pady=(2, 8))

        row = ttk.Frame(card, style="Card.TFrame")
        row.pack(fill="x")
        self.auto_var = tk.BooleanVar(value=bool(self.settings.get("auto_contribute", True)))
        ttk.Checkbutton(
            row,
            text="Start contributing automatically when a hub is found",
            variable=self.auto_var,
            style="Card.TCheckbutton",
            command=self._save_settings,
        ).pack(side="left")
        ttk.Button(row, text="RE-DETECT", command=self._redetect).pack(side="right")

        btns = ttk.Frame(self.tab_contribute)
        btns.pack(fill="x", pady=(4, 0))
        self.contribute_btn = ttk.Button(
            btns,
            text="START CONTRIBUTING",
            style="Accent.TButton",
            command=self.toggle_contribution,
        )
        self.contribute_btn.pack(side="left")
        self.contrib_status = ttk.Label(btns, text="idle", style="Muted.TLabel")
        self.contrib_status.pack(side="left", padx=12)

        self.adv_toggle = ttk.Button(
            self.tab_contribute, text="ADVANCED", command=self._toggle_advanced
        )
        self.adv_toggle.pack(anchor="w", pady=(14, 0))
        self.adv_frame = ttk.Frame(self.tab_contribute)

        self.gpu_var = tk.BooleanVar(value=self.hw.has_gpu)
        self.gpu_mb = tk.IntVar(value=self._default_gpu_mb())
        self.cpu_var = tk.BooleanVar(value=True)
        self.cpu_mb = tk.IntVar(value=self._default_cpu_mb())
        self.bind_lan = tk.BooleanVar(value=True)
        self._slider(
            self.adv_frame, "GPU / VRAM to share (MiB)", self.gpu_var, self.gpu_mb, 0, 24576
        )
        self._slider(self.adv_frame, "CPU RAM to share (MiB)", self.cpu_var, self.cpu_mb, 0, 65536)

        tok = ttk.Frame(self.adv_frame)
        tok.pack(fill="x", pady=(10, 0))
        ttk.Label(tok, text="Join token (only if off-LAN):", style="Muted.TLabel").pack(side="left")
        self.token = ttk.Entry(tok, width=30, show="•")
        self.token.pack(side="left", padx=6)

        adv2 = ttk.Frame(self.adv_frame)
        adv2.pack(fill="x", pady=(10, 0))
        ttk.Checkbutton(adv2, text="LAN reachable (bind 0.0.0.0)", variable=self.bind_lan).pack(
            side="left"
        )
        ttk.Label(adv2, text="  Advertise IP:", style="Muted.TLabel").pack(side="left")
        self.advertise = ttk.Entry(adv2, width=16)
        self.advertise.pack(side="left", padx=6)
        ttk.Label(adv2, text="(auto: tailnet/LAN)", style="Muted.TLabel").pack(side="left")

        adv3 = ttk.Frame(self.adv_frame)
        adv3.pack(fill="x", pady=(10, 0))
        ttk.Label(adv3, text="Ollama URL (blank = local):", style="Muted.TLabel").pack(side="left")
        self.ollama_url = ttk.Entry(adv3, width=34)
        self.ollama_url.pack(side="left", padx=6)
        saved_url = str(self.settings.get("ollama_url") or "")
        if saved_url and saved_url != "http://localhost:11434":
            self.ollama_url.insert(0, saved_url)

        self.adv_visible = False

    def _build_chat(self) -> None:
        bar = ttk.Frame(self.tab_chat)
        bar.pack(fill="x", pady=(0, 8))
        ttk.Label(bar, text="MODEL", style="Muted.TLabel").pack(side="left", padx=(0, 6))
        self.chat_model = ttk.Combobox(bar, width=40, state="readonly")
        self.chat_model.pack(side="left")
        self.chat_model.bind("<<ComboboxSelected>>", lambda _e: self._save_chat())
        ttk.Button(bar, text="NEW CHAT", command=self.new_chat).pack(side="right")
        self.chat_status = ttk.Label(bar, text="", style="Muted.TLabel")
        self.chat_status.pack(side="right", padx=10)

        wrap = ttk.Frame(self.tab_chat)
        wrap.pack(fill="both", expand=True)
        self.chat_view = ScrolledText(
            wrap,
            bg=CARD,
            fg=FG,
            bd=0,
            font=("Sans", 10),
            wrap="word",
            state="disabled",
        )
        self.chat_view.pack(fill="both", expand=True)
        self.chat_view.tag_configure("user", foreground=ACCENT, font=("Sans", 10, "bold"))
        self.chat_view.tag_configure("assistant", foreground=FG)
        self.chat_view.tag_configure("meta", foreground=MUTED, font=("Sans", 9, "italic"))
        self.chat_view.tag_configure("error", foreground=BAD)

        inp = ttk.Frame(self.tab_chat)
        inp.pack(fill="x", pady=(8, 0))
        self.chat_input = tk.Text(
            inp,
            height=3,
            bg=CARD2,
            fg=FG,
            bd=0,
            font=("Sans", 10),
            wrap="word",
            insertbackground=FG,
        )
        self.chat_input.pack(side="left", fill="x", expand=True)
        self.chat_input.bind("<Control-Return>", lambda _e: (self.send_chat(), "break")[1])
        self.send_btn = ttk.Button(inp, text="SEND", style="Accent.TButton", command=self.send_chat)
        self.send_btn.pack(side="right", padx=(8, 0))
        ttk.Label(
            self.tab_chat, text="Enter = send · Ctrl+Enter = newline", style="Muted.TLabel"
        ).pack(anchor="e", pady=(4, 0))
        self._render_chat()

    def _build_harness(self) -> None:
        top = ttk.Frame(self.tab_harness)
        top.pack(fill="x", pady=(0, 10))
        ttk.Label(
            top,
            text="Installed harnesses are detected and connected automatically.",
            style="Muted.TLabel",
        ).pack(side="left")
        ttk.Button(top, text="RE-DETECT", command=self.refresh_harnesses).pack(side="right")

        self.harness_rows = {}
        for key in ("claude", "opencode", "codex", "pi", "aider"):
            card = self._card(self.tab_harness)
            card.pack(fill="x", pady=(0, 8))
            head = ttk.Frame(card, style="Card.TFrame")
            head.pack(fill="x")
            title = ttk.Label(head, text=key, style="Card.TLabel", font=("Sans", 13, "bold"))
            title.pack(side="left")
            status = ttk.Label(head, text="checking…", style="CardMuted.TLabel")
            status.pack(side="left", padx=10)
            connect = ttk.Button(
                head,
                text="CONNECT",
                style="Accent.TButton",
                command=lambda k=key: self.connect_harness(k),
            )
            connect.pack(side="right")
            box = tk.Text(card, height=2, bg=CARD2, fg=OK, bd=0, font=("Monospace", 9), wrap="word")
            box.pack(fill="x", pady=(8, 0))
            self.harness_rows[key] = {"status": status, "cmd": box, "connect": connect}
        self._update_harness_status()

    def _build_logs(self) -> None:
        bar = ttk.Frame(self.tab_logs)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Label(bar, text=f"Log file: {logsetup.log_file()}", style="Muted.TLabel").pack(
            side="left"
        )
        ttk.Button(bar, text="CLEAR", command=self._clear_log).pack(side="right")
        self.log = ScrolledText(
            self.tab_logs, bg=CARD, fg="#cfcfd6", bd=0, font=("Monospace", 9), state="disabled"
        )
        self.log.pack(fill="both", expand=True)

    # ---------------------------------------------------------------- settings
    def _save_settings(self) -> None:
        self.settings["auto_contribute"] = bool(self.auto_var.get())
        if hasattr(self, "ollama_url"):
            self.settings["ollama_url"] = self.ollama_url.get().strip()
        _save_json(self.settings_path, self.settings)

    def _save_chat(self) -> None:
        _save_json(
            self.chat_path,
            {
                "messages": self.chat_messages,
                "model": self.chat_model.get()
                if hasattr(self, "chat_model")
                else self._chat_model_saved,
            },
        )

    def _default_gpu_mb(self) -> int:
        if not self.hw.has_gpu:
            return 4096
        return max(1024, int(self.hw.vram_free_gb * 1024 * 0.8))

    def _default_cpu_mb(self) -> int:
        if not self.hw.ram_available_gb:
            return 4096
        return max(512, int(self.hw.ram_available_gb * 1024 * 0.5))

    def _redetect(self) -> None:
        self.hw = detect_hardware()
        self.hw_label.configure(text=self.hw.summary())
        self.gpu_mb.set(self._default_gpu_mb())
        self.cpu_mb.set(self._default_cpu_mb())
        self.gpu_var.set(self.hw.has_gpu)
        log.info("re-detected hardware: %s", self.hw.summary())

    def _toggle_advanced(self) -> None:
        self.adv_visible = not self.adv_visible
        if self.adv_visible:
            self.adv_frame.pack(fill="x")
        else:
            self.adv_frame.pack_forget()

    # ---------------------------------------------------------------- helpers
    def _slider(self, parent, label, enabled_var, val_var, lo, hi) -> None:
        wrap = ttk.Frame(parent)
        wrap.pack(fill="x", pady=(10, 0))
        top = ttk.Frame(wrap)
        top.pack(fill="x")
        ttk.Checkbutton(top, text=label, variable=enabled_var).pack(side="left")
        val_lbl = ttk.Label(top, text=f"{val_var.get()} MiB", style="Muted.TLabel")
        val_lbl.pack(side="right")

        def on_move(v):
            val_var.set(int(float(v)))
            val_lbl.configure(text=f"{val_var.get()} MiB")

        ttk.Scale(wrap, from_=lo, to=hi, variable=val_var, command=on_move).pack(
            fill="x", pady=(4, 0)
        )
        presets = ttk.Frame(wrap)
        presets.pack(fill="x", pady=(4, 0))
        for gb in (2, 4, 6, 8, 12, 16, 24):
            ttk.Button(
                presets,
                text=f"{gb}G",
                width=4,
                command=lambda g=gb: (val_var.set(g * 1024), on_move(g * 1024)),
            ).pack(side="left", padx=(0, 4))

    def _set_pill(self, text: str, color: str) -> None:
        self.pill.configure(text=text, foreground=color)

    def _clear_log(self) -> None:
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def _append_log(self, line: str) -> None:
        if not hasattr(self, "log"):
            return
        self.log.configure(state="normal")
        self.log.insert("end", line + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    # --------------------------------------------------------------- discovery
    def discover_async(self) -> None:
        if self._discovering:
            return
        self._discovering = True
        self._set_pill("SEARCHING", MUTED)
        self.via.configure(text="discovering hub…")
        log.info("discovering hub…")
        threading.Thread(target=self._discover_worker, daemon=True).start()

    def _discover_worker(self) -> None:
        try:
            found = discover_hub(scan=True)
            client = HubClient(found.base_url) if found else None
            models = client.models() if client else []
        except Exception as exc:  # noqa: BLE001
            log.error("discovery failed: %s", exc)
            found, client, models = None, None, []
        self.q.put(("discovered", (found, client, models)))

    def _handle_discovered(self, found, client, models) -> None:
        self._discovering = False
        if not found:
            self._set_pill("OFFLINE", BAD)
            self.via.configure(text="no hub found — retrying / RESCAN")
            log.warning("no hub found")
            return
        self.discovery = found
        self.client = client
        self.models = models
        self._set_pill("ONLINE", OK)
        self.via.configure(text=f"connected · {found.via} · {found.host}")
        log.info("hub found at %s via %s (%d models)", found.base_url, found.via, len(models))
        self._render_hub(found.hub or {}, found)
        self.refresh_async()
        self._update_harness_status()
        self._refresh_chat_models()
        self._configured_models = set(models)
        self._auto_configure_harnesses()
        if self._pending_start and not self.contribution.running:
            self._pending_start = False
            self._start_contribution(self._manual_config())
        else:
            self._maybe_auto_contribute()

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
        except Exception as exc:  # noqa: BLE001
            log.warning("hub status failed: %s", exc)
            hub = {}
        try:
            nodes = client.nodes()
        except Exception as exc:  # noqa: BLE001
            log.warning("node list failed: %s", exc)
            nodes = []
        models = client._models_from_nodes(nodes)
        self.q.put(("refreshed", (hub, nodes, models)))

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
        total = hub.get("memory_total_bytes", 0) / (1024**3)
        avail = hub.get("memory_available_bytes", 0) / (1024**3)
        cpu = hub.get("cpu_usage_pct", 0)
        self.hub_meta.configure(
            text=f"{cores} cores · {total:.1f} GiB RAM ({avail:.1f} GiB free) · cpu {cpu:.0f}%"
        )

    @staticmethod
    def _node_best(items: list[dict]) -> dict:
        def score(n: dict):
            rank = _STATUS_RANK.get(n.get("status"), 0)
            hb = n.get("last_heartbeat") or 0
            return (rank, hb)

        return max(items, key=score)

    def _render_nodes(self, nodes: list[dict]) -> None:
        for child in self.nodes_inner.winfo_children():
            child.destroy()

        groups: dict[str, list[dict]] = {}
        for n in nodes:
            key = (n.get("hostname") or n.get("node_id") or "?").strip()
            groups.setdefault(key, []).append(n)

        ordered = sorted(
            groups.items(),
            key=lambda kv: (self._node_best(kv[1]).get("status") != "online", kv[0].lower()),
        )
        online = 0
        for host, items in ordered:
            best = self._node_best(items)
            if best.get("status") == "online":
                online += 1
            self._node_card(best, host, len(items), items)
        if not nodes:
            tk.Label(self.nodes_inner, text="No nodes yet.", bg=BG, fg=MUTED).pack(anchor="w")
        self._set_pill(f"ONLINE · {online}", OK)

    def _node_card(self, n: dict, host: str, count: int, items: list[dict]) -> None:
        card = tk.Frame(self.nodes_inner, bg=CARD, padx=12, pady=10)
        card.pack(fill="x", pady=3)
        status = n.get("status", "")
        color = OK if status == "online" else (WARN if status == "busy" else BAD)
        tk.Label(card, text="●", bg=CARD, fg=color, font=("Sans", 12)).pack(side="left")
        text = tk.Frame(card, bg=CARD)
        text.pack(side="left", fill="x", expand=True, padx=8)
        tk.Label(text, text=host, bg=CARD, fg=FG, font=("Sans", 11, "bold")).pack(anchor="w")
        res = n.get("resources", {}) or {}
        caps = n.get("capabilities", {}) or {}
        mem_gb = res.get("memory_total_bytes", 0) / (1024**3)
        rpc = caps.get("rpc_memory_mb", 0)
        gpu = res.get("gpu") or {}
        bits = [status or "unknown"]
        if gpu.get("model"):
            bits.append(gpu["model"])
        if mem_gb:
            bits.append(f"{mem_gb:.0f}G")
        if rpc:
            bits.append(f"rpc {rpc} MiB")
        tk.Label(text, text=" · ".join(bits), bg=CARD, fg=MUTED, font=("Sans", 9)).pack(anchor="w")
        if count > 1:
            tk.Label(card, text=f"{count} entries", bg=CARD, fg=WARN, font=("Sans", 9)).pack(
                side="right"
            )

    # ------------------------------------------------------------- clean stale
    def clean_stale_async(self) -> None:
        if not self.discovery:
            self.cluster_note.configure(text="no hub")
            return
        self.cluster_note.configure(text="cleaning…")
        threading.Thread(target=self._clean_stale_worker, daemon=True).start()

    def _clean_stale_worker(self) -> None:
        client = self.client or HubClient(self.discovery.base_url)
        try:
            nodes = client.nodes()
        except Exception as exc:  # noqa: BLE001
            self.q.put(("notice", f"clean failed: {exc}"))
            return
        groups: dict[str, list[dict]] = {}
        for n in nodes:
            key = (n.get("hostname") or n.get("node_id") or "?").strip()
            groups.setdefault(key, []).append(n)
        removed = 0
        for host, items in groups.items():
            keep = self._node_best(items)
            for n in items:
                if n is keep:
                    continue
                if client.remove_node(n.get("node_id", "")):
                    removed += 1
                    log.info("removed stale node %s (%s)", n.get("node_id"), host)
        self.q.put(("notice", f"removed {removed} stale node(s)"))

    # -------------------------------------------------------------- contribute
    def _manual_config(self) -> ContributionConfig:
        base = self.discovery.base_url if self.discovery else "http://127.0.0.1:8001"
        cfg = auto_config(base, self.token.get().strip() if hasattr(self, "token") else "")
        cfg.enable_gpu = bool(self.gpu_var.get()) and self.hw.has_gpu
        cfg.gpu_mb = int(self.gpu_mb.get())
        cfg.enable_cpu = bool(self.cpu_var.get()) and int(self.cpu_mb.get()) > 0
        cfg.cpu_mb = int(self.cpu_mb.get())
        cfg.bind_lan = bool(self.bind_lan.get())
        cfg.advertise_ip = (
            (self.advertise.get().strip() or None) if hasattr(self, "advertise") else None
        )
        url = (self.ollama_url.get().strip() if hasattr(self, "ollama_url") else "") or (
            "http://localhost:11434"
        )
        cfg.ollama_url = url
        if url != "http://localhost:11434" and self.settings.get("ollama_url") != url:
            self.settings["ollama_url"] = url
            _save_json(self.settings_path, self.settings)
        return cfg

    def toggle_contribution(self) -> None:
        if self.contribution.running:
            self._user_stopped = True
            self._pending_start = False
            self.contribution.stop()
            self.contribute_btn.configure(text="START CONTRIBUTING", style="Accent.TButton")
            self.contrib_status.configure(text="stopped")
            log.info("contribution stopped by user")
            return
        if not self.discovery:
            self.contrib_status.configure(text="waiting for a hub…")
            self._pending_start = True
            self.discover_async()
            return
        self._user_stopped = False
        self._start_contribution(self._manual_config())

    def _start_contribution(self, cfg: ContributionConfig) -> None:
        if self.contribution.running:
            return
        self.contribute_btn.configure(state="disabled")
        self.contrib_status.configure(text="joining pool…")
        threading.Thread(target=self._contribution_worker, args=(cfg,), daemon=True).start()

    def _contribution_worker(self, cfg: ContributionConfig) -> None:
        try:
            ensure_ollama(cfg.ollama_url)
            self.contribution.start(cfg)
            ok = wait_until_online(cfg.controller_url, self.contribution.node_id, timeout=40)
            self.q.put(("contrib", ("online" if ok else "starting", self.contribution.node_id)))
        except Exception as exc:  # noqa: BLE001
            log.error("contribution failed: %s\n%s", exc, traceback.format_exc())
            self.q.put(("contrib", ("error", str(exc))))

    def _maybe_auto_contribute(self) -> None:
        if not self.auto_var.get() or self._user_stopped or self._auto_started:
            return
        if self.contribution.running:
            return
        self._auto_started = True
        log.info("auto-contributing this machine")
        self._start_contribution(self._manual_config())

    def _on_close(self) -> None:
        log.info("desktop window closing; stopping worker")
        try:
            self.contribution.stop()
        finally:
            self.destroy()

    # ------------------------------------------------------------------ chat
    def _refresh_chat_models(self) -> None:
        values = list(self.models)
        if not values:
            self.chat_model.configure(values=[])
            self.chat_model.set("(no runnable models)")
            return
        current = self.chat_model.get()
        self.chat_model.configure(values=values)
        desired = current or self._chat_model_saved or values[0]
        if desired not in values:
            desired = values[0]
        self.chat_model.set(desired)

    def _current_model(self) -> str:
        return (self.chat_model.get() if hasattr(self, "chat_model") else "") or (
            self.models[0] if self.models else "lfhai-default"
        )

    def _render_chat(self) -> None:
        if not hasattr(self, "chat_view"):
            return
        self.chat_view.configure(state="normal")
        self.chat_view.delete("1.0", "end")
        for msg in self.chat_messages:
            role = msg.get("role", "assistant")
            content = msg.get("content", "")
            if role == "user":
                self.chat_view.insert("end", "You\n", "user")
            elif role == "assistant":
                self.chat_view.insert("end", "lfhai\n", "meta")
            else:
                self.chat_view.insert("end", f"{role}\n", "meta")
            self.chat_view.insert("end", content + "\n\n", "assistant")
        self.chat_view.see("end")
        self.chat_view.configure(state="disabled")

    def new_chat(self) -> None:
        self.chat_messages = []
        self._chat_stream_text = ""
        self._render_chat()
        self._save_chat()
        log.info("started a new chat")

    def send_chat(self) -> None:
        if self._chat_streaming:
            return
        text = self.chat_input.get("1.0", "end").strip()
        if not text:
            return
        if not self.discovery:
            self.chat_status.configure(text="no hub connected — RESCAN")
            return
        if not self.models:
            self.chat_status.configure(text="no models available")
            self.chat_view.configure(state="normal")
            self.chat_view.insert(
                "end",
                "No runnable models in the pool. Start a worker that serves a model "
                "(or pull one into Ollama), then RESCAN.\n\n",
                "error",
            )
            self.chat_view.see("end")
            self.chat_view.configure(state="disabled")
            return
        self.chat_input.delete("1.0", "end")
        self.chat_messages.append({"role": "user", "content": text})
        self._render_chat()
        self._save_chat()
        model = self._current_model()
        self._chat_streaming = True
        self._chat_stream_text = ""
        self._chat_header_done = False
        self.send_btn.configure(state="disabled")
        self.chat_status.configure(text="thinking…")
        log.info("chat request (%s, %d messages)", model, len(self.chat_messages))
        threading.Thread(
            target=self._chat_worker, args=(list(self.chat_messages), model), daemon=True
        ).start()

    def _chat_worker(self, messages: list[dict], model: str) -> None:
        url = f"{self.discovery.base_url}/v1/chat/completions"
        payload = {
            "model": model,
            "messages": messages,
            "stream": True,
            "temperature": 0.7,
            "max_tokens": 2048,
        }
        acc = ""
        try:
            with httpx.stream("POST", url, json=payload, timeout=None) as resp:
                if resp.status_code >= 400:
                    body = resp.read().decode(errors="replace")
                    self.q.put(("chat_error", f"HTTP {resp.status_code}: {body[:300]}"))
                    return
                for line in resp.iter_lines():
                    if not line:
                        continue
                    if line.startswith("data:"):
                        data = line[5:].strip()
                    else:
                        continue
                    if data == "[DONE]":
                        break
                    try:
                        obj = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(obj, dict) and obj.get("error"):
                        err = obj["error"]
                        msg = err.get("message") if isinstance(err, dict) else str(err)
                        self.q.put(("chat_error", msg or "gateway error"))
                        return
                    choices = obj.get("choices") or []
                    if not choices:
                        continue
                    choice = choices[0]
                    piece = (choice.get("delta") or {}).get("content") or (
                        choice.get("message") or {}
                    ).get("content", "")
                    if piece:
                        acc += piece
                        self.q.put(("chat_chunk", piece))
            self.q.put(("chat_done", acc))
        except Exception as exc:  # noqa: BLE001
            log.error("chat failed: %s\n%s", exc, traceback.format_exc())
            self.q.put(("chat_error", str(exc)))

    def _append_chat_stream(self, piece: str) -> None:
        self._chat_stream_text += piece
        self.chat_view.configure(state="normal")
        if not self._chat_header_done:
            self.chat_view.insert("end", "lfhai\n", "meta")
            self._chat_header_done = True
        self.chat_view.insert("end", piece, "assistant")
        self.chat_view.see("end")
        self.chat_view.configure(state="disabled")

    def _finish_chat(self, content: str) -> None:
        self._chat_streaming = False
        self.send_btn.configure(state="normal")
        if content:
            self.chat_messages.append({"role": "assistant", "content": content})
            self._save_chat()
        self._render_chat()
        self.chat_status.configure(text="")

    # --------------------------------------------------------------- harnesses
    def _update_harness_status(self) -> None:
        statuses = harness.detect_all()
        for key, row in self.harness_rows.items():
            st = statuses.get(key)
            if st and st.installed:
                detail = st.path or "config found"
                row["status"].configure(text=f"detected · {detail}", foreground=OK)
                row["connect"].configure(state="normal")
            else:
                row["status"].configure(text=st.hint if st else "not installed", foreground=MUTED)
                row["connect"].configure(state="disabled")

    def _auto_configure_harnesses(self) -> None:
        if not self.discovery:
            return
        model = self.models[0] if self.models else "lfhai-default"
        models = list(self.models)
        gateway = self.discovery.gateway_url
        openai_base = self.discovery.openai_base
        threading.Thread(
            target=self._auto_configure_worker,
            args=(gateway, openai_base, model, models),
            daemon=True,
        ).start()

    def _auto_configure_worker(
        self, gateway: str, openai_base: str, model: str, models: list[str]
    ) -> None:
        results = harness.configure_detected(gateway, openai_base, model, models)
        self.q.put(("harness", results))

    def _show_harness_result(self, key: str, result) -> None:
        row = self.harness_rows.get(key)
        if not row:
            return
        box = row["cmd"]
        box.delete("1.0", "end")
        lines = [f"run: {result.run_command}"]
        lines += [f"wrote: {f}" for f in result.files]
        lines += result.notes
        box.insert("1.0", "\n".join(lines))
        row["status"].configure(text="connected", foreground=OK)

    def refresh_harnesses(self) -> None:
        self._update_harness_status()
        self._auto_configure_harnesses()
        log.info("harness detection refreshed")

    def connect_harness(self, key: str) -> None:
        if not self.discovery:
            box = self.harness_rows[key]["cmd"]
            box.delete("1.0", "end")
            box.insert("1.0", "no hub connected yet — RESCAN first")
            return
        model = self.models[0] if self.models else "pool-model"
        try:
            result = harness.configure(
                key,
                gateway_url=self.discovery.gateway_url,
                openai_base=self.discovery.openai_base,
                model=model,
                models=list(self.models),
            )
        except Exception as exc:  # noqa: BLE001
            log.error("harness %s configure failed: %s", key, exc)
            box = self.harness_rows[key]["cmd"]
            box.delete("1.0", "end")
            box.insert("1.0", f"error: {exc}")
            return
        log.info("configured %s -> %s", key, result.run_command)
        self._show_harness_result(key, result)
        self.clipboard_clear()
        self.clipboard_append(result.run_command)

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
                    log.warning("lost connection to hub")
                    self.discovery = None
                    self.client = None
                    self.discover_async()
                elif kind == "refreshed":
                    hub, nodes, models = payload
                    if self.discovery:
                        self._render_hub(hub, self.discovery)
                    self._render_nodes(nodes)
                    if set(models) != set(self.models):
                        self.models = models
                        self._refresh_chat_models()
                        if set(models) != self._configured_models:
                            self._configured_models = set(models)
                            self._auto_configure_harnesses()
                elif kind == "contrib":
                    state, info = payload
                    self.contribute_btn.configure(state="normal")
                    if state == "online":
                        self.contribute_btn.configure(
                            text="STOP CONTRIBUTING", style="Danger.TButton"
                        )
                        self.contrib_status.configure(text=f"contributing · {info}")
                        log.info("contribution online as %s", info)
                    elif state == "error":
                        self.contribute_btn.configure(
                            text="START CONTRIBUTING", style="Accent.TButton"
                        )
                        self.contrib_status.configure(text=f"error: {info}")
                        self.contribution.stop()
                    else:
                        self.contribute_btn.configure(
                            text="STOP CONTRIBUTING", style="Danger.TButton"
                        )
                        self.contrib_status.configure(text=f"{state} · {info}")
                elif kind == "chat_chunk":
                    self._append_chat_stream(payload)
                elif kind == "chat_done":
                    self._finish_chat(payload)
                elif kind == "chat_error":
                    self._chat_streaming = False
                    self.send_btn.configure(state="normal")
                    self.chat_status.configure(text="error")
                    self._render_chat()
                    self.chat_view.configure(state="normal")
                    self.chat_view.insert("end", f"[error] {payload}\n\n", "error")
                    self.chat_view.see("end")
                    self.chat_view.configure(state="disabled")
                    log.error("chat error: %s", payload)
                elif kind == "harness":
                    for key, result in (payload or {}).items():
                        self._show_harness_result(key, result)
                elif kind == "notice":
                    self.cluster_note.configure(text=payload)
                    log.info("%s", payload)
        except queue.Empty:
            pass
        self.after(120, self._drain)


def main() -> None:
    logsetup.setup()
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
