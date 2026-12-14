"""Find a detection signature in a discovery log.

How it works: during discovery you press Enter each time you see a Teams
popup, which writes a "mark" record. For every mark we look at what Teams did
in the seconds just before it (windows that became visible, UI Automation
events), group similar candidates, and rank groups by:

  hits   - how many of your marks the group explains (want: all of them)
  noise  - how often the same kind of thing happened with no mark nearby
           (want: zero; those would be false alarms)

The best group becomes signature.json for detect mode.
"""
from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path

RELEVANT_EX_FLAGS = ("WS_EX_TOPMOST", "WS_EX_TOOLWINDOW", "WS_EX_NOACTIVATE", "WS_EX_LAYERED",
                     "WS_EX_TRANSPARENT", "WS_EX_APPWINDOW")
UIA_CANDIDATE_EVENTS = {"WindowOpened", "LiveRegionChanged", "Notification", "SystemAlert",
                        "StructureChanged:ChildAdded", "StructureChanged:ChildrenBulkAdded"}


def read_log(path: str | Path) -> list[dict]:
    out = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return out


def _win_key(rec: dict) -> tuple:
    m, p = rec.get("meta") or {}, rec.get("process") or {}
    flags = tuple(f for f in RELEVANT_EX_FLAGS if f in (m.get("ex_style_flags") or []))
    return ("win32", p.get("exe_name"), m.get("class_name"), (m.get("placement") or {}).get("region"), flags)


def _uia_key(rec: dict) -> tuple:
    u = rec.get("uia") or {}
    return ("uia", rec.get("event"), u.get("class_name"), u.get("control_type"), u.get("framework_id"),
            u.get("automation_id") or None)


def candidates(records: list[dict]) -> list[tuple[tuple, dict]]:
    out = []
    for r in records:
        if r.get("type") == "transition" and r.get("state") == "presented" and not r.get("initial"):
            out.append((_win_key(r), r))
        elif r.get("type") == "observation" and r.get("kind") == "uia" and r.get("event") in UIA_CANDIDATE_EVENTS:
            out.append((_uia_key(r), r))
    return out


def analyze(records: list[dict], before: float = 8.0, after: float = 1.0) -> dict:
    marks = [r["ts"] for r in records if r.get("type") == "mark"]
    cands = candidates(records)
    durations = {(r["hwnd"], r.get("episode")): r.get("duration_ms") for r in records
                 if r.get("type") == "transition" and r.get("state") == "unpresented"}

    def near_mark(ts):
        return [i for i, m in enumerate(marks) if m - before <= ts <= m + after]

    groups: dict[tuple, dict] = defaultdict(lambda: {"marks": set(), "hit_recs": [], "noise": 0})
    for key, rec in cands:
        g = groups[key]
        hits = near_mark(rec["ts"])
        if hits:
            g["marks"].update(hits)
            g["hit_recs"].append(rec)
        else:
            g["noise"] += 1

    ranked = []
    for key, g in groups.items():
        if not g["marks"]:
            continue
        recs = g["hit_recs"]
        entry = {"key": list(key), "hits": len(g["marks"]), "marks": len(marks), "noise": g["noise"],
                 "examples": len(recs)}
        if key[0] == "win32":
            ws = [(r.get("meta") or {}).get("logical_width") for r in recs]
            hs = [(r.get("meta") or {}).get("logical_height") for r in recs]
            ds = [durations[(r["hwnd"], r.get("episode"))] for r in recs
                  if durations.get((r["hwnd"], r.get("episode"))) is not None]
            entry.update(width=[min(ws), max(ws)], height=[min(hs), max(hs)],
                         duration_ms=[min(ds), max(ds)] if ds else None,
                         triggers=sorted({r.get("trigger_event") for r in recs}),
                         titles=sorted({(r.get("meta") or {}).get("title") or "" for r in recs})[:5])
        else:
            entry.update(names=sorted({(r.get("uia") or {}).get("name") or "" for r in recs})[:5],
                         sample_texts=(recs[0].get("texts") or [])[:8])
        ranked.append(entry)

    # Most marks explained first, then least noise, then prefer Win32 (cheaper, no accessibility overhead).
    ranked.sort(key=lambda e: (-e["hits"], e["noise"], 0 if e["key"][0] == "win32" else 1))
    return {"marks": len(marks), "candidates": len(cands), "groups": ranked,
            "signature": build_signature(ranked[0], len(marks)) if ranked else None}


def build_signature(best: dict, n_marks: int) -> dict | None:
    if n_marks == 0 or best["hits"] < max(1, math.ceil(0.6 * n_marks)):
        return None
    key = best["key"]
    if key[0] == "win32":
        _, exe, cls, region, flags = key
        w, h = best["width"], best["height"]
        return {
            "name": "teams-popup-win32",
            "source": "win32",
            "exe_names": [exe] if exe else [],
            "class_name": cls,
            "ex_style_required": list(flags),
            "logical_width": [math.floor(w[0] * 0.9), math.ceil(w[1] * 1.1)],
            "logical_height": [math.floor(h[0] * 0.9), math.ceil(h[1] * 1.1)],
            "regions": [region] if region else [],
            "_evidence": {"hits": best["hits"], "marks": n_marks, "noise": best["noise"]},
        }
    _, event, cls, ctype, fw, aid = key
    return {
        "name": "teams-popup-uia",
        "source": "uia",
        "events": [event],
        "class_name": cls,
        "control_type": ctype,
        "framework_id": fw,
        "automation_id": aid,
        "_evidence": {"hits": best["hits"], "marks": n_marks, "noise": best["noise"]},
    }


def format_report(result: dict) -> str:
    lines = [f"Marks (popups you flagged): {result['marks']}",
             f"Candidate events considered: {result['candidates']}", ""]
    if result["marks"] == 0:
        lines.append("No marks found. During discovery, press Enter each time a Teams popup appears.")
        return "\n".join(lines)
    if not result["groups"]:
        lines.append("Nothing Teams did lined up with your marks. See README > Troubleshooting.")
        return "\n".join(lines)
    lines.append("Top candidate groups (best first):")
    for i, g in enumerate(result["groups"][:8], 1):
        lines.append(f"{i}. {g['key']}")
        lines.append(f"     explains {g['hits']}/{g['marks']} marks, noise {g['noise']}, examples {g['examples']}")
        for k in ("width", "height", "duration_ms", "triggers", "titles", "names", "sample_texts"):
            if g.get(k):
                lines.append(f"     {k}: {g[k]}")
    lines.append("")
    if result["signature"]:
        lines.append("Proposed signature:")
        lines.append(json.dumps(result["signature"], indent=2))
    else:
        lines.append("No group explains at least 60% of your marks, so no signature was proposed.")
    return "\n".join(lines)
