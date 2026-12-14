"""Pure geometry helpers (no Windows calls), so they can be unit-tested anywhere."""
from __future__ import annotations


def to_logical(px: int, dpi: int | None) -> int:
    """Physical pixels -> logical (96-DPI) pixels."""
    if not dpi:
        return px
    return round(px * 96 / dpi)


def placement(rect: tuple[int, int, int, int], work: tuple[int, int, int, int],
              dpi: int | None) -> dict:
    """Where a window sits inside its monitor's work area.

    rect and work are (left, top, right, bottom) in physical pixels.
    Distances are returned in logical pixels so they compare across monitors
    with different scaling.
    """
    l, t, r, b = rect
    wl, wt, wr, wb = work
    ww, wh = max(1, wr - wl), max(1, wb - wt)
    cx, cy = (l + r) / 2, (t + b) / 2
    fx, fy = (cx - wl) / ww, (cy - wt) / wh
    vert = "top" if fy < 1 / 3 else "bottom" if fy > 2 / 3 else "middle"
    horiz = "left" if fx < 1 / 3 else "right" if fx > 2 / 3 else "center"
    return {
        "region": f"{vert}-{horiz}",
        "dist_top": to_logical(t - wt, dpi),
        "dist_bottom": to_logical(wb - b, dpi),
        "dist_left": to_logical(l - wl, dpi),
        "dist_right": to_logical(wr - r, dpi),
    }


def is_presented(meta: dict) -> bool:
    """True when a window is actually something a person could see.

    Visible flag alone is not enough: Chromium/WebView2 windows can be visible
    but DWM-cloaked, parked off-screen, zero-sized or fully transparent.
    """
    if not meta or not meta.get("exists", True):
        return False
    if not meta.get("visible") or meta.get("cloaked") or meta.get("minimized"):
        return False
    if not meta.get("onscreen"):
        return False
    if meta.get("width", 0) <= 0 or meta.get("height", 0) <= 0:
        return False
    alpha = meta.get("alpha")
    if alpha is not None and alpha == 0:
        return False
    return True
