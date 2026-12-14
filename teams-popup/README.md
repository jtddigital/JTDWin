# Teams popup detector (alternative approach)

The PowerShell forwarder in `../windows` only sees notifications that go through
the Windows notification center. New Teams can instead draw its **own** popups
(Settings → Notifications and activity → *Notification style* → **Teams built-in**).
Those never reach the notification center. This tool watches Teams' windows and
accessibility events directly to catch them. It can send each one to the same
Home Assistant webhook as the forwarder, so it reaches your iPhone the same way.

It runs in two steps, because **how Teams draws these popups is not publicly
documented**:

1. **Discover**: record everything Teams does on screen while you flag each
   popup you see. The tool doesn't assume anything about how popups work.
2. **Analyze, then Detect**: turn that recording into a *signature* of what a
   popup looked like on **your** PC and Teams version, then detect using only that.

Python 3.11+, no admin rights, no DLL injection, and nothing in Teams is modified.

## What is verified and what is hypothesis

| Statement | Status |
|---|---|
| The engine, analyzer, signatures, de-duplication and log format behave as designed | **Verified** by 17 unit tests on simulated windows (`tests/`) |
| The Windows-only code (hooks, polling, UI Automation) is syntactically valid and has no undefined names | **Verified** by compiling and linting (pyflakes) |
| comtypes calls the UIA handler methods by these names and keeps the event's element alive | **Verified** by reading comtypes 1.4.8 and CPython ctypes source |
| The hook, poller and UI Automation code works on a real Windows 11 PC | **Not yet verified.** It was written on Linux, where Windows can't run. Your first `discover` run is the real test. |
| Teams popups are separate top-level windows | **Hypothesis.** A popup still shows over other apps when Teams is minimised, so it probably can't be drawn inside the main window. But it may be a window that is **created once and reused** (shown/hidden, cloaked/uncloaked or moved on/off screen), not created per popup. The tool watches for all of those. |
| Popup windows belong to `ms-teams.exe`, with `msedgewebview2.exe` children | **Hypothesis.** Both are tracked; WebView2 only counts when its process ancestry leads to `ms-teams.exe`. |
| Popup size, position, class name, styles, timing and accessibility text | **Unknown until you run discovery.** Nothing is hardcoded. `--provisional` is an explicitly labelled guess. |

## What it watches

| Method | What it catches | Notes |
|---|---|---|
| **WinEventHook** (`SetWinEventHook`, out-of-context, skip own process) | create, destroy, show, hide, location change, **plus cloaked/uncloaked** | Event-driven, near-zero CPU. Cloak events were added because Chromium/WebView2 windows can be hidden by DWM cloaking without ShowWindow. |
| **EnumWindows poller** (every 250 ms) | new, changed, vanished Teams windows | Fallback in case an event is missed. Only Teams windows are inspected. |
| **UI Automation** (comtypes) | WindowOpened, LiveRegionChanged, SystemAlert, Notification, FocusChanged (desktop-wide, Teams only), StructureChanged (per visible Teams window) | Catches content drawn **inside** an existing window, and reads popup text (sender, preview) when Teams exposes it. |

A window counts as **"presented"** only when it is visible, not cloaked, not
minimised, on a monitor, non-zero size and not fully transparent. A popup
appears when a Teams window becomes presented, however that happens.

Each window snapshot records: timestamp, event, HWND, PID, exe name and path,
class, title, rectangle, width/height, DPI and logical (96-DPI) size, visible,
cloaked, minimised, styles and extended styles (TOPMOST, TOOLWINDOW, NOACTIVATE,
LAYERED, ...), topmost, alpha, owner/parent, foreground, monitor, and position
within the monitor's work area. The process runs per-monitor-DPI-aware, so
sizes are comparable across monitors and scaling settings.

## Install

1. Install **Python 3.11 or newer** from python.org (tick *Add python.exe to PATH*).
2. Get the code. The repo download command puts it in `%USERPROFILE%\JTDWin`:
   ```powershell
   irm https://raw.githubusercontent.com/jtddigital/JTDWin/claude/sharp-volta-fyq9mc/Get-JTDWin.ps1 | iex
   ```
3. Install the two dependencies:
   ```powershell
   cd $env:USERPROFILE\JTDWin\teams-popup
   python -m pip install -r requirements.txt
   ```

## Step 1: Discover

1. In Teams: Settings → Notifications and activity → *Notification style* → **Teams built-in**.
2. Start discovery:
   ```powershell
   cd $env:USERPROFILE\JTDWin\teams-popup
   python -m teams_popup discover
   ```
3. **Trigger popups.** Teams won't pop up for your own messages, or for the chat
   you're currently looking at. So:
   - Ask a colleague to send you a chat message, or message yourself from a second
     account in Teams on the web or your phone.
   - Have someone @mention you in a channel, or call you.
   - Minimise Teams or switch to another app first, so the popup isn't suppressed.
4. **Each time a popup appears, press Enter** in the discovery window. You can
   type a note first, e.g. `chat from Jane` then Enter. These marks are how the
   analyzer knows which events were popups. Trigger **at least 5 popups**, spread
   a minute or more apart.
5. Also leave it running a few minutes while you use Teams normally *without*
   popups (switch chats, open menus). That shows the analyzer what normal
   activity looks like, so it can tell popups apart.
6. Type `q` + Enter, or press Ctrl+C.

The console shows Teams windows becoming `PRESENTED`/`UNPRESENTED` and the main
UI Automation events. Everything (including every raw event) is in
`logs\discover-<date>-<time>.jsonl`.

**Reading the console while a popup is on screen**
- A `window PRESENTED` line just before your `*** MARK ***`, for a small window
  near a screen edge, usually followed by `UNPRESENTED after N ms`, means the
  popup **is a separate window**, and Win32 detection will work.
- No window line, but a `UIA WindowOpened` / `LiveRegionChanged` / `Notification`
  line with the message text, means the popup is only visible through **UI Automation**.
- Neither: see Troubleshooting.

Optional: while a popup is on screen, run this in a second window. It lists Teams
windows and their accessibility trees right now:
```powershell
python -m teams_popup snapshot --all --uia-tree --out snapshot.json
```

## Step 2: Analyze

```powershell
python -m teams_popup analyze
```
This reads the newest discovery log. For each mark it looks at what Teams did in
the 8 seconds before, then groups similar candidates and ranks them:

- **explains X/Y marks**: how many of your popups this group accounts for (want: all).
- **noise**: how often the same thing happened with *no* popup flagged (want: 0).

If one group explains at least 60% of your marks, it writes `signature.json`:
class name, required styles, size range (±10%) and screen region, or the UIA
event and element type. **Read it before trusting it.** If noise is above 0,
those would be false alarms. Edit the file (for example, tighten the size range,
add `"title_regex"` or `"max_edge_distance"`), or run more discovery. The
signature format is documented at the top of `teams_popup/signature.py`.

## Step 3: Detect

```powershell
python -m teams_popup detect
```
Each popup prints once, for example:
```
[2026-12-14 13:30:15.421] Teams notification detected Method: WinEventHook HWND: 0x001A093C PID: 12345 Position: (850, 10) Size: 400x120
[2026-12-14 13:30:15.790]   text: Jane Doe | Got a minute?
```
(Illustrative only, not real Teams data.) The second line appears only if UI
Automation can read the popup's text.

The hook and the poller often see the same window. Each popup is reported once:
once per window appearance, and UIA events within 2 s of the same popup are
folded in. A reused popup window that shows twice counts twice.

**Send to your iPhone via Home Assistant.** This uses the same webhook and
automation as the PowerShell forwarder:
```powershell
python -m teams_popup detect --forwarder-config ..\windows\config.json
```
The payload has the same fields as the forwarder's (`app` = "Microsoft Teams",
plus `title`, `body`, `computer`, `idle_seconds`), so the existing HA automation
works unchanged. The title and body come from the popup's accessibility text if
available; otherwise the push says "Teams notification".

**Run it in the background at every logon:**
```powershell
powershell -ExecutionPolicy Bypass -File .\Install-Detector.ps1
```
(`-Uninstall` removes it.) If Teams restarts, nothing needs re-attaching: the
hooks are system-wide, processes are looked up again by PID, and UI Automation
re-subscribes to new Teams windows as they appear.

**No signature yet?** `detect --provisional` uses a built-in *guess*: a small
Teams window appearing near the top or bottom edge. It is labelled
`[PROVISIONAL]` and is unverified. Use it only to try things out.

## Options

| Option | Meaning |
|---|---|
| `--poll-ms 250` | EnumWindows interval |
| `--no-hooks` / `--no-uia` | Turn a sensor off (to test which one actually sees the popup) |
| `discover --no-structure` | Skip UIA StructureChanged on Teams windows (much less log noise) |
| `-v` | Print every observation |
| `analyze --before 8 --after 1` | Search window around each mark, in seconds |
| `detect --webhook-url URL` | Post to any URL instead of reading the forwarder config |

## Troubleshooting

| Symptom | What to do |
|---|---|
| `Teams (ms-teams.exe) isn't running yet` | Start Teams; the tool picks it up automatically. Classic Teams (`Teams.exe`) is not supported. |
| No `window PRESENTED` line near your marks | Look for `UIA ...` lines instead; if those match, analyze will pick a UIA signature. Run `snapshot --all` while a popup is visible and look for a small window. |
| Nothing at all near your marks | Check the popup was really Teams' own and not a Windows notification (if it's listed under Win+N, the PowerShell forwarder already handles it). Press Enter sooner after the popup, or run `analyze --before 15`. |
| `UI Automation unavailable` | Run `python -m pip install -U comtypes`. If comtypes can't write its generated files to site-packages, run once from an elevated prompt, or use a virtualenv. Win32 detection still works without UIA. |
| Analyze explains most marks but noise > 0 | Edit `signature.json` to be stricter: narrower size, `regions`, `max_edge_distance`, or `title_regex`. |
| Teams uses more CPU while UIA runs | Expected: Chromium builds its accessibility tree when a UIA client appears. If the Win32 signature works, run `detect --no-uia` (you lose popup text). |
| Too many detections at once | Check that `logical_width` and `logical_height` in `signature.json` don't also match the main Teams window. |
| Popup shows but `idle_seconds` is 0 in HA | Expected: you were at the keyboard. Use the idle condition in the HA automation if you only want pushes while away. |

## Files

```
teams-popup/
  run.py                  launcher (works from any directory; used by the scheduled task)
  Install-Detector.ps1    run detect at logon
  requirements.txt        psutil, comtypes
  teams_popup/
    __main__.py           CLI: discover | analyze | detect | snapshot
    app.py                threads, main loop, shutdown
    sensors.py            WinEventHook thread (message loop) + EnumWindows poller
    uia.py                UI Automation thread and event handlers
    windowinfo.py         per-window metadata (ctypes)
    win32.py              ctypes declarations
    processes.py          Teams process identification (exe name + ancestry)
    engine.py             state machine, detection, de-duplication   (no Windows code)
    analyze.py            discovery log -> signature                 (no Windows code)
    signature.py          signature format and matching              (no Windows code)
    geometry.py           DPI and placement helpers                  (no Windows code)
    output.py             JSONL log, console lines, HA webhook
  tests/test_logic.py     python -m unittest discover -s tests
```
