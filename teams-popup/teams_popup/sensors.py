"""Win32 sensors: WinEvent hook (event-driven) and EnumWindows poller (fallback).

Both push observation dicts onto ctx.queue; the processor thread does the rest.
"""
from __future__ import annotations

import ctypes
import threading
import time
import traceback
from ctypes import wintypes

from . import win32 as w
from .windowinfo import collect, enum_top_level, is_root, window_pid


class Context:
    """Shared between threads. Only the processor writes known_hwnds."""

    def __init__(self, queue, resolver, stop: threading.Event):
        self.queue = queue
        self.resolver = resolver
        self.stop = stop
        self.known_hwnds: set[int] = set()

    def diag(self, message: str, **extra):
        self.queue.put({"kind": "diag", "ts": time.time(), "message": message, **extra})


class WinEventHookThread(threading.Thread):
    """SetWinEventHook with WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS.

    Out-of-context callbacks are delivered through this thread's message
    queue, so the thread runs a GetMessage/DispatchMessage loop.
    """

    RANGES = [
        (w.EVENT_OBJECT_CREATE, w.EVENT_OBJECT_HIDE),          # create, destroy, show, hide
        (w.EVENT_OBJECT_LOCATIONCHANGE, w.EVENT_OBJECT_LOCATIONCHANGE),
        # Not in the original list: Chromium/WebView2 windows can be hidden by
        # DWM cloaking instead of ShowWindow, which raises only these events.
        (w.EVENT_OBJECT_CLOAKED, w.EVENT_OBJECT_UNCLOAKED),
    ]

    def __init__(self, ctx: Context):
        super().__init__(name="WinEventHook", daemon=True)
        self.ctx = ctx
        self.thread_id = None
        self.ready = threading.Event()
        self._hooks = []
        self._proc = w.WINEVENTPROC(self._callback)  # keep a reference: ctypes won't
        self._errors = 0

    def run(self):
        self.thread_id = w.GetCurrentThreadId()
        msg = wintypes.MSG()
        # Make sure this thread has a message queue before anyone posts WM_QUIT to it.
        ctypes.windll.user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        flags = w.WINEVENT_OUTOFCONTEXT | w.WINEVENT_SKIPOWNPROCESS
        for lo, hi in self.RANGES:
            h = w.SetWinEventHook(lo, hi, None, self._proc, 0, 0, flags)
            if h:
                self._hooks.append(h)
            else:
                self.ctx.diag("SetWinEventHook failed", range=[hex(lo), hex(hi)],
                              error=ctypes.get_last_error())
        self.ctx.diag("WinEvent hooks installed", count=len(self._hooks))
        self.ready.set()
        try:
            while w.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                w.TranslateMessage(ctypes.byref(msg))
                w.DispatchMessageW(ctypes.byref(msg))
        finally:
            for h in self._hooks:
                w.UnhookWinEvent(h)
            self._hooks.clear()

    def stop(self):
        if self.thread_id:
            w.PostThreadMessageW(self.thread_id, w.WM_QUIT, 0, 0)

    def _callback(self, _hook, event, hwnd, id_object, id_child, _thread, ms_time):
        # Runs for every matching event on the desktop: keep the common path cheap.
        try:
            if id_object != w.OBJID_WINDOW or id_child != w.CHILDID_SELF or not hwnd:
                return
            name = w.EVENT_NAMES.get(event, hex(event))
            if event == w.EVENT_OBJECT_DESTROY:
                if hwnd in self.ctx.known_hwnds:
                    self._put(name, hwnd, None, None, ms_time)
                return
            pid, _ = window_pid(hwnd)
            if not pid:
                return
            info = self.ctx.resolver.lookup(pid)
            if not info.is_teams:
                return
            if event == w.EVENT_OBJECT_LOCATIONCHANGE and not is_root(hwnd):
                return  # child windows move with their parent; pure noise
            self._put(name, hwnd, collect(hwnd), info.as_dict(), ms_time)
        except Exception:  # never let an exception escape into the ctypes callback
            self._errors += 1
            if self._errors <= 5:
                self.ctx.diag("hook callback error", error=traceback.format_exc(limit=3))

    def _put(self, event, hwnd, meta, process, ms_time):
        self.ctx.queue.put({"kind": "win32", "method": "WinEventHook", "event": event, "ts": time.time(),
                            "hwnd": hwnd, "meta": meta, "process": process, "event_time_ms": ms_time})


class PollerThread(threading.Thread):
    """EnumWindows every interval; reports Teams windows that appear, change or vanish."""

    def __init__(self, ctx: Context, interval: float = 0.25):
        super().__init__(name="EnumWindowsPoller", daemon=True)
        self.ctx = ctx
        self.interval = interval

    def run(self):
        prev: dict[int, tuple] = {}
        teams_pids: set[int] = set()
        first = True
        while not self.ctx.stop.is_set():
            try:
                current: dict[int, tuple] = {}
                roots_now: set[int] = set()
                for hwnd in enum_top_level():
                    pid, _ = window_pid(hwnd)
                    if not pid:
                        continue
                    info = self.ctx.resolver.lookup(pid)
                    if not info.is_teams:
                        continue
                    if info.teams_root_pid:
                        roots_now.add(info.teams_root_pid)
                    meta = collect(hwnd)
                    if not meta.get("exists"):
                        continue
                    key = (meta["visible"], meta["cloaked"], meta["minimized"], meta["rect"],
                           meta["style"], meta["ex_style"], meta["alpha"], meta["title"])
                    current[hwnd] = key
                    old = prev.get(hwnd)
                    if old is None or old != key:
                        self._put("poll_new" if old is None else "poll_change", hwnd, meta, info.as_dict(), first)
                for hwnd in prev.keys() - current.keys():
                    self._put("poll_gone", hwnd, None, None, False)
                if roots_now != teams_pids:
                    started, exited = roots_now - teams_pids, teams_pids - roots_now
                    if started:
                        self.ctx.diag("Teams process seen", pids=sorted(started))
                    if exited:
                        self.ctx.diag("Teams process gone (exited or restarted)", pids=sorted(exited))
                    teams_pids = roots_now
                prev = current
                first = False
            except Exception:
                self.ctx.diag("poller error", error=traceback.format_exc(limit=3))
            self.ctx.stop.wait(self.interval)

    def _put(self, event, hwnd, meta, process, initial):
        self.ctx.queue.put({"kind": "win32", "method": "EnumWindows", "event": event, "ts": time.time(),
                            "hwnd": hwnd, "meta": meta, "process": process, "initial": initial})
