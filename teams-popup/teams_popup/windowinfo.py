"""Collect metadata about a top-level window (Windows only)."""
from __future__ import annotations

import ctypes
from ctypes import wintypes

from . import win32 as w
from .geometry import placement, to_logical

_TEXT_MAX = 512


def window_pid(hwnd) -> tuple[int, int]:
    pid = wintypes.DWORD()
    tid = w.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value, tid


def class_name(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    n = w.GetClassNameW(hwnd, buf, 256)
    return buf.value[:n] if n else ""


def window_text(hwnd) -> str:
    # For windows in another process GetWindowText reads the stored caption;
    # it does not send WM_GETTEXT, so a hung Teams cannot block us.
    buf = ctypes.create_unicode_buffer(_TEXT_MAX)
    n = w.GetWindowTextW(hwnd, buf, _TEXT_MAX)
    return buf.value[:n] if n else ""


def is_root(hwnd) -> bool:
    root = w.GetAncestor(hwnd, w.GA_ROOT)
    return bool(root) and root == hwnd


def _cloaked(hwnd) -> bool | None:
    val = wintypes.DWORD()
    hr = w.DwmGetWindowAttribute(hwnd, w.DWMWA_CLOAKED, ctypes.byref(val), ctypes.sizeof(val))
    return bool(val.value) if hr == 0 else None


def _alpha(hwnd, ex_style: int) -> int | None:
    if not ex_style & w.EX_STYLE_FLAGS["WS_EX_LAYERED"]:
        return None
    key, alpha, flags = wintypes.DWORD(), ctypes.c_ubyte(), wintypes.DWORD()
    if w.GetLayeredWindowAttributes(hwnd, ctypes.byref(key), ctypes.byref(alpha), ctypes.byref(flags)):
        if flags.value & w.LWA_ALPHA:
            return alpha.value
    return None  # UpdateLayeredWindow-style windows don't report alpha


def _monitor(hmon) -> dict | None:
    if not hmon:
        return None
    mi = w.MONITORINFOEXW()
    mi.cbSize = ctypes.sizeof(mi)
    if not w.GetMonitorInfoW(hmon, ctypes.byref(mi)):
        return None
    m, k = mi.rcMonitor, mi.rcWork
    return {"device": mi.szDevice, "primary": bool(mi.dwFlags & 1),
            "rect": (m.left, m.top, m.right, m.bottom), "work": (k.left, k.top, k.right, k.bottom)}


def flag_names(value: int, table: dict[str, int]) -> list[str]:
    return [name for name, bit in table.items() if value & bit]


def collect(hwnd) -> dict:
    """Snapshot of one window. Returns {'exists': False} if it's gone."""
    if not hwnd or not w.IsWindow(hwnd):
        return {"exists": False}
    pid, tid = window_pid(hwnd)
    rc = w.RECT()
    w.GetWindowRect(hwnd, ctypes.byref(rc))
    rect = (rc.left, rc.top, rc.right, rc.bottom)
    style = w.GetWindowLongPtrW(hwnd, w.GWL_STYLE) & 0xFFFFFFFF
    ex_style = w.GetWindowLongPtrW(hwnd, w.GWL_EXSTYLE) & 0xFFFFFFFF
    dpi = w.GetDpiForWindow(hwnd) if w.GetDpiForWindow else None
    mon = _monitor(w.MonitorFromWindow(hwnd, w.MONITOR_DEFAULTTONEAREST))
    onscreen = bool(w.MonitorFromRect(ctypes.byref(rc), w.MONITOR_DEFAULTTONULL))
    owner = w.GetWindow(hwnd, w.GW_OWNER)
    parent = w.GetAncestor(hwnd, w.GA_PARENT)
    root = w.GetAncestor(hwnd, w.GA_ROOT)
    width, height = rect[2] - rect[0], rect[3] - rect[1]

    meta = {
        "exists": True,
        "hwnd": hwnd_str(hwnd),
        "pid": pid,
        "tid": tid,
        "class_name": class_name(hwnd),
        "title": window_text(hwnd),
        "rect": rect,
        "width": width,
        "height": height,
        "dpi": dpi,
        "logical_width": to_logical(width, dpi),
        "logical_height": to_logical(height, dpi),
        "visible": bool(w.IsWindowVisible(hwnd)),
        "minimized": bool(w.IsIconic(hwnd)),
        "cloaked": _cloaked(hwnd),
        "onscreen": onscreen,
        "style": f"0x{style:08X}",
        "ex_style": f"0x{ex_style:08X}",
        "style_flags": flag_names(style, w.STYLE_FLAGS),
        "ex_style_flags": flag_names(ex_style, w.EX_STYLE_FLAGS),
        "topmost": bool(ex_style & w.EX_STYLE_FLAGS["WS_EX_TOPMOST"]),
        "alpha": _alpha(hwnd, ex_style),
        "owner": hwnd_str(owner) if owner else None,
        "parent": hwnd_str(parent) if parent else None,
        "is_root": bool(root) and root == hwnd,
        "foreground": w.GetForegroundWindow() == hwnd,
        "monitor": mon["device"] if mon else None,
        "monitor_primary": mon["primary"] if mon else None,
    }
    if mon:
        meta["placement"] = placement(rect, mon["work"], dpi)
    return meta


def hwnd_str(hwnd) -> str:
    return f"0x{int(hwnd):08X}"


def enum_top_level() -> list[int]:
    out: list[int] = []

    @w.WNDENUMPROC
    def _cb(hwnd, _lparam):
        out.append(hwnd)
        return True

    w.EnumWindows(_cb, 0)
    return out
