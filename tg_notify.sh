#!/bin/bash
# tg_notify.sh — send agent messages and files through Telegram Bot API
# 사용법:
#   tg_notify.sh "메시지 텍스트"
#   tg_notify.sh "메시지" --photo /path/to/image.png
#   tg_notify.sh "메시지" --doc /path/to/file.mp4
#   tg_notify.sh "메시지" --reply_to <message_id>
#   tg_notify.sh "메시지" --reply_markup '<inline-keyboard-json>'
#   tg_notify.sh "메시지" --thread_id <message_thread_id>
#   tg_notify.sh "작업 전 브리핑" --briefing
#   tg_notify.sh "중대한 오류 또는 계획 변경" --progress
#   tg_notify.sh "중앙 watcher 완료 알림" --completion

set -euo pipefail
umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_PATH="${TG_NOTIFY_ENV_FILE:-${SCRIPT_DIR}/.env}"
OUTBOUND_PATH="${TG_NOTIFY_OUTBOUND_FILE:-${SCRIPT_DIR}/outbound.jsonl}"
BRIEFING_PATH="${TG_NOTIFY_BRIEFING_FILE:-${SCRIPT_DIR}/briefings.jsonl}"
TOPICS_PATH="${TG_NOTIFY_TOPICS_FILE:-${SCRIPT_DIR}/topics.json}"
read_env_value() {
  python3 - "$ENV_PATH" "$1" "$SCRIPT_DIR" <<'PY'
import sys

path, wanted, script_dir = sys.argv[1:4]
sys.path.insert(0, script_dir)
from env_utils import load_env_file

print(load_env_file(__import__("pathlib").Path(path)).get(wanted, ""), end="")
PY
}

TELEGRAM_BOT_TOKEN="$(read_env_value TELEGRAM_BOT_TOKEN)"
TELEGRAM_CHAT_ID="$(read_env_value TELEGRAM_CHAT_ID)"

: "${TELEGRAM_BOT_TOKEN:?TELEGRAM_BOT_TOKEN not set in .env}"
: "${TELEGRAM_CHAT_ID:?TELEGRAM_CHAT_ID not set in .env}"

CHAT_ID="${TELEGRAM_CHAT_ID}"
API="https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}"

if [ $# -eq 0 ]; then
  echo "Usage: $0 \"message text\" [--photo path | --doc path] [--reply_to id] [--reply_markup json] [--thread_id id] [--briefing | --progress | --completion]" >&2
  exit 1
fi

TEXT="$1"
shift

PHOTO=""
DOC=""
REPLY_TO=""
REPLY_MARKUP=""
THREAD_ID=""
BRIEFING=0
PROGRESS=0
COMPLETION=0

while [ $# -gt 0 ]; do
  case "$1" in
    --photo) PHOTO="$2"; shift 2 ;;
    --doc)   DOC="$2";   shift 2 ;;
    --reply_to) REPLY_TO="$2"; shift 2 ;;
    --reply_markup) REPLY_MARKUP="$2"; shift 2 ;;
    --thread_id) THREAD_ID="$2"; shift 2 ;;
    --briefing) BRIEFING=1; shift ;;
    --progress) PROGRESS=1; shift ;;
    --completion) COMPLETION=1; shift ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done

if [ $((BRIEFING + PROGRESS + COMPLETION)) -gt 1 ]; then
  echo "--briefing, --progress, and --completion cannot be used together" >&2
  exit 1
fi

# Normalize agent replies before sending. Telegram counts UTF-16 units and caps
# normal messages at 4096, media captions at 1024; leave safety headroom.
if [ -n "$PHOTO" ] || [ -n "$DOC" ]; then
  TEXT_LIMIT=1000
else
  TEXT_LIMIT=3900
fi
COMPACT_FORMAT=$((BRIEFING || PROGRESS))
if [ "$BRIEFING" -eq 1 ]; then
  MESSAGE_KIND="briefing"
elif [ "$PROGRESS" -eq 1 ]; then
  MESSAGE_KIND="progress"
elif [ "$COMPLETION" -eq 1 ] \
  || { [ "${HERDR_ENV:-}" = "1" ] && [ -n "${HERDR_PANE_ID:-}" ]; }; then
  MESSAGE_KIND="completion"
else
  MESSAGE_KIND=""
fi
TEXT="$(python3 "${SCRIPT_DIR}/telegram_format.py" "$TEXT" "$TEXT_LIMIT" "$COMPACT_FORMAT" "$MESSAGE_KIND")"

if [ -n "$THREAD_ID" ] && ! [[ "$THREAD_ID" =~ ^[1-9][0-9]*$ ]]; then
  echo "--thread_id must be a positive integer" >&2
  exit 1
fi

# Resolve the pane once and reuse it for topic routing, buttons, and markers.
# A system-required note may precede the pane header, so scan only the first
# few lines for an explicit header. The current Herdr pane is a fail-closed
# fallback when no header is present; an explicit header always wins.
PANE_ID="$(python3 - "$TEXT" "${HERDR_ENV:-}" "${HERDR_PANE_ID:-}" <<'PY'
import re
import sys

text, herdr_env, herdr_pane_id = sys.argv[1:4]
pane_id = ""
header = re.compile(r"^\[([^\]\s]+)\s+·\s+[^\]]+\]\s*$")
for line in text[:2048].splitlines()[:12]:
    match = header.match(line.strip())
    if match:
        pane_id = match.group(1)
        break
if not pane_id and herdr_env == "1" and re.fullmatch(r"[^\]\s]+", herdr_pane_id):
    pane_id = herdr_pane_id
print(pane_id, end="")
PY
)"

# Resolve the pane to the private Telegram topic created by the poller unless
# the caller supplied a thread explicitly.
if [ -z "$THREAD_ID" ] && [ -n "$PANE_ID" ]; then
  THREAD_ID="$(python3 - "$PANE_ID" "$TOPICS_PATH" <<'PY'
import json
import sys

pane_id, path = sys.argv[1], sys.argv[2]
try:
    with open(path, encoding="utf-8") as handle:
        entry = (json.load(handle).get("panes") or {}).get(pane_id) or {}
    thread_id = int(entry.get("thread_id") or 0)
except (OSError, ValueError, TypeError, json.JSONDecodeError):
    thread_id = 0
if thread_id > 0:
    print(thread_id)
PY
)"
fi

# Telegram's legacy General topic is represented as logical thread 1 in the
# local pane mapping, but sendMessage/sendPhoto/sendDocument must omit
# message_thread_id to deliver there. Keep THREAD_ID for routing/markers and
# use SEND_THREAD_ID only for the actual Bot API request.
SEND_THREAD_ID="$THREAD_ID"
if [ "$SEND_THREAD_ID" = "1" ]; then
  SEND_THREAD_ID=""
fi

# Final replies from a Herdr pane get the same navigation buttons as completion
# notifications in the legacy General chat. Topic-routed messages need no pane
# selection buttons. Briefings and progress alerts stay visually lightweight.
# Explicit --reply_markup always wins (for example, /panes).
if [ -z "$REPLY_MARKUP" ] \
  && [ -z "$THREAD_ID" ] \
  && [ "$BRIEFING" -eq 0 ] \
  && [ "$PROGRESS" -eq 0 ] \
  && [ -n "$PANE_ID" ]; then
  REPLY_MARKUP="$(python3 - "$PANE_ID" <<'PY'
import json
import sys

pane_id = sys.argv[1]
select_data = f"herdr:select:{pane_id}"
screen_data = f"herdr:screen:{pane_id}"
if max(len(select_data.encode()), len(screen_data.encode())) <= 64:
    print(json.dumps({
        "inline_keyboard": [[
            {"text": "🎯 이 pane 선택", "callback_data": select_data},
            {"text": "📺 화면 보기", "callback_data": screen_data},
        ]]
    }, ensure_ascii=False, separators=(",", ":")))
PY
)"
fi

PARSE_RESULT='python3 -c "import json,sys; d=json.load(sys.stdin); ok=bool(d.get(\"ok\")); print(\"✅\" if ok else \"❌\", d.get(\"result\",{}).get(\"message_id\") or d.get(\"description\",\"\")); raise SystemExit(0 if ok else 1)"'

if [ -n "$PHOTO" ]; then
  # sendPhoto는 multipart (-F)
  ARGS=(-F "chat_id=${CHAT_ID}" -F "photo=@${PHOTO}" -F "caption=${TEXT}")
  [ -n "$SEND_THREAD_ID" ] && ARGS+=(-F "message_thread_id=${SEND_THREAD_ID}")
  [ -n "$REPLY_TO" ] && ARGS+=(-F "reply_to_message_id=${REPLY_TO}")
  [ -n "$REPLY_MARKUP" ] && ARGS+=(-F "reply_markup=${REPLY_MARKUP}")
  curl -sS -X POST "${API}/sendPhoto" "${ARGS[@]}" | eval "$PARSE_RESULT"
elif [ -n "$DOC" ]; then
  # sendDocument는 multipart (-F)
  ARGS=(-F "chat_id=${CHAT_ID}" -F "document=@${DOC}" -F "caption=${TEXT}")
  [ -n "$SEND_THREAD_ID" ] && ARGS+=(-F "message_thread_id=${SEND_THREAD_ID}")
  [ -n "$REPLY_TO" ] && ARGS+=(-F "reply_to_message_id=${REPLY_TO}")
  [ -n "$REPLY_MARKUP" ] && ARGS+=(-F "reply_markup=${REPLY_MARKUP}")
  curl -sS -X POST "${API}/sendDocument" "${ARGS[@]}" | eval "$PARSE_RESULT"
else
  # sendMessage는 form-urlencoded (-d)
  ARGS=(-d "chat_id=${CHAT_ID}" --data-urlencode "text=${TEXT}")
  [ -n "$SEND_THREAD_ID" ] && ARGS+=(-d "message_thread_id=${SEND_THREAD_ID}")
  [ -n "$REPLY_TO" ] && ARGS+=(-d "reply_to_message_id=${REPLY_TO}")
  [ -n "$REPLY_MARKUP" ] && ARGS+=(--data-urlencode "reply_markup=${REPLY_MARKUP}")
  curl -sS -X POST "${API}/sendMessage" "${ARGS[@]}" | eval "$PARSE_RESULT"
fi

# Pane-prefixed final replies and briefings leave their respective success
# markers only after Telegram accepted the message. Progress alerts deliberately
# leave neither marker, so they cannot suppress the briefing fallback or the
# final completion reply. No message body or credential is persisted.
if [ "$BRIEFING" -eq 1 ]; then
  MARKER_PATH="${BRIEFING_PATH}"
elif [ "$PROGRESS" -eq 1 ]; then
  MARKER_PATH=""
else
  MARKER_PATH="${OUTBOUND_PATH}"
fi
if [ -n "$MARKER_PATH" ]; then
python3 - "$PANE_ID" "${MARKER_PATH}" "${THREAD_ID}" "$SCRIPT_DIR" <<'PY'
import sys
import time
from pathlib import Path

pane_id, path, raw_thread_id, script_dir = sys.argv[1:5]
sys.path.insert(0, script_dir)
from marker_store import append_marker

if pane_id:
    entry = {
        "timestamp": time.time(),
        "pane_id": pane_id,
    }
    if raw_thread_id:
        entry["thread_id"] = int(raw_thread_id)
    append_marker(Path(path), entry)
PY
fi

# When an agent inside Herdr sends its final Telegram reply, leave the same
# readable result in the pane transcript. The standalone poller has no
# HERDR_PANE_ID, so bot commands and daemon notifications do not flood logs.
# Briefings and progress alerts are already visible as commentary and are not
# repeated as final answers.
if [ "$BRIEFING" -eq 0 ] \
  && [ "$PROGRESS" -eq 0 ] \
  && [ "${HERDR_ENV:-}" = "1" ] \
  && [ -n "${HERDR_PANE_ID:-}" ]; then
  printf '\n📨 Telegram으로 보낸 최종 답변\n%s\n' "$TEXT"
fi
