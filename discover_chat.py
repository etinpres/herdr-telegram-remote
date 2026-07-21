#!/usr/bin/env python3
"""List recent Telegram chat and sender IDs without printing message bodies."""
from __future__ import annotations

import argparse
import json
import urllib.parse
import urllib.request
import urllib.error
from pathlib import Path

from doctor import load_env


BASE_DIR = Path(__file__).resolve().parent


def fetch_updates(token: str) -> list[dict]:
    query = urllib.parse.urlencode({"timeout": "0", "limit": "100"})
    url = f"https://api.telegram.org/bot{token}/getUpdates?{query}"
    try:
        with urllib.request.urlopen(url, timeout=15) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 409:
            raise SystemExit(
                "Telegram getUpdates 409: tg_poll daemon is already running.\n"
                "Stop it before discovery, then start it again afterward.\n"
                "macOS: launchctl bootout gui/$(id -u)/com.$(whoami).tg-poll\n"
                "Linux: systemctl --user stop tg-poll"
            ) from None
        raise
    if not data.get("ok"):
        raise SystemExit(data.get("description") or "Telegram getUpdates failed")
    return data.get("result") or []


def summarize_updates(updates: list[dict]) -> list[tuple[str, str, str, str]]:
    rows: set[tuple[str, str, str, str]] = set()
    for update in updates:
        message = update.get("message") or update.get("edited_message") or {}
        callback = update.get("callback_query") or {}
        if callback:
            message = callback.get("message") or message
        chat = message.get("chat") or {}
        sender = callback.get("from") or message.get("from") or {}
        chat_id = str(chat.get("id") or "")
        sender_id = str(sender.get("id") or "")
        if not chat_id:
            continue
        title = str(
            chat.get("title")
            or chat.get("username")
            or chat.get("first_name")
            or "(untitled)"
        )
        rows.add((chat_id, str(chat.get("type") or "unknown"), title, sender_id))
    return sorted(rows)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", type=Path, default=BASE_DIR / ".env")
    args = parser.parse_args()
    if not args.env_file.exists():
        raise SystemExit(f"missing environment file: {args.env_file}")
    token = load_env(args.env_file).get("TELEGRAM_BOT_TOKEN", "")
    if not token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is missing")
    rows = summarize_updates(fetch_updates(token))
    if not rows:
        print("No recent updates. Send a message to the bot or forum group, then retry.")
        return 1
    print("chat_id\ttype\ttitle\tsender_user_id")
    for row in rows:
        print("\t".join(row))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
