# Contributing

Issues and pull requests are welcome. This project is intentionally Herdr-only;
tmux compatibility is out of scope.

## Development

Requirements: Python 3.10+, Bash, pytest, Ruff, and Herdr 0.7.4+ for live tests.

```bash
python3 -m pip install pytest ruff
bash -n install.sh tg_notify.sh
python3 -m py_compile *.py
python3 -m pytest -q
ruff check .
git diff --check
```

Use a temporary `HOME`, a separate named Herdr test session, and a dedicated
Telegram test bot for installer or live integration work. Never run destructive
tests against someone else's panes or production bot.

## Pull requests

- Add tests for behavior changes.
- Keep pane IDs opaque and fail closed rather than using the UI-focused pane.
- Preserve both Codex and Claude Code paths, or clearly mark an agent-specific
  feature.
- Do not commit `.env`, Telegram updates, logs, screenshots, pane transcripts,
  session IDs, or personal test phrases.
- Run Gitleaks before pushing.

The bot UI is Korean-first in the initial beta. Localization changes should
keep Korean behavior stable and add language-specific tests.
