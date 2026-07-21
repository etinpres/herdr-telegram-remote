"""Unit tests for tg_commands dispatch.

Run:  python3 -m pytest test_tg_commands.py -v
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tg_commands as tc
from tg_commands import dispatch


# --- Task 1: fallback baseline ---

def test_empty_text_falls_back():
    r = dispatch("")
    assert r.action == "fallback_prefix"


def test_plain_text_falls_back():
    r = dispatch("hello there")
    assert r.action == "fallback_prefix"
    assert r.payload == "hello there"


# --- Task 2: raw slash passthrough ---

def test_compact_is_raw_inject():
    r = dispatch("/compact")
    assert r.action == "raw_inject"
    assert r.payload == "/compact"
    # /compact is long-running → dispatcher tags it for background watcher
    assert r.metadata.get("watch") == "compact"


def test_fast_has_no_watcher():
    r = dispatch("/fast")
    assert r.action == "raw_inject"
    # non-compact raw_slash shouldn't trigger the watcher
    assert r.metadata.get("watch") is None
    assert r.metadata.get("screen_feedback") is True


def test_fast_is_raw_inject():
    r = dispatch("/fast")
    assert r.action == "raw_inject"


def test_model_with_arg_is_raw_inject():
    r = dispatch("/model claude-sonnet-4-6")
    assert r.action == "raw_inject"
    assert r.payload == "/model claude-sonnet-4-6"


def test_skill_slash_is_raw_inject():
    r = dispatch("/recap")
    assert r.action == "raw_inject"
    assert r.metadata.get("screen_feedback") is None


def test_usage_requests_automatic_screen_feedback():
    r = dispatch("/usage")
    assert r.action == "raw_inject"
    assert r.payload == "/usage"
    assert r.metadata.get("screen_feedback") is True


def test_skill_slash_with_args():
    r = dispatch("/qa taxi-ledger")
    assert r.action == "raw_inject"
    assert r.payload == "/qa taxi-ledger"


def test_unknown_slash_is_injected_raw():
    # Unknown but well-formed slashes pass through — Claude Code TUI handles them.
    r = dispatch("/totallyunknownxyz foo")
    assert r.action == "raw_inject"
    assert r.payload == "/totallyunknownxyz foo"


def test_digit_slash_maps_to_key_event_not_raw_inject():
    # /N must go through key_inject, NOT raw_inject with "/N" text.
    # Otherwise modal prompts dismiss with the default option.
    for n in range(10):
        r = dispatch(f"/{n}")
        assert r.action == "key_inject", f"/{n} should be key_inject, got {r.action}"
        assert r.keys == (str(n), "Enter"), f"/{n} keys were {r.keys}"
        assert r.metadata.get("screen_feedback") is True


def test_plugin_namespaced_slash_injected_raw():
    # plugin:skill form (e.g. /superpowers:write-plan) must pass through.
    r = dispatch("/superpowers:write-plan")
    assert r.action == "raw_inject"
    assert r.payload == "/superpowers:write-plan"


def test_plugin_namespaced_slash_with_args():
    r = dispatch("/vercel-plugin:deploy prod")
    assert r.action == "raw_inject"
    assert r.payload == "/vercel-plugin:deploy prod"


def test_malformed_slash_falls_back():
    # Spaces/weird chars in the command itself → fallback_prefix.
    r = dispatch("/ hello world")
    assert r.action == "fallback_prefix"


# --- Task 3: key sequence injection ---

def test_cancel_maps_to_ctrl_c():
    r = dispatch("/cancel")
    assert r.action == "key_inject"
    assert r.keys == ("C-c",)


def test_esc_maps_to_escape():
    r = dispatch("/esc")
    assert r.action == "key_inject"
    assert r.keys == ("Escape",)


def test_yes_is_choice_one_then_enter():
    r = dispatch("/yes")
    assert r.action == "key_inject"
    assert r.keys == ("1", "Enter")


def test_no_is_choice_two_then_enter():
    r = dispatch("/no")
    assert r.keys == ("2", "Enter")


def test_arrow_up():
    r = dispatch("/up")
    assert r.keys == ("Up",)
    assert r.metadata.get("screen_feedback") is None


def test_tab():
    r = dispatch("/tab")
    assert r.keys == ("Tab",)


# --- Task 4: screen capture ---

def test_screen_default_lines():
    r = dispatch("/screen")
    assert r.action == "screen_text"
    assert r.payload == "50"


def test_tail_with_count():
    r = dispatch("/tail 200")
    assert r.action == "screen_text"
    assert r.payload == "200"


def test_tail_default_when_no_arg():
    r = dispatch("/tail")
    assert r.action == "screen_text"
    assert r.payload == "50"


def test_tail_invalid_arg_defaults():
    r = dispatch("/tail banana")
    assert r.action == "screen_text"
    assert r.payload == "50"


def test_tail_clamps_negative():
    r = dispatch("/tail -1")
    assert r.action == "screen_text"
    assert r.payload == "50"  # negative is invalid, falls back to default


def test_tail_clamps_too_large():
    r = dispatch("/tail 99999")
    assert r.action == "screen_text"
    assert int(r.payload) <= 500


def test_screenshot():
    r = dispatch("/screenshot")
    assert r.action == "screen_png"


# --- Task 5: dangerous-command confirmation ---

def test_confirm_with_no_pending_shows_error(tmp_path, monkeypatch):
    monkeypatch.setattr(tc, "PENDING_FILE", tmp_path / "pending.json")
    r = dispatch("/confirm")
    assert r.action == "status_reply"
    assert "pending" in r.reply_text.lower() or "없" in r.reply_text


def test_confirm_without_token_auto_selects_latest(tmp_path, monkeypatch):
    monkeypatch.setattr(tc, "PENDING_FILE", tmp_path / "pending.json")
    t = 1_700_000_000.0
    dispatch("/clear", now=t, target_pane_id="w1:p1")
    r = dispatch("/confirm", now=t + 5)
    assert r.action == "raw_inject"
    assert r.payload == "/clear"


def test_quit_requires_confirmation(tmp_path, monkeypatch):
    monkeypatch.setattr(tc, "PENDING_FILE", tmp_path / "pending.json")
    r = dispatch("/quit", now=1_700_000_000.0, target_pane_id="w1:p1")
    assert r.action == "confirm_required"
    assert r.pending_token.startswith("quit-")


def test_quit_confirm_emits_double_ctrl_c(tmp_path, monkeypatch):
    monkeypatch.setattr(tc, "PENDING_FILE", tmp_path / "pending.json")
    t = 1_700_000_000.0
    dispatch("/quit", now=t, target_pane_id="w1:p1")
    r = dispatch("/confirm", now=t + 5)
    assert r.action == "key_inject"
    assert r.keys[0] == "C-c"
    assert r.keys[-1] == "C-c"
    assert any(k.startswith("sleep:") for k in r.keys)


def test_exit_requires_same_confirmation_as_quit(tmp_path, monkeypatch):
    monkeypatch.setattr(tc, "PENDING_FILE", tmp_path / "pending.json")
    t = 1_700_000_000.0
    requested = dispatch("/exit", now=t, target_pane_id="w1:p1")
    assert requested.action == "confirm_required"

    confirmed = dispatch("/confirm", now=t + 1)
    assert confirmed.action == "key_inject"
    assert confirmed.keys == tc.DANGEROUS_KEY_SEQS["/exit"]


def test_logout_requires_confirmation_before_raw_injection(tmp_path, monkeypatch):
    monkeypatch.setattr(tc, "PENDING_FILE", tmp_path / "pending.json")
    t = 1_700_000_000.0
    requested = dispatch("/logout", now=t, target_pane_id="w1:p1")
    assert requested.action == "confirm_required"

    confirmed = dispatch("/confirm", now=t + 1)
    assert confirmed.action == "raw_inject"
    assert confirmed.payload == "/logout"


def test_restart_default_uses_claude():
    r = dispatch("/restart")
    assert r.action == "restart_agent"
    assert r.payload == ""


def test_restart_x_requires_confirmation_and_keeps_target(tmp_path, monkeypatch):
    monkeypatch.setattr(tc, "PENDING_FILE", tmp_path / "pending.json")
    first = dispatch("/restart x", now=100, target_pane_id="w1:p4")
    assert first.action == "confirm_required"
    assert first.pending_token.startswith("restart-x-")

    confirmed = dispatch(f"/confirm {first.pending_token}", now=101)
    assert confirmed.action == "restart_agent"
    assert confirmed.payload == "claude_bypass"
    assert confirmed.metadata["target_pane_id"] == "w1:p4"


def test_restart_unknown_arg_falls_back_to_claude():
    r = dispatch("/restart bogus")
    assert r.action == "status_reply"


def test_restart_codex_is_supported():
    r = dispatch("/restart codex")
    assert r.action == "restart_agent"
    assert r.payload == "codex"


def test_clear_requires_confirmation(tmp_path, monkeypatch):
    monkeypatch.setattr(tc, "PENDING_FILE", tmp_path / "pending.json")
    r = dispatch("/clear", now=1_700_000_000.0, target_pane_id="w1:p4")
    assert r.action == "confirm_required"
    assert r.pending_token.startswith("clear-")
    assert "/confirm" in r.reply_text


def test_confirm_with_valid_token_executes(tmp_path, monkeypatch):
    monkeypatch.setattr(tc, "PENDING_FILE", tmp_path / "pending.json")
    t = 1_700_000_000.0
    r1 = dispatch("/clear", now=t, target_pane_id="w1:p4")
    r2 = dispatch(f"/confirm {r1.pending_token}", now=t + 5)
    assert r2.action == "raw_inject"
    assert r2.payload == "/clear"
    assert r2.metadata["target_pane_id"] == "w1:p4"


def test_confirm_with_unknown_token_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(tc, "PENDING_FILE", tmp_path / "pending.json")
    r = dispatch("/confirm nonsense-1234")
    assert r.action == "status_reply"
    assert "만료" in r.reply_text or "알 수 없" in r.reply_text


def test_confirm_expires(tmp_path, monkeypatch):
    monkeypatch.setattr(tc, "PENDING_FILE", tmp_path / "pending.json")
    monkeypatch.setattr(tc, "CONFIRM_TTL_SECONDS", 0.05)
    r1 = dispatch("/clear", now=time.time(), target_pane_id="w1:p1")
    time.sleep(0.15)
    r2 = dispatch(f"/confirm {r1.pending_token}")
    assert r2.action == "status_reply"


def test_confirm_is_single_use(tmp_path, monkeypatch):
    monkeypatch.setattr(tc, "PENDING_FILE", tmp_path / "pending.json")
    r1 = dispatch("/clear", now=time.time(), target_pane_id="w1:p1")
    r2 = dispatch(f"/confirm {r1.pending_token}")
    assert r2.action == "raw_inject"
    r3 = dispatch(f"/confirm {r1.pending_token}")
    assert r3.action == "status_reply"  # token already consumed


def test_confirm_is_bound_to_requesting_telegram_user(tmp_path, monkeypatch):
    monkeypatch.setattr(tc, "PENDING_FILE", tmp_path / "pending.json")
    requested = dispatch(
        "/clear",
        now=100,
        target_pane_id="w1:p1",
        requester_user_id="111",
    )

    rejected = dispatch(
        f"/confirm {requested.pending_token}",
        now=101,
        requester_user_id="222",
    )
    confirmed = dispatch(
        f"/confirm {requested.pending_token}",
        now=102,
        requester_user_id="111",
    )

    assert rejected.action == "status_reply"
    assert "요청한 Telegram 계정만" in rejected.reply_text
    assert confirmed.action == "raw_inject"
    assert confirmed.payload == "/clear"
    assert tc.PENDING_FILE.stat().st_mode & 0o777 == 0o600


def test_tokenless_confirm_only_selects_same_users_pending(tmp_path, monkeypatch):
    monkeypatch.setattr(tc, "PENDING_FILE", tmp_path / "pending.json")
    dispatch(
        "/clear",
        now=100,
        target_pane_id="w1:p1",
        requester_user_id="111",
    )
    dispatch(
        "/logout",
        now=101,
        target_pane_id="w1:p2",
        requester_user_id="222",
    )

    confirmed = dispatch("/confirm", now=102, requester_user_id="111")

    assert confirmed.action == "raw_inject"
    assert confirmed.payload == "/clear"


# --- Task 6: /help ---

def test_help_returns_status_reply():
    r = dispatch("/help")
    assert r.action == "status_reply"
    assert "/compact" in r.reply_text
    assert "/screen" in r.reply_text
    assert "/panes" in r.reply_text


def test_pane_management_commands():
    assert dispatch("/panes").action == "pane_list"
    assert dispatch("/where").action == "pane_current"
    selected = dispatch("/use w1:p4")
    assert selected.action == "pane_select"
    assert selected.payload == "w1:p4"


def test_targeted_message_routes_selector_and_payload():
    r = dispatch("/at w1:p4 텔레그램에서 보낸 메시지")
    assert r.action == "targeted"
    assert r.metadata["selector"] == "w1:p4"
    assert r.payload == "텔레그램에서 보낸 메시지"


def test_targeted_requires_message():
    r = dispatch("/at w1:p4")
    assert r.action == "status_reply"


def test_dangerous_command_requires_selected_pane(tmp_path, monkeypatch):
    monkeypatch.setattr(tc, "PENDING_FILE", tmp_path / "pending.json")
    r = dispatch("/clear", now=1_700_000_000.0)
    assert r.action == "status_reply"
    assert "pane" in r.reply_text
