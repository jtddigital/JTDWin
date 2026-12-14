"""Microsoft UI Automation sensor (fallback for popups drawn inside existing windows).

Runs on its own MTA thread (UIA's recommended model for clients that handle
events). Event handlers are called on UIA's worker threads and only push
data onto queues; anything that makes further cross-process UIA calls
(text collection, (un)registering handlers) happens on this thread.

Events:
  desktop-wide, filtered to Teams processes:
    WindowOpened, LiveRegionChanged, SystemAlert, Notification (IUIAutomation5), FocusChanged
  per visible Teams window (chatty, so only on request):
    StructureChanged

Note: Chromium-based apps (Teams uses WebView2) build their accessibility
tree only once a UIA client shows up. Running this sensor can therefore make
Teams use a bit more CPU and memory while it runs.
"""
from __future__ import annotations

import queue
import sys
import threading
import time
import traceback

from .windowinfo import hwnd_str

TreeScope_Element, TreeScope_Children, TreeScope_Subtree = 1, 2, 7

PROPS = {  # UIA property IDs -> our keys
    30001: "bounding_rect", 30002: "process_id", 30003: "control_type", 30004: "localized_control_type",
    30005: "name", 30011: "automation_id", 30012: "class_name", 30020: "native_window_handle",
    30022: "is_offscreen", 30024: "framework_id", 30101: "aria_role", 30135: "live_setting",
}
EVENTS = {20016: "WindowOpened", 20024: "LiveRegionChanged", 20023: "SystemAlert", 20035: "Notification"}
DESKTOP_EVENTS = (20016, 20024, 20023)
TEXT_EVENTS = {"WindowOpened", "LiveRegionChanged", "SystemAlert", "Notification"}
STRUCTURE_CHANGES = {0: "ChildAdded", 1: "ChildRemoved", 2: "ChildrenInvalidated", 3: "ChildrenBulkAdded",
                     4: "ChildrenBulkRemoved", 5: "ChildrenReordered"}
CONTROL_TYPES = {50000: "Button", 50004: "Edit", 50005: "Hyperlink", 50006: "Image", 50008: "List",
                 50007: "ListItem", 50020: "Text", 50021: "ToolBar", 50025: "Custom", 50026: "Group",
                 50030: "Document", 50032: "Window", 50033: "Pane", 50037: "AppBar"}
NOTIFICATION_KINDS = {0: "ItemAdded", 1: "ItemRemoved", 2: "ActionCompleted", 3: "ActionAborted", 4: "Other"}
MAX_TEXTS = 40
MAX_TEXT_AREA = 1400 * 1000   # don't walk huge subtrees (e.g. the whole main window)
TEXT_DELAY = 0.35             # let the popup render its content first


class UiaThread(threading.Thread):
    def __init__(self, ctx, collect_text: bool = True):
        super().__init__(name="UIAutomation", daemon=True)
        self.ctx = ctx
        self.collect_text = collect_text
        self.commands: queue.Queue = queue.Queue()
        self.ready = threading.Event()
        self.ok = False
        self._watched: dict[int, object] = {}

    # --- called from other threads -------------------------------------
    def watch(self, hwnd: int):
        self.commands.put(("watch", hwnd))

    def unwatch(self, hwnd: int):
        self.commands.put(("unwatch", hwnd))

    def request_text(self, hwnd: int, token: int):
        self.commands.put(("text_hwnd", hwnd, token, time.time() + TEXT_DELAY))

    def stop(self):
        self.commands.put(("stop",))

    # --- UIA thread ------------------------------------------------------
    def run(self):
        try:
            self._init()
        except Exception:
            self.ctx.diag("UI Automation unavailable; continuing with Win32 only",
                          error=traceback.format_exc(limit=4))
            self.ready.set()
            return
        self.ok = True
        self.ready.set()
        delayed: list[tuple] = []
        while True:
            timeout = 0.2
            if delayed:
                timeout = max(0.0, min(d[-1] for d in delayed) - time.time())
            try:
                cmd = self.commands.get(timeout=timeout)
            except queue.Empty:
                cmd = None
            now = time.time()
            due = [d for d in delayed if d[-1] <= now]
            delayed = [d for d in delayed if d[-1] > now]
            if cmd is not None:
                if cmd[0] == "stop":
                    break
                if cmd[0] in ("text_hwnd", "enrich") and cmd[-1] > now:
                    delayed.append(cmd)
                else:
                    due.append(cmd)
            for c in due:
                self._run_command(c)
        self._shutdown()

    def _init(self):
        # comtypes initialises COM on import using sys.coinit_flags; import it
        # here (first time in this process) so this thread becomes MTA.
        sys.coinit_flags = 0  # COINIT_MULTITHREADED
        import comtypes
        import comtypes.client
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as UIA
        self.comtypes, self.UIA = comtypes, UIA

        self.has_notification = False
        try:
            self.uia = comtypes.client.CreateObject(UIA.CUIAutomation8, interface=UIA.IUIAutomation5)
            self.has_notification = True
        except Exception:
            self.uia = comtypes.client.CreateObject(UIA.CUIAutomation, interface=UIA.IUIAutomation)

        self.cache = self.uia.CreateCacheRequest()
        for pid in PROPS:
            self.cache.AddProperty(pid)
        self.name_cache = self.uia.CreateCacheRequest()
        self.name_cache.AddProperty(30005)
        self.true_cond = self.uia.CreateTrueCondition()

        sensor = self

        class AutomationHandler(comtypes.COMObject):
            _com_interfaces_ = [UIA.IUIAutomationEventHandler]

            def HandleAutomationEvent(self, sender, eventId):
                sensor._on_event(EVENTS.get(eventId, str(eventId)), sender, {})

        class FocusHandler(comtypes.COMObject):
            _com_interfaces_ = [UIA.IUIAutomationFocusChangedEventHandler]

            def HandleFocusChangedEvent(self, sender):
                sensor._on_event("FocusChanged", sender, {})

        class StructureHandler(comtypes.COMObject):
            _com_interfaces_ = [UIA.IUIAutomationStructureChangedEventHandler]

            def HandleStructureChangedEvent(self, sender, changeType, runtimeId):
                sensor._on_event("StructureChanged:" + STRUCTURE_CHANGES.get(changeType, str(changeType)),
                                 sender, {})

        self.auto_handler = AutomationHandler()
        self.focus_handler = FocusHandler()
        self.structure_handler = StructureHandler()

        root = self.uia.GetRootElement()
        for eid in DESKTOP_EVENTS:
            self.uia.AddAutomationEventHandler(eid, root, TreeScope_Subtree, self.cache, self.auto_handler)
        self.uia.AddFocusChangedEventHandler(self.cache, self.focus_handler)

        if self.has_notification and hasattr(UIA, "IUIAutomationNotificationEventHandler"):
            class NotificationHandler(comtypes.COMObject):
                _com_interfaces_ = [UIA.IUIAutomationNotificationEventHandler]

                def HandleNotificationEvent(self, sender, notificationKind, notificationProcessing,
                                            displayString, activityId):
                    kind = _plain(notificationKind)
                    sensor._on_event("Notification", sender, {
                        "notification_kind": NOTIFICATION_KINDS.get(kind, kind),
                        "display_string": _plain(displayString), "activity_id": _plain(activityId)})

            self.notification_handler = NotificationHandler()
            self.uia.AddNotificationEventHandler(root, TreeScope_Subtree, self.cache, self.notification_handler)
        self.ctx.diag("UI Automation handlers registered", notification_events=self.has_notification)

    def _shutdown(self):
        try:
            self.uia.RemoveAllEventHandlers()
        except Exception:
            pass

    # --- handlers (UIA worker threads): read cached props, filter, hand off
    def _on_event(self, name: str, sender, extra: dict):
        try:
            props = self.cached_props(sender)
            pid = props.get("process_id")
            if not pid:
                return
            info = self.ctx.resolver.lookup(pid)
            if not info.is_teams:
                return
            obs = {"kind": "uia", "method": "UIAutomation", "event": name, "ts": time.time(),
                   "uia": props, "process": info.as_dict(), **extra}
            if name in TEXT_EVENTS and self.collect_text:
                self.commands.put(("enrich", obs, sender, time.time() + TEXT_DELAY))
            else:
                self.ctx.queue.put(obs)
        except Exception:
            pass  # an element that vanished mid-event is normal

    def cached_props(self, el) -> dict:
        return cached_props(el)

    # --- commands (this thread) ------------------------------------------
    def _run_command(self, cmd):
        try:
            kind = cmd[0]
            if kind == "watch":
                self._watch(cmd[1])
            elif kind == "unwatch":
                self._unwatch(cmd[1])
            elif kind == "enrich":
                obs, el = cmd[1], cmd[2]
                obs["texts"] = self._texts(el, obs.get("uia", {}).get("bounding_rect"))
                self.ctx.queue.put(obs)
            elif kind == "text_hwnd":
                _, hwnd, token, _due = cmd
                texts = []
                try:
                    el = self.uia.ElementFromHandleBuildCache(hwnd, self.cache)
                    texts = self._texts(el, self.cached_props(el).get("bounding_rect"))
                except Exception:
                    pass
                self.ctx.queue.put({"kind": "uia_text", "ts": time.time(), "token": token, "texts": texts})
        except Exception:
            self.ctx.diag("UI Automation command failed", command=cmd[0], error=traceback.format_exc(limit=2))

    def _watch(self, hwnd: int):
        if hwnd in self._watched or len(self._watched) >= 40:
            return
        el = self.uia.ElementFromHandle(hwnd)
        self.uia.AddStructureChangedEventHandler(el, TreeScope_Subtree, self.cache, self.structure_handler)
        self._watched[hwnd] = el

    def _unwatch(self, hwnd: int):
        el = self._watched.pop(hwnd, None)
        if el is not None:
            try:
                self.uia.RemoveStructureChangedEventHandler(el, self.structure_handler)
            except Exception:
                pass  # window already gone

    def _texts(self, el, rect) -> list[str]:
        if rect and rect[2] * rect[3] > MAX_TEXT_AREA:
            return []
        names: list[str] = []
        try:
            own = el.CurrentName
            if own:
                names.append(own)
        except Exception:
            pass
        arr = el.FindAllBuildCache(TreeScope_Subtree, self.true_cond, self.name_cache)
        for i in range(min(arr.Length, 400)):
            try:
                n = arr.GetElement(i).CachedName
            except Exception:
                continue
            if n and n not in names:
                names.append(n)
                if len(names) >= MAX_TEXTS:
                    break
        return names


def _plain(v):
    """ctypes may hand callbacks a ctypes object instead of a Python value."""
    return getattr(v, "value", v)


def cached_props(el) -> dict:
    """Our dict of the element's cached UIA properties."""
    out = {}
    for pid, key in PROPS.items():
        try:
            v = el.GetCachedPropertyValue(pid)
        except Exception:
            continue
        if key == "bounding_rect" and v is not None:
            v = tuple(int(x) for x in v)  # (left, top, width, height)
        elif key == "control_type":
            v = CONTROL_TYPES.get(v, v)
        elif key == "native_window_handle":
            v = int(v or 0)
        out[key] = v
    if out.get("native_window_handle"):
        try:
            from . import win32 as w
            root = w.GetAncestor(out["native_window_handle"], w.GA_ROOT)
            out["root_hwnd"] = hwnd_str(root) if root else None
            out["native_window_handle"] = hwnd_str(out["native_window_handle"])
        except Exception:
            pass
    return out


def dump_tree(hwnd: int, max_depth: int = 8, max_nodes: int = 1500) -> dict:
    """Snapshot of a window's UIA control-view tree (for `snapshot --uia-tree`)."""
    sys.coinit_flags = 0
    import comtypes
    import comtypes.client
    comtypes.client.GetModule("UIAutomationCore.dll")
    from comtypes.gen import UIAutomationClient as UIA
    uia = comtypes.client.CreateObject(UIA.CUIAutomation, interface=UIA.IUIAutomation)
    cache = uia.CreateCacheRequest()
    for pid in PROPS:
        cache.AddProperty(pid)
    walker = uia.ControlViewWalker
    count = [0]

    def node(el, depth):
        count[0] += 1
        d = cached_props(el)
        if depth >= max_depth or count[0] >= max_nodes:
            return d
        kids = []
        try:
            child = walker.GetFirstChildElementBuildCache(el, cache)
            while child and count[0] < max_nodes:
                kids.append(node(child, depth + 1))
                child = walker.GetNextSiblingElementBuildCache(child, cache)
        except Exception:
            pass
        if kids:
            d["children"] = kids
        return d

    return node(uia.ElementFromHandleBuildCache(hwnd, cache), 0)
