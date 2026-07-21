from __future__ import annotations

import io
import json

import pytest

import tg_commands as tc
import tg_poll as poll
from herdr_transport import PaneChoice, PaneNotFound


def test_allow_any_requires_explicit_second_acknowledgement(monkeypatch):
    monkeypatch.setattr(poll, "log", lambda _message: None)

    with pytest.raises(SystemExit):
        poll.parse_allowed_ids({"ALLOW_ANY": "1"})

    assert poll.parse_allowed_ids({
        "ALLOW_ANY": "1",
        "I_UNDERSTAND_ALLOW_ANY": "1",
    }) == set()


def test_private_runtime_files_are_hardened(tmp_path):
    names = (
        ".env",
        "state.json",
        "inbox.jsonl",
        "outbound.jsonl",
        "briefings.jsonl",
        "topics.json",
        "pending.json",
        "poll.log",
        "launchd.out.log",
        "launchd.err.log",
        "systemd.out.log",
        "systemd.err.log",
    )
    for name in names:
        path = tmp_path / name
        path.write_text("private", encoding="utf-8")
        path.chmod(0o644)
    photos = tmp_path / "photos"
    photos.mkdir(mode=0o755)
    image = photos / "telegram.jpg"
    image.write_bytes(b"image")
    image.chmod(0o644)

    poll._harden_private_files(tmp_path)

    assert all((tmp_path / name).stat().st_mode & 0o777 == 0o600 for name in names)
    assert photos.stat().st_mode & 0o777 == 0o700
    assert image.stat().st_mode & 0o777 == 0o600


def test_download_photo_uses_collision_resistant_name_timeout_and_permissions(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr(poll, "BASE_DIR", tmp_path)
    monkeypatch.setattr(poll, "log", lambda _message: None)
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(timeout)
        if len(calls) % 2 == 1:
            payload = {"ok": True, "result": {"file_path": "photos/file.jpg"}}
            return io.BytesIO(json.dumps(payload).encode("utf-8"))
        return io.BytesIO(b"image-bytes")

    monkeypatch.setattr(poll.urllib.request, "urlopen", fake_urlopen)
    shared_prefix = "AgACAgUAAyEFAATtUp4Y"

    first = poll.download_photo("token", shared_prefix + "-first", "unique-a")
    second = poll.download_photo("token", shared_prefix + "-second", "unique-b")

    assert first != second
    assert (tmp_path / "photos" / first.rsplit("/", 1)[-1]).read_bytes() == b"image-bytes"
    assert (tmp_path / "photos" / second.rsplit("/", 1)[-1]).read_bytes() == b"image-bytes"
    assert calls == [10, poll.PHOTO_DOWNLOAD_TIMEOUT_S] * 2
    assert (tmp_path / "photos").stat().st_mode & 0o777 == 0o700
    assert all(
        path.stat().st_mode & 0o777 == 0o600
        for path in (tmp_path / "photos").iterdir()
    )


def test_download_photo_rejects_stream_over_local_size_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(poll, "BASE_DIR", tmp_path)
    messages = []
    monkeypatch.setattr(poll, "log", messages.append)
    responses = iter([
        io.BytesIO(json.dumps({
            "ok": True,
            "result": {"file_path": "photos/oversize.jpg"},
        }).encode("utf-8")),
        io.BytesIO(b"123456"),
    ])
    monkeypatch.setattr(
        poll.urllib.request,
        "urlopen",
        lambda _request, timeout: next(responses),
    )

    result = poll.download_photo("token", "file-id", max_bytes=5)

    assert result is None
    assert not list((tmp_path / "photos").glob("*.tmp"))
    assert not list((tmp_path / "photos").glob("telegram-*"))
    assert any("exceeds local limit" in message for message in messages)


def test_raw_slash_log_hides_arguments(monkeypatch):
    transport = FakeTransport()
    messages = []
    monkeypatch.setattr(poll, "log", messages.append)

    assert poll.send_raw_slash(
        transport,
        "w1:p1",
        "/config secret-token-value",
    )

    assert transport.sent[-1] == ("w1:p1", "/config secret-token-value")
    assert any("/config (arguments hidden)" in message for message in messages)
    assert all("secret-token-value" not in message for message in messages)


def test_save_state_is_atomic_and_private(tmp_path, monkeypatch):
    state_file = tmp_path / "state.json"
    monkeypatch.setattr(poll, "STATE_FILE", state_file)

    poll.save_state({"last_update_id": 42, "active_pane_id": "w1:p4"})

    assert json.loads(state_file.read_text(encoding="utf-8"))["last_update_id"] == 42
    assert state_file.stat().st_mode & 0o777 == 0o600
    assert not (tmp_path / "state.json.tmp").exists()


class FakeTransport:
    def __init__(self) -> None:
        self.sent = []
        self.visible = {}
        self.choices = [
            PaneChoice("w1:p1", "main", "codex", "idle", "w1", "w1:t1"),
            PaneChoice("w1:p2", "review", "claude", "blocked", "w1", "w1:t1"),
        ]

    def panes(self):
        return list(self.choices)

    def get_pane(self, pane_id):
        choice = next((p for p in self.choices if p.pane_id == pane_id), None)
        if not choice:
            raise PaneNotFound(pane_id)
        return {
            "pane_id": choice.pane_id,
            "label": choice.label,
            "agent_status": choice.status,
            "agent_session": {"agent": choice.agent},
        }

    def resolve_pane(self, selector):
        matches = [
            p for p in self.choices
            if p.pane_id == selector or p.label.casefold() == selector.casefold()
        ]
        if len(matches) != 1:
            raise PaneNotFound(selector)
        return matches[0]

    def send_prompt(self, pane_id, text):
        self.sent.append((pane_id, text))

    def read(self, pane_id, source="visible", lines=120):
        return self.visible.get(pane_id, "")


def test_pane_list_shows_all_panes_and_active_marker(monkeypatch):
    replies = []
    monkeypatch.setattr(
        poll,
        "tg_reply",
        lambda text, reply_markup=None: replies.append((text, reply_markup)),
    )
    state = {"last_update_id": 1, "active_pane_id": "w1:p2"}
    poll.handle_command_result(tc.dispatch("/panes"), FakeTransport(), state)
    text, markup = replies[0]
    assert "w1:p1 · main" in text
    assert "✅ w1:p2 · review" in text
    buttons = [row[0] for row in markup["inline_keyboard"]]
    assert [button["callback_data"] for button in buttons] == [
        "herdr:select:w1:p1",
        "herdr:select:w1:p2",
    ]


def test_callback_user_id_comes_from_callback_sender():
    update = {"callback_query": {"from": {"id": 12345}}}
    assert poll.user_id_of(update) == "12345"


def test_chat_id_reads_messages_and_callbacks():
    assert poll.chat_id_of({"message": {"chat": {"id": -100123}}}) == "-100123"
    assert poll.chat_id_of({
        "callback_query": {"message": {"chat": {"id": -100456}}},
    }) == "-100456"
    assert poll.chat_id_of({"message": {}}) == ""


def test_select_button_changes_default_and_acknowledges(monkeypatch):
    saved = []
    answers = []
    replies = []
    monkeypatch.setattr(poll, "save_state", lambda state: saved.append(dict(state)))
    monkeypatch.setattr(poll, "tg_reply", replies.append)
    monkeypatch.setattr(
        poll,
        "answer_callback_query",
        lambda token, callback_id, text, **kwargs: answers.append(
            (token, callback_id, text, kwargs)
        ),
    )
    state = {"last_update_id": 1, "active_pane_id": "w1:p1"}

    poll.handle_callback_query(
        {"id": "cb-1", "data": "herdr:select:w1:p2"},
        "token",
        FakeTransport(),
        state,
    )

    assert state["active_pane_id"] == "w1:p2"
    assert saved[-1]["active_pane_id"] == "w1:p2"
    assert answers[-1][0:2] == ("token", "cb-1")
    assert "w1:p2 · review" in answers[-1][2]
    assert "기본 pane 변경 완료" in replies[-1]
    assert "평문 메시지는 이 pane" in replies[-1]


def test_selecting_current_pane_leaves_persistent_confirmation(monkeypatch):
    replies = []
    monkeypatch.setattr(poll, "save_state", lambda state: None)
    monkeypatch.setattr(poll, "answer_callback_query", lambda *a, **k: None)
    monkeypatch.setattr(poll, "tg_reply", replies.append)
    state = {"last_update_id": 1, "active_pane_id": "w1:p1"}

    poll.handle_callback_query(
        {"id": "cb-current", "data": "herdr:select:w1:p1"},
        "token",
        FakeTransport(),
        state,
    )

    assert replies == ["✅ 이미 기본 pane으로 선택됨: w1:p1 · main"]


def test_screen_button_reads_target_without_changing_default(monkeypatch):
    screens = []
    monkeypatch.setattr(poll, "answer_callback_query", lambda *a, **k: None)
    monkeypatch.setattr(
        poll,
        "send_screen_text",
        lambda transport, pane_id, lines: screens.append((pane_id, lines)),
    )
    state = {"last_update_id": 1, "active_pane_id": "w1:p1"}

    poll.handle_callback_query(
        {"id": "cb-2", "data": "herdr:screen:w1:p2"},
        "token",
        FakeTransport(),
        state,
    )

    assert screens == [("w1:p2", tc.DEFAULT_TAIL_LINES)]
    assert state["active_pane_id"] == "w1:p1"


def test_closed_pane_button_fails_closed(monkeypatch):
    answers = []
    monkeypatch.setattr(
        poll,
        "answer_callback_query",
        lambda token, callback_id, text, **kwargs: answers.append((text, kwargs)),
    )
    state = {"last_update_id": 1, "active_pane_id": "w1:p1"}

    poll.handle_callback_query(
        {"id": "cb-3", "data": "herdr:select:w9:p9"},
        "token",
        FakeTransport(),
        state,
    )

    assert state["active_pane_id"] == "w1:p1"
    assert answers[-1][1]["show_alert"] is True


def test_completion_buttons_target_exact_pane():
    markup = poll._completion_keyboard("w1:p5")
    assert markup["inline_keyboard"][0][0]["callback_data"] == (
        "herdr:select:w1:p5"
    )
    assert markup["inline_keyboard"][0][1]["callback_data"] == (
        "herdr:screen:w1:p5"
    )


def test_use_selects_exact_label_and_persists(monkeypatch):
    replies = []
    saved = []
    monkeypatch.setattr(poll, "tg_reply", replies.append)
    monkeypatch.setattr(poll, "save_state", lambda state: saved.append(dict(state)))
    state = {"last_update_id": 1}
    poll.handle_command_result(tc.dispatch("/use review"), FakeTransport(), state)
    assert state["active_pane_id"] == "w1:p2"
    assert saved[-1]["active_pane_id"] == "w1:p2"
    assert "review" in replies[-1]


def test_at_routes_once_without_changing_default(monkeypatch):
    sent = []
    monkeypatch.setattr(
        poll, "inject_to_agent",
        lambda transport, pane_id, text: sent.append((pane_id, text)) or True,
    )
    state = {"last_update_id": 1, "active_pane_id": "w1:p1"}
    poll.handle_command_result(
        tc.dispatch("/at w1:p2 hello"), FakeTransport(), state,
    )
    assert sent == [("w1:p2", "hello")]
    assert state["active_pane_id"] == "w1:p1"


def test_topic_forced_pane_overrides_general_default(monkeypatch):
    sent = []
    monkeypatch.setattr(
        poll, "inject_to_agent",
        lambda transport, pane_id, text: sent.append((pane_id, text)) or True,
    )
    state = {"last_update_id": 1, "active_pane_id": "w1:p1"}

    poll.handle_command_result(
        tc.dispatch("topic message", target_pane_id="w1:p2"),
        FakeTransport(),
        state,
        forced_pane_id="w1:p2",
    )

    assert sent == [("w1:p2", "topic message")]
    assert state["active_pane_id"] == "w1:p1"


def test_interactive_slash_starts_screen_feedback(monkeypatch):
    started = []
    monkeypatch.setattr(poll, "send_raw_slash", lambda *_args: True)
    monkeypatch.setattr(
        poll,
        "start_interactive_screen_feedback",
        lambda transport, pane_id, **kwargs: started.append(
            (transport, pane_id, kwargs)
        ),
    )
    transport = FakeTransport()
    state = {"last_update_id": 1, "active_pane_id": "w1:p2"}

    poll.handle_command_result(tc.dispatch("/usage"), transport, state)

    assert started == [(
        transport,
        "w1:p2",
        {"baseline": ""},
    )]


def test_numeric_choice_starts_screen_feedback(monkeypatch):
    started = []
    monkeypatch.setattr(poll, "send_keys_seq", lambda *_args: True)
    monkeypatch.setattr(
        poll,
        "start_interactive_screen_feedback",
        lambda transport, pane_id, **kwargs: started.append(
            (transport, pane_id, kwargs)
        ),
    )
    transport = FakeTransport()
    state = {"last_update_id": 1, "active_pane_id": "w1:p2"}

    poll.handle_command_result(tc.dispatch("/1"), transport, state)

    assert started == [(
        transport,
        "w1:p2",
        {"baseline": ""},
    )]


def test_interactive_screen_worker_routes_compact_payload_to_pane_topic(monkeypatch):
    replies = []
    transport = FakeTransport()
    transport.visible["w1:p2"] = "old line\nnew result\n"
    monkeypatch.setattr(poll, "TOPICS_FILE", "topics.json")
    monkeypatch.setattr(
        poll,
        "thread_for_pane",
        lambda pane_id, path: 202 if pane_id == "w1:p2" else None,
    )
    monkeypatch.setattr(
        poll,
        "tg_reply",
        lambda text, reply_markup=None, **kwargs: replies.append(
            (text, reply_markup, kwargs)
        ) or True,
    )

    poll._interactive_screen_feedback_worker(
        transport,
        "w1:p2",
        baseline="old line\n",
        delay_s=0,
        lines=12,
    )

    text, markup, kwargs = replies[0]
    assert "new result" in text
    assert "old line" not in text
    assert markup["inline_keyboard"][0][0]["callback_data"] == (
        "herdr:screen:w1:p2"
    )
    assert kwargs == {"message_thread_id": 202}


def test_usage_menu_becomes_compact_card_with_choice_buttons():
    raw = """
Usage
View account usage or redeem an earned reset.
› 1. Show usage  View recent account token usage.
  2. Redeem usage limit reset  You have 2 usage limit resets available.
Press enter to confirm or esc to go back
"""

    text, markup = poll._interactive_feedback_payload("w1:p2", "", raw)

    assert "📊 w1:p2 Usage" in text
    assert "■" not in text
    buttons = markup["inline_keyboard"]
    assert buttons[0][0]["callback_data"] == "herdr:choice:1:w1:p2"
    assert buttons[0][1]["callback_data"] == "herdr:choice:2:w1:p2"
    assert buttons[1][0]["callback_data"] == "herdr:screen:w1:p2"


def test_usage_result_drops_heatmap_and_keeps_key_metrics():
    raw = """
/usage daily
 Token activity   last 12 months
 Lifetime 6.82B · Peak 1.65B · Streak 12d
 Longest task 2h 25m
 Su ■ ■ ■ ■ ■ ■ ■ ■ ■
 Mo ■ ■ ■ ■ ■ ■ ■ ■ ■
 Less ■ ■ ■ ■ ■ More
 daily · weekly · cumulative
› Improve documentation in @filename
"""

    text, markup = poll._interactive_feedback_payload("w1:p2", "", raw)

    assert "Token activity · last 12 months" in text
    assert "Lifetime 6.82B · Peak 1.65B · Streak 12d" in text
    assert "Longest task 2h 25m" in text
    assert "보기: daily" in text
    assert "■" not in text
    assert "Improve documentation" not in text
    assert markup["inline_keyboard"][0][0]["callback_data"] == (
        "herdr:screen:w1:p2"
    )


def test_status_result_becomes_compact_card_and_joins_wrapped_resets():
    raw = """
/status
╭─────────────────────────╮
│ >_ OpenAI Codex (v0.144.6) │
│ Model: gpt-5.6-sol (reasoning) │
│ Directory: ~ │
│ Permissions: Full Access │
│ Agents.md: .codex/AGENTS.md │
│ Account: private@example.com │
│ Thread name: 각종 질문 │
│ Collaboration mode: Default │
│ Session: 019f-private-session-id │
│ Context window: 56% left (120K used / │
│ 272K) │
│ Weekly limit: 27% left │
│ (resets 12:24 on │
│ 25 Jul) │
│ GPT-5.3-Codex-Spark Weekly limit: 100% left │
│ (resets 16:14 on │
│ 27 Jul) │
│ Warning: limits may be stale - │
╰─────────────────────────╯
› Improve documentation in @filename
"""

    text, markup = poll._interactive_feedback_payload("w1:p2", "", raw)

    assert text == (
        "🩺 w1:p2 Status\n\n"
        "Codex v0.144.6 · gpt-5.6-sol\n\n"
        "Thread: 각종 질문\n\n"
        "Directory: ~ · Permissions: Full Access\n\n"
        "Context: 56% left · 120K used\n\n"
        "Weekly: 27% left · resets 12:24 on 25 Jul\n\n"
        "Spark weekly: 100% left · resets 16:14 on 27 Jul\n\n"
        "⚠️ limits may be stale"
    )
    assert "Account" not in text
    assert "Session" not in text
    assert "│" not in text
    assert "Improve documentation" not in text
    assert markup["inline_keyboard"][0][0]["callback_data"] == (
        "herdr:screen:w1:p2"
    )


def test_generic_interactive_feedback_is_delta_limited():
    baseline = "same\nold value\n"
    current = "same\nnew value\n" + "\n".join(
        f"added {index}" for index in range(20)
    )

    text, _markup = poll._interactive_feedback_payload(
        "w1:p2",
        baseline,
        current,
        max_lines=8,
    )

    assert "same" not in text
    assert "added 19" in text
    assert len(text.splitlines()) <= 10


def test_usage_choice_button_sends_key_and_starts_compact_feedback(monkeypatch):
    answers = []
    sent = []
    started = []
    transport = FakeTransport()
    transport.visible["w1:p2"] = "Usage menu"
    monkeypatch.setattr(
        poll,
        "answer_callback_query",
        lambda token, callback_id, text, **kwargs: answers.append(
            (token, callback_id, text, kwargs)
        ),
    )
    monkeypatch.setattr(
        poll,
        "send_keys_seq",
        lambda transport, pane_id, keys: sent.append((pane_id, keys)) or True,
    )
    monkeypatch.setattr(
        poll,
        "start_interactive_screen_feedback",
        lambda transport, pane_id, **kwargs: started.append((pane_id, kwargs)),
    )

    poll.handle_callback_query(
        {"id": "cb-usage", "data": "herdr:choice:1:w1:p2"},
        "token",
        transport,
        {"active_pane_id": "w1:p1"},
    )

    assert sent == [("w1:p2", ("1", "Enter"))]
    assert started == [("w1:p2", {"baseline": "Usage menu"})]
    assert "1번 선택 전달" in answers[-1][2]


def test_where_inside_topic_reports_topic_pane(monkeypatch):
    replies = []
    monkeypatch.setattr(poll, "tg_reply", replies.append)
    state = {"last_update_id": 1, "active_pane_id": "w1:p1"}

    poll.handle_command_result(
        tc.dispatch("/where"),
        FakeTransport(),
        state,
        forced_pane_id="w1:p2",
    )

    assert "w1:p2 · review" in replies[-1]


def test_message_thread_id_reads_messages_and_callbacks():
    assert poll._message_thread_id({
        "message": {"message_thread_id": 404},
    }) == 404
    assert poll._message_thread_id({
        "callback_query": {"message": {"message_thread_id": 505}},
    }) == 505
    assert poll._message_thread_id({"message": {}}) is None


def test_topicless_general_message_resolves_sentinel_mapping(tmp_path, monkeypatch):
    monkeypatch.setattr(poll, "TOPICS_FILE", tmp_path / "topics.json")
    (tmp_path / "topics.json").write_text(
        json.dumps({
            "version": 1,
            "panes": {
                "w1:p1": {"thread_id": 1, "label": "herdr"},
            },
        }),
        encoding="utf-8",
    )

    assert poll._pane_for_message_thread(None) == "w1:p1"
    assert poll._pane_for_message_thread(1) == "w1:p1"
    assert poll._pane_for_message_thread(404) == ""


def test_tg_reply_routes_pane_prefix_to_topic(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(poll, "TOPICS_FILE", tmp_path / "topics.json")
    monkeypatch.setattr(poll, "thread_for_pane", lambda pane_id, path: 404)
    monkeypatch.setattr(
        poll.subprocess,
        "run",
        lambda args, **kwargs: calls.append((args, kwargs)),
    )

    assert poll.tg_reply("[w1:p4 · Romance Chat]\n\n완료") is True

    assert "--thread_id" in calls[0][0]
    assert calls[0][0][calls[0][0].index("--thread_id") + 1] == "404"


def test_injected_prompt_contains_only_metadata_and_user_text():
    transport = FakeTransport()
    with poll._BRIEFING_LOCK:
        poll._BRIEFING_PENDING.clear()

    assert poll.inject_to_agent(transport, "w1:p1", "테스트 메시지") is True
    assert transport.sent == [
        (
            "w1:p1",
            "[텔레그램 수신 메시지][Herdr pane w1:p1 · main] 테스트 메시지",
        )
    ]
    prompt = transport.sent[0][1]
    assert "tg_notify.sh" not in prompt
    assert "이 턴의 최종 답변" not in prompt
    with poll._BRIEFING_LOCK:
        pending = poll._BRIEFING_PENDING.pop("w1:p1")
    assert pending.label == "main"


def test_injection_does_not_schedule_fallback_for_already_working_pane():
    transport = FakeTransport()
    transport.choices[0] = PaneChoice(
        "w1:p1", "main", "codex", "working", "w1", "w1:t1"
    )
    with poll._BRIEFING_LOCK:
        poll._BRIEFING_PENDING.clear()

    assert poll.inject_to_agent(transport, "w1:p1", "추가 지시") is True

    with poll._BRIEFING_LOCK:
        assert "w1:p1" not in poll._BRIEFING_PENDING


def test_unknown_status_working_footer_does_not_schedule_fallback():
    transport = FakeTransport()
    transport.choices[0] = PaneChoice(
        "w1:p1", "main", "codex", "unknown", "w1", "w1:t1"
    )
    transport.visible["w1:p1"] = "• Working (7m 12s • esc to interrupt)"
    with poll._BRIEFING_LOCK:
        poll._BRIEFING_PENDING.clear()

    assert poll.inject_to_agent(transport, "w1:p1", "추가 지시") is True

    with poll._BRIEFING_LOCK:
        assert "w1:p1" not in poll._BRIEFING_PENDING


def test_confirm_stays_bound_to_original_pane(tmp_path, monkeypatch):
    monkeypatch.setattr(tc, "PENDING_FILE", tmp_path / "pending.json")
    sent = []
    monkeypatch.setattr(
        poll, "send_raw_slash",
        lambda transport, pane_id, text: sent.append((pane_id, text)) or True,
    )
    monkeypatch.setattr(poll, "tg_reply", lambda text: None)
    t = 1_700_000_000.0
    request = tc.dispatch("/clear", now=t, target_pane_id="w1:p1")
    state = {"last_update_id": 1, "active_pane_id": "w1:p2"}
    confirmed = tc.dispatch(f"/confirm {request.pending_token}", now=t + 1)
    poll.handle_command_result(confirmed, FakeTransport(), state)
    assert sent == [("w1:p1", "/clear")]


def test_rejected_restart_does_not_emit_outer_success(monkeypatch):
    class RunningTransport(FakeTransport):
        def process_info(self, pane_id):
            return {
                "foreground_processes": [{"name": "codex", "argv0": "codex"}],
            }

    replies = []
    monkeypatch.setattr(poll, "tg_reply", replies.append)
    monkeypatch.setattr(poll, "log", lambda _message: None)
    result = tc.CommandResult(
        action="restart_agent",
        payload="codex",
        reply_text="✅ 위험 옵션으로 Claude Code 재기동",
    )

    poll.handle_command_result(
        result,
        RunningTransport(),
        {"last_update_id": 1, "active_pane_id": "w1:p1"},
    )

    assert len(replies) == 1
    assert replies[0].startswith("❌")
    assert not any(reply.startswith("✅") for reply in replies)


def test_closed_active_pane_does_not_fall_back_to_another():
    state = {"last_update_id": 1, "active_pane_id": "w9:p9"}
    assert poll._active_pane_id(state, FakeTransport()) == ""


def test_unknown_agent_status_uses_codex_working_footer():
    pane = """
• Ran a long test
• Working (12m 14s • esc to interrupt)

› Run /review on my current changes
"""
    assert poll._pane_is_working("unknown", pane) is True
    assert poll._working_elapsed_seconds(pane) == 12 * 60 + 14
    assert poll._pane_is_working("unknown", "─ Worked for 12m 14s ─\n› ") is False


def test_work_completion_waits_for_settle_and_keeps_elapsed_hint():
    state = poll._PaneWorkState()
    working_pane = "• Working (2m 10s • esc to interrupt)"

    assert poll._update_work_state(
        state,
        working_now=True,
        blocked_now=False,
        pane=working_pane,
        now=1_000.0,
    ) is None
    assert poll._update_work_state(
        state,
        working_now=False,
        blocked_now=False,
        pane="─ Worked for 2m 10s ─",
        now=1_003.0,
    ) is None
    completion = poll._update_work_state(
        state,
        working_now=False,
        blocked_now=False,
        pane="─ Worked for 2m 10s ─",
        now=1_009.0,
    )

    assert completion == 139.0


def test_blocked_prompt_is_not_treated_as_completion():
    state = poll._PaneWorkState(working=True, started_at=100.0)

    assert poll._update_work_state(
        state,
        working_now=False,
        blocked_now=True,
        pane="❓ Allow command?\n❯ 1. Yes",
        now=200.0,
        settle_s=0,
    ) is None
    assert state.working is True


def test_outbound_marker_suppresses_only_matching_delivered_reply(tmp_path):
    path = tmp_path / "outbound.jsonl"
    path.write_text(
        '{"timestamp": 100.0, "pane_id": "w1:p4"}\n'
        '{"timestamp": 120.0, "pane_id": "w1:p5"}\n',
        encoding="utf-8",
    )

    assert poll._outbound_sent_since("w1:p5", 110.0, path) is True
    assert poll._outbound_sent_since("w1:p4", 110.0, path) is False
    assert poll._outbound_sent_since("w1:p4", 90.0, path) is True


def test_outbound_marker_checks_rotated_generation(tmp_path):
    path = tmp_path / "outbound.jsonl"
    path.write_text(
        json.dumps({"timestamp": 130.0, "pane_id": "w1:p5"}) + "\n",
        encoding="utf-8",
    )
    path.with_suffix(".jsonl.1").write_text(
        json.dumps({"timestamp": 120.0, "pane_id": "w1:p4"}) + "\n",
        encoding="utf-8",
    )

    assert poll._outbound_sent_since("w1:p4", 110.0, path) is True


def _install_pending_briefing(*, injected_epoch=100.0, injected_monotonic=10.0):
    pending = poll._PendingBriefing(
        label="Smartstore Company",
        injected_epoch=injected_epoch,
        injected_monotonic=injected_monotonic,
    )
    with poll._BRIEFING_LOCK:
        poll._BRIEFING_PENDING.clear()
        poll._BRIEFING_PENDING["w1:p5"] = pending
    return pending


def test_briefing_fallback_sends_only_after_working_delay(tmp_path, monkeypatch):
    pending = _install_pending_briefing()
    replies = []
    monkeypatch.setattr(poll, "log", lambda _message: None)
    monkeypatch.setattr(
        poll,
        "tg_reply",
        lambda text, reply_markup=None, *, briefing=False: (
            replies.append((text, reply_markup, briefing)) or True
        ),
    )
    briefing_path = tmp_path / "briefings.jsonl"
    outbound_path = tmp_path / "outbound.jsonl"

    assert poll._process_briefing_fallback(
        "w1:p5",
        working_now=True,
        now_monotonic=20.0,
        delay_s=30.0,
        briefing_path=briefing_path,
        outbound_path=outbound_path,
    ) is None
    assert pending.working_since == 20.0
    assert poll._process_briefing_fallback(
        "w1:p5",
        working_now=True,
        now_monotonic=49.9,
        delay_s=30.0,
        briefing_path=briefing_path,
        outbound_path=outbound_path,
    ) is None
    assert replies == []

    assert poll._process_briefing_fallback(
        "w1:p5",
        working_now=True,
        now_monotonic=50.0,
        delay_s=30.0,
        briefing_path=briefing_path,
        outbound_path=outbound_path,
    ) == "sent"
    text, markup, briefing = replies[0]
    assert text.startswith("[w1:p5 · Smartstore Company]\n\n")
    assert "작업을 진행 중" in text
    assert markup is None
    assert briefing is True
    with poll._BRIEFING_LOCK:
        assert "w1:p5" not in poll._BRIEFING_PENDING


def test_real_briefing_marker_cancels_fallback(tmp_path, monkeypatch):
    _install_pending_briefing(injected_epoch=100.0)
    briefing_path = tmp_path / "briefings.jsonl"
    briefing_path.write_text(
        '{"timestamp": 101.0, "pane_id": "w1:p5"}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        poll,
        "tg_reply",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("no reply")),
    )

    assert poll._process_briefing_fallback(
        "w1:p5",
        working_now=True,
        now_monotonic=50.0,
        delay_s=30.0,
        briefing_path=briefing_path,
        outbound_path=tmp_path / "outbound.jsonl",
    ) == "acknowledged"


def test_fast_final_reply_cancels_fallback(tmp_path, monkeypatch):
    _install_pending_briefing(injected_epoch=100.0)
    outbound_path = tmp_path / "outbound.jsonl"
    outbound_path.write_text(
        '{"timestamp": 101.0, "pane_id": "w1:p5"}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        poll,
        "tg_reply",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("no reply")),
    )

    assert poll._process_briefing_fallback(
        "w1:p5",
        working_now=False,
        now_monotonic=20.0,
        delay_s=30.0,
        briefing_path=tmp_path / "briefings.jsonl",
        outbound_path=outbound_path,
    ) == "acknowledged"


def test_short_work_clears_pending_without_fallback(tmp_path, monkeypatch):
    _install_pending_briefing()
    monkeypatch.setattr(
        poll,
        "tg_reply",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("no reply")),
    )
    paths = {
        "briefing_path": tmp_path / "briefings.jsonl",
        "outbound_path": tmp_path / "outbound.jsonl",
    }
    assert poll._process_briefing_fallback(
        "w1:p5", working_now=True, now_monotonic=20.0, delay_s=30.0, **paths
    ) is None
    assert poll._process_briefing_fallback(
        "w1:p5", working_now=False, now_monotonic=25.0, delay_s=30.0, **paths
    ) == "cleared"


def test_completion_preview_extracts_final_answer_without_tool_log():
    raw = """
• Ran node --test
  └ 126 tests passed

• 콜드스타트 문제를 수정했고 관련 테스트 126개가 모두 통과했어.
  새 승인 카드를 확인해줘.

─ Worked for 8m 03s ─

›
"""
    assert poll._completion_preview(raw) == (
        "콜드스타트 문제를 수정했고 관련 테스트 126개가 모두 통과했어.\n"
        "  새 승인 카드를 확인해줘."
    )
