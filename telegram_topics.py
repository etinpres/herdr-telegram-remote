"""Telegram private-chat topic mapping for Herdr panes.

The poller is the only writer. Agent-side ``tg_notify.sh`` processes only read
the atomically replaced mapping file, so a pane-prefixed reply can be routed to
the same Telegram topic without coupling agents to the long-polling process.
"""
from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterable


BASE_DIR = Path(__file__).resolve().parent
TOPICS_FILE = BASE_DIR / "topics.json"
TOPIC_RENAME_STABLE_SECONDS = 60.0
TOPIC_RENAME_MIN_INTERVAL_SECONDS = 300.0


class TelegramTopicError(RuntimeError):
    """Telegram rejected a topic operation or returned an invalid response."""


def load_topics(path: Path = TOPICS_FILE) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return {"version": 1, "panes": {}}
    panes = data.get("panes")
    if not isinstance(panes, dict):
        panes = {}
    return {"version": 1, "panes": panes}


def save_topics(data: dict[str, Any], path: Path = TOPICS_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    tmp.chmod(0o600)
    os.replace(tmp, path)
    path.chmod(0o600)


def topic_name(pane_id: str, label: str) -> str:
    clean_label = " ".join(str(label or pane_id).split())
    name = f"{pane_id} · {clean_label}"
    return name[:128]


def topic_name_for_entry(pane_id: str, label: str,
                         entry: dict[str, Any]) -> str:
    """Build a pane topic name while preserving an optional UI prefix.

    A prefix lets a real pane topic remain visually distinct from Telegram's
    undeletable implicit legacy conversation, even when both describe p1.
    """
    prefix = str(entry.get("title_prefix") or "")
    return f"{prefix}{topic_name(pane_id, label)}"[:128]


def thread_for_pane(pane_id: str, path: Path = TOPICS_FILE) -> int | None:
    entry = load_topics(path)["panes"].get(str(pane_id)) or {}
    try:
        value = int(entry.get("thread_id"))
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def pane_for_thread(thread_id: int | str | None,
                    path: Path = TOPICS_FILE) -> str:
    try:
        wanted = int(thread_id or 0)
    except (TypeError, ValueError):
        return ""
    if wanted <= 0:
        return ""
    for pane_id, entry in load_topics(path)["panes"].items():
        try:
            current = int((entry or {}).get("thread_id"))
        except (TypeError, ValueError):
            continue
        if current == wanted:
            return str(pane_id)
    return ""


def _api_call(token: str, method: str, params: dict[str, Any]) -> Any:
    payload = urllib.parse.urlencode(params).encode("utf-8")
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=payload,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            data = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise TelegramTopicError(f"{method} 요청 실패: {exc}") from exc
    if not data.get("ok"):
        raise TelegramTopicError(
            f"{method} 거부됨: {data.get('description') or data}"
        )
    return data.get("result")


def create_topic(token: str, chat_id: str, name: str) -> int:
    result = _api_call(token, "createForumTopic", {
        "chat_id": chat_id,
        "name": name,
    })
    try:
        thread_id = int((result or {}).get("message_thread_id"))
    except (AttributeError, TypeError, ValueError) as exc:
        raise TelegramTopicError("createForumTopic 응답에 thread id가 없음") from exc
    if thread_id <= 0:
        raise TelegramTopicError("createForumTopic이 잘못된 thread id를 반환함")
    return thread_id


def edit_topic(token: str, chat_id: str, thread_id: int, name: str) -> None:
    _api_call(token, "editForumTopic", {
        "chat_id": chat_id,
        "message_thread_id": str(thread_id),
        "name": name,
    })


def topics_available(token: str, chat_id: str) -> bool:
    """Return whether the configured private chat or group supports topics."""
    chat = _api_call(token, "getChat", {"chat_id": chat_id}) or {}
    if chat.get("type") in {"group", "supergroup"}:
        return chat.get("is_forum") is True
    bot = _api_call(token, "getMe", {}) or {}
    return bot.get("has_topics_enabled") is True


def sync_topics(token: str, chat_id: str, panes: Iterable[Any],
                path: Path = TOPICS_FILE, *, now: float | None = None,
                rename_stable_seconds: float = TOPIC_RENAME_STABLE_SECONDS,
                rename_min_interval_seconds: float = (
                    TOPIC_RENAME_MIN_INTERVAL_SECONDS
                )) -> list[tuple[str, str, int]]:
    """Create missing pane topics and debounce label-derived topic renames.

    Returns ``(action, pane_id, thread_id)`` tuples for observable changes.
    Closed-pane mappings are preserved so their conversation history remains
    addressable and stale topic input can fail closed instead of being retargeted.
    """
    data = load_topics(path)
    mappings = data["panes"]
    changes: list[tuple[str, str, int]] = []
    changed = False
    current_time = time.time() if now is None else now

    for pane in panes:
        pane_id = str(getattr(pane, "pane_id", "") or "").strip()
        if not pane_id:
            continue
        label = str(getattr(pane, "label", pane_id) or pane_id)
        entry = mappings.get(pane_id) or {}
        name = topic_name_for_entry(pane_id, label, entry)
        try:
            thread_id = int(entry.get("thread_id"))
        except (TypeError, ValueError):
            thread_id = 0

        if thread_id <= 0:
            thread_id = create_topic(token, chat_id, name)
            entry.update({
                "thread_id": thread_id,
                "label": label,
                "topic_name": name,
                "updated_at": current_time,
            })
            mappings[pane_id] = entry
            changes.append(("created", pane_id, thread_id))
            changed = True
            save_topics(data, path)
            continue

        if entry.get("topic_name") == name:
            if "pending_topic_name" in entry or "pending_since" in entry:
                entry.pop("pending_topic_name", None)
                entry.pop("pending_since", None)
                mappings[pane_id] = entry
                changed = True
            continue

        if entry.get("pending_topic_name") != name:
            entry["pending_topic_name"] = name
            entry["pending_since"] = current_time
            mappings[pane_id] = entry
            changed = True
            continue

        pending_since = float(entry.get("pending_since") or current_time)
        updated_at = float(entry.get("updated_at") or 0.0)
        stable_long_enough = (
            current_time - pending_since >= max(0.0, rename_stable_seconds)
        )
        interval_elapsed = (
            current_time - updated_at >= max(0.0, rename_min_interval_seconds)
        )
        if stable_long_enough and interval_elapsed:
            edit_topic(token, chat_id, thread_id, name)
            entry.update({
                "label": label,
                "topic_name": name,
                "updated_at": current_time,
            })
            entry.pop("pending_topic_name", None)
            entry.pop("pending_since", None)
            mappings[pane_id] = entry
            changes.append(("renamed", pane_id, thread_id))
            changed = True

    if changed or not path.exists():
        save_topics(data, path)
    return changes
