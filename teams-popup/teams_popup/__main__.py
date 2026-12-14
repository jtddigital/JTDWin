"""Command line: python -m teams_popup {discover,analyze,detect,snapshot} ..."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
DEFAULT_LOGS = HERE / "logs"
DEFAULT_SIGNATURE = HERE / "signature.json"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m teams_popup",
                                 description="Detect Microsoft Teams desktop popup notifications.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def sensors(p):
        p.add_argument("--logs", type=Path, default=DEFAULT_LOGS, help="folder for JSONL logs")
        p.add_argument("--poll-ms", type=int, default=250, help="EnumWindows poll interval (default 250)")
        p.add_argument("--no-hooks", action="store_true", help="disable SetWinEventHook (poll only)")
        p.add_argument("--no-uia", action="store_true", help="disable UI Automation")
        p.add_argument("-v", "--verbose", action="store_true", help="print every observation")

    d = sub.add_parser("discover", help="record everything Teams does; press Enter when you see a popup")
    sensors(d)
    d.add_argument("--no-structure", action="store_true",
                   help="don't subscribe to UIA StructureChanged on Teams windows (less noise)")

    a = sub.add_parser("analyze", help="turn a discovery log into signature.json")
    a.add_argument("log", type=Path, nargs="?", help="discovery log (default: newest in logs/)")
    a.add_argument("--before", type=float, default=8.0, help="seconds before a mark to search (default 8)")
    a.add_argument("--after", type=float, default=1.0, help="seconds after a mark to search (default 1)")
    a.add_argument("--out", type=Path, default=DEFAULT_SIGNATURE)
    a.add_argument("--json", action="store_true", help="print the full analysis as JSON")

    t = sub.add_parser("detect", help="detect popups using signature.json")
    sensors(t)
    t.add_argument("--signature", type=Path, default=DEFAULT_SIGNATURE)
    t.add_argument("--provisional", action="store_true",
                   help="no signature yet: use a built-in GUESS (unverified; expect misses/false alarms)")
    t.add_argument("--webhook-url", help="POST each popup here, e.g. http://ha:8123/api/webhook/<id>")
    t.add_argument("--forwarder-config", type=Path,
                   help="read HomeAssistantUrl + WebhookId from the PowerShell forwarder's config.json")

    s = sub.add_parser("snapshot", help="list Teams windows right now (and optionally their UIA trees)")
    s.add_argument("--uia-tree", action="store_true", help="also dump UIA trees of visible Teams windows")
    s.add_argument("--all", action="store_true", help="include hidden/cloaked windows")
    s.add_argument("--out", type=Path, help="write JSON here")

    args = ap.parse_args(argv)

    if args.cmd == "analyze":
        return _analyze(args)
    if sys.platform != "win32":
        ap.error(f"'{args.cmd}' only runs on Windows")
    if args.cmd == "snapshot":
        return _snapshot(args)

    from .app import run
    if args.cmd == "discover":
        run("discover", out_dir=args.logs, poll_ms=args.poll_ms, use_hooks=not args.no_hooks,
            use_uia=not args.no_uia, watch_structure=False if args.no_structure else None,
            verbose=args.verbose)
        print("Next: python -m teams_popup analyze")
        return 0

    from . import signature as sigmod
    if args.provisional:
        sigs = sigmod.PROVISIONAL
        print("WARNING: --provisional uses a guessed signature, not one measured on your PC.")
    elif args.signature.exists():
        sigs = sigmod.load(args.signature)
    else:
        print(f"No signature at {args.signature}. Run 'discover' then 'analyze' first "
              f"(or use --provisional to try a guess).")
        return 2
    url = args.webhook_url
    if not url and args.forwarder_config:
        from .output import webhook_url_from_forwarder_config
        url = webhook_url_from_forwarder_config(str(args.forwarder_config))
    run("detect", out_dir=args.logs, signatures=sigs, poll_ms=args.poll_ms, use_hooks=not args.no_hooks,
        use_uia=not args.no_uia, webhook_url=url, verbose=args.verbose)
    return 0


def _latest_log(folder: Path) -> Path | None:
    logs = sorted(folder.glob("discover-*.jsonl"), key=lambda p: p.stat().st_mtime)
    return logs[-1] if logs else None


def _analyze(args) -> int:
    from .analyze import analyze, format_report, read_log
    path = args.log or _latest_log(DEFAULT_LOGS)
    if not path or not path.exists():
        print("No discovery log found. Run: python -m teams_popup discover")
        return 2
    print(f"Analyzing {path}\n")
    result = analyze(read_log(path), before=args.before, after=args.after)
    print(json.dumps(result, indent=2, default=str) if args.json else format_report(result))
    if result["signature"]:
        args.out.write_text(json.dumps([result["signature"]], indent=2), encoding="utf-8")
        print(f"\nWrote {args.out}. Review it, then run: python -m teams_popup detect")
        return 0
    return 1


def _snapshot(args) -> int:
    from . import win32
    from .processes import ProcessResolver
    from .geometry import is_presented
    from .windowinfo import collect, enum_top_level, window_pid
    win32.enable_dpi_awareness()
    res = ProcessResolver()
    rows = []
    for hwnd in enum_top_level():
        pid, _ = window_pid(hwnd)
        info = res.lookup(pid)
        if not info.is_teams:
            continue
        meta = collect(hwnd)
        if not args.all and not is_presented(meta):
            continue
        row = {"meta": meta, "process": info.as_dict(), "presented": is_presented(meta)}
        if args.uia_tree and is_presented(meta):
            try:
                from .uia import dump_tree
                row["uia_tree"] = dump_tree(hwnd)
            except Exception as e:
                row["uia_tree_error"] = repr(e)
        rows.append(row)
        m = meta
        print(f"{m['hwnd']} {str(info.name):20} presented={row['presented']!s:5} class={m['class_name']!r} "
              f"title={m['title']!r} {m['logical_width']}x{m['logical_height']} "
              f"{(m.get('placement') or {}).get('region')} ex={m['ex_style_flags']}")
    if not rows:
        print("No Teams windows found" + ("" if args.all else " (try --all to include hidden ones)") + ".")
    if args.out:
        args.out.write_text(json.dumps(rows, indent=2, default=str), encoding="utf-8")
        print(f"Wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
