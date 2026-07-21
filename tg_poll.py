#!/usr/bin/env python3
"""
tg_poll.py — Telegram Bot long-polling 데몬

Herdr와 독립 프로세스로 작동하며 launchd/systemd로 상주 실행.
메시지를 받으면 inbox.jsonl에 한 줄씩 append.
last_update_id는 state.json에 저장해서 재시작해도 중복 수신 방지.

실행:
  python3 tg_poll.py   # 무한 루프 (launchd가 호출)
"""
from __future__ import annotations

import json
import difflib
import hashlib
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"
STATE_FILE = BASE_DIR / "state.json"
INBOX_FILE = BASE_DIR / "inbox.jsonl"
LOG_FILE = BASE_DIR / "poll.log"
OUTBOUND_FILE = BASE_DIR / "outbound.jsonl"
BRIEFING_FILE = BASE_DIR / "briefings.jsonl"
TOPICS_FILE = BASE_DIR / "topics.json"

TG_NOTIFY = BASE_DIR / "tg_notify.sh"


_WINDOW_ID_HELPER = r"""
import sys
from Quartz import (
    CGWindowListCopyWindowInfo,
    kCGWindowListOptionOnScreenOnly,
    kCGNullWindowID,
)
needle = sys.argv[1].lower()
candidates = []
for w in CGWindowListCopyWindowInfo(kCGWindowListOptionOnScreenOnly, kCGNullWindowID):
    owner = (w.get("kCGWindowOwnerName") or "").lower()
    if owner != needle and needle not in owner:
        continue
    bounds = w.get("kCGWindowBounds") or {}
    area = (bounds.get("Width", 0) or 0) * (bounds.get("Height", 0) or 0)
    wid = w.get("kCGWindowNumber")
    if wid is not None:
        candidates.append((area, wid))
candidates.sort(reverse=True)
print(candidates[0][1] if candidates else "")
"""


def _resolve_window_id(app_name: str) -> int | None:
    """Find the front on-screen window for `app_name` via Quartz.

    Quartz (PyObjC) may not be importable by the Python running this poller
    — e.g. when the service runs under `/usr/bin/python3` for TCC (Screen
    Recording) permission reasons, and PyObjC lives in a different Python.
    So we first try in-process import; if that fails, we fall out to any
    other `python3` on PATH and run the helper there.
    """
    if not app_name:
        return None
    # In-process fast path.
    try:
        from Quartz import (  # type: ignore
            CGWindowListCopyWindowInfo,
            kCGWindowListOptionOnScreenOnly,
            kCGNullWindowID,
        )
        wins = CGWindowListCopyWindowInfo(
            kCGWindowListOptionOnScreenOnly, kCGNullWindowID
        )
        needle = app_name.lower()
        candidates = []
        for w in wins:
            owner = (w.get("kCGWindowOwnerName") or "").lower()
            if owner != needle and needle not in owner:
                continue
            bounds = w.get("kCGWindowBounds") or {}
            area = (bounds.get("Width", 0) or 0) * (bounds.get("Height", 0) or 0)
            wid = w.get("kCGWindowNumber")
            if wid is not None:
                candidates.append((area, wid))
        if candidates:
            candidates.sort(reverse=True)
            return int(candidates[0][1])
        return None
    except Exception:
        pass
    # Out-of-process helper: pick a python3 that's not the one running us.
    helper_pythons = [
        shutil.which("python3"),
        "/opt/homebrew/bin/python3",
        "/usr/local/bin/python3",
        "/usr/bin/python3",
    ]
    self_exe = sys.executable
    for py in helper_pythons:
        if not py or py == self_exe or not Path(py).exists():
            continue
        try:
            proc = subprocess.run(
                [py, "-c", _WINDOW_ID_HELPER, app_name],
                capture_output=True, text=True, timeout=3,
            )
            out = (proc.stdout or "").strip()
            if out.isdigit():
                return int(out)
        except Exception:
            continue
    return None


# Platform-specific screenshot tool detection. macOS uses `screencapture`;
# Linux has several options depending on display server (X11 vs Wayland).
def _resolve_screenshot_cmd(out_path: Path, window_id: int | None = None) -> list[str] | None:
    if sys.platform == "darwin":
        if Path("/usr/sbin/screencapture").exists():
            if window_id is not None:
                # `-l <id>` captures only that window. `-o` drops the shadow.
                return ["/usr/sbin/screencapture", "-x", "-o",
                        "-l", str(window_id), str(out_path)]
            return ["/usr/sbin/screencapture", "-x", str(out_path)]
        return None
    # Linux / BSD: try common tools in order of preference.
    # grim (Wayland), gnome-screenshot (GNOME), scrot (X11 lightweight), maim (X11).
    for tool, args in (
        ("grim", [str(out_path)]),
        ("gnome-screenshot", ["-f", str(out_path)]),
        ("scrot", [str(out_path)]),
        ("maim", [str(out_path)]),
    ):
        path = shutil.which(tool)
        if path:
            return [path, *args]
    return None

LONG_POLL_TIMEOUT = 30  # seconds — Telegram 서버에서 최대 대기
HTTP_TIMEOUT = LONG_POLL_TIMEOUT + 10

sys.path.insert(0, str(BASE_DIR))
from tg_commands import DEFAULT_TAIL_LINES, CommandResult, dispatch  # noqa: E402
from env_utils import load_env_file  # noqa: E402
from marker_store import marker_sent_since  # noqa: E402
from herdr_transport import (  # noqa: E402
    HerdrError,
    HerdrTransport,
    PaneAmbiguous,
    PaneNotFound,
)
from telegram_topics import (  # noqa: E402
    TelegramTopicError,
    pane_for_thread,
    sync_topics,
    thread_for_pane,
    topics_available,
)


LOG_MAX_BYTES = 5 * 1024 * 1024   # 5 MB per file
LOG_KEEP_ROTATIONS = 3            # keep .1, .2, .3
PHOTO_MAX_AGE_SECONDS = 7 * 24 * 3600  # screenshots older than 7 days
PHOTO_DOWNLOAD_TIMEOUT_S = 15
PHOTO_MAX_BYTES = 20 * 1024 * 1024
PHOTO_DOWNLOAD_CHUNK_BYTES = 64 * 1024
INTERACTIVE_SCREEN_DELAY_S = 0.8
INTERACTIVE_SCREEN_LINES = 12


def _harden_private_files(base_dir: Path = BASE_DIR) -> None:
    """Restrict Telegram state, message logs, and downloaded media to the user."""
    private_names = (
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
    for name in private_names:
        path = base_dir / name
        try:
            if path.exists():
                path.chmod(0o600)
        except OSError:
            pass
    photos_dir = base_dir / "photos"
    try:
        if photos_dir.exists():
            photos_dir.chmod(0o700)
            for path in photos_dir.iterdir():
                if path.is_file():
                    path.chmod(0o600)
    except OSError:
        pass


def rotate_if_large(path: Path, max_bytes: int = LOG_MAX_BYTES,
                    keep: int = LOG_KEEP_ROTATIONS) -> None:
    """Rotate a log file when it crosses the size threshold.

    Renames path.N → path.(N+1), dropping the oldest beyond `keep`,
    then moves the current path → path.1. Cheap enough to call anywhere;
    no-op if the file is under threshold or missing.
    """
    try:
        if not path.exists() or path.stat().st_size < max_bytes:
            return
        # Shift existing rotations: .(keep-1) → .keep, ..., .1 → .2
        oldest = path.with_suffix(path.suffix + f".{keep}")
        if oldest.exists():
            oldest.unlink()
        for i in range(keep - 1, 0, -1):
            src = path.with_suffix(path.suffix + f".{i}")
            dst = path.with_suffix(path.suffix + f".{i + 1}")
            if src.exists():
                src.rename(dst)
        path.rename(path.with_suffix(path.suffix + ".1"))
    except Exception:
        # Rotation is best-effort — do not crash the poller over log plumbing.
        pass


def log(msg: str) -> None:
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    rotate_if_large(LOG_FILE)
    with LOG_FILE.open("a") as f:
        f.write(line + "\n")


def cleanup_old_photos(max_age: int = PHOTO_MAX_AGE_SECONDS) -> int:
    """Delete screenshots older than `max_age` seconds. Returns count removed."""
    photos_dir = BASE_DIR / "photos"
    if not photos_dir.exists():
        return 0
    cutoff = time.time() - max_age
    removed = 0
    try:
        for p in photos_dir.iterdir():
            if p.is_file() and p.stat().st_mtime < cutoff:
                p.unlink()
                removed += 1
    except Exception:
        pass
    return removed


def load_env() -> dict:
    if not ENV_FILE.exists():
        log(f"❌ .env not found at {ENV_FILE}")
        sys.exit(1)
    env = load_env_file(ENV_FILE)
    if "TELEGRAM_BOT_TOKEN" not in env:
        log("❌ TELEGRAM_BOT_TOKEN not found in .env")
        sys.exit(1)
    return env


def parse_allowed_ids(env: dict) -> set[str]:
    """Parse ALLOWED_USER_IDS. Accept-all requires two explicit switches."""
    raw = env.get("ALLOWED_USER_IDS", "").strip()
    allow_any = env.get("ALLOW_ANY", "").strip() == "1"
    understood = env.get("I_UNDERSTAND_ALLOW_ANY", "").strip() == "1"
    if not raw and not (allow_any and understood):
        log("❌ ALLOWED_USER_IDS not set — aborting. "
            "Set ALLOWED_USER_IDS=<your_telegram_user_id>. "
            "Accept-all development mode requires both ALLOW_ANY=1 and "
            "I_UNDERSTAND_ALLOW_ANY=1.")
        sys.exit(2)
    if not raw:
        log("⚠️ accept-all development mode enabled — every sender is trusted.")
        return set()
    return {s.strip() for s in raw.split(",") if s.strip()}


def user_id_of(update: dict) -> str:
    callback = update.get("callback_query") or {}
    if callback:
        return str((callback.get("from") or {}).get("id", ""))
    msg = update.get("message") or update.get("edited_message") or {}
    return str((msg.get("from") or {}).get("id", ""))


def chat_id_of(update: dict) -> str:
    callback = update.get("callback_query") or {}
    message = (
        callback.get("message")
        or update.get("message")
        or update.get("edited_message")
        or {}
    )
    return str((message.get("chat") or {}).get("id", ""))


def _pane_agent(pane: dict) -> str:
    direct = str(pane.get("agent") or "").strip()
    if direct:
        return direct
    return str((pane.get("agent_session") or {}).get("agent") or "").strip()


def _pane_label(pane: dict) -> str:
    value = str(
        pane.get("label")
        or pane.get("terminal_title_stripped")
        or pane.get("pane_id")
        or "pane"
    ).strip()
    return " ".join(value.split())[:80]


@dataclass
class _PendingBriefing:
    label: str
    injected_epoch: float
    injected_monotonic: float
    working_since: float | None = None


_BRIEFING_PENDING: dict[str, _PendingBriefing] = {}
_BRIEFING_LOCK = threading.Lock()


def _register_briefing_fallback(
    pane_id: str,
    label: str,
    *,
    pane_status: str,
) -> None:
    """Track a Telegram turn only when the pane was not already working."""
    if pane_status.casefold() in {"working", "blocked"}:
        return
    with _BRIEFING_LOCK:
        _BRIEFING_PENDING[pane_id] = _PendingBriefing(
            label=label,
            injected_epoch=time.time(),
            injected_monotonic=time.monotonic(),
        )


def inject_to_agent(transport: HerdrTransport, pane_id: str, text: str) -> bool:
    """Send one Telegram-originated user turn to an explicit Herdr pane."""
    # 개행·캐리지리턴 제거 → 한 줄로 (여러 줄 입력 방지)
    clean = text.replace("\r", " ").replace("\n", " ").strip()
    if not clean:
        return False
    if len(clean) > 3500:
        clean = clean[:3500] + " ...(잘림)"
    try:
        pane = transport.get_pane(pane_id)
        label = _pane_label(pane)
        pane_status = str(pane.get("agent_status") or "unknown")
        if pane_status.casefold() == "unknown":
            try:
                before_send = transport.read(
                    pane_id, source="detection", lines=40
                )
                if _pane_is_working(pane_status, before_send):
                    pane_status = "working"
            except HerdrError:
                pass
        prompt = f"[텔레그램 수신 메시지][Herdr pane {pane_id} · {label}] {clean}"
        transport.send_prompt(pane_id, prompt)
        _register_briefing_fallback(
            pane_id,
            label,
            pane_status=pane_status,
        )
        log(f"➡️  injected to Herdr {pane_id} ({label})")
        return True
    except HerdrError as e:
        log(f"⚠️ Herdr prompt injection failed ({pane_id}): {e}")
        return False


def send_raw_slash(transport: HerdrTransport, pane_id: str, text: str) -> bool:
    try:
        transport.send_prompt(pane_id, text)
        command, _, arguments = text.partition(" ")
        argument_note = " (arguments hidden)" if arguments else ""
        log(f"🔑 raw_inject {pane_id} → {command[:80]}{argument_note}")
        return True
    except HerdrError as e:
        log(f"⚠️ raw_inject failed ({pane_id}): {e}")
        return False


def send_keys_seq(transport: HerdrTransport, pane_id: str,
                  keys: tuple[str, ...]) -> bool:
    try:
        for k in keys:
            if k.startswith("sleep:"):
                time.sleep(float(k.split(":", 1)[1]))
                continue
            transport.send_keys(pane_id, k)
        log(f"⌨️  key_inject {pane_id} → {keys}")
        return True
    except HerdrError as e:
        log(f"⚠️ key_inject failed ({pane_id}): {e}")
        return False


def tg_reply(
    text: str,
    reply_markup: dict | None = None,
    *,
    briefing: bool = False,
    completion: bool = False,
    message_thread_id: int | None = None,
) -> bool:
    try:
        if message_thread_id is None:
            match = re.match(r"^\[([^\]\s]+)\s+·\s+[^\]]+\]", text)
            if match:
                message_thread_id = thread_for_pane(match.group(1), TOPICS_FILE)
        if message_thread_id is None:
            message_thread_id = _current_reply_thread()
        args = [str(TG_NOTIFY), text]
        if message_thread_id:
            args.extend(["--thread_id", str(message_thread_id)])
        if reply_markup:
            args.extend([
                "--reply_markup",
                json.dumps(reply_markup, ensure_ascii=False, separators=(",", ":")),
            ])
        if briefing:
            args.append("--briefing")
        if completion:
            args.append("--completion")
        subprocess.run(
            args, check=True, timeout=15, capture_output=True, text=True,
        )
        return True
    except Exception as e:
        log(f"⚠️ tg_reply failed: {e}")
        return False


_REPLY_CONTEXT = threading.local()


def _set_reply_thread(message_thread_id: int | str | None) -> None:
    try:
        value = int(message_thread_id or 0)
    except (TypeError, ValueError):
        value = 0
    _REPLY_CONTEXT.message_thread_id = value if value > 0 else None


def _current_reply_thread() -> int | None:
    value = getattr(_REPLY_CONTEXT, "message_thread_id", None)
    return int(value) if value else None


_RESTART_COMMANDS = {
    "claude": "claude",
    "claude_bypass": "claude --dangerously-skip-permissions",
    "codex": "codex",
}


def _agent_process_running(process_info: dict) -> bool:
    for proc in process_info.get("foreground_processes") or []:
        haystack = " ".join([
            str(proc.get("name") or ""),
            str(proc.get("argv0") or ""),
            str(proc.get("cmdline") or ""),
        ]).casefold()
        if "claude" in haystack or "codex" in haystack:
            return True
    return False


def handle_restart_agent(transport: HerdrTransport, pane_id: str, mode: str) -> bool:
    """Launch the selected or explicitly requested agent in a Herdr pane."""
    try:
        pane = transport.get_pane(pane_id)
        detected = _pane_agent(pane).casefold()
        selected_mode = mode or (detected if detected in ("claude", "codex") else "")
        command = _RESTART_COMMANDS.get(selected_mode)
        if command is None:
            tg_reply("❌ 이전 에이전트를 판별할 수 없음. /restart claude 또는 /restart codex 사용.")
            return False
        if _agent_process_running(transport.process_info(pane_id)):
            tg_reply(f"❌ {pane_id}에서 에이전트가 실행 중. 먼저 /quit 로 종료해.")
            log("🚫 /restart refused — TUI still alive (process check)")
            return False
        transport.run(pane_id, command)
        tg_reply(f"✅ {pane_id}에 {command} 재기동 요청 전송")
        log(f"🔄 /restart {pane_id} → {command}")
        return True
    except HerdrError as e:
        log(f"⚠️ restart failed: {e}")
        tg_reply(f"❌ restart 실패: {e}")
        return False


_SEP_CHARS = set("─━═-━╌╍╴╶╸╺")


def _is_separator(line: str) -> bool:
    stripped = line.strip()
    if len(stripped) < 5:
        return False
    return all(c in _SEP_CHARS for c in stripped)


_SEPARATOR_REPLACEMENT = "─" * 20  # short enough to not wrap on a phone screen


def _collapse_tui_noise(lines: list[str]) -> list[str]:
    """Collapse consecutive separator and blank lines, shorten separators.

    Claude Code renders full-width `─` frame dividers (often 150+ chars)
    plus padding blanks to fill the pane vertically. Telegram on a phone
    wraps a single 150-char divider into 8-9 visible rows, so even one
    divider looks like a wall. Replace each run of separators with a
    short fixed-length one (20 chars), and collapse blank runs to one.
    """
    out: list[str] = []
    prev_blank = False
    prev_sep = False
    for line in lines:
        if _is_separator(line):
            if prev_sep:
                continue
            prev_sep = True
            prev_blank = False
            out.append(_SEPARATOR_REPLACEMENT)
        elif not line.strip():
            if prev_blank:
                continue
            prev_blank = True
            prev_sep = False
            out.append("")
        else:
            prev_blank = False
            prev_sep = False
            out.append(line)
    # Trim leading/trailing blanks (but keep separators — they're boundaries).
    while out and not out[0].strip():
        out.pop(0)
    while out and not out[-1].strip():
        out.pop()
    return out


def _split_body_chrome(all_lines: list[str]) -> tuple[list[str], list[str]]:
    """Split pane into (body, chrome) using the last ❯ input prompt as boundary.

    Returns (all_lines, []) when no prompt found (raw fallback).
    Chrome starts at the separator line above the prompt if present, else at the prompt line.
    """
    chrome_start = None
    for i in range(len(all_lines) - 1, -1, -1):
        stripped = all_lines[i].lstrip()
        if stripped.startswith("❯"):
            chrome_start = i - 1 if i > 0 and _is_separator(all_lines[i - 1]) else i
            break
    if chrome_start is None:
        return all_lines, []
    return all_lines[:chrome_start], all_lines[chrome_start:]


def send_screen_text(
    transport: HerdrTransport,
    pane_id: str,
    lines: int,
    *,
    message_thread_id: int | None = None,
) -> None:
    try:
        raw = transport.read(
            pane_id,
            source="recent-unwrapped",
            lines=lines + 50,
        )
        all_lines = raw.rstrip("\n").split("\n") if raw else []
        body, chrome = _split_body_chrome(all_lines)
        if chrome:
            # Strip TUI noise (separator lines, duplicated blanks) from both
            # halves before counting — otherwise body N reflects chrome
            # padding instead of real content.
            body = _collapse_tui_noise(body)
            chrome = _collapse_tui_noise(chrome)
            # Count only non-blank lines toward `lines`; blank lines come along for free.
            non_blank = 0
            start_idx = 0
            for idx in range(len(body) - 1, -1, -1):
                if body[idx].strip():
                    non_blank += 1
                    if non_blank >= lines:
                        start_idx = idx
                        break
            else:
                start_idx = 0
            body = body[start_idx:]
            combined = body + ([""] if chrome else []) + chrome
            text = "\n".join(combined) if combined else "(empty pane)"
            non_blank_count = sum(1 for line in body if line.strip())
            header = f"📺 {pane_id} screen (body {non_blank_count}/{lines} + chrome):"
        else:
            # Fallback: no prompt detected, raw tail
            all_lines = _collapse_tui_noise(all_lines)
            if len(all_lines) > lines:
                all_lines = all_lines[-lines:]
            text = "\n".join(all_lines) if all_lines else "(empty pane)"
            header = f"📺 {pane_id} screen (last {lines} lines, raw):"
        if len(text) > 3800:
            text = "…(잘림)\n" + text[-3800:]
        tg_reply(
            f"{header}\n{text}",
            message_thread_id=message_thread_id,
        )
    except HerdrError as e:
        log(f"⚠️ screen_text failed: {e}")
        tg_reply(f"❌ screen 실패: {e}", message_thread_id=message_thread_id)


def _interactive_screen_feedback_worker(
    transport: HerdrTransport,
    pane_id: str,
    *,
    baseline: str = "",
    delay_s: float = INTERACTIVE_SCREEN_DELAY_S,
    lines: int = INTERACTIVE_SCREEN_LINES,
) -> None:
    """Return a compact settled result after an interactive slash/key command."""
    time.sleep(max(0.0, delay_s))
    message_thread_id = thread_for_pane(pane_id, TOPICS_FILE)
    current = _pane_text(transport, pane_id)
    text, reply_markup = _interactive_feedback_payload(
        pane_id,
        baseline,
        current,
        max_lines=lines,
    )
    tg_reply(
        text,
        reply_markup=reply_markup,
        message_thread_id=message_thread_id,
    )


def start_interactive_screen_feedback(
    transport: HerdrTransport,
    pane_id: str,
    *,
    baseline: str = "",
) -> None:
    threading.Thread(
        target=_interactive_screen_feedback_worker,
        args=(transport, pane_id),
        kwargs={"baseline": baseline},
        daemon=True,
        name=f"interactive-screen-{pane_id}",
    ).start()


def _full_screen_keyboard(pane_id: str) -> dict:
    return {
        "inline_keyboard": [[{
            "text": "📺 전체 화면 보기",
            "callback_data": f"herdr:screen:{pane_id}",
        }]],
    }


def _usage_menu_keyboard(pane_id: str) -> dict:
    return {
        "inline_keyboard": [
            [
                {
                    "text": "📊 사용량 보기",
                    "callback_data": f"herdr:choice:1:{pane_id}",
                },
                {
                    "text": "♻️ 리셋 메뉴",
                    "callback_data": f"herdr:choice:2:{pane_id}",
                },
            ],
            _full_screen_keyboard(pane_id)["inline_keyboard"][0],
        ],
    }


def _compact_line(line: str) -> str:
    return " ".join(line.strip().split())


def _last_matching_line(lines: list[str], pattern: str) -> str:
    regex = re.compile(pattern, re.IGNORECASE)
    for line in reversed(lines):
        compact = _compact_line(line)
        if regex.search(compact):
            return compact
    return ""


def _usage_feedback_payload(pane_id: str, current: str) -> tuple[str, dict] | None:
    lines = current.splitlines()
    joined = "\n".join(lines)
    if "Show usage" in joined and "Redeem usage limit reset" in joined:
        return (
            f"📊 {pane_id} Usage\n\n"
            "계정 사용량을 확인하거나 사용량 리셋 메뉴를 열 수 있어.",
            _usage_menu_keyboard(pane_id),
        )

    lifetime = _last_matching_line(lines, r"^Lifetime\b")
    longest = _last_matching_line(lines, r"^Longest task\b")
    if not lifetime or not longest:
        return None
    activity = _last_matching_line(lines, r"^Token activity\b")
    mode_line = _last_matching_line(lines, r"^/usage\s+")
    mode = mode_line.split(maxsplit=1)[1] if " " in mode_line else ""
    parts = [f"📊 {pane_id} Usage"]
    if activity:
        parts.append(activity.replace("Token activity", "Token activity ·", 1))
    parts.extend([lifetime, longest])
    if mode:
        parts.append(f"보기: {mode}")
    return "\n\n".join(parts), _full_screen_keyboard(pane_id)


_STATUS_FIELDS = {
    "Model",
    "Directory",
    "Permissions",
    "Thread name",
    "Collaboration mode",
    "Context window",
    "Weekly limit",
    "GPT-5.3-Codex-Spark Weekly limit",
    "Warning",
}


def _status_fields(lines: list[str]) -> dict[str, str]:
    fields: dict[str, str] = {}
    current_key = ""
    for raw_line in lines:
        clean = raw_line.strip().strip("│").strip()
        if not clean:
            continue
        if clean.startswith("╰") or clean.startswith("›"):
            break
        matched_key = next(
            (key for key in _STATUS_FIELDS if clean.startswith(f"{key}:")),
            "",
        )
        if matched_key:
            fields[matched_key] = _compact_line(
                clean[len(matched_key) + 1:]
            )
            current_key = matched_key
            continue
        if re.match(r"^[A-Za-z][^:]{0,79}:\s*", clean):
            current_key = ""
            continue
        if current_key and not clean.startswith(("╭", "╰")):
            fields[current_key] = _compact_line(
                f"{fields[current_key]} {clean}"
            )
    return fields


def _limit_line(label: str, value: str) -> str:
    percent = re.search(r"(\d+)%\s+left", value, re.IGNORECASE)
    reset = re.search(r"resets\s+(.+?)\)?$", value, re.IGNORECASE)
    parts = [f"{label}: {percent.group(1)}% left"] if percent else [f"{label}: {value}"]
    if reset:
        parts.append(f"resets {reset.group(1).rstrip(' )')}")
    return " · ".join(parts)


def _status_feedback_payload(pane_id: str, current: str) -> tuple[str, dict] | None:
    lines = current.splitlines()
    starts = [
        index for index, line in enumerate(lines)
        if _compact_line(line) == "/status"
    ]
    if starts:
        lines = lines[starts[-1]:]
    joined = "\n".join(lines)
    if "OpenAI Codex" not in joined or "Context window:" not in joined:
        return None

    fields = _status_fields(lines)
    context = fields.get("Context window", "")
    weekly = fields.get("Weekly limit", "")
    if not context or not weekly:
        return None

    version_match = re.search(r"OpenAI Codex\s*\((v[^)]+)\)", joined)
    model_match = re.search(r"^([^\s(]+)", fields.get("Model", ""))
    heading_bits = []
    if version_match:
        heading_bits.append(f"Codex {version_match.group(1)}")
    if model_match:
        heading_bits.append(model_match.group(1))

    context_percent = re.search(r"(\d+)%\s+left", context, re.IGNORECASE)
    context_used = re.search(r"([\d.]+[KMB]?)\s+used", context, re.IGNORECASE)
    context_bits = []
    if context_percent:
        context_bits.append(f"{context_percent.group(1)}% left")
    if context_used:
        context_bits.append(f"{context_used.group(1)} used")

    parts = [f"🩺 {pane_id} Status"]
    if heading_bits:
        parts.append(" · ".join(heading_bits))
    thread_name = fields.get("Thread name", "")
    if thread_name:
        parts.append(f"Thread: {thread_name}")
    environment = []
    if fields.get("Directory"):
        environment.append(f"Directory: {fields['Directory']}")
    if fields.get("Permissions"):
        environment.append(f"Permissions: {fields['Permissions']}")
    if environment:
        parts.append(" · ".join(environment))
    if context_bits:
        parts.append(f"Context: {' · '.join(context_bits)}")
    parts.append(_limit_line("Weekly", weekly))
    spark = fields.get("GPT-5.3-Codex-Spark Weekly limit", "")
    if spark:
        parts.append(_limit_line("Spark weekly", spark))
    warning = fields.get("Warning", "").rstrip(" -")
    if warning:
        parts.append(f"⚠️ {warning}")
    return "\n\n".join(parts), _full_screen_keyboard(pane_id)


def _feedback_lines(raw: str) -> list[str]:
    result = []
    for line in raw.splitlines():
        compact = _compact_line(line)
        if not compact or _is_separator(compact):
            continue
        if compact.count("■") >= 3 or compact.count("□") >= 3:
            continue
        result.append(compact)
    return result


def _interactive_feedback_payload(
    pane_id: str,
    baseline: str,
    current: str,
    *,
    max_lines: int = INTERACTIVE_SCREEN_LINES,
    max_chars: int = 1200,
) -> tuple[str, dict]:
    usage = _usage_feedback_payload(pane_id, current)
    if usage is not None:
        return usage
    status = _status_feedback_payload(pane_id, current)
    if status is not None:
        return status

    before = _feedback_lines(baseline)
    after = _feedback_lines(current)
    changed: list[str] = []
    matcher = difflib.SequenceMatcher(a=before, b=after, autojunk=False)
    for tag, _i1, _i2, j1, j2 in matcher.get_opcodes():
        if tag in {"replace", "insert"}:
            changed.extend(after[j1:j2])
    if not changed:
        changed = after[-max_lines:]
    changed = changed[-max(1, max_lines):]
    body = "\n".join(changed).strip() or "화면 변화가 감지되지 않았어."
    if len(body) > max_chars:
        body = body[:max_chars].rstrip() + "\n…(잘림)"
    return (
        f"🧭 {pane_id} 대화형 명령 결과\n\n{body}",
        _full_screen_keyboard(pane_id),
    )


def _pane_text(transport: HerdrTransport, pane_id: str) -> str:
    """Capture current visible pane content (best-effort; empty string on failure)."""
    try:
        return transport.read(pane_id, source="visible", lines=200)
    except HerdrError:
        return ""


def _is_compacting(pane: str) -> bool:
    """Heuristic: Claude Code shows 'Compacting' / 'compact' while the work runs."""
    lower = pane.lower()
    return ("compacting" in lower) or ("compact…" in lower) or ("compact..." in lower)


def watch_compact(transport: HerdrTransport, pane_id: str,
                  max_wait_s: int = 180,
                  poll_s: float = 2.0,
                  grace_s: int = 15,
                  message_thread_id: int | None = None) -> None:
    """Background watcher: poll one Herdr pane and notify on completion.

    State machine:
      1. Wait up to grace_s for 'Compacting' text to appear.
      2. Once seen, wait for it to disappear → send ✅ notification.
      3. If grace elapses without seeing it → send ⚠️ (CLI may have ignored).
      4. If max_wait elapses mid-compact → send ⏱️ timeout notification.
    """
    start = time.time()
    seen_compacting = False

    while time.time() - start < max_wait_s:
        time.sleep(poll_s)
        pane = _pane_text(transport, pane_id)
        compacting_now = _is_compacting(pane)

        if compacting_now:
            seen_compacting = True
            continue

        if seen_compacting:
            elapsed = int(time.time() - start)
            tg_reply(
                f"✅ {pane_id} /compact 완료 ({elapsed}초)",
                message_thread_id=message_thread_id,
            )
            return

        if (time.time() - start) > grace_s:
            tg_reply(
                "⚠️ /compact 감지 실패 — CLI가 명령을 인식 못 했을 수 있음. /screen으로 확인.",
                message_thread_id=message_thread_id,
            )
            return

    tg_reply(
        f"⏱️ /compact 타임아웃 ({max_wait_s}초) — 여전히 진행 중일 수 있음.",
        message_thread_id=message_thread_id,
    )


WATCHERS = {
    "compact": watch_compact,
}


# --- Prompt watcher (always-on) ---
#
# Detects active AskUserQuestion modals and permission prompts so the user
# gets notified on Telegram when Claude Code is waiting for input. Without
# this, an idle remote user has no way of knowing a prompt appeared without
# polling /screen manually.

# Cursor char Claude Code uses to mark the currently-selected option.
# Permission prompts render "❯ 1. Yes" while AskUserQuestion renders
# "❯ 1. A) ..." — both start with `❯ ` followed by a digit+period.
_PROMPT_OPTION_RE = re.compile(r"^\s*[❯>]\s*(\d+)\.\s")
_PROMPT_CONT_RE = re.compile(r"^\s*(\d+)\.\s")
_WORKING_RE = re.compile(r"\bWorking\s*\(([^)\n]*)", re.IGNORECASE)
# Lines that are mostly box-drawing / divider chars — stop context scan here
# so TUI frame lines don't pollute the notification preview.
_DIVIDER_CHARS = set("─━═╌╍╴╶╸╺│┃┆┇┊┋┌┍┎┏┐┑┒┓└┕┖┗┘┙┚┛━╸╺")


def _is_divider(line: str) -> bool:
    """Only a line made mostly of box-drawing characters counts as a divider.

    Blank lines are NOT dividers — Claude Code renders an empty line between
    the question and the option block, and treating that as a stop would
    clip the question from the notification preview.
    """
    stripped = line.strip()
    if not stripped:
        return False
    non_space = [c for c in stripped if not c.isspace()]
    if not non_space:
        return False
    divider_count = sum(1 for c in non_space if c in _DIVIDER_CHARS)
    return divider_count / len(non_space) >= 0.8


def detect_prompt(pane: str) -> tuple[str, list[str], int] | None:
    """Look for an active numbered-option prompt in the pane.

    Returns (hash, preview_lines, cursor_option) if a prompt is detected,
    else None. `hash` is stable for the same visible prompt so repeat polls
    don't re-notify. `preview_lines` is the context + options block to send.
    `cursor_option` is the number currently selected by the `❯` cursor — used
    to detect arrow-key navigation between polls.
    """
    lines = pane.splitlines()
    # Scan from the bottom up. Active prompts sit near the bottom of the pane.
    cursor_idx = None
    for i in range(len(lines) - 1, -1, -1):
        if _PROMPT_OPTION_RE.match(lines[i]):
            cursor_idx = i
            break
    if cursor_idx is None:
        return None
    cursor_match = _PROMPT_OPTION_RE.match(lines[cursor_idx])
    cursor_option = int(cursor_match.group(1)) if cursor_match else 0

    # Collect the full option block. AskUserQuestion often renders an indented
    # description after each `  N. label` line, so we can't require option
    # lines to be strictly consecutive. Allow a small gap of non-divider,
    # non-option lines (the description) between entries.
    MAX_GAP = 3

    def _is_block_line(idx: int) -> bool:
        return bool(
            _PROMPT_CONT_RE.match(lines[idx])
            or _PROMPT_OPTION_RE.match(lines[idx])
        )

    block_start = cursor_idx
    j = cursor_idx - 1
    gap = 0
    while j >= 0 and gap <= MAX_GAP:
        if _is_block_line(j):
            block_start = j
            gap = 0
        elif _is_divider(lines[j]):
            break
        elif lines[j].strip():
            gap += 1
        j -= 1

    block_end = cursor_idx
    k = cursor_idx + 1
    gap = 0
    while k < len(lines) and gap <= MAX_GAP:
        if _is_block_line(k):
            block_end = k
            gap = 0
        elif _is_divider(lines[k]):
            break
        elif lines[k].strip():
            gap += 1
        k += 1

    # Include any description lines trailing the last matched option — these
    # sit between the last numbered line and the next blank/divider boundary.
    k = block_end + 1
    while k < len(lines):
        line = lines[k]
        if _is_divider(line) or _is_block_line(k) or not line.strip():
            break
        block_end = k
        k += 1

    # Context = the question text above the option block. Blank lines are
    # skipped (Claude Code renders an empty line between question and
    # options), but real box-drawing dividers hard-stop the scan so that
    # unrelated TUI chrome / prior output never leaks in. Bounded search
    # window so the scan can't run up the entire pane.
    MAX_CTX_SCAN = 15
    ctx_lines: list[str] = []
    j = block_start - 1
    stop_at = max(-1, block_start - 1 - MAX_CTX_SCAN)
    while j > stop_at and len(ctx_lines) < 4:
        line = lines[j].rstrip()
        if _is_divider(line):
            break
        if line.strip():
            ctx_lines.insert(0, line)
        j -= 1

    options = [lines[k].rstrip() for k in range(block_start, block_end + 1)]
    preview = ctx_lines + options

    # Hash the option block only (not context). Context can flicker across
    # re-renders; options are the stable identity of a prompt. The `❯` cursor
    # marker is stripped so navigating between options doesn't change the hash.
    normalized = [re.sub(r"^[❯>]\s*", "", line.strip()) for line in options]
    digest_input = "\n".join(normalized).encode("utf-8")
    prompt_hash = hashlib.sha256(digest_input).hexdigest()[:12]
    return prompt_hash, preview, cursor_option


@dataclass
class _PaneWorkState:
    working: bool = False
    started_at: float | None = None
    quiet_since: float | None = None


def _working_tail(pane: str, lines: int = 12) -> str:
    non_blank = [line for line in pane.splitlines() if line.strip()]
    return "\n".join(non_blank[-lines:])


def _working_elapsed_seconds(pane: str) -> float:
    """Parse Codex's visible `Working (12m 14s ...)` elapsed duration."""
    matches = list(_WORKING_RE.finditer(_working_tail(pane)))
    if not matches:
        return 0.0
    body = matches[-1].group(1)
    total = 0
    for suffix, multiplier in (("h", 3600), ("m", 60), ("s", 1)):
        match = re.search(rf"(\d+)\s*{suffix}\b", body, re.IGNORECASE)
        if match:
            total += int(match.group(1)) * multiplier
    return float(total)


def _pane_is_working(status: str, pane: str) -> bool:
    normalized = (status or "unknown").casefold()
    if normalized == "working":
        return True
    if normalized in {"idle", "done", "blocked"}:
        return False
    tail = _working_tail(pane)
    return bool(
        _WORKING_RE.search(tail)
        or "esc to interrupt" in tail.casefold()
    )


def _update_work_state(
    state: _PaneWorkState,
    *,
    working_now: bool,
    blocked_now: bool,
    pane: str,
    now: float,
    settle_s: float = 5.0,
) -> float | None:
    """Return duration after a settled work completion."""
    if working_now:
        if not state.working:
            elapsed_hint = _working_elapsed_seconds(pane)
            state.working = True
            state.started_at = now - elapsed_hint
        state.quiet_since = None
        return None

    if blocked_now:
        # A permission/question prompt is not completion. Preserve the cycle.
        state.quiet_since = None
    elif state.working:
        if state.quiet_since is None:
            state.quiet_since = now
        if now - state.quiet_since < max(0.0, settle_s):
            return None
        started_at = state.started_at if state.started_at is not None else now
        result = max(0.0, now - started_at)
        state.working = False
        state.started_at = None
        state.quiet_since = None
        return result
    return None


def _marker_sent_since(
    pane_id: str,
    since_epoch: float,
    path: Path,
) -> bool:
    """Return whether tg_notify delivered this pane's marked message."""
    return marker_sent_since(path, pane_id, since_epoch)


def _outbound_sent_since(
    pane_id: str,
    since_epoch: float,
    path: Path = OUTBOUND_FILE,
) -> bool:
    return _marker_sent_since(pane_id, since_epoch, path)


def _briefing_sent_since(
    pane_id: str,
    since_epoch: float,
    path: Path = BRIEFING_FILE,
) -> bool:
    return _marker_sent_since(pane_id, since_epoch, path)


def _briefing_fallback_action(
    pending: _PendingBriefing,
    *,
    working_now: bool,
    now_monotonic: float,
    delay_s: float,
    expire_s: float = 300.0,
) -> str | None:
    """Advance one pending fallback and return ``send`` or ``clear``."""
    if now_monotonic - pending.injected_monotonic >= max(expire_s, delay_s):
        return "clear"
    if working_now:
        if pending.working_since is None:
            pending.working_since = now_monotonic
            return None
        if now_monotonic - pending.working_since >= max(0.0, delay_s):
            return "send"
        return None
    if pending.working_since is not None:
        return "clear"
    return None


def _clear_pending_briefing(pane_id: str, expected: _PendingBriefing) -> None:
    with _BRIEFING_LOCK:
        if _BRIEFING_PENDING.get(pane_id) is expected:
            _BRIEFING_PENDING.pop(pane_id, None)


def _process_briefing_fallback(
    pane_id: str,
    *,
    working_now: bool,
    now_monotonic: float,
    delay_s: float,
    briefing_path: Path = BRIEFING_FILE,
    outbound_path: Path = OUTBOUND_FILE,
) -> str | None:
    """Send one low-noise fallback only when the real briefing was missed."""
    with _BRIEFING_LOCK:
        pending = _BRIEFING_PENDING.get(pane_id)
    if pending is None:
        return None

    if (
        _briefing_sent_since(pane_id, pending.injected_epoch, briefing_path)
        or _outbound_sent_since(pane_id, pending.injected_epoch, outbound_path)
    ):
        _clear_pending_briefing(pane_id, pending)
        return "acknowledged"

    action = _briefing_fallback_action(
        pending,
        working_now=working_now,
        now_monotonic=now_monotonic,
        delay_s=delay_s,
    )
    if action == "clear":
        _clear_pending_briefing(pane_id, pending)
        return "cleared"
    if action != "send":
        return None

    delivered = tg_reply(
        f"[{pane_id} · {pending.label}]\n\n"
        "작업 지시가 정상 전달되어 현재 작업을 진행 중입니다.\n\n"
        "작업 전 브리핑 전송이 확인되지 않아 자동으로 상태를 알려드립니다.",
        briefing=True,
    )
    if not delivered:
        return "retry"
    _clear_pending_briefing(pane_id, pending)
    log(f"🛟 briefing fallback sent {pane_id} ({delay_s:.1f}s without marker)")
    return "sent"


def _completion_preview(raw: str, max_chars: int = 900) -> str:
    """Extract the last Codex final-answer block without tool logs or TUI chrome."""
    lines = raw.rstrip("\n").splitlines()
    worked = [i for i, line in enumerate(lines) if "Worked for" in line]
    selected: list[str] = []
    if worked:
        end = worked[-1]
        starts = [
            i for i in range(end - 1, -1, -1)
            if lines[i].lstrip().startswith("•")
        ]
        if starts:
            selected = lines[starts[0]:end]
    if not selected:
        body, _chrome = _split_body_chrome(lines)
        selected = body[-16:]
    selected = _collapse_tui_noise(selected)
    if selected:
        selected[0] = re.sub(r"^\s*•\s?", "", selected[0])
    text = "\n".join(selected).strip()
    if len(text) > max_chars:
        text = text[:max_chars].rstrip() + "\n…(잘림)"
    return text


def _format_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    parts = []
    if hours:
        parts.append(f"{hours}시간")
    if minutes:
        parts.append(f"{minutes}분")
    if secs or not parts:
        parts.append(f"{secs}초")
    return " ".join(parts)


def watch_prompts(transport: HerdrTransport, interval_s: float = 3.0) -> None:
    """Watch every open agent pane for prompts and settled completions.

    Runs as a daemon thread for the lifetime of the poller. Notification is
    delayed so the user has a chance to handle the prompt locally before
    Telegram pings. If the `❯` cursor moves to a different option during the
    delay window, we infer the user is engaging at the CLI and skip the
    notification entirely. Same prompt is never notified twice.
    """
    try:
        delay = float(os.environ.get("PROMPT_NOTIFY_DELAY_S", "15"))
    except ValueError:
        delay = 15.0
    try:
        completion_min_s = float(
            os.environ.get("COMPLETION_NOTIFY_MIN_S", "300")
        )
    except ValueError:
        completion_min_s = 300.0
    try:
        briefing_fallback_s = float(
            os.environ.get("BRIEFING_FALLBACK_DELAY_S", "30")
        )
    except ValueError:
        briefing_fallback_s = 30.0
    Key = tuple[str, str]  # (pane_id, prompt_hash)
    pending: dict[Key, tuple[float, int]] = {}
    engaged: set[Key] = set()
    decided: set[Key] = set()
    work_states: dict[str, _PaneWorkState] = {}
    log(
        f"👀 all-pane watcher started (prompt_delay={delay:.1f}s, "
        f"completion_min={completion_min_s:.1f}s, "
        f"briefing_fallback={briefing_fallback_s:.1f}s)"
    )
    while True:
        try:
            time.sleep(interval_s)
            seen: set[Key] = set()
            open_panes: set[str] = set()
            for choice in transport.panes():
                if choice.agent == "shell":
                    continue
                open_panes.add(choice.pane_id)
                pane = _pane_text(transport, choice.pane_id)
                prompt_result = detect_prompt(pane) if pane else None
                now = time.monotonic()
                state = work_states.setdefault(
                    choice.pane_id, _PaneWorkState()
                )
                working_now = _pane_is_working(choice.status, pane)
                _process_briefing_fallback(
                    choice.pane_id,
                    working_now=working_now,
                    now_monotonic=now,
                    delay_s=briefing_fallback_s,
                )
                completion = _update_work_state(
                    state,
                    working_now=working_now,
                    blocked_now=(
                        choice.status.casefold() == "blocked"
                        or prompt_result is not None
                    ),
                    pane=pane,
                    now=now,
                )
                if completion is not None:
                    duration_s = completion
                    replied_directly = _outbound_sent_since(
                        choice.pane_id,
                        time.time() - duration_s - 15.0,
                    )
                    if replied_directly:
                        log(
                            f"🤫 completion notif suppressed {choice.pane_id} "
                            "(direct Telegram reply already delivered)"
                        )
                    elif duration_s < completion_min_s:
                        log(
                            f"🤫 completion notif suppressed {choice.pane_id} "
                            f"(short task {duration_s:.1f}s)"
                        )
                    else:
                        try:
                            raw = transport.read(
                                choice.pane_id,
                                source="recent-unwrapped",
                                lines=120,
                            )
                            preview = _completion_preview(raw)
                        except HerdrError:
                            preview = ""
                        message = (
                            f"[{choice.pane_id} · {choice.label}]\n\n"
                            f"✅ 작업 완료\n"
                            f"소요: {_format_duration(duration_s)}"
                        )
                        if preview:
                            message += f"\n\n최근 결과:\n{preview}"
                        message += (
                            f"\n\n추가 지시: /at {choice.pane_id} <메시지>\n"
                            f"화면 확인: /at {choice.pane_id} /screen"
                        )
                        tg_reply(
                            message,
                            completion=True,
                            reply_markup=(
                                None
                                if thread_for_pane(choice.pane_id, TOPICS_FILE)
                                else _completion_keyboard(choice.pane_id)
                            ),
                        )
                        log(
                            f"✅ completion notif sent {choice.pane_id} "
                            f"({duration_s:.1f}s)"
                        )

                if prompt_result is None:
                    continue
                prompt_hash, preview, cursor_option = prompt_result
                key = (choice.pane_id, prompt_hash)
                seen.add(key)
                if key in decided:
                    continue
                if key not in pending:
                    pending[key] = (time.monotonic(), cursor_option)
                    continue
                first_seen, initial_cursor = pending[key]
                if cursor_option != initial_cursor:
                    engaged.add(key)
                elapsed = time.monotonic() - first_seen
                if elapsed < delay:
                    continue
                decided.add(key)
                if key in engaged:
                    log(
                        f"🤫 suppressed notif {choice.pane_id} "
                        f"(cursor moved during {delay:.1f}s window)"
                    )
                    continue
                body = "\n".join(preview)
                if len(body) > 1500:
                    body = body[:1500] + "\n…(잘림)"
                tg_reply(
                    f"[{choice.pane_id} · {choice.label}]\n\n"
                    f"🔔 {choice.agent} 응답 대기\n\n{body}\n\n"
                    f"응답: /at {choice.pane_id} /1  (또는 /2 /yes /no /esc)\n"
                    f"기본 대상으로 전환: /use {choice.pane_id}"
                )

            stale = (set(pending) | engaged | decided) - seen
            for key in stale:
                pending.pop(key, None)
                engaged.discard(key)
                decided.discard(key)
            for pane_id in set(work_states) - open_panes:
                work_states.pop(pane_id, None)
                with _BRIEFING_LOCK:
                    _BRIEFING_PENDING.pop(pane_id, None)
        except Exception as e:
            # Never let this thread die; just log and keep going.
            log(f"⚠️ prompt watcher error: {e}")
            time.sleep(interval_s)


def start_watcher(name: str, transport: HerdrTransport, pane_id: str) -> None:
    fn = WATCHERS.get(name)
    if not fn:
        log(f"⚠️ unknown watcher: {name}")
        return
    message_thread_id = _current_reply_thread()
    t = threading.Thread(
        target=fn,
        args=(transport, pane_id),
        kwargs={"message_thread_id": message_thread_id},
        daemon=True,
    )
    t.start()
    log(f"👀 watcher started: {name} ({pane_id})")


def send_screen_png(terminal_app: str = "") -> None:
    out = BASE_DIR / "photos" / f"screen-{int(time.time())}.png"
    out.parent.mkdir(exist_ok=True)
    window_id = _resolve_window_id(terminal_app) if terminal_app else None
    scope = f"window:{terminal_app}" if window_id else "fullscreen"
    cmd = _resolve_screenshot_cmd(out, window_id=window_id)
    if cmd is None:
        msg = (
            "❌ screenshot 도구를 찾을 수 없음. "
            "macOS는 screencapture, Linux는 grim/gnome-screenshot/scrot/maim 중 하나 필요"
        )
        log(f"⚠️ {msg}")
        tg_reply(msg)
        return
    try:
        subprocess.run(cmd, check=True, timeout=10, capture_output=True, text=True)
        out.chmod(0o600)
        args = [str(TG_NOTIFY), f"📸 screenshot ({scope})", "--photo", str(out)]
        message_thread_id = _current_reply_thread()
        if message_thread_id:
            args.extend(["--thread_id", str(message_thread_id)])
        subprocess.run(
            args, check=True, timeout=20, capture_output=True, text=True,
        )
    except Exception as e:
        log(f"⚠️ screen_png failed ({scope}): {e}")
        tg_reply(f"❌ screenshot 실패: {e}")


def download_photo(
    token: str,
    file_id: str,
    file_unique_id: str = "",
    *,
    max_bytes: int = PHOTO_MAX_BYTES,
) -> str | None:
    """Telegram getFile API로 사진 다운로드, 로컬 경로 반환."""
    photos_dir = BASE_DIR / "photos"
    photos_dir.mkdir(mode=0o700, exist_ok=True)
    photos_dir.chmod(0o700)
    temp_path: Path | None = None
    try:
        url = f"https://api.telegram.org/bot{token}/getFile?file_id={file_id}"
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if not data.get("ok"):
            return None
        file_path = data["result"]["file_path"]
        dl_url = f"https://api.telegram.org/file/bot{token}/{file_path}"
        ext = Path(file_path).suffix or ".jpg"
        identity = file_unique_id or file_id
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]
        local_name = f"telegram-{digest}{ext}"
        local_path = photos_dir / local_name
        temp_path = photos_dir / f".{local_name}.{os.getpid()}.tmp"
        download_request = urllib.request.Request(dl_url)
        with urllib.request.urlopen(
            download_request, timeout=PHOTO_DOWNLOAD_TIMEOUT_S
        ) as response, temp_path.open("wb") as output:
            raw_length = getattr(response, "headers", {}).get("Content-Length")
            if raw_length and int(raw_length) > max_bytes:
                raise ValueError(
                    f"Telegram image exceeds local limit ({max_bytes} bytes)"
                )
            total = 0
            while True:
                chunk = response.read(PHOTO_DOWNLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(
                        f"Telegram image exceeds local limit ({max_bytes} bytes)"
                    )
                output.write(chunk)
        temp_path.chmod(0o600)
        os.replace(temp_path, local_path)
        local_path.chmod(0o600)
        log(f"📷 photo saved: {local_path}")
        return str(local_path)
    except Exception as e:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
        log(f"⚠️ photo download failed: {e}")
        return None


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text())
        except Exception:
            pass
    return {"last_update_id": 0}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_name(STATE_FILE.name + ".tmp")
    tmp.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    tmp.chmod(0o600)
    os.replace(tmp, STATE_FILE)
    STATE_FILE.chmod(0o600)


def append_inbox(update: dict) -> None:
    rotate_if_large(INBOX_FILE)
    with INBOX_FILE.open("a") as f:
        f.write(json.dumps(update, ensure_ascii=False) + "\n")


class TelegramRateLimited(Exception):
    """Raised when Telegram returns 429. `retry_after` is seconds to wait."""
    def __init__(self, retry_after: int, message: str = "") -> None:
        super().__init__(message or f"rate limited, retry after {retry_after}s")
        self.retry_after = retry_after


class TelegramAuthError(Exception):
    """401 (bad token) or 404 (malformed URL). Not retryable without human fix."""


class TelegramConflict(Exception):
    """409 — another poller holds getUpdates. Backoff hard to avoid duel."""


def get_updates(token: str, offset: int) -> list[dict]:
    params = {
        "offset": offset,
        "timeout": LONG_POLL_TIMEOUT,
        "allowed_updates": json.dumps(["message", "edited_message", "callback_query"]),
    }
    url = f"https://api.telegram.org/bot{token}/getUpdates?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url)
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        # Telegram returns structured JSON even on error responses.
        try:
            body = json.loads(e.read().decode("utf-8"))
        except Exception:
            body = {}
        code = e.code
        desc = body.get("description", "")
        retry_after = int(body.get("parameters", {}).get("retry_after", 0) or 0)
        if code == 429:
            # Prefer the server's Retry-After; fall back to header, then 1s.
            header_ra = int(e.headers.get("Retry-After", "0") or 0)
            wait = max(retry_after, header_ra, 1)
            raise TelegramRateLimited(wait, desc) from e
        if code in (401, 404):
            raise TelegramAuthError(f"{code} {desc}") from e
        if code == 409:
            raise TelegramConflict(desc) from e
        raise RuntimeError(f"Telegram HTTP {code}: {desc}") from e
    if not data.get("ok"):
        raise RuntimeError(f"Telegram API error: {data}")
    return data.get("result", [])


def answer_callback_query(token: str, callback_query_id: str, text: str,
                          *, show_alert: bool = False) -> None:
    """Acknowledge a Telegram inline-button press and clear its spinner."""
    payload = urllib.parse.urlencode({
        "callback_query_id": callback_query_id,
        "text": text[:200],
        "show_alert": "true" if show_alert else "false",
    }).encode("utf-8")
    url = f"https://api.telegram.org/bot{token}/answerCallbackQuery"
    req = urllib.request.Request(url, data=payload, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if not data.get("ok"):
            raise RuntimeError(data.get("description") or "Telegram API error")
    except Exception as e:
        log(f"⚠️ answerCallbackQuery failed: {e}")


def extract_summary(update: dict) -> str:
    callback = update.get("callback_query") or {}
    if callback:
        frm = callback.get("from", {}) or {}
        who = frm.get("first_name") or frm.get("username") or f"id={frm.get('id')}"
        data = str(callback.get("data") or "")
        return f"{who}: button {data[:80]}"
    msg = update.get("message") or update.get("edited_message") or {}
    frm = msg.get("from", {}) or {}
    who = frm.get("first_name") or frm.get("username") or f"id={frm.get('id')}"
    text = msg.get("text") or msg.get("caption") or "(non-text)"
    return f"{who}: {text[:80]}"


def extract_private_summary(update: dict) -> str:
    callback = update.get("callback_query") or {}
    if callback:
        return "callback_query"
    msg = update.get("message") or update.get("edited_message") or {}
    if msg.get("photo"):
        return "photo"
    if msg.get("document"):
        return "document"
    if msg.get("text") or msg.get("caption"):
        return "text"
    return "non-text"


def _pane_callback_data(action: str, pane_id: str) -> str:
    data = f"herdr:{action}:{pane_id}"
    if len(data.encode("utf-8")) > 64:
        raise ValueError("Telegram callback_data exceeds 64 bytes")
    return data


def _pane_list_payload(transport: HerdrTransport,
                       active_pane_id: str = "") -> tuple[str, dict | None]:
    choices = transport.panes()
    if not choices:
        return "❌ 열린 Herdr pane이 없음", None
    lines = ["🐑 열린 Herdr pane"]
    keyboard = []
    for choice in choices[:60]:
        marker = "✅" if choice.pane_id == active_pane_id else "▫️"
        lines.append(
            f"{marker} {choice.pane_id} · {choice.label} "
            f"[{choice.agent}/{choice.status}]"
        )
        keyboard.append([{
            "text": f"{marker} {choice.pane_id} · {choice.label}"[:48],
            "callback_data": _pane_callback_data("select", choice.pane_id),
        }])
    if len(choices) > 60:
        lines.append(f"…외 {len(choices) - 60}개")
    lines.append("\n버튼으로 선택하거나 /use <pane-id> 사용")
    return "\n".join(lines), {"inline_keyboard": keyboard}


def _pane_list_text(transport: HerdrTransport, active_pane_id: str = "") -> str:
    return _pane_list_payload(transport, active_pane_id)[0]


def _completion_keyboard(pane_id: str) -> dict:
    return {
        "inline_keyboard": [[
            {
                "text": "🎯 이 pane 선택",
                "callback_data": _pane_callback_data("select", pane_id),
            },
            {
                "text": "📺 화면 보기",
                "callback_data": _pane_callback_data("screen", pane_id),
            },
        ]]
    }


def _active_pane_id(state: dict, transport: HerdrTransport) -> str:
    pane_id = str(state.get("active_pane_id") or "").strip()
    if not pane_id:
        return ""
    try:
        transport.get_pane(pane_id)
        return pane_id
    except HerdrError:
        # Fail closed. Never replace a vanished pane with whichever pane is focused.
        return ""


def _target_for_result(result: CommandResult, state: dict,
                       transport: HerdrTransport,
                       forced_pane_id: str = "") -> str:
    bound = str(result.metadata.get("target_pane_id") or "").strip()
    return bound or forced_pane_id or _active_pane_id(state, transport)


def handle_command_result(result: CommandResult, transport: HerdrTransport,
                          state: dict, *, terminal_app: str = "",
                          depth: int = 0,
                          forced_pane_id: str = "") -> None:
    """Execute a dispatched command against an explicit, validated pane."""
    if result.action == "pane_list":
        text, keyboard = _pane_list_payload(
            transport,
            _active_pane_id(state, transport),
        )
        tg_reply(text, reply_markup=keyboard)
        return

    if result.action == "pane_select":
        if not result.payload:
            tg_reply("사용법: /use <pane-id 또는 정확한 pane 라벨>")
            return
        try:
            choice = transport.resolve_pane(result.payload)
        except (PaneNotFound, PaneAmbiguous, HerdrError) as e:
            tg_reply(f"❌ pane 선택 실패: {e}\n\n{_pane_list_text(transport)}")
            return
        state["active_pane_id"] = choice.pane_id
        save_state(state)
        tg_reply(
            f"✅ 기본 pane: {choice.pane_id} · {choice.label} "
            f"[{choice.agent}/{choice.status}]"
        )
        return

    if result.action == "pane_current":
        pane_id = forced_pane_id or _active_pane_id(state, transport)
        if not pane_id:
            tg_reply("❌ 선택된 pane 없음. /panes 후 /use <pane-id>.")
            return
        try:
            choice = transport.resolve_pane(pane_id)
            tg_reply(
                f"✅ 현재 pane: {choice.pane_id} · {choice.label} "
                f"[{choice.agent}/{choice.status}]"
            )
        except HerdrError as e:
            tg_reply(f"❌ 현재 pane 확인 실패: {e}")
        return

    if result.action == "targeted":
        if depth > 0:
            tg_reply("❌ /at 중첩은 지원하지 않음")
            return
        try:
            choice = transport.resolve_pane(str(result.metadata.get("selector") or ""))
        except (PaneNotFound, PaneAmbiguous, HerdrError) as e:
            tg_reply(f"❌ /at 대상 선택 실패: {e}")
            return
        nested = dispatch(
            result.payload,
            target_pane_id=choice.pane_id,
            requester_user_id=str(
                result.metadata.get("requester_user_id") or ""
            ),
        )
        if nested.action in ("pane_select", "pane_list", "pane_current", "targeted"):
            tg_reply("❌ /at 뒤에는 pane 명령이 아닌 메시지나 에이전트 명령을 사용해.")
            return
        nested.metadata.setdefault("target_pane_id", choice.pane_id)
        handle_command_result(
            nested, transport, state,
            terminal_app=terminal_app,
            depth=depth + 1,
            forced_pane_id=forced_pane_id,
        )
        return

    if result.action in ("confirm_required", "status_reply"):
        tg_reply(result.reply_text)
        return

    if result.action == "screen_png":
        send_screen_png(terminal_app)
        return

    pane_id = _target_for_result(
        result, state, transport, forced_pane_id=forced_pane_id
    )
    if not pane_id:
        tg_reply("❌ 선택된 pane 없음 또는 닫힘. /panes 후 /use <pane-id>.")
        return
    try:
        transport.get_pane(pane_id)
    except HerdrError as e:
        tg_reply(f"❌ 대상 pane을 사용할 수 없음: {e}\n/panes에서 다시 선택해.")
        return

    feedback_baseline = (
        _pane_text(transport, pane_id)
        if result.metadata.get("screen_feedback") else ""
    )
    success = False
    if result.action == "fallback_prefix":
        success = inject_to_agent(transport, pane_id, result.payload)
    elif result.action == "raw_inject":
        success = send_raw_slash(transport, pane_id, result.payload)
        if success:
            watcher_name = result.metadata.get("watch")
            if watcher_name:
                start_watcher(watcher_name, transport, pane_id)
    elif result.action == "key_inject":
        success = send_keys_seq(transport, pane_id, result.keys)
    elif result.action == "screen_text":
        send_screen_text(transport, pane_id, int(result.payload))
        success = True
    elif result.action == "restart_agent":
        success = handle_restart_agent(transport, pane_id, result.payload)
    else:
        log(f"⚠️ unknown action: {result.action}")
        tg_reply(f"❌ 지원하지 않는 내부 action: {result.action}")
        return

    if success and result.metadata.get("screen_feedback"):
        start_interactive_screen_feedback(
            transport,
            pane_id,
            baseline=feedback_baseline,
        )

    if not success and result.action not in ("screen_text", "restart_agent"):
        tg_reply(f"❌ {pane_id} 전송 실패. /panes와 /screen으로 상태를 확인해.")
    elif success and result.reply_text and result.action != "restart_agent":
        tg_reply(f"{result.reply_text} · pane {pane_id}")


def handle_callback_query(callback: dict, token: str,
                          transport: HerdrTransport, state: dict) -> None:
    """Handle fail-closed Herdr pane buttons from Telegram."""
    callback_id = str(callback.get("id") or "")
    data = str(callback.get("data") or "")
    if data.startswith("herdr:choice:"):
        choice_parts = data.split(":", 3)
        if (
            len(choice_parts) != 4
            or choice_parts[2] not in set("0123456789")
        ):
            answer_callback_query(
                token, callback_id, "지원하지 않는 선택 버튼이야.", show_alert=True,
            )
            return
        digit, pane_id = choice_parts[2], choice_parts[3]
        try:
            pane = transport.resolve_pane(pane_id)
        except (PaneNotFound, PaneAmbiguous, HerdrError) as e:
            answer_callback_query(
                token, callback_id, f"pane을 사용할 수 없어: {e}", show_alert=True,
            )
            return
        baseline = _pane_text(transport, pane.pane_id)
        if not send_keys_seq(transport, pane.pane_id, (digit, "Enter")):
            answer_callback_query(
                token, callback_id, "선택 입력에 실패했어.", show_alert=True,
            )
            return
        answer_callback_query(
            token, callback_id, f"{pane.pane_id}에 {digit}번 선택 전달",
        )
        start_interactive_screen_feedback(
            transport,
            pane.pane_id,
            baseline=baseline,
        )
        log(f"🔢 inline choice {digit} sent {pane.pane_id} ({pane.label})")
        return

    parts = data.split(":", 2)
    if len(parts) != 3 or parts[0] != "herdr":
        answer_callback_query(
            token, callback_id, "지원하지 않는 버튼이야.", show_alert=True,
        )
        return

    action, pane_id = parts[1], parts[2]
    try:
        choice = transport.resolve_pane(pane_id)
    except (PaneNotFound, PaneAmbiguous, HerdrError) as e:
        answer_callback_query(
            token, callback_id, f"pane을 사용할 수 없어: {e}", show_alert=True,
        )
        return

    if action == "select":
        previous_pane_id = str(state.get("active_pane_id") or "")
        state["active_pane_id"] = choice.pane_id
        save_state(state)
        if previous_pane_id == choice.pane_id:
            confirmation = (
                f"✅ 이미 기본 pane으로 선택됨: "
                f"{choice.pane_id} · {choice.label}"
            )
        else:
            confirmation = (
                f"✅ 기본 pane 변경 완료: {choice.pane_id} · {choice.label}\n"
                "이제 평문 메시지는 이 pane으로 전달돼."
            )
        answer_callback_query(
            token,
            callback_id,
            confirmation,
        )
        tg_reply(confirmation)
        log(f"🎯 inline pane selected {choice.pane_id} ({choice.label})")
        return

    if action == "screen":
        answer_callback_query(
            token, callback_id, f"📺 {choice.pane_id} 화면 가져오는 중",
        )
        send_screen_text(transport, choice.pane_id, DEFAULT_TAIL_LINES)
        log(f"📺 inline screen requested {choice.pane_id} ({choice.label})")
        return

    answer_callback_query(
        token, callback_id, "지원하지 않는 버튼이야.", show_alert=True,
    )


def _sync_topics_once(token: str, chat_id: str,
                      transport: HerdrTransport) -> None:
    choices = transport.panes()
    labels = {choice.pane_id: choice.label for choice in choices}
    changes = sync_topics(token, chat_id, choices, TOPICS_FILE)
    for action, pane_id, thread_id in changes:
        label = labels.get(pane_id, pane_id)
        if action == "created":
            tg_reply(
                f"🐑 Herdr pane 연결 완료\n\n"
                f"{pane_id} · {label}\n\n"
                "이 토픽에 보내는 메시지는 이 pane으로만 전달됩니다.",
                message_thread_id=thread_id,
            )
        log(f"🧵 topic {action} {pane_id} → thread {thread_id}")


def watch_topics(token: str, chat_id: str, transport: HerdrTransport,
                 interval_s: float = 15.0) -> None:
    """Keep open Herdr panes mapped to private Telegram topics."""
    log(f"🧵 pane-topic watcher started (interval={interval_s:.1f}s)")
    while True:
        time.sleep(interval_s)
        try:
            _sync_topics_once(token, chat_id, transport)
        except (TelegramTopicError, HerdrError, OSError) as exc:
            log(f"⚠️ topic sync failed: {exc}")


def _message_thread_id(update: dict) -> int | None:
    callback = update.get("callback_query") or {}
    message = (
        callback.get("message")
        or update.get("message")
        or update.get("edited_message")
        or {}
    )
    try:
        value = int(message.get("message_thread_id") or 0)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _pane_for_message_thread(message_thread_id: int | None) -> str:
    """Resolve explicit topics and the topic-less General conversation.

    Telegram omits ``message_thread_id`` for messages in General. The local
    topic map uses the sentinel thread ID 1 so General can stay permanently
    bound to a pane without depending on the mutable global /use selection.
    """
    logical_thread_id = message_thread_id if message_thread_id is not None else 1
    return pane_for_thread(logical_thread_id, TOPICS_FILE)


def main() -> None:
    os.umask(0o077)
    _harden_private_files()
    env = load_env()
    token = env["TELEGRAM_BOT_TOKEN"]
    chat_id = env.get("TELEGRAM_CHAT_ID", "").strip()
    if not chat_id:
        log("❌ TELEGRAM_CHAT_ID not found in .env")
        sys.exit(1)
    herdr_session = env.get("HERDR_SESSION", "default").strip() or "default"
    default_pane = env.get("HERDR_DEFAULT_PANE", "").strip()
    terminal_app = env.get("TERMINAL_APP", "")
    os.environ["PROMPT_NOTIFY_DELAY_S"] = env.get("PROMPT_NOTIFY_DELAY_S", "15")
    os.environ["COMPLETION_NOTIFY_MIN_S"] = env.get(
        "COMPLETION_NOTIFY_MIN_S", "300"
    )
    os.environ["BRIEFING_FALLBACK_DELAY_S"] = env.get(
        "BRIEFING_FALLBACK_DELAY_S", "30"
    )
    store_inbox = env.get("STORE_INBOX", "0").strip() == "1"
    log_message_preview = env.get("LOG_MESSAGE_PREVIEW", "0").strip() == "1"
    try:
        photo_max_bytes = int(
            env.get("PHOTO_MAX_BYTES", str(PHOTO_MAX_BYTES)).strip()
        )
    except ValueError:
        log("❌ PHOTO_MAX_BYTES must be a positive integer")
        sys.exit(2)
    if photo_max_bytes < 1:
        log("❌ PHOTO_MAX_BYTES must be a positive integer")
        sys.exit(2)
    allowed_ids = parse_allowed_ids(env)
    state = load_state()
    state.setdefault("last_update_id", 0)
    transport = HerdrTransport(session=herdr_session)
    topic_mode = env.get("TOPIC_MODE", "auto").strip().casefold()
    if topic_mode not in {"auto", "on", "off"}:
        log("❌ TOPIC_MODE must be auto, on, or off")
        sys.exit(2)
    if topic_mode == "off":
        topics_enabled = False
    elif topic_mode == "on":
        topics_enabled = True
    else:
        try:
            topics_enabled = topics_available(token, chat_id)
        except TelegramTopicError as exc:
            topics_enabled = False
            log(f"⚠️ topic capability check failed; continuing without topics: {exc}")

    if not state.get("active_pane_id") and default_pane:
        try:
            state["active_pane_id"] = transport.resolve_pane(default_pane).pane_id
            save_state(state)
        except HerdrError as e:
            log(f"⚠️ HERDR_DEFAULT_PANE 선택 실패: {e}")

    log(f"🚀 tg_poll started (last_update_id={state['last_update_id']}, "
        f"herdr_session={herdr_session}, "
        f"active_pane={state.get('active_pane_id') or 'NONE'}, "
        f"allowlist={len(allowed_ids)} ids)")
    removed = cleanup_old_photos()
    if removed:
        log(f"🧹 cleaned {removed} stale screenshot(s) older than 7 days")

    if topics_enabled:
        try:
            _sync_topics_once(token, chat_id, transport)
        except (TelegramTopicError, HerdrError, OSError) as exc:
            log(f"⚠️ initial topic sync failed: {exc}")
    else:
        log("🧵 Telegram topics disabled; using /panes and /use routing")

    # Always-on watchers cover every currently open Herdr pane.
    threading.Thread(target=watch_prompts, args=(transport,), daemon=True).start()
    if topics_enabled:
        threading.Thread(
            target=watch_topics,
            args=(token, chat_id, transport),
            daemon=True,
        ).start()

    backoff = 1.0
    consecutive_failures = 0
    MAX_CONSECUTIVE_FAILURES = 100  # launchd/systemd가 재기동
    while True:
        try:
            offset = state["last_update_id"] + 1
            updates = get_updates(token, offset)
            backoff = 1.0  # 성공하면 리셋
            consecutive_failures = 0
            for u in updates:
                message_thread_id = _message_thread_id(u)
                _set_reply_thread(message_thread_id)
                state["last_update_id"] = max(state["last_update_id"], u["update_id"])

                # After migration to a private forum group, ignore the old
                # one-to-one bot chat (and every unrelated chat) completely.
                # This keeps a stale private-chat message from being injected
                # into a Herdr pane or answered in the configured group.
                if chat_id_of(u) != chat_id:
                    log("🚫 blocked update from unrelated chat")
                    continue

                # Allowlist gate. Empty `allowed_ids` only reaches here if
                # Empty allowlist reaches here only after both accept-all
                # acknowledgement flags passed environment parsing.
                if allowed_ids and user_id_of(u) not in allowed_ids:
                    log("🚫 blocked update from unauthorized user")
                    continue

                # Retention and message previews happen only after both the
                # configured-chat and allowed-user gates have passed.
                if store_inbox:
                    append_inbox(u)
                summary = (
                    extract_summary(u)
                    if log_message_preview else extract_private_summary(u)
                )
                log(f"📥 update_id={u['update_id']} — {summary}")

                callback = u.get("callback_query") or {}
                if callback:
                    handle_callback_query(callback, token, transport, state)
                    continue

                msg = u.get("message") or u.get("edited_message") or {}
                topic_pane_id = _pane_for_message_thread(message_thread_id)
                if (
                    message_thread_id
                    and message_thread_id != 1
                    and not topic_pane_id
                ):
                    tg_reply(
                        "❌ 이 토픽은 열린 Herdr pane과 연결되어 있지 않아. "
                        "General에서 /panes를 확인해줘.",
                        message_thread_id=message_thread_id,
                    )
                    continue
                text = msg.get("text") or msg.get("caption") or ""
                photos = msg.get("photo")
                doc = msg.get("document") or {}

                # 사진(및 이미지 document)은 Herdr 여부와 무관하게 항상
                # photos/ 에 저장 — 선택한 원격 에이전트가 디스크에서 직접 읽는다.
                photo_paths: list[str] = []
                if photos:
                    best = photos[-1]
                    local = download_photo(
                        token,
                        best["file_id"],
                        str(best.get("file_unique_id") or ""),
                        max_bytes=photo_max_bytes,
                    )
                    if local:
                        photo_paths.append(local)
                elif str(doc.get("mime_type", "")).startswith("image/"):
                    local = download_photo(
                        token,
                        doc["file_id"],
                        str(doc.get("file_unique_id") or ""),
                        max_bytes=photo_max_bytes,
                    )
                    if local:
                        photo_paths.append(local)

                if photo_paths:
                    injected = False
                    pane_id = (
                        topic_pane_id or _active_pane_id(state, transport)
                    )
                    if pane_id:
                        parts = [f"[이미지: {p}]" for p in photo_paths]
                        if text:
                            parts.append(text)
                        injected = inject_to_agent(transport, pane_id, " ".join(parts))
                    if not injected:
                        tg_reply(
                            f"📥 이미지 저장됨: {photo_paths[0]}\n"
                            "pane이 선택되지 않았습니다. /panes 후 /use <pane-id>를 보내세요."
                        )
                    continue

                if not text:
                    continue

                result: CommandResult = dispatch(
                    text,
                    target_pane_id=(
                        topic_pane_id or _active_pane_id(state, transport)
                    ),
                    requester_user_id=user_id_of(u),
                )
                handle_command_result(
                    result,
                    transport,
                    state,
                    terminal_app=terminal_app,
                    forced_pane_id=topic_pane_id,
                )
            if updates:
                save_state(state)
        except TelegramRateLimited as e:
            # 429 — honor server's retry_after, do NOT exponential backoff on top.
            wait = e.retry_after
            log(f"⏳ Telegram 429 rate limited — sleeping {wait}s (server request)")
            time.sleep(wait)
            # Do not bump consecutive_failures: rate limit is benign, not an outage.
        except TelegramAuthError as e:
            log(f"🔑 Auth error: {e}. Check TELEGRAM_BOT_TOKEN in .env. "
                f"Sleeping 5min before retry.")
            time.sleep(300)
            consecutive_failures += 1
        except TelegramConflict as e:
            # Another getUpdates poller is active. Sleep long to avoid a duel.
            log(f"⚔️ Polling conflict: {e}. Sleeping 30s.")
            time.sleep(30)
            consecutive_failures += 1
        except urllib.error.URLError as e:
            log(f"⚠️ Network error: {e} — retry in {backoff:.1f}s")
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)
            consecutive_failures += 1
        except Exception as e:
            log(f"❌ Unexpected error: {e} — retry in {backoff:.1f}s")
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)
            consecutive_failures += 1
        if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            log(f"💀 {consecutive_failures} consecutive failures — exiting so "
                f"launchd/systemd can restart cleanly")
            sys.exit(1)


if __name__ == "__main__":
    main()
