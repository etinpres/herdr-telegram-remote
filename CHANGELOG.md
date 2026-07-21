# Changelog

All notable changes are documented here.

## 0.1.0-beta.4 - 2026-07-21

- Bound dangerous-command confirmations to the Telegram account that requested
  them, including tokenless confirmation selection.
- Moved optional raw-update and message-preview retention behind both chat and
  user authorization gates, and hid slash-command arguments from every log.
- Added a configurable 20 MiB local cap for Telegram image downloads.
- Stopped unbounded launchd/systemd append logs; operational events remain in
  the private rotating `poll.log`, while Linux fatal stderr uses journald.
- Added repository security automation and documented the hardened defaults.

## 0.1.0-beta.3 - 2026-07-21

- Serialized delivery-marker rotation and appends with a cross-process file
  lock, preventing rare duplicate notifications at the rotation boundary.
- Searched current and rotated marker generations when suppressing fallback or
  completion alerts.
- Ignored crash-leftover `*.tmp` files and runtime `*.lock` files.
- Made `doctor.py` inspect the Python interpreter configured for the actual
  launchd or systemd poller service, not only the interactive shell.

## 0.1.0-beta.2 - 2026-07-21

- Prevented Telegram photo overwrites with collision-resistant names, bounded
  download time, atomic replacement, and immediate private permissions.
- Debounced pane-topic renames to avoid volatile terminal-title churn and
  Telegram API rate-limit pressure.
- Added confirmation gates for `/exit` and `/logout`, and removed contradictory
  success replies when an agent restart is refused.
- Added rotation and ignore rules for every JSONL/log runtime artifact, atomic
  state writes, inline `.env` comments, and actionable `getUpdates` 409 help.
- Rewrote public Git history to remove a personal Telegram user ID from every
  reachable commit and tag.

## 0.1.0-beta.1 - 2026-07-21

- Replaced the old tmux transport with explicit Herdr CLI/socket pane routing.
- Added Codex and Claude Code pane discovery, selection, one-off targeting, and
  fail-closed stale-pane handling.
- Added per-pane Telegram topics, briefing/progress/completion message types,
  prompt notifications, long-task completion alerts, and compact Codex usage
  and status cards.
- Added managed Codex/Claude global reply rules and Herdr integration setup.
- Added privacy-first logging defaults, read-only doctor/chat discovery tools,
  installer hardening, and `/restart x` confirmation.
- Added MIT license, security/privacy/contribution docs, and CI.

This release does not include tmux compatibility.
