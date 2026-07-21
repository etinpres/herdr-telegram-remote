"""Command dispatch for Telegram → agents running in Herdr panes.

Pure functions only. No I/O beyond the confirmation-token state file.
The poller (tg_poll.py) is responsible for actually executing the
CommandResult it receives.
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

BASE_DIR = Path(__file__).resolve().parent
PENDING_FILE = BASE_DIR / "pending.json"
CONFIRM_TTL_SECONDS = 60
DEFAULT_TAIL_LINES = 50

# Pattern-based slash passthrough: matches any /foo, /foo:bar, /foo-bar_baz.
# Applied AFTER allowlist and special handlers, BEFORE fallback_prefix.
# Rationale: supports plugin:skill form (e.g. /superpowers:write-plan) and
# user-installed skills without hard-coding every name.
SLASH_PATTERN = re.compile(r"^/[a-z0-9][a-z0-9:_-]*$", re.IGNORECASE)

Action = Literal[
    "raw_inject",
    "key_inject",
    "screen_text",
    "screen_png",
    "confirm_required",
    "status_reply",
    "fallback_prefix",
    "restart_agent",
    "pane_list",
    "pane_select",
    "pane_current",
    "targeted",
]


@dataclass
class CommandResult:
    action: Action
    payload: str = ""
    keys: tuple[str, ...] = ()
    reply_text: str = ""
    pending_token: str = ""
    metadata: dict = field(default_factory=dict)


# --- Whitelists ---

# Common/native agent slash commands (no args) safe to pass through verbatim.
# NOTE: /help is intentionally NOT listed here — it has a dedicated branch
# in dispatch() that returns a status_reply.
RAW_SLASH = {
    "/compact", "/fast", "/cost", "/agents", "/config", "/status",
    "/ide", "/mcp", "/privacy", "/terminal-setup", "/bug", "/login",
    "/logout", "/doctor", "/memory", "/pr_comments",
}

# User skill slash commands.
SKILL_SLASH = {
    "/browse", "/qa", "/qa-only", "/ship", "/recap", "/youtube",
    "/review", "/investigate", "/land-and-deploy", "/canary",
    "/benchmark", "/codex", "/assemble", "/design-review",
    "/plan-ceo-review", "/plan-eng-review", "/plan-design-review",
    "/autoplan", "/office-hours", "/cso", "/retro", "/document-release",
    "/setup-browser-cookies", "/setup-deploy", "/health",
    "/gstack-upgrade", "/design-consultation", "/memory_review",
    "/freeze", "/unfreeze", "/careful", "/guard",
}

# Commands where the first token is fixed but arguments follow.
RAW_SLASH_WITH_ARGS = {"/model", "/config", "/codex", "/browse", "/qa", "/review"}

# Native TUI commands that open a menu or render an immediate status view.
# The poller sends the changed pane screen back to Telegram after injecting
# these commands. Long-running skills stay excluded to avoid noisy snapshots.
INTERACTIVE_SCREEN_SLASH = {
    "/usage", "/fast", "/cost", "/agents", "/config", "/status",
    "/model", "/ide", "/mcp", "/privacy", "/doctor", "/memory",
}

# Choice/confirmation keys commonly used inside those TUI views. Arrow and Tab
# navigation deliberately stay silent because snapshotting every move is noisy.
INTERACTIVE_SCREEN_KEYS = {
    "/esc", "/escape", "/enter", "/yes", "/no", "/opt3", "/opt4",
    "/0", "/1", "/2", "/3", "/4", "/5", "/6", "/7", "/8", "/9",
}

# Slash aliases → Herdr key names. Keys are sent literally (no Enter suffix
# unless the tuple includes "Enter").
KEY_COMMANDS: dict[str, tuple[str, ...]] = {
    "/cancel":  ("C-c",),
    "/stop":    ("C-c",),
    "/esc":     ("Escape",),
    "/escape":  ("Escape",),
    "/enter":   ("Enter",),
    "/tab":     ("Tab",),
    "/up":      ("Up",),
    "/down":    ("Down",),
    "/yes":     ("1", "Enter"),
    "/no":      ("2", "Enter"),
    "/opt3":    ("3", "Enter"),
    "/opt4":    ("4", "Enter"),
    # Numeric shortcuts for AskUserQuestion / permission prompts.
    # MUST inject as key events (digit + Enter), not as slash text —
    # injecting "/2" as raw text makes the TUI treat it as a slash
    # command and dismisses the modal with the default option.
    "/0":       ("0", "Enter"),
    "/1":       ("1", "Enter"),
    "/2":       ("2", "Enter"),
    "/3":       ("3", "Enter"),
    "/4":       ("4", "Enter"),
    "/5":       ("5", "Enter"),
    "/6":       ("6", "Enter"),
    "/7":       ("7", "Enter"),
    "/8":       ("8", "Enter"),
    "/9":       ("9", "Enter"),
}

# Dangerous — requires /confirm <token> within TTL.
DANGEROUS = {"/clear", "/kill", "/quit", "/exit", "/logout"}

# Dangerous commands that emit a key sequence instead of text raw_inject.
DANGEROUS_KEY_SEQS: dict[str, tuple[str, ...]] = {
    "/quit": ("C-c", "sleep:0.3", "C-c"),
    "/exit": ("C-c", "sleep:0.3", "C-c"),
}

HELP_TEXT = """Herdr 에이전트 리모컨 명령어

[pane 선택]
/panes                 → 열린 pane 목록 + 선택 버튼
/use <pane-id|라벨>    → 기본 대상 선택
/where                 → 현재 선택한 pane
/at <pane-id> <메시지> → 선택을 바꾸지 않고 해당 pane으로 전송

완료 알림과 pane 직접 답장의 버튼으로 해당 pane 선택·화면 확인 가능
긴 Telegram 작업은 에이전트가 작업 전 브리핑, 완료 후 최종 답장을 전송

[슬래시 - CLI에 그대로 전달]
/compact  /fast  /cost  /agents  /status  /config
/model <name>
/browse  /qa  /ship  /recap  /review  /codex  /assemble
(그 외 사용자 스킬 슬래시도 대부분 지원)
대화형 슬래시와 숫자 선택은 요약 카드 또는 변경분만 자동 회신

[키 시퀀스]
/cancel /stop   → Ctrl+C (작업 인터럽트)
/esc /escape    → Escape (다이얼로그/모달 dismiss · /fast 승인창 포함)
/enter /tab     → Enter / Tab
/up /down       → 화살표
/yes /no /opt3  → permission 프롬프트 숫자 응답 (1/2/3)

[화면]
/screen         → 최근 50줄
/tail <N>       → 최근 N줄 (1-500)
/screenshot     → 맥 스크린샷 PNG

[위험 명령 (confirm 필요)]
/clear  /kill   → 선택한 에이전트에 슬래시 입력
/quit /exit     → 세션 완전 종료 (Ctrl+C × 2)
/logout         → 계정 로그아웃
승인: /confirm   (60초 TTL, 토큰 생략 가능)

[세션 재시작]
/restart              → 선택 pane의 이전 에이전트 재기동
/restart claude|codex → 지정 에이전트 재기동
/restart x            → Claude Code bypass 모드

[도움말]
/help"""


# --- Pending confirmation state (atomic write) ---

def _load_pending() -> dict:
    if not PENDING_FILE.exists():
        return {}
    try:
        return json.loads(PENDING_FILE.read_text())
    except Exception:
        return {}


def _save_pending(data: dict) -> None:
    # Atomic write: write to sibling tmp, then rename. Survives mid-write
    # daemon restarts and guards against a manual `python3 tg_poll.py`
    # accidentally racing the launchd instance.
    tmp = PENDING_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    tmp.chmod(0o600)
    os.replace(tmp, PENDING_FILE)
    PENDING_FILE.chmod(0o600)


def _prune(data: dict, now: float) -> dict:
    return {k: v for k, v in data.items() if v.get("expires_at", 0) > now}


def _store_pending(token: str, command: str, now: float,
                   target_pane_id: str = "", *, action: str = "",
                   payload: str = "", requester_user_id: str = "") -> None:
    data = _prune(_load_pending(), now)
    data[token] = {
        "command": command,
        "expires_at": now + CONFIRM_TTL_SECONDS,
        "target_pane_id": target_pane_id,
        "action": action,
        "payload": payload,
        "requester_user_id": requester_user_id,
    }
    _save_pending(data)


def _consume_pending(token: str, now: float) -> dict | None:
    data = _prune(_load_pending(), now)
    entry = data.pop(token, None)
    _save_pending(data)
    return entry


# --- Dispatch ---

def dispatch(text: str, now: float | None = None,
             target_pane_id: str = "",
             requester_user_id: str = "") -> CommandResult:
    """Classify inbound Telegram text into an action for the poller."""
    text = (text or "").strip()
    if not text or not text.startswith("/"):
        return CommandResult(action="fallback_prefix", payload=text)

    parts = text.split(maxsplit=1)
    cmd = parts[0]
    rest = parts[1] if len(parts) > 1 else ""

    ts = now if now is not None else time.time()

    # 1. /confirm [token] — consume pending dangerous command.
    #    인자 없으면 가장 최근 등록된 pending 하나를 자동 선택.
    if cmd == "/confirm":
        token = rest.strip()
        if not token:
            data = _prune(_load_pending(), ts)
            eligible = {
                key: entry for key, entry in data.items()
                if not entry.get("requester_user_id")
                or str(entry.get("requester_user_id")) == requester_user_id
            }
            if not eligible:
                return CommandResult(
                    action="status_reply",
                    reply_text="❌ 이 계정이 확인할 pending 명령 없음",
                )
            token = max(
                eligible,
                key=lambda key: eligible[key].get("expires_at", 0),
            )
        pending = _prune(_load_pending(), ts).get(token)
        if pending is not None:
            expected_user_id = str(pending.get("requester_user_id") or "")
            if expected_user_id and expected_user_id != requester_user_id:
                return CommandResult(
                    action="status_reply",
                    reply_text="❌ 이 명령을 요청한 Telegram 계정만 승인할 수 있음",
                )
        entry = _consume_pending(token, ts)
        if entry is None:
            return CommandResult(
                action="status_reply",
                reply_text=f"❌ 알 수 없거나 만료된 토큰: {token}",
            )
        stored = str(entry.get("command") or "")
        stored_cmd = stored.split(maxsplit=1)[0]
        target = str(entry.get("target_pane_id") or "")
        if entry.get("action") == "restart_agent":
            return CommandResult(
                action="restart_agent",
                payload=str(entry.get("payload") or ""),
                reply_text="✅ 위험 옵션으로 Claude Code 재기동",
                metadata={"target_pane_id": target},
            )
        if stored_cmd in DANGEROUS_KEY_SEQS:
            return CommandResult(
                action="key_inject",
                keys=DANGEROUS_KEY_SEQS[stored_cmd],
                reply_text=f"✅ {stored_cmd} 실행",
                metadata={"target_pane_id": target},
            )
        return CommandResult(
            action="raw_inject",
            payload=stored_cmd,
            reply_text=f"✅ {stored_cmd} 실행",
            metadata={"target_pane_id": target},
        )

    # 2. Dangerous commands — require /confirm.
    if cmd in DANGEROUS:
        if not target_pane_id:
            return CommandResult(
                action="status_reply",
                reply_text="❌ 선택된 pane 없음. 먼저 /panes 후 /use <pane-id>.",
            )
        token = f"{cmd[1:]}-{uuid.uuid4().hex[:6]}"
        _store_pending(
            token,
            text,
            ts,
            target_pane_id,
            requester_user_id=requester_user_id,
        )
        return CommandResult(
            action="confirm_required",
            pending_token=token,
            reply_text=(
                f"⚠️ 위험 명령: {cmd}\n"
                f"60초 내 승인: /confirm  (또는 /confirm {token})"
            ),
        )

    # 3. /help — built-in status reply.
    if cmd == "/help":
        return CommandResult(action="status_reply", reply_text=HELP_TEXT)

    # 3b. Herdr pane discovery and explicit routing.
    if cmd in ("/panes", "/pane"):
        return CommandResult(action="pane_list")

    if cmd == "/where":
        return CommandResult(action="pane_current")

    if cmd == "/use":
        return CommandResult(action="pane_select", payload=rest.strip())

    if cmd == "/at":
        target_and_message = rest.split(maxsplit=1)
        if len(target_and_message) < 2:
            return CommandResult(
                action="status_reply",
                reply_text="사용법: /at <pane-id> <메시지 또는 /명령>",
            )
        return CommandResult(
            action="targeted",
            payload=target_and_message[1],
            metadata={
                "selector": target_and_message[0],
                "requester_user_id": requester_user_id,
            },
        )

    # 3c. /restart [agent] — re-launch an agent in the selected pane.
    if cmd == "/restart":
        variant = rest.strip().lower()
        mode = "claude_bypass" if variant == "x" else variant
        if mode not in ("", "claude", "codex", "claude_bypass"):
            return CommandResult(
                action="status_reply",
                reply_text="사용법: /restart [claude|codex|x]",
            )
        if mode == "claude_bypass":
            if not target_pane_id:
                return CommandResult(
                    action="status_reply",
                    reply_text="❌ 선택된 pane 없음. 먼저 /panes 후 /use <pane-id>.",
                )
            token = f"restart-x-{uuid.uuid4().hex[:6]}"
            _store_pending(
                token,
                text,
                ts,
                target_pane_id,
                action="restart_agent",
                payload="claude_bypass",
                requester_user_id=requester_user_id,
            )
            return CommandResult(
                action="confirm_required",
                pending_token=token,
                reply_text=(
                    "⚠️ 위험 옵션: Claude Code 권한 우회 재기동\n"
                    f"60초 내 승인: /confirm {token}"
                ),
            )
        return CommandResult(action="restart_agent", payload=mode)

    # 4. Key sequence aliases.
    if cmd in KEY_COMMANDS:
        metadata = {"screen_feedback": True} if cmd in INTERACTIVE_SCREEN_KEYS else {}
        return CommandResult(
            action="key_inject",
            keys=KEY_COMMANDS[cmd],
            metadata=metadata,
        )

    # 5. Screen capture.
    if cmd == "/screen":
        return CommandResult(action="screen_text", payload=str(DEFAULT_TAIL_LINES))

    if cmd == "/tail":
        n_str = rest.strip()
        try:
            n = int(n_str)
            if n < 1:
                n = DEFAULT_TAIL_LINES
            else:
                n = min(n, 500)  # clamp upper bound
        except (ValueError, TypeError):
            n = DEFAULT_TAIL_LINES
        return CommandResult(action="screen_text", payload=str(n))

    if cmd == "/screenshot":
        return CommandResult(action="screen_png")

    # 6. Raw slash pass-through.
    if not rest and (cmd in RAW_SLASH or cmd in SKILL_SLASH):
        meta = {"watch": "compact"} if cmd == "/compact" else {}
        if cmd in INTERACTIVE_SCREEN_SLASH:
            meta["screen_feedback"] = True
        return CommandResult(action="raw_inject", payload=cmd, metadata=meta)

    if rest and (cmd in RAW_SLASH_WITH_ARGS or cmd in SKILL_SLASH):
        metadata = (
            {"screen_feedback": True}
            if cmd in INTERACTIVE_SCREEN_SLASH else {}
        )
        return CommandResult(
            action="raw_inject",
            payload=f"{cmd} {rest}".strip(),
            metadata=metadata,
        )

    # 7. Pattern-based passthrough — any well-formed slash (incl. plugin:skill)
    #    gets injected raw. The selected agent TUI handles unknowns itself.
    if SLASH_PATTERN.match(cmd):
        payload = f"{cmd} {rest}".strip() if rest else cmd
        metadata = (
            {"screen_feedback": True}
            if cmd in INTERACTIVE_SCREEN_SLASH else {}
        )
        return CommandResult(
            action="raw_inject",
            payload=payload,
            metadata=metadata,
        )

    # 8. Default: malformed slash → fall back to the prefixed injection path.
    return CommandResult(action="fallback_prefix", payload=text)
