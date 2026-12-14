# JTDWin: Windows notifications → Home Assistant → iPhone

Sends every notification that pops up on your Windows PC (Teams, Zoom, Outlook,
anything else) to your iPhone through Home Assistant.

```
Windows notification center ──► NotificationForwarder.ps1 ──► HA webhook ──► HA Companion app ──► iPhone
```

- **`windows/NotificationForwarder.ps1`** reads new notifications from the Windows
  notification center every 2 seconds and POSTs them to a Home Assistant webhook.
- **`windows/Install.ps1`** starts the forwarder hidden each time you log on, using a
  Scheduled Task. If it crashes, the task restarts it after a minute.
- **`homeassistant/windows_notifications_automation.yaml`** is the HA automation that
  sends each one to your phone, grouped by app.

Requirements: Windows 10 or 11, Home Assistant, and the Home Assistant Companion app
on your iPhone, logged in with notifications allowed. Nothing to install on Windows:
the scripts use the built-in Windows PowerShell 5.1.

## Setup

### 1. Home Assistant

1. Make up a random webhook ID, for example `windows-notif-8f3k2q9x7m`. Anyone who
   knows it can send you notifications, so treat it like a password.
2. Settings → Automations & Scenes → Create automation → Create new automation →
   ⋮ → **Edit in YAML**. Paste in `homeassistant/windows_notifications_automation.yaml`.
3. In the pasted automation, replace `webhook_id` with your ID and
   `notify.mobile_app_YOUR_IPHONE` with your phone's notify action. To find it, go to
   Developer tools → Actions and type `notify.mobile_app`. Save.

### 2. Windows

1. Download it: open PowerShell on the PC and paste this. It puts everything in
   `%USERPROFILE%\JTDWin` and opens `config.json` in Notepad. Run it again any time to
   update; your `config.json` is kept.
   ```powershell
   irm https://raw.githubusercontent.com/jtddigital/JTDWin/claude/sharp-volta-fyq9mc/Get-JTDWin.ps1 | iex
   ```
2. **Allow notification access:** Settings → Privacy & security → **Notifications** →
   turn on *Let apps access your notifications*. If your build also shows a switch for
   desktop apps, turn that on too.
3. In `config.json` (step 1 created it from `config.example.json`), set:
   - `HomeAssistantUrl`: for example `http://homeassistant.local:8123` or `http://192.168.1.50:8123`
   - `WebhookId`: the same ID you used in Home Assistant
4. Open a PowerShell window in that folder and send a test notification:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\NotificationForwarder.ps1 -Test
   ```
   It should arrive on your iPhone within a few seconds.
5. Install it so it starts each time you log on:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\Install.ps1
   ```
   To remove it: `.\Install.ps1 -Uninstall`. The log is at `%LOCALAPPDATA%\JTDWin\forwarder.log`.

### 3. Make sure Teams and Zoom send real Windows notifications

The forwarder only sees notifications that appear in the **Windows notification
center** (press **Win + N**). Some apps draw their own pop-ups instead:

- **Microsoft Teams (new):** Settings → Notifications and activity → *Notification
  style* → choose **Windows**, not *Teams built-in*.
- **Zoom:** send yourself a chat message, then press Win + N. If the message isn't
  listed there, Zoom drew its own pop-up and the forwarder can't see it. In that case,
  use the Zoom iPhone app's own notifications for Zoom.
- **Any app:** check Settings → System → Notifications and make sure the app is
  allowed and *Show notifications in notification center* is on.

To see the exact app names Windows reports, which you need for filters, run:
```powershell
powershell -ExecutionPolicy Bypass -File .\NotificationForwarder.ps1 -ListApps
```

## Options (`config.json`)

| Setting | Default | Meaning |
|---|---|---|
| `IncludeApps` | `[]` (all apps) | Only forward these apps. Wildcards allowed: `["*Teams*", "Zoom*", "Outlook"]` |
| `ExcludeApps` | `["Windows Security", "Snipping Tool"]` | Never forward these apps |
| `OnlyWhenIdleSeconds` | `0` (always) | Forward only if you haven't touched the keyboard or mouse for this many seconds. `120` stops your phone buzzing while you're at your desk. |
| `PollIntervalSeconds` | `2` | How often to check for new notifications |

You can also make this decision in Home Assistant: every message includes
`idle_seconds` and `computer`. The automation has a commented-out idle condition you
can turn on, and you could add other conditions, such as "only when I'm not in the
office zone".

## Good to know

- **Do Not Disturb / Focus on Windows** doesn't stop forwarding. Windows still files
  the notifications in the notification center silently, and the forwarder picks them up.
- **Laptop away from home:** the automation sets `local_only: true`, so it only accepts
  webhooks from your home network. To forward from elsewhere, set it to `false` and put
  your external or Nabu Casa URL in `config.json`.
- **Calls and meetings:** if the text contains "call", "meeting" or "starting", the
  automation marks the push *time-sensitive*, so it breaks through iPhone Focus modes.
- Notifications already present when the forwarder starts are not resent.
- **Teams "built-in" popups:** if Teams is set to its own notification style, its popups
  never reach the notification center, so this forwarder can't see them. Use the
  detector in [`teams-popup/`](teams-popup/README.md), which watches Teams' windows directly
  and sends to the same Home Assistant webhook.
- **Teams-only alternative:** the Teams iPhone app can notify you itself. In the Teams
  mobile app → Settings → Notifications, turn off the option that blocks notifications
  while you're active on desktop. The wording differs between versions.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Log says `Notification access is 'Denied'` | Turn on the privacy setting in Windows step 2, then restart the task or log off and on again. |
| `-Test` fails to connect | Check `HomeAssistantUrl` in a browser on the PC. Use the IP address if `homeassistant.local` doesn't resolve. |
| `-Test` succeeds but nothing reaches the phone | Check the automation's trace in HA (Automations → ⋮ → Traces) and the notify action name. |
| Some app's notifications never arrive | Check it shows up under Win + N. Run `-ListApps` and check your include/exclude filters. |
| "running scripts is disabled" | Use the `powershell -ExecutionPolicy Bypass -File ...` form shown above. |
