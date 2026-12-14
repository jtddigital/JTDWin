"""Detection signatures: data that says what a Teams popup looks like.

Signatures are produced by ``analyze`` from your own discovery log, so the
rules come from what your Teams version actually did, not from guesses.

Win32 signature example (all keys optional except "source"):
{
  "name": "teams-popup-win32",
  "source": "win32",
  "exe_names": ["ms-teams.exe"],
  "class_name": "Chrome_WidgetWin_1",
  "title_regex": null,
  "ex_style_required": ["WS_EX_TOOLWINDOW", "WS_EX_TOPMOST"],
  "ex_style_forbidden": [],
  "logical_width": [340, 420],
  "logical_height": [90, 260],
  "regions": ["bottom-right"],
  "edges": ["bottom"], "max_edge_distance": 120,
  "require_windowsapps_path": false
}

UI Automation signature example:
{
  "name": "teams-popup-uia",
  "source": "uia",
  "events": ["WindowOpened"],
  "class_name": null, "control_type": "Window", "framework_id": "Chrome",
  "automation_id": null, "name_regex": null
}
"""
from __future__ import annotations

import json
import re
from pathlib import Path

# A guess, used only with --provisional before you've run discovery.
# It is a hypothesis, not a verified description of Teams.
PROVISIONAL = [{
    "name": "provisional-small-edge-window",
    "provisional": True,
    "source": "win32",
    "exe_names": ["ms-teams.exe", "msedgewebview2.exe"],
    "logical_width": [200, 700],
    "logical_height": [50, 600],
    "edges": ["top", "bottom"],
    "max_edge_distance": 160,
}]


def load(path: str | Path) -> list[dict]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    sigs = data if isinstance(data, list) else data.get("signatures", [data])
    for s in sigs:
        if s.get("source") not in ("win32", "uia"):
            raise ValueError(f"signature {s.get('name')!r}: source must be 'win32' or 'uia'")
    return sigs


def _in_range(value, rng) -> bool:
    if rng is None:
        return True
    lo, hi = rng
    return value is not None and lo <= value <= hi


def _regex(pattern, text) -> bool:
    return pattern is None or re.search(pattern, text or "") is not None


def match_win32(sig: dict, meta: dict, process: dict) -> tuple[bool, str]:
    """Return (matched, reason-if-not)."""
    if sig.get("source") != "win32":
        return False, "not a win32 signature"
    names = [n.lower() for n in sig.get("exe_names") or []]
    if names and (process.get("exe_name") or "").lower() not in names:
        return False, "exe_name"
    if sig.get("require_windowsapps_path") and not process.get("teams_path_in_windowsapps"):
        return False, "path"
    if sig.get("class_name") is not None and meta.get("class_name") != sig["class_name"]:
        return False, "class_name"
    if not _regex(sig.get("title_regex"), meta.get("title")):
        return False, "title"
    flags = set(meta.get("ex_style_flags") or [])
    if not set(sig.get("ex_style_required") or []) <= flags:
        return False, "ex_style_required"
    if set(sig.get("ex_style_forbidden") or []) & flags:
        return False, "ex_style_forbidden"
    if not _in_range(meta.get("logical_width"), sig.get("logical_width")):
        return False, "width"
    if not _in_range(meta.get("logical_height"), sig.get("logical_height")):
        return False, "height"
    place = meta.get("placement") or {}
    if sig.get("regions") and place.get("region") not in sig["regions"]:
        return False, "region"
    if sig.get("max_edge_distance") is not None:
        edges = sig.get("edges") or ["top", "bottom", "left", "right"]
        dists = [place.get(f"dist_{e}") for e in edges if place.get(f"dist_{e}") is not None]
        if not dists or min(abs(d) for d in dists) > sig["max_edge_distance"]:
            return False, "edge_distance"
    return True, ""


def match_uia(sig: dict, obs: dict) -> tuple[bool, str]:
    if sig.get("source") != "uia":
        return False, "not a uia signature"
    props = obs.get("uia") or {}
    if sig.get("events") and obs.get("event") not in sig["events"]:
        return False, "event"
    for key in ("class_name", "control_type", "framework_id", "automation_id"):
        if sig.get(key) is not None and props.get(key) != sig[key]:
            return False, key
    if not _regex(sig.get("name_regex"), props.get("name")):
        return False, "name"
    if sig.get("text_regex") and not _regex(sig["text_regex"], "\n".join(obs.get("texts") or [])):
        return False, "text"
    return True, ""
