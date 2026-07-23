from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parent
SCRIPT = ROOT / "tg_notify.sh"


def _fake_environment(tmp_path: Path) -> tuple[dict[str, str], Path, Path]:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "TELEGRAM_BOT_TOKEN=test-token\nTELEGRAM_CHAT_ID=12345\n",
        encoding="utf-8",
    )
    outbound = tmp_path / "outbound.jsonl"
    briefings = tmp_path / "briefings.jsonl"
    topics = tmp_path / "topics.json"
    curl_args = tmp_path / "curl-args.json"
    fake_curl = tmp_path / "curl"
    fake_curl.write_text(
        """#!/bin/bash
python3 - "$@" <<'PY'
import json
import os
import sys
from pathlib import Path
Path(os.environ["FAKE_CURL_ARGS"]).write_text(
    json.dumps(sys.argv[1:], ensure_ascii=False), encoding="utf-8"
)
print('{"ok":true,"result":{"message_id":777}}')
PY
""",
        encoding="utf-8",
    )
    fake_curl.chmod(0o755)

    env = os.environ.copy()
    env.pop("HERDR_ENV", None)
    env.pop("HERDR_PANE_ID", None)
    env.update({
        "TG_NOTIFY_ENV_FILE": str(env_file),
        "TG_NOTIFY_OUTBOUND_FILE": str(outbound),
        "TG_NOTIFY_BRIEFING_FILE": str(briefings),
        "TG_NOTIFY_TOPICS_FILE": str(topics),
        "FAKE_CURL_ARGS": str(curl_args),
        "PATH": f"{tmp_path}{os.pathsep}{env.get('PATH', '')}",
    })
    return env, outbound, curl_args


def _send(
    tmp_path: Path,
    *args: str,
    herdr: bool = False,
) -> tuple[Path, list[str], str]:
    env, outbound, curl_args = _fake_environment(tmp_path)
    if herdr:
        env["HERDR_ENV"] = "1"
        env["HERDR_PANE_ID"] = "w1:p1"
    result = subprocess.run(
        [str(SCRIPT), *args],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "✅ 777" in result.stdout
    return (
        outbound,
        json.loads(curl_args.read_text(encoding="utf-8")),
        result.stdout,
    )


def test_final_reply_formats_buttons_and_writes_completion_marker(tmp_path):
    outbound, curl_args, stdout = _send(
        tmp_path,
        "[w1:p4 · Romance Chat] 첫 문단.\\n\\n둘째 문단.",
        herdr=True,
    )

    text_arg = next(arg for arg in curl_args if arg.startswith("text="))
    assert text_arg == "text=[w1:p4 · 완료 · Romance Chat]\n\n첫 문단.\n\n둘째 문단."
    markup_arg = next(arg for arg in curl_args if arg.startswith("reply_markup="))
    assert "herdr:select:w1:p4" in markup_arg
    assert "herdr:screen:w1:p4" in markup_arg
    marker = json.loads(outbound.read_text(encoding="utf-8"))
    assert marker["pane_id"] == "w1:p4"
    assert "📨 Telegram으로 보낸 최종 답변" in stdout
    assert "[w1:p4 · 완료 · Romance Chat]\n\n첫 문단.\n\n둘째 문단." in stdout


def test_pane_reply_routes_to_mapped_topic_without_navigation_buttons(tmp_path):
    (tmp_path / "topics.json").write_text(
        json.dumps({
            "version": 1,
            "panes": {
                "w1:p4": {"thread_id": 404, "label": "Romance Chat"},
            },
        }),
        encoding="utf-8",
    )
    outbound, curl_args, _stdout = _send(
        tmp_path,
        "[w1:p4 · Romance Chat] 토픽 답장",
        herdr=True,
    )

    assert "message_thread_id=404" in curl_args
    assert not any(arg.startswith("reply_markup=") for arg in curl_args)
    marker = json.loads(outbound.read_text(encoding="utf-8"))
    assert marker["thread_id"] == 404


def test_recall_note_before_explicit_header_routes_to_header_pane(tmp_path):
    (tmp_path / "topics.json").write_text(
        json.dumps({
            "version": 1,
            "panes": {
                "w1:p1": {"thread_id": 101, "label": "Orca"},
                "w1:p4": {"thread_id": 404, "label": "Romance Chat"},
            },
        }),
        encoding="utf-8",
    )
    outbound, curl_args, _stdout = _send(
        tmp_path,
        (
            "회수 노트: 관련 기억을 불러왔어.\n\n"
            "[w1:p4 · 완료 · Romance Chat]\n\n작업을 마쳤어."
        ),
        herdr=True,
    )

    assert "message_thread_id=404" in curl_args
    assert "message_thread_id=101" not in curl_args
    assert not any(arg.startswith("reply_markup=") for arg in curl_args)
    marker = json.loads(outbound.read_text(encoding="utf-8"))
    assert marker["pane_id"] == "w1:p4"
    assert marker["thread_id"] == 404


def test_unprefixed_herdr_reply_falls_back_to_current_pane(tmp_path):
    (tmp_path / "topics.json").write_text(
        json.dumps({
            "version": 1,
            "panes": {
                "w1:p1": {"thread_id": 101, "label": "Orca"},
            },
        }),
        encoding="utf-8",
    )
    outbound, curl_args, _stdout = _send(
        tmp_path,
        "회수 노트: 관련 기억을 불러왔어.\n\n작업을 마쳤어.",
        herdr=True,
    )

    assert "message_thread_id=101" in curl_args
    assert not any(arg.startswith("reply_markup=") for arg in curl_args)
    marker = json.loads(outbound.read_text(encoding="utf-8"))
    assert marker["pane_id"] == "w1:p1"
    assert marker["thread_id"] == 101


def test_pane_reply_routes_general_sentinel_without_thread_parameter(tmp_path):
    (tmp_path / "topics.json").write_text(
        json.dumps({
            "version": 1,
            "panes": {
                "w1:p1": {"thread_id": 1, "label": "herdr"},
            },
        }),
        encoding="utf-8",
    )
    outbound, curl_args, _stdout = _send(
        tmp_path,
        "[w1:p1 · herdr] General 답장",
        herdr=True,
    )

    assert not any(arg.startswith("message_thread_id=") for arg in curl_args)
    assert not any(arg.startswith("reply_markup=") for arg in curl_args)
    marker = json.loads(outbound.read_text(encoding="utf-8"))
    assert marker["thread_id"] == 1


def test_explicit_thread_id_routes_unprefixed_poller_reply(tmp_path):
    _outbound, curl_args, _stdout = _send(
        tmp_path,
        "화면 결과",
        "--thread_id",
        "202",
    )

    assert "message_thread_id=202" in curl_args


def test_briefing_has_no_buttons_and_does_not_write_completion_marker(tmp_path):
    outbound, curl_args, stdout = _send(
        tmp_path,
        "[w1:p5 · Smartstore] 작업 방향을 먼저 확인할게. 구현을 시작하겠어.",
        "--briefing",
        herdr=True,
    )

    text_arg = next(arg for arg in curl_args if arg.startswith("text="))
    assert text_arg == (
        "text=[w1:p5 · 브리핑 · Smartstore]\n\n"
        "작업 방향을 먼저 확인할게.\n\n구현을 시작하겠어."
    )
    assert not any(arg.startswith("reply_markup=") for arg in curl_args)
    assert not outbound.exists()
    marker = json.loads((tmp_path / "briefings.jsonl").read_text(encoding="utf-8"))
    assert marker["pane_id"] == "w1:p5"
    assert "📨 Telegram으로 보낸 최종 답변" not in stdout


def test_progress_alert_has_no_buttons_or_markers_and_is_not_final(tmp_path):
    outbound, curl_args, stdout = _send(
        tmp_path,
        (
            "[w1:p5 · Smartstore] ⚠️ 중간 알림. "
            "승인 데이터 불일치를 발견했어. 원격 변경은 아직 실행되지 않았어. "
            "현재 상태를 다시 봉인한 뒤 계속할게."
        ),
        "--progress",
        herdr=True,
    )

    text_arg = next(arg for arg in curl_args if arg.startswith("text="))
    assert text_arg == (
        "text=[w1:p5 · 중간 · Smartstore]\n\n"
        "⚠️ 중간 알림.\n\n"
        "승인 데이터 불일치를 발견했어.\n\n"
        "원격 변경은 아직 실행되지 않았어.\n\n"
        "현재 상태를 다시 봉인한 뒤 계속할게."
    )
    assert not any(arg.startswith("reply_markup=") for arg in curl_args)
    assert not outbound.exists()
    assert not (tmp_path / "briefings.jsonl").exists()
    assert "📨 Telegram으로 보낸 최종 답변" not in stdout


def test_briefing_and_progress_are_mutually_exclusive(tmp_path):
    env, _outbound, _curl_args = _fake_environment(tmp_path)
    result = subprocess.run(
        [str(SCRIPT), "[w1:p1 · herdr] 중간 알림", "--briefing", "--progress"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    assert "cannot be used together" in result.stderr


def test_completion_marker_rotates_before_append(tmp_path):
    env, outbound, curl_args = _fake_environment(tmp_path)
    outbound.write_bytes(b"x" * (5 * 1024 * 1024))

    subprocess.run(
        [str(SCRIPT), "[w1:p1 · herdr] rotation test"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )

    assert outbound.with_suffix(".jsonl.1").stat().st_size == 5 * 1024 * 1024
    assert json.loads(outbound.read_text(encoding="utf-8"))["pane_id"] == "w1:p1"
    assert outbound.stat().st_mode & 0o777 == 0o600
    assert curl_args.exists()


def test_standalone_completion_flag_adds_kind_without_cli_mirror(tmp_path):
    _outbound, curl_args, stdout = _send(
        tmp_path,
        "[w1:p4 · Romance Chat] 자동 완료 알림",
        "--completion",
    )

    text_arg = next(arg for arg in curl_args if arg.startswith("text="))
    assert text_arg == "text=[w1:p4 · 완료 · Romance Chat]\n\n자동 완료 알림"
    assert "📨 Telegram으로 보낸 최종 답변" not in stdout


def test_standalone_poller_send_does_not_mirror_into_daemon_stdout(tmp_path):
    _outbound, _curl_args, stdout = _send(
        tmp_path,
        "중앙 poller 알림",
    )

    assert "📨 Telegram으로 보낸 최종 답변" not in stdout
    assert "중앙 poller 알림" not in stdout


def test_long_message_is_limited_before_telegram_send(tmp_path):
    _outbound, curl_args, _stdout = _send(
        tmp_path,
        "[w1:p1 · herdr] " + "😀" * 2500,
    )

    text_arg = next(arg for arg in curl_args if arg.startswith("text="))
    text = text_arg.removeprefix("text=")
    assert len(text.encode("utf-16-le")) // 2 <= 3900
    assert text.endswith("…(Telegram 길이 제한으로 잘림)")


def test_media_caption_uses_smaller_limit(tmp_path):
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(b"photo")
    _outbound, curl_args, _stdout = _send(
        tmp_path,
        "[w1:p1 · herdr] " + "가" * 2000,
        "--photo",
        str(photo),
    )

    caption_arg = next(arg for arg in curl_args if arg.startswith("caption="))
    caption = caption_arg.removeprefix("caption=")
    assert len(caption.encode("utf-16-le")) // 2 <= 1000
    assert caption.endswith("…(Telegram 길이 제한으로 잘림)")
