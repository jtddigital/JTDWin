"""Thin ctypes bindings for the Win32 calls this tool uses.

Only user32 / dwmapi / kernel32 / shcore; no pywin32 needed. Every function
gets explicit argtypes/restype so 64-bit handles are not truncated.
"""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

if sys.platform != "win32":  # pragma: no cover - import guard for tests on other OSes
    raise ImportError("teams_popup.win32 only works on Windows")

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")

HWND = wintypes.HWND
LONG_PTR = ctypes.c_ssize_t

# --- WinEvent constants (https://learn.microsoft.com/windows/win32/winauto/event-constants)
EVENT_OBJECT_CREATE = 0x8000
EVENT_OBJECT_DESTROY = 0x8001
EVENT_OBJECT_SHOW = 0x8002
EVENT_OBJECT_HIDE = 0x8003
EVENT_OBJECT_LOCATIONCHANGE = 0x800B
EVENT_OBJECT_CLOAKED = 0x8017
EVENT_OBJECT_UNCLOAKED = 0x8018

EVENT_NAMES = {
    EVENT_OBJECT_CREATE: "create",
    EVENT_OBJECT_DESTROY: "destroy",
    EVENT_OBJECT_SHOW: "show",
    EVENT_OBJECT_HIDE: "hide",
    EVENT_OBJECT_LOCATIONCHANGE: "locationchange",
    EVENT_OBJECT_CLOAKED: "cloaked",
    EVENT_OBJECT_UNCLOAKED: "uncloaked",
}

WINEVENT_OUTOFCONTEXT = 0x0000
WINEVENT_SKIPOWNPROCESS = 0x0002
OBJID_WINDOW = 0
CHILDID_SELF = 0

# --- Window styles
GWL_STYLE = -16
GWL_EXSTYLE = -20
WS_VISIBLE = 0x10000000
WS_POPUP = 0x80000000
WS_CHILD = 0x40000000
WS_CAPTION = 0x00C00000

EX_STYLE_FLAGS = {
    "WS_EX_TOPMOST": 0x00000008,
    "WS_EX_TRANSPARENT": 0x00000020,
    "WS_EX_TOOLWINDOW": 0x00000080,
    "WS_EX_APPWINDOW": 0x00040000,
    "WS_EX_LAYERED": 0x00080000,
    "WS_EX_NOREDIRECTIONBITMAP": 0x00200000,
    "WS_EX_NOACTIVATE": 0x08000000,
}
STYLE_FLAGS = {
    "WS_POPUP": WS_POPUP,
    "WS_CHILD": WS_CHILD,
    "WS_CAPTION": WS_CAPTION,
    "WS_VISIBLE": WS_VISIBLE,
}

GA_PARENT = 1
GA_ROOT = 2
GW_OWNER = 4
MONITOR_DEFAULTTONULL = 0
MONITOR_DEFAULTTONEAREST = 2
DWMWA_CLOAKED = 14
LWA_ALPHA = 0x2
WM_QUIT = 0x0012


class RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT), ("rcWork", RECT),
                ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


WINEVENTPROC = ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.DWORD, HWND,
                                  wintypes.LONG, wintypes.LONG, wintypes.DWORD, wintypes.DWORD)
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, HWND, wintypes.LPARAM)


def _fn(dll, name, restype, *argtypes):
    f = getattr(dll, name)
    f.restype = restype
    f.argtypes = list(argtypes)
    return f


SetWinEventHook = _fn(user32, "SetWinEventHook", wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                      wintypes.HMODULE, WINEVENTPROC, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD)
UnhookWinEvent = _fn(user32, "UnhookWinEvent", wintypes.BOOL, wintypes.HANDLE)
GetMessageW = _fn(user32, "GetMessageW", wintypes.BOOL, ctypes.POINTER(wintypes.MSG), HWND,
                  wintypes.UINT, wintypes.UINT)
TranslateMessage = _fn(user32, "TranslateMessage", wintypes.BOOL, ctypes.POINTER(wintypes.MSG))
DispatchMessageW = _fn(user32, "DispatchMessageW", LONG_PTR, ctypes.POINTER(wintypes.MSG))
PostThreadMessageW = _fn(user32, "PostThreadMessageW", wintypes.BOOL, wintypes.DWORD, wintypes.UINT,
                         wintypes.WPARAM, wintypes.LPARAM)
GetCurrentThreadId = _fn(kernel32, "GetCurrentThreadId", wintypes.DWORD)

EnumWindows = _fn(user32, "EnumWindows", wintypes.BOOL, WNDENUMPROC, wintypes.LPARAM)
IsWindow = _fn(user32, "IsWindow", wintypes.BOOL, HWND)
IsWindowVisible = _fn(user32, "IsWindowVisible", wintypes.BOOL, HWND)
IsIconic = _fn(user32, "IsIconic", wintypes.BOOL, HWND)
GetWindowThreadProcessId = _fn(user32, "GetWindowThreadProcessId", wintypes.DWORD, HWND,
                               ctypes.POINTER(wintypes.DWORD))
GetWindowRect = _fn(user32, "GetWindowRect", wintypes.BOOL, HWND, ctypes.POINTER(RECT))
GetClassNameW = _fn(user32, "GetClassNameW", ctypes.c_int, HWND, wintypes.LPWSTR, ctypes.c_int)
GetWindowTextW = _fn(user32, "GetWindowTextW", ctypes.c_int, HWND, wintypes.LPWSTR, ctypes.c_int)
GetAncestor = _fn(user32, "GetAncestor", HWND, HWND, wintypes.UINT)
GetWindow = _fn(user32, "GetWindow", HWND, HWND, wintypes.UINT)
GetForegroundWindow = _fn(user32, "GetForegroundWindow", HWND)
GetLayeredWindowAttributes = _fn(user32, "GetLayeredWindowAttributes", wintypes.BOOL, HWND,
                                 ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(ctypes.c_ubyte),
                                 ctypes.POINTER(wintypes.DWORD))
MonitorFromWindow = _fn(user32, "MonitorFromWindow", wintypes.HMONITOR, HWND, wintypes.DWORD)
MonitorFromRect = _fn(user32, "MonitorFromRect", wintypes.HMONITOR, ctypes.POINTER(RECT), wintypes.DWORD)
GetMonitorInfoW = _fn(user32, "GetMonitorInfoW", wintypes.BOOL, wintypes.HMONITOR,
                      ctypes.POINTER(MONITORINFOEXW))
GetLastInputInfo = _fn(user32, "GetLastInputInfo", wintypes.BOOL, ctypes.POINTER(LASTINPUTINFO))
GetTickCount = _fn(kernel32, "GetTickCount", wintypes.DWORD)

if ctypes.sizeof(ctypes.c_void_p) == 8:
    GetWindowLongPtrW = _fn(user32, "GetWindowLongPtrW", LONG_PTR, HWND, ctypes.c_int)
else:  # 32-bit Python
    GetWindowLongPtrW = _fn(user32, "GetWindowLongW", wintypes.LONG, HWND, ctypes.c_int)

try:
    GetDpiForWindow = _fn(user32, "GetDpiForWindow", wintypes.UINT, HWND)
except AttributeError:  # very old Windows 10
    GetDpiForWindow = None

DwmGetWindowAttribute = _fn(dwmapi, "DwmGetWindowAttribute", ctypes.c_long, HWND, wintypes.DWORD,
                            ctypes.c_void_p, wintypes.DWORD)


def enable_dpi_awareness() -> str:
    """Make GetWindowRect return physical pixels on every monitor.

    Must run before any window is queried. Returns the mode that took effect.
    """
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 == (HANDLE)-4
        fn = _fn(user32, "SetProcessDpiAwarenessContext", wintypes.BOOL, wintypes.HANDLE)
        if fn(wintypes.HANDLE(-4)):
            return "per-monitor-v2"
    except AttributeError:
        pass
    try:
        shcore = ctypes.WinDLL("shcore")
        if shcore.SetProcessDpiAwareness(2) == 0:  # PROCESS_PER_MONITOR_DPI_AWARE
            return "per-monitor"
    except (OSError, AttributeError):
        pass
    user32.SetProcessDPIAware()
    return "system"


def idle_seconds() -> int:
    lii = LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(lii)
    if not GetLastInputInfo(ctypes.byref(lii)):
        return 0
    return ((GetTickCount() - lii.dwTime) & 0xFFFFFFFF) // 1000
