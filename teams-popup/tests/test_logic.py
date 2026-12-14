"""Tests for the platform-independent logic, using simulated windows.

These check that the engine, analyzer and signatures behave as designed.
They say nothing about how real Teams behaves; only discovery on a real PC can.
Run: python -m unittest discover -s tests
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from teams_popup.analyze import analyze  # noqa: E402
from teams_popup.engine import Engine, summarize_texts  # noqa: E402
from teams_popup.geometry import is_presented, placement  # noqa: E402
from teams_popup.signature import PROVISIONAL, match_uia, match_win32  # noqa: E402

TEAMS = {"exe_name": "ms-teams.exe", "is_teams": True, "teams_path_in_windowsapps": True}
WORK = (0, 0, 2560, 1400)  # 150% scaling monitor, physical px
DPI = 144


def meta(hwnd, rect, visible=True, cloaked=False, cls="Chrome_WidgetWin_1", flags=("WS_EX_TOOLWINDOW", "WS_EX_TOPMOST"),
         title="", alpha=None):
    w, h = rect[2] - rect[0], rect[3] - rect[1]
    return {"exists": True, "hwnd": f"0x{hwnd:08X}", "pid": 100, "class_name": cls, "title": title, "rect": rect,
            "width": w, "height": h, "dpi": DPI, "logical_width": round(w * 96 / DPI),
            "logical_height": round(h * 96 / DPI), "visible": visible, "minimized": False, "cloaked": cloaked,
            "onscreen": rect[2] > 0 and rect[0] < 2560, "ex_style_flags": list(flags), "alpha": alpha,
            "style": "0x94000000", "ex_style": "0x00000088", "is_root": True,
            "placement": placement(rect, WORK, DPI)}


def obs(ts, hwnd, m, event="show", method="WinEventHook", initial=False):
    return {"kind": "win32", "method": method, "event": event, "ts": ts, "hwnd": hwnd, "meta": m,
            "process": TEAMS, "initial": initial}


POPUP = (1950, 1080, 2550, 1380)       # 600x300 physical = 400x200 logical, bottom-right
OFFSCREEN = (-32000, -32000, -31400, -31700)
MAIN = (0, 0, 2400, 1350)


def simulate(engine, n_popups=3, with_marks=False, mark_delay=1.0, reuse_hwnd=True):
    """Main window already open; a popup window pre-created hidden, then shown/hidden n times."""
    out = []
    feed = out.extend
    feed(engine.handle(obs(0.0, 0x10, meta(0x10, MAIN), "poll_new", "EnumWindows", initial=True)))
    feed(engine.handle(obs(0.1, 0x20, meta(0x20, OFFSCREEN, visible=False), "poll_new", "EnumWindows", initial=True)))
    t = 10.0
    for i in range(n_popups):
        hwnd = 0x20 if reuse_hwnd else 0x30 + i
        # Hook sees it, then the poller sees the same state (duplicate source).
        feed(engine.handle(obs(t, hwnd, meta(hwnd, POPUP), "show")))
        feed(engine.handle(obs(t + 0.2, hwnd, meta(hwnd, POPUP), "poll_change", "EnumWindows")))
        if with_marks:
            feed(engine.handle({"kind": "mark", "ts": t + mark_delay, "note": ""}))
        # Unrelated noise: main window moves (no mark).
        feed(engine.handle(obs(t + 3, 0x10, meta(0x10, (10, 10, 2410, 1360)), "locationchange")))
        feed(engine.handle(obs(t + 6, hwnd, meta(hwnd, POPUP, visible=False), "hide")))
        t += 20
    return out


class GeometryTests(unittest.TestCase):
    def test_placement_logical(self):
        p = placement(POPUP, WORK, DPI)
        self.assertEqual(p["region"], "bottom-right")
        self.assertEqual(p["dist_bottom"], 13)  # (1400-1380)*96/144
        self.assertEqual(p["dist_right"], 7)

    def test_presented_requires_visible_uncloaked_onscreen_opaque(self):
        self.assertTrue(is_presented(meta(1, POPUP)))
        self.assertFalse(is_presented(meta(1, POPUP, visible=False)))
        self.assertFalse(is_presented(meta(1, POPUP, cloaked=True)))
        self.assertFalse(is_presented(meta(1, OFFSCREEN)))
        self.assertFalse(is_presented(meta(1, POPUP, alpha=0)))


class EngineTests(unittest.TestCase):
    def test_discovery_records_transitions_and_durations(self):
        recs = simulate(Engine("discover", start_ts=0), n_popups=2)
        trans = [r for r in recs if r["type"] == "transition" and r["hwnd"] == "0x00000020"]
        self.assertEqual([r["state"] for r in trans], ["presented", "unpresented"] * 2)
        self.assertEqual(trans[1]["duration_ms"], 6000)
        self.assertFalse(any(r["type"] == "detection" for r in recs))

    def test_cloak_uncloak_is_an_appearance(self):
        e = Engine("discover", start_ts=0)
        e.handle(obs(5, 0x40, meta(0x40, POPUP, cloaked=True), "create"))
        recs = e.handle(obs(6, 0x40, meta(0x40, POPUP, cloaked=False), "uncloaked"))
        self.assertEqual([r["state"] for r in recs if r["type"] == "transition"], ["presented"])

    def test_detect_once_per_popup_despite_hook_and_poll(self):
        sig = [{"name": "t", "source": "win32", "class_name": "Chrome_WidgetWin_1",
                "logical_width": [380, 420], "logical_height": [180, 220], "regions": ["bottom-right"]}]
        recs = simulate(Engine("detect", sig, start_ts=0), n_popups=3)
        dets = [r for r in recs if r["type"] == "detection"]
        self.assertEqual(len(dets), 3)  # reused HWND, three separate popups
        self.assertEqual(dets[0]["position"], (1950, 1080))
        self.assertEqual(dets[0]["method"], "WinEventHook")

    def test_window_on_screen_at_startup_is_not_a_detection(self):
        sig = [{"name": "t", "source": "win32"}]
        e = Engine("detect", sig, start_ts=0)
        recs = e.handle(obs(0.5, 0x50, meta(0x50, POPUP), "poll_new", "EnumWindows", initial=True))
        recs += e.handle(obs(2.0, 0x50, meta(0x50, (1950, 1070, 2550, 1370)), "locationchange"))
        self.assertFalse(any(r["type"] == "detection" for r in recs))

    def test_slide_in_animation_matches_once_in_place(self):
        sig = [{"name": "t", "source": "win32", "regions": ["bottom-right"], "max_edge_distance": 40,
                "edges": ["bottom"]}]
        e = Engine("detect", sig, start_ts=0)
        start = (1950, 1300, 2550, 1600)   # mostly below the work area
        recs = e.handle(obs(10, 0x60, meta(0x60, start), "show"))
        self.assertFalse(any(r["type"] == "detection" for r in recs))
        recs = e.handle(obs(10.2, 0x60, meta(0x60, POPUP), "locationchange"))
        self.assertEqual(sum(r["type"] == "detection" for r in recs), 1)

    def test_uia_duplicate_of_win32_is_suppressed(self):
        sig = [{"name": "w", "source": "win32"}, {"name": "u", "source": "uia", "events": ["WindowOpened"]}]
        e = Engine("detect", sig, start_ts=0)
        e.handle(obs(10, 0x70, meta(0x70, POPUP), "show"))
        recs = e.handle({"kind": "uia", "method": "UIAutomation", "event": "WindowOpened", "ts": 10.4,
                         "uia": {"process_id": 100, "root_hwnd": "0x00000070"}, "process": TEAMS, "texts": ["x"]})
        self.assertEqual([r["type"] for r in recs], ["suppressed"])

    def test_text_arrives_or_times_out(self):
        sig = [{"name": "w", "source": "win32"}]
        e = Engine("detect", sig, start_ts=0)
        d1 = [r for r in e.handle(obs(10, 0x80, meta(0x80, POPUP), "show")) if r["type"] == "detection"][0]
        n1 = e.handle({"kind": "uia_text", "token": d1["token"], "ts": 10.5,
                       "texts": ["Jane Doe", "Got a minute?", "Reply", "Close"]})
        self.assertEqual((n1[0]["title"], n1[0]["body"]), ("Jane Doe", "Got a minute?"))
        e.handle(obs(30, 0x81, meta(0x81, POPUP), "show"))
        self.assertEqual(e.tick(30.5), [])
        n2 = e.tick(32.0)
        self.assertEqual((n2[0]["title"], n2[0]["body"]), ("Teams notification", ""))

    def test_structure_events_rate_limited_in_discovery(self):
        e = Engine("discover", start_ts=0)
        logged = 0
        for i in range(200):
            recs = e.handle({"kind": "uia", "method": "UIAutomation", "event": "StructureChanged:ChildAdded",
                             "ts": 100 + i * 0.001, "uia": {"process_id": 1}, "process": TEAMS})
            logged += sum(r["type"] == "observation" for r in recs)
        recs = e.handle({"kind": "uia", "method": "UIAutomation", "event": "StructureChanged:ChildAdded",
                         "ts": 101.5, "uia": {"process_id": 1}, "process": TEAMS})
        self.assertEqual(logged, 25)
        self.assertEqual(recs[0]["type"], "suppressed")
        self.assertEqual(recs[0]["count"], 175)


class AnalyzeTests(unittest.TestCase):
    def test_discovery_to_signature_to_detection(self):
        recs = simulate(Engine("discover", start_ts=0), n_popups=4, with_marks=True)
        result = analyze(recs)
        sig = result["signature"]
        self.assertIsNotNone(sig)
        self.assertEqual(sig["source"], "win32")
        self.assertEqual(sig["class_name"], "Chrome_WidgetWin_1")
        self.assertEqual(sig["regions"], ["bottom-right"])
        self.assertEqual(result["groups"][0]["hits"], 4)
        self.assertEqual(result["groups"][0]["noise"], 0)
        # The generated signature detects every popup and nothing else.
        recs = simulate(Engine("detect", [sig], start_ts=0), n_popups=4)
        self.assertEqual(sum(r["type"] == "detection" for r in recs), 4)

    def test_no_marks_no_signature(self):
        result = analyze(simulate(Engine("discover", start_ts=0), n_popups=2))
        self.assertIsNone(result["signature"])

    def test_uia_only_popup(self):
        recs = []
        for i in range(3):
            t = 10 + i * 20
            recs.append({"type": "observation", "kind": "uia", "event": "WindowOpened", "ts": t,
                         "uia": {"class_name": "Chrome_WidgetWin_1", "control_type": "Window",
                                 "framework_id": "Chrome", "name": "Jane"}, "texts": ["Jane", "hi"]})
            recs.append({"type": "mark", "ts": t + 1})
        sig = analyze(recs)["signature"]
        self.assertEqual(sig["source"], "uia")
        ok, _ = match_uia(sig, {"event": "WindowOpened", "uia": recs[0]["uia"]})
        self.assertTrue(ok)


class SignatureTests(unittest.TestCase):
    def test_provisional_excludes_main_window(self):
        self.assertTrue(match_win32(PROVISIONAL[0], meta(1, POPUP), TEAMS)[0])
        self.assertFalse(match_win32(PROVISIONAL[0], meta(1, MAIN), TEAMS)[0])

    def test_webview_needs_listed_exe(self):
        sig = {"source": "win32", "exe_names": ["ms-teams.exe"]}
        self.assertFalse(match_win32(sig, meta(1, POPUP), {"exe_name": "msedgewebview2.exe"})[0])

    def test_summarize(self):
        self.assertEqual(summarize_texts([]), ("Teams notification", ""))
        self.assertEqual(summarize_texts(["A", "A", "Dismiss", "b"]), ("A", "b"))



class LogRoundTripTests(unittest.TestCase):
    def test_jsonl_roundtrip_then_analyze(self):
        import tempfile
        from teams_popup.analyze import read_log
        from teams_popup.output import JsonlLog
        recs = simulate(Engine("discover", start_ts=0), n_popups=3, with_marks=True)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "discover-test.jsonl"
            log = JsonlLog(path)
            for r in recs:
                log.write(r)
            log.close()
            sig = analyze(read_log(path))["signature"]
        recs = simulate(Engine("detect", [sig], start_ts=0), n_popups=3)
        self.assertEqual(sum(r["type"] == "detection" for r in recs), 3)


if __name__ == "__main__":
    unittest.main()
