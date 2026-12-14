"""Turns raw sensor observations into log records, transitions and detections.

Runs on a single thread (the processor), so its state needs no locks. It has
no Windows dependencies, which keeps it unit-testable.

Observation dicts coming in (built by the sensors):
  {"kind": "win32", "method": "WinEventHook"|"EnumWindows", "event": str,
   "ts": float, "hwnd": int, "meta": dict|None, "process": dict, "initial": bool}
  {"kind": "uia", "method": "UIAutomation", "event": str, "ts": float,
   "uia": dict, "process": dict, "texts": [str]|None}
  {"kind": "uia_text", "token": int, "texts": [str], "ts": float}
  {"kind": "mark", "ts": float, "note": str}
  {"kind": "diag", "ts": float, ...}

Records going out all carry "type": observation | transition | detection |
notification | mark | diag | suppressed.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from . import signature as sigmod
from .geometry import is_presented

GONE_EVENTS = {"destroy", "poll_gone"}
# How long after a window appears we keep re-checking it against signatures
# (popups often slide in, so the first frame may have the wrong size or place).
MATCH_WINDOW_SECONDS = 3.0
STRUCTURE_LOG_PER_SECOND = 25
TEXT_WAIT_SECONDS = 1.5

# Accessibility names of popup controls that are not message content.
_CHROME_WORDS = {"close", "dismiss", "reply", "like", "settings", "more options", "minimize",
                 "maximize", "restore", "open", "mute", "unmute", "accept", "decline", "join"}


@dataclass
class WinState:
    hwnd: str
    first_seen: float
    presented: bool = False
    presented_since: float | None = None
    episode: int = 0
    detected_episode: int = -1
    initial_episode: int = -1   # episode that was already on screen at startup
    log_key: tuple | None = None
    meta: dict | None = None
    process: dict | None = None


def _log_key(meta: dict) -> tuple:
    return (meta.get("visible"), meta.get("cloaked"), meta.get("minimized"), tuple(meta.get("rect") or ()),
            meta.get("style"), meta.get("ex_style"), meta.get("alpha"), meta.get("title"))


class Engine:
    def __init__(self, mode: str, signatures: list[dict] | None = None,
                 known_hwnds: set | None = None, cooldown: float = 2.0,
                 start_ts: float | None = None, startup_grace: float = 1.5):
        assert mode in ("discover", "detect")
        self.mode = mode
        self.signatures = signatures or []
        self.known_hwnds = known_hwnds if known_hwnds is not None else set()
        self.cooldown = cooldown
        # Windows already on screen when we start are not new popups.
        self.start_ts = time.time() if start_ts is None else start_ts
        self.startup_grace = startup_grace
        self.windows: dict[str, WinState] = {}
        self.recent: list[dict] = []          # recent detections, for dedupe
        self.pending: dict[int, dict] = {}    # detections waiting for UIA text
        self._token = 0
        self._rate: dict[tuple, list] = {}    # (event, pid) -> [second, count, suppressed]

    # ------------------------------------------------------------------
    def handle(self, obs: dict) -> list[dict]:
        kind = obs.get("kind")
        if kind == "win32":
            return self._win32(obs)
        if kind == "uia":
            return self._uia(obs)
        if kind == "uia_text":
            return self._uia_text(obs)
        if kind == "mark":
            return [{"type": "mark", "ts": obs["ts"], "note": obs.get("note", "")}]
        if kind == "diag":
            return [{**obs, "type": "diag"}]
        return []

    def tick(self, now: float | None = None) -> list[dict]:
        """Finish detections whose UIA text never arrived."""
        now = time.time() if now is None else now
        out = []
        for token, det in list(self.pending.items()):
            if now - det["ts"] >= TEXT_WAIT_SECONDS:
                del self.pending[token]
                out.append(self._notification(det, []))
        return out

    # ------------------------------------------------------------------
    def _win32(self, obs: dict) -> list[dict]:
        out: list[dict] = []
        if obs["ts"] - self.start_ts < self.startup_grace:
            obs = {**obs, "initial": True}
        key = _hwnd_key(obs["hwnd"])
        meta = obs.get("meta")

        if obs["event"] in GONE_EVENTS or not meta or not meta.get("exists", True):
            st = self.windows.pop(key, None)
            self.known_hwnds.discard(obs["hwnd"])
            if st is None:
                return out
            out.append(self._observation(obs, st.meta, st.process))
            if st.presented:
                out.append(self._transition(obs, st, "unpresented", st.meta))
            return out

        if not meta.get("is_root", True):
            if self.mode == "discover":
                out.append(self._observation(obs, meta, obs.get("process")))
            return out

        st = self.windows.get(key)
        if st is None:
            st = self.windows[key] = WinState(hwnd=key, first_seen=obs["ts"])
            self.known_hwnds.add(obs["hwnd"])
        st.meta, st.process = meta, obs.get("process") or st.process

        lk = _log_key(meta)
        if lk == st.log_key and obs["event"] != "create":
            # Nothing changed (common for location-change and repeated polls).
            return self._maybe_detect(obs, st) if self.mode == "detect" else out
        st.log_key = lk
        if self.mode == "discover":
            out.append(self._observation(obs, meta, st.process))

        now_presented = is_presented(meta)
        if now_presented and not st.presented:
            st.presented, st.presented_since = True, obs["ts"]
            st.episode += 1
            if obs.get("initial"):
                st.initial_episode = st.episode
            out.append(self._transition(obs, st, "presented", meta))
        elif not now_presented and st.presented:
            out.append(self._transition(obs, st, "unpresented", meta))
            st.presented, st.presented_since = False, None

        if self.mode == "detect":
            out += self._maybe_detect(obs, st)
        return out

    def _maybe_detect(self, obs: dict, st: WinState) -> list[dict]:
        if not st.presented or st.detected_episode == st.episode or st.initial_episode == st.episode:
            return []
        if st.presented_since is not None and obs["ts"] - st.presented_since > MATCH_WINDOW_SECONDS:
            return []
        for sig in self.signatures:
            ok, _ = sigmod.match_win32(sig, st.meta, st.process or {})
            if not ok:
                continue
            st.detected_episode = st.episode
            meta = st.meta
            rect = meta.get("rect") or (0, 0, 0, 0)
            return self._detect(obs, method=obs["method"], hwnd=st.hwnd, pid=meta.get("pid"),
                                position=(rect[0], rect[1]), size=(meta.get("width"), meta.get("height")),
                                sig=sig, extra={"meta": meta, "process": st.process})
        return []

    # ------------------------------------------------------------------
    def _uia(self, obs: dict) -> list[dict]:
        out: list[dict] = []
        props = obs.get("uia") or {}
        if self.mode == "discover":
            if obs["event"].startswith("Structure") or obs["event"] == "FocusChanged":
                limited = self._rate_limit(obs, props.get("process_id"))
                if limited is not None:
                    return limited
            out.append(self._observation(obs, None, obs.get("process")))
            return out

        for sig in self.signatures:
            ok, _ = sigmod.match_uia(sig, obs)
            if ok:
                hwnd = props.get("root_hwnd") or props.get("native_window_handle") or None
                rect = props.get("bounding_rect") or (0, 0, 0, 0)
                det = self._detect(obs, method="UIAutomation", hwnd=_hwnd_key(hwnd) if hwnd else None,
                                   pid=props.get("process_id"), position=(rect[0], rect[1]),
                                   size=(rect[2], rect[3]), sig=sig, extra={"uia": props})
                # UIA events already carry their text, so finish immediately.
                if det and det[0]["type"] == "detection" and obs.get("texts") is not None:
                    self.pending.pop(det[0]["token"], None)
                    det.append(self._notification(det[0], obs["texts"]))
                return det
        return out

    def _uia_text(self, obs: dict) -> list[dict]:
        det = self.pending.pop(obs.get("token"), None)
        return [self._notification(det, obs.get("texts") or [])] if det else []

    # ------------------------------------------------------------------
    def _detect(self, obs, *, method, hwnd, pid, position, size, sig, extra) -> list[dict]:
        now = obs["ts"]
        self.recent = [d for d in self.recent if now - d["ts"] < self.cooldown]
        for d in self.recent:
            same_target = d["hwnd"] is None or hwnd is None or d["hwnd"] == hwnd
            # Win32 vs Win32 duplicates are already handled per window episode,
            # so a reused popup window shown twice in a row still counts twice.
            # Anything involving UIA is matched by time and window instead.
            if same_target and "UIAutomation" in (d["method"], method):
                return [{"type": "suppressed", "ts": now, "reason": "duplicate", "method": method,
                         "hwnd": hwnd, "duplicate_of": d["token"]}]
        self._token += 1
        det = {"type": "detection", "ts": now, "token": self._token, "method": method,
               "trigger_event": obs.get("event"), "hwnd": hwnd, "pid": pid,
               "position": position, "size": size, "signature": sig.get("name"),
               "provisional": bool(sig.get("provisional")), **extra}
        self.recent.append(det)
        self.pending[self._token] = det
        return [det]

    def _notification(self, det: dict, texts: list[str]) -> dict:
        title, body = summarize_texts(texts)
        return {"type": "notification", "ts": time.time(), "detected_ts": det["ts"],
                "token": det["token"], "method": det["method"], "hwnd": det["hwnd"], "pid": det["pid"],
                "title": title, "body": body, "texts": texts}

    def _transition(self, obs, st: WinState, state: str, meta) -> dict:
        rec = {"type": "transition", "ts": obs["ts"], "state": state, "hwnd": st.hwnd,
               "method": obs.get("method"), "trigger_event": obs.get("event"),
               "initial": bool(obs.get("initial")), "episode": st.episode,
               "meta": meta, "process": st.process}
        if state == "unpresented" and st.presented_since is not None:
            rec["duration_ms"] = round((obs["ts"] - st.presented_since) * 1000)
        return rec

    @staticmethod
    def _observation(obs, meta, process) -> dict:
        rec = {"type": "observation", "ts": obs["ts"], "kind": obs["kind"], "method": obs.get("method"),
               "event": obs.get("event"), "hwnd": _hwnd_key(obs["hwnd"]) if obs.get("hwnd") else None,
               "initial": bool(obs.get("initial")), "process": process}
        for k in ("meta", "uia", "texts", "event_time_ms"):
            if k == "meta":
                if meta is not None:
                    rec["meta"] = meta
            elif obs.get(k) is not None:
                rec[k] = obs[k]
        return rec

    def _rate_limit(self, obs, pid) -> list[dict] | None:
        sec = int(obs["ts"])
        key = (obs["event"], pid)
        slot = self._rate.get(key)
        if slot is None or slot[0] != sec:
            out = []
            if slot and slot[2]:
                out.append({"type": "suppressed", "ts": obs["ts"], "reason": "rate_limit",
                            "event": obs["event"], "pid": pid, "count": slot[2], "second": slot[0]})
            self._rate[key] = [sec, 1, 0]
            return None if not out else out + [self._observation(obs, None, obs.get("process"))]
        slot[1] += 1
        if slot[1] > STRUCTURE_LOG_PER_SECOND:
            slot[2] += 1
            return []
        return None


def summarize_texts(texts: list[str]) -> tuple[str, str]:
    """Best-effort title/body from accessibility names (heuristic, unverified)."""
    clean = []
    for t in texts or []:
        t = " ".join(str(t).split())
        if t and t.lower() not in _CHROME_WORDS and t not in clean:
            clean.append(t)
    if not clean:
        return "Teams notification", ""
    return clean[0][:200], " · ".join(clean[1:6])[:1000]


def _hwnd_key(hwnd) -> str:
    if isinstance(hwnd, str):
        return hwnd
    return f"0x{int(hwnd):08X}"
