"""Wires sensors -> processor -> outputs, and handles startup/shutdown."""
from __future__ import annotations

import json
import queue
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from .engine import Engine
from .output import JsonlLog, Webhook, console_line, fmt_ts


def _stdin_marks(ctx):
    """Discovery: Enter = 'I see a popup now'; text + Enter = mark with a note; q = quit."""
    if sys.stdin is None or not sys.stdin.isatty():
        return
    while not ctx.stop.is_set():
        try:
            line = sys.stdin.readline()
        except Exception:
            return
        if line == "":
            return
        text = line.strip()
        if text.lower() in ("q", "quit", "exit"):
            ctx.stop.set()
            return
        ctx.queue.put({"kind": "mark", "ts": time.time(), "note": text})


def run(mode: str, *, out_dir: Path, signatures: list[dict] | None = None, poll_ms: int = 250,
        use_hooks: bool = True, use_uia: bool = True, watch_structure: bool | None = None,
        webhook_url: str | None = None, verbose: bool = False) -> Path:
    from . import win32
    from .processes import ProcessResolver
    from .sensors import Context, PollerThread, WinEventHookThread

    dpi_mode = win32.enable_dpi_awareness()  # before touching any window
    stop = threading.Event()
    ctx = Context(queue.Queue(), ProcessResolver(), stop)

    log_path = out_dir / f"{mode}-{datetime.now():%Y%m%d-%H%M%S}.jsonl"
    log = JsonlLog(log_path)
    engine = Engine(mode, signatures, known_hwnds=ctx.known_hwnds)
    if watch_structure is None:
        # Discovery watches everything; detection only if a signature needs it.
        watch_structure = mode == "discover" or any(
            s.get("source") == "uia" and any(e.startswith("Structure") for e in s.get("events") or [])
            for s in signatures or [])

    log.write({"type": "session", "ts": time.time(), "mode": mode, "dpi_awareness": dpi_mode,
               "poll_ms": poll_ms, "hooks": use_hooks, "uia": use_uia, "watch_structure": watch_structure,
               "signatures": signatures, "python": sys.version, "teams_pids": ctx.resolver.teams_pids()})

    threads = []
    hook = WinEventHookThread(ctx) if use_hooks else None
    poller = PollerThread(ctx, poll_ms / 1000)
    uia = None
    if use_uia:
        from .uia import UiaThread
        uia = UiaThread(ctx)
    webhook = Webhook(webhook_url, idle_fn=win32.idle_seconds,
                      on_error=lambda m: ctx.diag(m)) if webhook_url else None
    for t in (hook, uia, poller, webhook):
        if t:
            t.start()
            threads.append(t)
    if mode == "discover":
        threading.Thread(target=_stdin_marks, args=(ctx,), name="stdin", daemon=True).start()

    print(f"[{fmt_ts(time.time())}] {mode} mode running. Log: {log_path}")
    if mode == "discover":
        print("  Press Enter each time a Teams popup appears (type a note first if you like).")
        print("  Type q + Enter, or press Ctrl+C, to stop.")
    else:
        print("  Press Ctrl+C to stop.")
    if not ctx.resolver.teams_pids():
        print("  Teams (ms-teams.exe) isn't running yet; waiting for it.")

    counts = {"detection": 0, "mark": 0, "transition": 0}
    try:
        while not stop.is_set():
            try:
                obs = ctx.queue.get(timeout=0.2)
                records = engine.handle(obs)
            except queue.Empty:
                records = []
            records += engine.tick()
            for rec in records:
                log.write(rec)
                counts[rec["type"]] = counts.get(rec["type"], 0) + 1
                line = console_line(rec, verbose)
                if line:
                    print(line, flush=True)
                _side_effects(rec, uia, webhook, watch_structure, ctx)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        for t in threads:
            if hasattr(t, "stop"):
                t.stop()
        for t in threads:
            t.join(timeout=2)
        log.write({"type": "session_end", "ts": time.time(), "counts": counts})
        log.close()
        print(f"\nStopped. {json.dumps(counts)}  Log: {log_path}")
    return log_path


def _side_effects(rec, uia, webhook, watch_structure, ctx):
    t = rec["type"]
    if t == "detection" and uia is not None and uia.ok and rec.get("hwnd") and rec["method"] != "UIAutomation":
        uia.request_text(int(rec["hwnd"], 16), rec["token"])
    elif t == "notification" and webhook is not None:
        webhook.send(rec)
    elif t == "transition" and uia is not None and uia.ok and watch_structure:
        hwnd = int(rec["hwnd"], 16)
        if rec["state"] == "presented":
            uia.watch(hwnd)
        else:
            uia.unwatch(hwnd)
