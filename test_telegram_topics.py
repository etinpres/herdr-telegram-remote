from __future__ import annotations

import json

import telegram_topics as topics
from herdr_transport import PaneChoice


def _pane(pane_id: str, label: str) -> PaneChoice:
    return PaneChoice(pane_id, label, "codex", "idle", "w1", "w1:t1")


def test_topic_mapping_round_trip_and_private_permissions(tmp_path):
    path = tmp_path / "topics.json"
    topics.save_topics({
        "version": 1,
        "panes": {
            "w1:p4": {
                "thread_id": 404,
                "label": "Romance Chat",
                "topic_name": "w1:p4 · Romance Chat",
            }
        },
    }, path)

    assert topics.thread_for_pane("w1:p4", path) == 404
    assert topics.pane_for_thread(404, path) == "w1:p4"
    assert topics.pane_for_thread(999, path) == ""
    assert path.stat().st_mode & 0o777 == 0o600


def test_topics_available_for_forum_group(monkeypatch):
    monkeypatch.setattr(
        topics,
        "_api_call",
        lambda token, method, params: {
            "type": "supergroup",
            "is_forum": True,
        },
    )

    assert topics.topics_available("token", "-100123") is True


def test_topics_available_for_private_threaded_bot(monkeypatch):
    responses = {
        "getChat": {"type": "private"},
        "getMe": {"has_topics_enabled": True},
    }
    monkeypatch.setattr(
        topics,
        "_api_call",
        lambda token, method, params: responses[method],
    )

    assert topics.topics_available("token", "123") is True


def test_topics_unavailable_for_plain_private_chat(monkeypatch):
    responses = {
        "getChat": {"type": "private"},
        "getMe": {"has_topics_enabled": False},
    }
    monkeypatch.setattr(
        topics,
        "_api_call",
        lambda token, method, params: responses[method],
    )

    assert topics.topics_available("token", "123") is False


def test_sync_creates_missing_and_debounces_existing_rename(tmp_path, monkeypatch):
    path = tmp_path / "topics.json"
    path.write_text(json.dumps({
        "version": 1,
        "panes": {
            "w1:p1": {
                "thread_id": 101,
                "label": "old",
                "topic_name": "w1:p1 · old",
            }
        },
    }), encoding="utf-8")
    created = []
    renamed = []
    monkeypatch.setattr(
        topics,
        "create_topic",
        lambda token, chat_id, name: created.append((token, chat_id, name)) or 202,
    )
    monkeypatch.setattr(
        topics,
        "edit_topic",
        lambda token, chat_id, thread_id, name: renamed.append(
            (token, chat_id, thread_id, name)
        ),
    )

    changes = topics.sync_topics(
        "token",
        "chat",
        [_pane("w1:p1", "main"), _pane("w1:p2", "review")],
        path,
        now=1000,
    )

    assert changes == [("created", "w1:p2", 202)]
    assert created == [("token", "chat", "w1:p2 · review")]
    assert renamed == []
    assert topics.load_topics(path)["panes"]["w1:p1"]["pending_topic_name"] == (
        "w1:p1 · main"
    )

    changes = topics.sync_topics(
        "token",
        "chat",
        [_pane("w1:p1", "main"), _pane("w1:p2", "review")],
        path,
        now=1061,
    )

    assert changes == [("renamed", "w1:p1", 101)]
    assert renamed == [("token", "chat", 101, "w1:p1 · main")]
    assert topics.thread_for_pane("w1:p2", path) == 202


def test_sync_resets_debounce_when_volatile_label_changes(tmp_path, monkeypatch):
    path = tmp_path / "topics.json"
    topics.save_topics({
        "version": 1,
        "panes": {
            "w1:p8": {
                "thread_id": 808,
                "label": "Claude Code",
                "topic_name": "w1:p8 · Claude Code",
                "updated_at": 100,
            }
        },
    }, path)
    renamed = []
    monkeypatch.setattr(
        topics,
        "edit_topic",
        lambda *args: renamed.append(args),
    )

    topics.sync_topics(
        "token", "chat", [_pane("w1:p8", "Working A")], path, now=1000,
    )
    topics.sync_topics(
        "token", "chat", [_pane("w1:p8", "Working B")], path, now=1045,
    )
    topics.sync_topics(
        "token", "chat", [_pane("w1:p8", "Working B")], path, now=1090,
    )

    assert renamed == []

    topics.sync_topics(
        "token", "chat", [_pane("w1:p8", "Working B")], path, now=1106,
    )
    assert len(renamed) == 1


def test_sync_preserves_closed_pane_history(tmp_path, monkeypatch):
    path = tmp_path / "topics.json"
    topics.save_topics({
        "version": 1,
        "panes": {
            "w1:p9": {
                "thread_id": 909,
                "label": "closed",
                "topic_name": "w1:p9 · closed",
            }
        },
    }, path)
    monkeypatch.setattr(topics, "create_topic", lambda *_args: 101)

    topics.sync_topics("token", "chat", [_pane("w1:p1", "main")], path)

    assert topics.thread_for_pane("w1:p9", path) == 909
    assert topics.thread_for_pane("w1:p1", path) == 101


def test_sync_preserves_title_prefix_for_legacy_name_collision(tmp_path, monkeypatch):
    path = tmp_path / "topics.json"
    topics.save_topics({
        "version": 1,
        "panes": {
            "w1:p1": {
                "thread_id": 0,
                "title_prefix": "🟢 ",
            }
        },
    }, path)
    created = []
    monkeypatch.setattr(
        topics,
        "create_topic",
        lambda token, chat_id, name: created.append(name) or 303,
    )

    changes = topics.sync_topics(
        "token",
        "chat",
        [_pane("w1:p1", "herdr")],
        path,
    )

    assert changes == [("created", "w1:p1", 303)]
    assert created == ["🟢 w1:p1 · herdr"]
    entry = topics.load_topics(path)["panes"]["w1:p1"]
    assert entry["thread_id"] == 303
    assert entry["title_prefix"] == "🟢 "
    assert entry["topic_name"] == "🟢 w1:p1 · herdr"
