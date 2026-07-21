# Changelog

All notable changes are documented here.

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
