# Herdr Agent Telegram Remote

English | **[한국어](README.md)**

> **New to Herdr?** Herdr is an agent-focused terminal multiplexer that runs and keeps multiple terminals and coding agents in panes. This project connects those panes to Telegram.

A lightweight bot that lets you drive Codex and Claude Code panes in Herdr directly from Telegram on your phone.

> **Beta:** the bot UI is currently Korean-first. Both Codex and Claude Code are supported; tmux is not.

- Native slash command injection (`/ship`, `/compact`, `/cost`, etc.)
- Screen capture as text + PNG (`/screen`, `/tail N`, `/screenshot`)
- Remote answers to permission prompts (`/yes`, `/no`, `/1`, `/2`, ...)
- **Smart prompt notifications** — when a prompt appears, no Telegram ping if you navigate options with arrow keys at the CLI; if you stay idle (= away), a notification fires after 15s ([details](#smart-prompt-notifications))
- Dangerous commands (`/clear`, `/kill`, `/quit`) are guarded by a 60-second TTL confirm token
- Automatic support for every installed skill (including plugin-style names like `/superpowers:write-plan`)
- Pane discovery and explicit routing with `/panes`, `/use`, and `/at`

---

## Let your coding agent install it (recommended)

Paste this repository URL and the prompt below into Codex or Claude Code. The
agent checks the current environment and performs every automatable step. It
pauses and guides you one step at a time for BotFather, Telegram topics, and
secret entry that require a person.

```text
Read the repository below and install Herdr Telegram Remote.

https://github.com/etinpres/herdr-telegram-remote

Start by checking the operating system and whether Herdr is installed. If it is
missing, use the official installation method, then stop and tell me when I must
restart Codex or Claude Code inside Herdr. Perform the repository clone,
installer, integrations, background service, and doctor checks yourself when
they can be automated safely.

Guide me one step at a time through work I must do in Telegram, including
creating the bot with BotFather and configuring Topics plus the Manage Topics
permission in a private forum group. Explain private-chat Threaded Mode as an
alternative, but recommend a private forum supergroup by default.

Never ask me to paste the bot token or chat/user IDs into this conversation.
Tell me the exact local .env path and how to edit it, but do not read or print
the .env contents or token. After I confirm that I saved the token locally, run
discover_chat.py to find the IDs and continue the remaining setup.

When installation is complete, run doctor.py and verify Telegram /help, /panes,
and one real message round trip. If anything fails, inspect the current output
and the README troubleshooting section instead of guessing.
```

> **Human-only steps:** create the Telegram bot and private group, enable Topics
> and the bot's **Manage Topics** permission, then enter the token directly in
> the local `.env`. Never paste the token into an agent chat, GitHub issue, or
> screen recording.

If Herdr is already installed, the smoothest path is to run `codex` or `claude`
inside a Herdr pane and send the prompt above. To run every command yourself,
continue with the [manual install](#install-3-minutes).

---

## Requirements

- macOS (launchd) or Linux with systemd
- **Windows: not supported natively. Use [WSL2](#windows-wsl2-guide) and follow the Linux path**
- Python 3.10+, `curl`, **Herdr 0.7.4+ (required)**
- A Telegram account

> The bot uses Herdr's CLI/socket API. It never auto-targets the UI-focused pane; a closed selection fails closed and must be selected again.

---

## Windows (WSL2) Guide

The installer does not support native Windows. Run inside **WSL2 (Windows Subsystem for Linux 2)** and follow the Linux installation path.

### What's WSL2?

An official Microsoft feature. A virtualized environment that runs a real Linux distribution (Ubuntu by default) inside Windows. One-line install, free.

### Install WSL2 (PowerShell as Administrator)

```powershell
wsl --install
```

- Requires Windows 10 (build 19041+) or Windows 11
- After a single reboot, the Ubuntu terminal opens automatically → set username/password
- Launch "Ubuntu" from the Start menu to enter the Linux shell anytime

### Install the remote inside WSL2

From the Ubuntu terminal, follow the Linux path as-is:

```bash
sudo apt update && sudo apt install -y python3 curl git
curl -fsSL https://herdr.dev/install.sh | sh
git clone https://github.com/etinpres/herdr-telegram-remote.git \
  ~/.local/share/herdr-telegram-remote
cd ~/.local/share/herdr-telegram-remote
./install.sh
```

`install.sh` registers a systemd `--user` service automatically.

### Run Herdr inside WSL2 too

Open Herdr from Ubuntu, then run `codex` or `claude` in its panes.

```bash
herdr
# run codex or claude inside a Herdr pane
```

### Caveats

- By default, WSL2 shuts down when you log out of Windows. `loginctl enable-linger` helps (install.sh tries it, but its effect is limited inside WSL2) — in practice, **keeping your Windows session logged in with one Ubuntu terminal open is the most reliable**.
- `/screenshot` doesn't work in WSL2 even with Linux tools installed, because WSL2 has no display server. Use `/screen` / `/tail` (text) instead.
- Performance tip: keep your repo on the WSL2 filesystem (`~/`). Windows drives (`/mnt/c/...`) are slow for I/O.

---

## Herdr Install + Pane Setup

### Install Herdr

| OS | Command |
|----|---------|
| macOS (Homebrew) | `brew install herdr` |
| Linux / WSL2 | `curl -fsSL https://herdr.dev/install.sh \| sh` |

Verify with `herdr --version`.

### Run agents inside Herdr

Open Herdr, create panes, and run `codex` or `claude` in each pane:

```bash
herdr
# run codex or claude in each pane
```

### Select a pane

```bash
/panes
/use w1:p4
/where
/at w1:p2 summarize the work in this pane
```

`/use` changes the default target. `/at` performs a one-off send without changing it. Pane IDs are opaque Herdr IDs; if one disappears, the bot does not retarget another pane.

The `/panes` response also includes one selection button per pane. Tapping one makes it the default target for subsequent plain-text messages. A stale button for a closed pane fails closed instead of selecting another pane.

---

## Install (3 minutes)

### 1. Create a Telegram bot

1. In Telegram, start a chat with [@BotFather](https://t.me/BotFather)
2. `/newbot` → enter name/username → receive the **bot token**
3. Send any message to your new bot first (otherwise the bot can't reply to you)

### 2. Get your Chat ID

For a one-to-one bot chat, [@userinfobot](https://t.me/userinfobot) returns the same ID for the chat and user. For pane-separated topics, a **private forum supergroup containing only you and the bot** is recommended. Send one message in that group, put only the token in `.env`, then run the local discovery tool, which never prints message bodies:

```bash
./discover_chat.py
```

Put the negative `chat_id` in `TELEGRAM_CHAT_ID` and your positive `sender_user_id` in `ALLOWED_USER_IDS`.

### 3. Clone + install

```bash
git clone https://github.com/etinpres/herdr-telegram-remote.git \
  ~/.local/share/herdr-telegram-remote
cd ~/.local/share/herdr-telegram-remote
./install.sh
```

On first run, an `.env` template is created and the script stops. Open `.env` and fill in:

```env
TELEGRAM_BOT_TOKEN=<BOT_TOKEN>               # the token from step 1
TELEGRAM_CHAT_ID=123456789                    # the number from step 2
TOPIC_MODE=auto                               # enable only when the chat supports topics
HERDR_SESSION=default                         # Herdr named session
HERDR_DEFAULT_PANE=                           # optional; select later with /use
COMPLETION_NOTIFY_MIN_S=300                   # notify after work of at least this many seconds
BRIEFING_FALLBACK_DELAY_S=30                  # work-start fallback only when a briefing is missed
STORE_INBOX=0                                 # persist raw Telegram updates locally (off by default)
LOG_MESSAGE_PREVIEW=0                         # log sender/message previews (off by default)
PHOTO_MAX_BYTES=20971520                      # per-image local storage limit (20 MiB)
ALLOWED_USER_IDS=123456789                    # your user ID (comma-separated for multiple)
```

After startup, send `/panes` and `/use <pane-id>` in Telegram.

For pane-separated conversations in a forum group, enable Topics and grant the bot the **Manage Topics** admin permission. The poller creates topics automatically. Private-chat Threaded Mode can also work, but client-specific General/badge behavior makes a forum group more consistent.

Re-run `./install.sh`. It installs the Codex and Claude Code Herdr integrations, managed reply rules, and the background service. Use `--agents codex` or `--agents claude` for a single agent.

```bash
./doctor.py
```

`doctor.py` performs read-only checks for the Herdr version/server/integrations, managed rules, `.env` permissions, and Telegram API. The installer preserves existing `~/.codex/AGENTS.md` and `~/.claude/CLAUDE.md` content and adds only a marked managed block.

### 4. Verify

From Telegram, send `/help` to your bot. If the command list comes back as a reply, you're good.

---

## Commands

| Command | Description |
|---------|-------------|
| `/help` | List available commands |
| `/panes` | List every open Herdr pane with selection buttons |
| `/use <pane-id or label>` | Select the default pane |
| `/where` | Show the selected pane |
| `/at <pane-id> <message>` | Send once without changing the default |
| `/screen`, `/tail N` | Send the selected Herdr pane as text |
| `/screenshot` | Send the screen as a PNG ([platform support ↓](#screenshot-platform-support)) |
| `/cancel`, `/esc`, `/enter` | Inject key events |
| `/yes`, `/no`, `/1`–`/9` | Respond to option prompts |
| `/compact`, `/cost`, `/agents`, `/model <n>` | Native slashes supported by the selected agent |
| `/ship`, `/review`, `/assemble`, ... | User skill slashes (auto-detected) |
| `/clear`, `/kill`, `/quit` | Dangerous — requires `/confirm <token>` within 60 seconds |
| `/restart [claude\|codex\|x]` | Relaunch an agent in an exited pane |
| Any other `/...` | Forwarded verbatim to the selected agent TUI |

Interactive commands that open a menu or immediate status view, including
`/usage`, `/fast`, `/cost`, `/agents`, `/config`, `/status`, and `/model`,
automatically return a compact result to the same Telegram topic after about
0.8 seconds. `/usage` drops the annual heatmap and TUI chrome, keeping only
Lifetime, Peak, Streak, and Longest task in a dedicated summary card. Its first
menu becomes **Show usage** and **Reset menu** Telegram buttons, and their result
is summarized automatically. `/status` keeps only the version, model, thread,
working directory, permissions, context, weekly limits, and reset times while
dropping account details, session IDs, and TUI chrome. Other interactive commands
return only content that changed after the command, capped at 12 lines and 1200
characters. Every card includes a **View full screen** button. `/up`, `/down`,
`/tab`, and long-running skills remain excluded to avoid notification floods and
duplicate briefing/completion messages.

---

## Per-pane Telegram topics

With Threaded Mode enabled in a private bot chat, or Topics enabled in a private forum group, the poller automatically creates one topic per open Herdr pane, named like `w1:p1 · herdr`. Only the chat configured by `TELEGRAM_CHAT_ID` is accepted, so messages from the old one-to-one chat or unrelated groups are never injected into Herdr.

- Plain text, photos, and commands sent inside a topic always target that pane, regardless of the global `/use` selection.
- Briefings, significant-error updates, prompts, completion notifications, and final replies return to the same pane topic.
- A pane-label change renames its topic within 15 seconds.
- Closing a pane preserves its topic and history; the mapping never retargets another pane.
- In a private bot chat, `General` remains available for global commands and the legacy fallback. In a forum group, an admin bot can hide `General` and keep only pane topics.
- `topics.json` stores only pane IDs, thread IDs, and labels, with mode `600`; it stores no message body or token.

Pane-selection buttons are omitted inside mapped topics because the topic already fixes the target. No agent-session restart is needed; the central poller and `tg_notify.sh` own the routing.

---

## Pre-work briefing

When a Telegram request requires tools, file changes, research, or a build, the target agent sends a short version of its normal CLI start-of-work commentary before the first tool call.

- The briefing states what the agent understood and what it will inspect or change next in one to three sentences.
- Briefings put each sentence in its own paragraph and stay lightweight without pane buttons.
- Simple conversation and immediate answers do not receive a separate briefing.
- Briefings use `tg_notify.sh --briefing`, so they are not recorded as final replies.
- A successful briefing writes a separate `briefings.jsonl` marker without storing its body.
- The agent sends a separate final result to the same pane topic after the work finishes. The legacy General fallback retains pane buttons.
- If the final reply is missing, the existing five-minute completion watcher can still provide a fallback alert.

This exposes the agent's real plan immediately instead of sending a generic receipt after a fixed delay.

## Message-type headers

Primary work messages from a pane show their type immediately after the pane ID.

- `[w1:p1 · 브리핑 · herdr]` — pre-work briefing
- `[w1:p1 · 중간 · herdr]` — major error, safety gate, or plan change
- `[w1:p1 · 완료 · herdr]` — final agent reply or long-task completion watcher

`tg_notify.sh` derives the type from `--briefing`, `--progress`, a Herdr agent
environment, or the central watcher's `--completion` flag. The Telegram display
therefore updates immediately without restarting existing pane sessions. Bot
utility messages such as prompt alerts, `/screen`, and `/panes` remain untyped so
they are not mistaken for completion reports.

## Significant error and plan-change updates

If a significant error or exception materially changes the plan, result, or expected duration of work started from Telegram, the target agent sends an update before the final reply.

- an external write or deployment is stopped by a safety gate
- approved or supplied input no longer matches the current state
- recovery, a fallback, or a plan change is required
- work cannot continue without user judgment

Expected test failures, transient errors resolved by an immediate retry, warnings with no result impact, and routine progress are not sent. Each incident is reported once unless its impact or next action materially changes again.

Updates use `tg_notify.sh --progress` and briefly state the discovery, current safety state, whether work is continuing or paused, and the next action. `--progress` adds no pane buttons, completion marker, briefing marker, or duplicate final-answer block. It therefore does not interfere with the briefing fallback or the five-minute completion watcher, and the agent still sends a separate final reply when work ends.

The central poller also provides a safety net for one-off instruction misses. If a Telegram turn sent to an idle/done pane enters `working` state and has neither a briefing marker nor a final-reply marker for 30 seconds, the poller sends one button-free work-start confirmation. A normal briefing, a quick final reply, work that finishes inside 30 seconds, and input sent to an already-working pane all suppress the fallback. Configure the delay with `BRIEFING_FALLBACK_DELAY_S`.

Whether a briefing is sent is controlled by the global instructions loaded when Codex or Claude starts. A session that was already running before the instruction was added needs one exit-and-resume or restart to load this behavior. Transport-level formatter and button changes take effect immediately without a session restart.

### CLI final-reply record

After `tg_notify.sh` successfully sends a final reply from a Herdr agent pane, the assistant final response repeats the entire Telegram body without summarizing it. The full result therefore remains readable in a clean final-answer block even when Codex folds multi-line tool output. The helper also keeps a `📨 Telegram으로 보낸 최종 답변` tool-output block as delivery evidence.

- The helper tool-output record applies immediately. If an existing session still summarizes its assistant final response, exit and resume it once so it loads the updated global instruction.
- Pre-work briefings are already visible as CLI commentary and are not duplicated.
- Central poller messages such as `/panes` and completion-watcher alerts do not copy their bodies into daemon logs.
- Telegram and the CLI final response use the same complete body rather than a summary.

---

## Smart Prompt Notifications

The bot scans every open Herdr agent pane for numbered permission/question prompts and includes the pane ID in each Telegram alert. Use `/at w1:p4 /1` to answer without changing the default pane.

1. Prompt detected → notification is **deferred for 15 seconds**
2. If during that window the `❯` cursor moves to a different option (e.g. you press up/down) → user is engaging at the CLI → **notification cancelled**
3. If the cursor doesn't move and the prompt is still active after the window → user is away → **notification sent**
4. Each prompt notifies at most once (a new prompt after you respond starts a fresh window)

**Design principle**: zero false negatives — when you're truly away you can't press keys, so the notification always fires. The only downside is when you stop to think for >15s at the CLI you'll get one alert (which is actually useful when you parked a long task and walked away).

Adjust the delay via `PROMPT_NOTIFY_DELAY_S` in `.env` (default 15, in seconds). After changing, restart with `launchctl kickstart -k gui/$(id -u)/com.$(whoami).tg-poll` (macOS) or `systemctl --user restart tg-poll` (Linux).

---

## Long-task completion notifications

The bot watches every open Herdr agent pane. When work runs for at least 5 minutes (300 seconds) and then settles as completed, Telegram receives:

- the pane ID and label
- approximate elapsed time
- up to 900 characters from the latest final answer
- an `/at <pane-id> <message>` follow-up hint
- Telegram buttons to select that pane or view its recent screen

For older Codex sessions that report `agent_status=unknown`, the watcher also recognizes the visible `Working (...)` footer. A permission/question prompt is treated as blocked rather than completed and continues through the prompt-notification path. The watcher suppresses a duplicate completion alert only when that pane's direct `tg_notify.sh` reply was actually delivered. Older sessions that have not loaded the reply rule therefore still receive the completion alert as a fallback.

Completion alerts and final agent replies beginning with `[pane-id · label]` receive the same buttons. Pre-work briefings do not receive buttons. **Select this pane** changes the default target and leaves a persistent confirmation in chat. **View screen** sends that pane's recent screen without changing the default. The central Telegram poller and sender script own this button behavior, so existing pane sessions do not need a restart.

`tg_notify.sh` also normalizes reply readability: the pane prefix gets its own line, shell-safe `\n` sequences become real newlines, and unusually long or three-plus-sentence single-line pane replies are conservatively split at sentence boundaries. Use `\\n` when a literal `\n` must be displayed. The global Codex and Claude rules also require blank lines between topic changes and one line per list item.

To prevent an overlong Telegram payload from failing entirely, normal messages are capped with headroom at 3900 UTF-16 units and photo/document captions at 1000. Truncation ends with `…(Telegram 길이 제한으로 잘림)`; attach long logs or code with `--doc` instead.

Set `COMPLETION_NOTIFY_MIN_S` in `.env` lower for more alerts or higher for fewer alerts.

---

## `/screenshot` Platform Support

| Platform | Support | Notes |
|----------|---------|-------|
| **macOS** | ✅ Full | Per-window capture supported (see macOS setup below) |
| **Linux desktop (X11/Wayland)** | ⚠️ Full-screen only | Requires one of `grim`, `scrot`, `gnome-screenshot`, `maim` |
| **WSL2** | ❌ Not available | No display server — fall back to `/screen` / `/tail` |
| **Headless server** | ❌ Not available | Same reason |

Install a Linux tool:
```bash
# Ubuntu/Debian (Wayland)
sudo apt install -y grim

# or X11
sudo apt install -y scrot
```

The bot probes `PATH` in order: `grim → gnome-screenshot → scrot → maim`.

---

## macOS Additional Setup

### 1. Screen Recording permission (required)

For `/screenshot` to work, the `python3` binary that launchd executes must have **Screen Recording** permission.

1. **System Settings → Privacy & Security → Screen Recording**
2. `+` → add `/usr/bin/python3` (or whatever Python path install.sh baked into the plist)
3. Toggle ON
4. Restart the daemon after granting permission:
   ```bash
   launchctl kickstart -k gui/$(id -u)/com.$(whoami).tg-poll
   ```

> **Warning**: `/Library/Frameworks/Python.framework/Versions/3.x/bin/python3` is a symlink and TCC won't recognize it. You may need to add the real bundle path (`.../Resources/Python.app`). The most reliable option is `/usr/bin/python3` (install.sh's default).

### 2. pyobjc for window-scoped capture (optional)

Set `TERMINAL_APP` in `.env` to capture **only that app's window**, not the whole desktop. Resolving the window ID via Quartz (CoreGraphics) requires pyobjc:

```bash
pip3 install --user pyobjc-framework-Quartz
```

Without it, the bot **silently falls back to full-screen capture** — strictly optional.

Example `.env`:
```
TERMINAL_APP=Termius     # or iTerm, Terminal, Warp, Ghostty, kitty, Alacritty, WezTerm
```

Case-insensitive substring match. Captures the largest on-screen window of that app.

### 3. When using Homebrew python3

`install.sh` bakes the output of `command -v python3` into the plist, so if Homebrew's `/opt/homebrew/bin/python3` is picked up first, that path gets registered. In that case:

- **Screen Recording permission** must be granted to the Homebrew python3 path
- Or edit the plist to use `/usr/bin/python3` and kickstart

The rule: grant permission to **the binary the plist actually executes**.

---

## Security

- Both `TELEGRAM_CHAT_ID` and `ALLOWED_USER_IDS` are checked; other chats and senders are silently rejected
- `.env` is `chmod 600` and included in `.gitignore`
- On startup, the poller enforces mode `600` on inbox/state/outbound/briefings/topics/pending/log files, `700` on `photos/`, and `600` on saved images.
- Dangerous commands are gated by a requesting-account-bound UUID token with a 60-second TTL
- Raw Telegram updates and message previews are not retained by default (`STORE_INBOX=0`, `LOG_MESSAGE_PREVIEW=0`)
- Even when retention is enabled, only updates that pass both chat/user gates are recorded; slash arguments are always hidden from logs
- Telegram image downloads are capped by `PHOTO_MAX_BYTES` (20 MiB by default)
- Accept-all mode requires both `ALLOW_ANY=1` and `I_UNDERSTAND_ALLOW_ANY=1`; `/restart x` also requires a separate confirmation
- `/screenshot` on macOS requires Screen Recording permission — see [macOS Additional Setup](#macos-additional-setup)

See [PRIVACY.md](PRIVACY.md) for local/Telegram retention boundaries and [SECURITY.md](SECURITY.md) for vulnerability reports and token-revocation steps.

---

## Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| Bot doesn't reply | `ALLOWED_USER_IDS` missing | Check `.env` and restart the service |
| `/screenshot` fails | Screen Recording permission (macOS) / missing tool (Linux) | Grant macOS permission / `sudo apt install grim` etc. |
| Service is down (macOS) | launchd failed to start | `launchctl kickstart -k gui/$(id -u)/com.$(whoami).tg-poll`; operational logs are in `poll.log` |
| Service is down (Linux) | systemd failed to start | `systemctl --user status tg-poll`, `journalctl --user -u tg-poll` |
| Commands aren't landing | Selected pane closed or wrong Herdr session | Send `/panes`, then `/use <pane-id>`; check `HERDR_SESSION` |

---

## Uninstall

```bash
./install.sh --uninstall
```

Managed Codex/Claude rules are removed. Herdr integrations are retained because other Herdr workflows may use them, and `.env` plus logs are not deleted automatically. Verify the clone path yourself before a full wipe.

---

## Architecture

```
Telegram (long-polling)
    ↓
tg_poll.py (launchd/systemd resident)
    ├── tg_commands.dispatch() → action classification
    │    ├── RAW_SLASH / SKILL_SLASH (allowlist)
    │    ├── Pattern passthrough (every well-formed /slash)
    │    ├── KEY_COMMANDS (ctrl-c, esc, enter, digits …)
    │    ├── DANGEROUS + /confirm (60s TTL)
    │    └── fallback_prefix (plain text)
    ↓
herdr_transport.py → Herdr CLI/socket API → explicit Codex/Claude pane
```

Pure-function dispatch plus an isolated Herdr transport keeps pane routing testable. Dangerous confirmations are bound to the pane selected when the command was requested.

---

## License

MIT
