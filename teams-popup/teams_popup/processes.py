"""Decide whether a process ID belongs to the new Microsoft Teams.

Rules:
  * ms-teams.exe is Teams (``reason = "exe_name"``).
  * Any other process (typically msedgewebview2.exe) counts as Teams only if
    one of its ancestors is a Teams ms-teams.exe process
    (``reason = "ancestor:<pid>"``). A WebView2 process on its own is never
    enough, because Outlook, Widgets and many other apps use WebView2 too.

Results are cached per (pid, create_time), so a reused PID after a Teams
restart is recognised as a different process.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

import psutil

TEAMS_EXE_NAMES = {"ms-teams.exe"}
MAX_ANCESTRY_DEPTH = 6
CACHE_TTL_SECONDS = 30.0


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    name: str | None
    exe: str | None
    is_teams: bool
    reason: str | None = None          # why it counts as Teams
    teams_root_pid: int | None = None  # the ms-teams.exe pid it belongs to
    path_in_windowsapps: bool = False  # exe under ...\WindowsApps\MSTeams_*
    ancestry: tuple = field(default_factory=tuple)  # ((pid, name), ...) nearest parent first

    def as_dict(self) -> dict:
        return {
            "pid": self.pid, "exe_name": self.name, "exe_path": self.exe,
            "is_teams": self.is_teams, "teams_reason": self.reason,
            "teams_root_pid": self.teams_root_pid,
            "teams_path_in_windowsapps": self.path_in_windowsapps,
            "ancestry": [f"{p}:{n}" for p, n in self.ancestry],
        }


def _path_is_store_teams(exe: str | None) -> bool:
    if not exe:
        return False
    low = exe.lower().replace("/", "\\")
    return "\\windowsapps\\msteams_" in low and low.endswith("\\ms-teams.exe")


class ProcessResolver:
    def __init__(self, exe_names: set[str] | None = None):
        self._names = {n.lower() for n in (exe_names or TEAMS_EXE_NAMES)}
        self._cache: dict[int, tuple[float, float | None, ProcessInfo]] = {}
        self._lock = threading.Lock()

    def lookup(self, pid: int) -> ProcessInfo:
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(pid)
        if hit and now - hit[0] < CACHE_TTL_SECONDS:
            return hit[2]
        info, ctime = self._resolve(pid)
        with self._lock:
            self._cache[pid] = (now, ctime, info)
            if len(self._cache) > 4096:
                self._cache.clear()
        return info

    def is_teams(self, pid: int) -> bool:
        return bool(pid) and self.lookup(pid).is_teams

    def teams_pids(self) -> list[int]:
        """Every ms-teams.exe currently running (used by snapshot/diagnostics)."""
        out = []
        for p in psutil.process_iter(["pid", "name"]):
            if (p.info.get("name") or "").lower() in self._names:
                out.append(p.info["pid"])
        return out

    # ------------------------------------------------------------------
    def _resolve(self, pid: int) -> tuple[ProcessInfo, float | None]:
        if not pid:
            return ProcessInfo(pid, None, None, False), None
        try:
            proc = psutil.Process(pid)
            name = proc.name()
            ctime = proc.create_time()
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            return ProcessInfo(pid, None, None, False), None
        exe = _safe(proc.exe)

        if name.lower() in self._names:
            return ProcessInfo(pid, name, exe, True, "exe_name", pid,
                               _path_is_store_teams(exe)), ctime

        ancestry = []
        cur = proc
        for _ in range(MAX_ANCESTRY_DEPTH):
            parent = _safe(cur.parent)
            if parent is None:
                break
            pname = _safe(parent.name) or "?"
            # A parent must have started before its child, or the PID was reused.
            pctime = _safe(parent.create_time)
            cctime = _safe(cur.create_time)
            if pctime is not None and cctime is not None and pctime > cctime:
                break
            ancestry.append((parent.pid, pname))
            if pname.lower() in self._names:
                pexe = _safe(parent.exe)
                return ProcessInfo(pid, name, exe, True, f"ancestor:{parent.pid}", parent.pid,
                                   _path_is_store_teams(pexe), tuple(ancestry)), ctime
            cur = parent
        return ProcessInfo(pid, name, exe, False, None, None, False, tuple(ancestry)), ctime


def _safe(fn):
    try:
        return fn()
    except (psutil.Error, OSError):
        return None
