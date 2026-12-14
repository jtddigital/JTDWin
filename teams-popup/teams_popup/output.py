"""Outputs: JSONL log, console lines, optional Home Assistant webhook."""
from __future__ import annotations

import json
import queue
import socket
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path


def fmt_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


class JsonlLog:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._fh = open(path, "a", encoding="utf-8", buffering=1)
        self._lock = threading.Lock()

    def write(self, record: dict):
        rec = {"time": fmt_ts(record.get("ts", time.time())), **record}
        line = json.dumps(rec, default=_json_default, ensure_ascii=False)
        with self._lock:
            self._fh.write(line + "\n")

    def close(self):
        with self._lock:
            self._fh.close()


def _json_default(o):
    if isinstance(o, (set, tuple)):
        return list(o)
    return str(o)


def console_line(rec: dict, verbose: bool = False) -> str | None:
    t = rec.get("type")
    ts = fmt_ts(rec.get("ts", time.time()))
    if t == "detection":
        pos, size = rec.get("position") or (0, 0), rec.get("size") or (0, 0)
        tag = " [PROVISIONAL]" if rec.get("provisional") else ""
        return (f"[{ts}] Teams notification detected{tag} Method: {rec['method']} HWND: {rec.get('hwnd') or '-'} "
                f"PID: {rec.get('pid')} Position: ({pos[0]}, {pos[1]}) Size: {size[0]}x{size[1]}")
    if t == "notification":
        if rec.get("texts"):
            return f"[{ts}]   text: {rec['title']} | {rec['body']}"
        return None
    if t == "mark":
        return f"[{ts}] *** MARK *** {rec.get('note') or ''}"
    if t == "diag":
        extra = {k: v for k, v in rec.items() if k not in ("type", "ts", "kind", "message", "error")}
        line = f"[{ts}] (info) {rec.get('message')} {extra if extra else ''}"
        if rec.get("error"):
            line += "\n" + rec["error"]
        return line
    if t == "transition":
        m = rec.get("meta") or {}
        p = rec.get("process") or {}
        if rec.get("initial") and not verbose:
            return None
        dur = f" after {rec['duration_ms']} ms" if "duration_ms" in rec else ""
        return (f"[{ts}] window {rec['state'].upper():11} {rec['hwnd']} {p.get('exe_name')} "
                f"class={m.get('class_name')!r} title={m.get('title')!r} "
                f"{m.get('logical_width')}x{m.get('logical_height')} at {tuple(m.get('rect') or ())[:2]} "
                f"{(m.get('placement') or {}).get('region')} via {rec['method']}/{rec['trigger_event']}{dur}")
    if t == "observation" and rec.get("kind") == "uia":
        ev = rec.get("event") or ""
        if not verbose and (ev.startswith("Structure") or ev == "FocusChanged"):
            return None
        u = rec.get("uia") or {}
        texts = rec.get("texts") or []
        return (f"[{ts}] UIA {ev} {u.get('control_type')} class={u.get('class_name')!r} "
                f"name={str(u.get('name'))[:80]!r} texts={texts[:4]}")
    if verbose and t in ("observation", "suppressed"):
        return f"[{ts}] {t} {rec.get('method')}/{rec.get('event')} {rec.get('hwnd')}"
    return None


class Webhook(threading.Thread):
    """POSTs notifications to Home Assistant, same payload as the PowerShell forwarder."""

    def __init__(self, url: str, idle_fn=None, on_error=None):
        super().__init__(name="Webhook", daemon=True)
        self.url = url
        self.idle_fn = idle_fn
        self.on_error = on_error
        self.q: queue.Queue = queue.Queue()

    def send(self, rec: dict):
        self.q.put(rec)

    def run(self):
        while True:
            rec = self.q.get()
            if rec is None:
                return
            payload = {
                "app": "Microsoft Teams",
                "title": rec.get("title") or "Teams notification",
                "body": rec.get("body") or "",
                "computer": socket.gethostname(),
                "idle_seconds": self.idle_fn() if self.idle_fn else None,
                "timestamp": datetime.fromtimestamp(rec.get("detected_ts", time.time())).astimezone().isoformat(),
                "id": rec.get("token"),
                "source": "teams-popup",
            }
            data = json.dumps(payload).encode("utf-8")
            for attempt in range(3):
                try:
                    req = urllib.request.Request(self.url, data=data, method="POST",
                                                 headers={"Content-Type": "application/json; charset=utf-8"})
                    urllib.request.urlopen(req, timeout=10).read()
                    break
                except Exception as e:  # network errors, HTTP errors
                    if attempt == 2 and self.on_error:
                        self.on_error(f"webhook failed: {e}")
                    time.sleep(2 * (attempt + 1))

    def stop(self):
        self.q.put(None)


def webhook_url_from_forwarder_config(path: str) -> str:
    cfg = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    base = str(cfg.get("HomeAssistantUrl", "")).rstrip("/")
    wid = str(cfg.get("WebhookId", ""))
    if not base or not wid:
        raise ValueError(f"{path}: HomeAssistantUrl and WebhookId are required")
    return f"{base}/api/webhook/{wid}"
