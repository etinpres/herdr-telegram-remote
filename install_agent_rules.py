#!/usr/bin/env python3
"""Install or remove the managed agent rule used by Herdr Telegram Remote."""
from __future__ import annotations

import argparse
import os
import shutil
import time
from pathlib import Path


START_MARKER = "<!-- HERDR_TELEGRAM_REMOTE_START -->"
END_MARKER = "<!-- HERDR_TELEGRAM_REMOTE_END -->"


def _managed_span(text: str) -> tuple[int, int] | None:
    start = text.find(START_MARKER)
    end = text.find(END_MARKER)
    if start < 0 and end < 0:
        return None
    if start < 0 or end < 0 or end < start:
        raise ValueError("managed rule markers are incomplete or out of order")
    end += len(END_MARKER)
    return start, end


def render_rule(template: str, notify_path: Path) -> str:
    resolved = notify_path.expanduser().resolve()
    return template.replace("__TG_NOTIFY_PATH__", str(resolved)).strip()


def install_rule(target: Path, rule: str, *, backup: bool = True) -> bool:
    target = target.expanduser()
    existing = target.read_text(encoding="utf-8") if target.exists() else ""
    span = _managed_span(existing)
    if span is not None:
        updated = existing[:span[0]].rstrip() + "\n\n" + rule + "\n"
        updated += existing[span[1]:].lstrip("\n")
    else:
        prefix = existing.rstrip()
        updated = f"{prefix}\n\n{rule}\n" if prefix else f"{rule}\n"
    if updated == existing:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    if backup and target.exists() and span is None:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup_path = target.with_name(f"{target.name}.herdr-tg-backup-{stamp}")
        shutil.copy2(target, backup_path)
        backup_path.chmod(0o600)
    temp = target.with_name(f".{target.name}.herdr-tg.tmp")
    temp.write_text(updated, encoding="utf-8")
    temp.chmod(0o600)
    os.replace(temp, target)
    target.chmod(0o600)
    return True


def remove_rule(target: Path) -> bool:
    target = target.expanduser()
    if not target.exists():
        return False
    existing = target.read_text(encoding="utf-8")
    span = _managed_span(existing)
    if span is None:
        return False
    updated = (
        existing[:span[0]].rstrip()
        + "\n\n"
        + existing[span[1]:].lstrip("\n")
    )
    updated = updated.rstrip() + ("\n" if updated.strip() else "")
    temp = target.with_name(f".{target.name}.herdr-tg.tmp")
    temp.write_text(updated, encoding="utf-8")
    temp.chmod(0o600)
    os.replace(temp, target)
    target.chmod(0o600)
    return True


def default_targets() -> dict[str, Path]:
    home = Path.home()
    codex_home = Path(os.environ.get("CODEX_HOME", home / ".codex"))
    claude_home = Path(os.environ.get("CLAUDE_CONFIG_DIR", home / ".claude"))
    return {
        "codex": codex_home / "AGENTS.md",
        "claude": claude_home / "CLAUDE.md",
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("install", "uninstall", "check"))
    parser.add_argument("--agents", choices=("both", "codex", "claude"), default="both")
    parser.add_argument("--notify-path", type=Path)
    parser.add_argument("--template", type=Path, required=True)
    parser.add_argument("--codex-path", type=Path)
    parser.add_argument("--claude-path", type=Path)
    parser.add_argument("--no-backup", action="store_true")
    args = parser.parse_args()

    targets = default_targets()
    if args.codex_path:
        targets["codex"] = args.codex_path
    if args.claude_path:
        targets["claude"] = args.claude_path
    selected = ("codex", "claude") if args.agents == "both" else (args.agents,)

    template = args.template.read_text(encoding="utf-8")
    if args.action == "install":
        if args.notify_path is None:
            parser.error("--notify-path is required for install")
        rule = render_rule(template, args.notify_path)
        for agent in selected:
            changed = install_rule(
                targets[agent], rule, backup=not args.no_backup
            )
            print(f"{agent}: {'installed' if changed else 'current'} ({targets[agent]})")
        return 0

    if args.action == "uninstall":
        for agent in selected:
            changed = remove_rule(targets[agent])
            print(f"{agent}: {'removed' if changed else 'not installed'} ({targets[agent]})")
        return 0

    failed = False
    for agent in selected:
        target = targets[agent]
        try:
            text = target.read_text(encoding="utf-8")
            current = _managed_span(text) is not None
        except (OSError, ValueError):
            current = False
        print(f"{agent}: {'current' if current else 'missing'} ({target})")
        failed = failed or not current
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
