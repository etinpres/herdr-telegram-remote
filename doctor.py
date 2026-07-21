#!/usr/bin/env python3
"""Read-only installation checks for Herdr Telegram Remote."""
from __future__ import annotations

import argparse
import getpass
import json
import plistlib
import re
import shlex
import stat
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

import install_agent_rules
from env_utils import load_env_file


BASE_DIR = Path(__file__).resolve().parent
MIN_HERDR = (0, 7, 4)
MIN_PYTHON = (3, 10, 0)


def load_env(path: Path) -> dict[str, str]:
    return load_env_file(path)


def parse_version(text: str) -> tuple[int, int, int] | None:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
    if not match:
        return None
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def run(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, text=True, timeout=10)


def daemon_python_from_service(
    *,
    platform_name: str | None = None,
    home: Path | None = None,
    username: str | None = None,
) -> str:
    """Return the interpreter configured for the installed background service."""
    platform_name = platform_name or sys.platform
    home = home or Path.home()
    username = username or getpass.getuser()
    if platform_name == "darwin":
        plist_path = (
            home / "Library" / "LaunchAgents" / f"com.{username}.tg-poll.plist"
        )
        try:
            with plist_path.open("rb") as handle:
                arguments = plistlib.load(handle).get("ProgramArguments") or []
        except (FileNotFoundError, OSError, plistlib.InvalidFileException):
            return ""
        return str(arguments[0]) if arguments else ""

    unit_path = home / ".config" / "systemd" / "user" / "tg-poll.service"
    try:
        lines = unit_path.read_text(encoding="utf-8").splitlines()
    except (FileNotFoundError, OSError):
        return ""
    exec_start = next(
        (line.split("=", 1)[1] for line in lines if line.startswith("ExecStart=")),
        "",
    )
    try:
        arguments = shlex.split(exec_start)
    except ValueError:
        return ""
    return arguments[0] if arguments else ""


def check_daemon_python(
    report: "Report",
    *,
    platform_name: str | None = None,
    home: Path | None = None,
    username: str | None = None,
) -> None:
    interpreter = daemon_python_from_service(
        platform_name=platform_name,
        home=home,
        username=username,
    )
    if not interpreter:
        report.warn("tg_poll service interpreter could not be determined")
        return
    try:
        result = run([interpreter, "--version"])
    except (OSError, subprocess.TimeoutExpired) as exc:
        report.warn(f"tg_poll service Python could not be executed: {interpreter} ({exc})")
        return
    version_text = result.stdout + result.stderr
    version = parse_version(version_text)
    if result.returncode == 0 and version and version >= MIN_PYTHON:
        report.ok(f"tg_poll service Python {'.'.join(map(str, version))} ({interpreter})")
        return
    shown = ".".join(map(str, version)) if version else "unknown"
    report.warn(
        f"tg_poll service uses Python {shown} at {interpreter}; "
        "project support target is 3.10+"
    )


def telegram_call(token: str, method: str, params: dict[str, str] | None = None) -> dict:
    query = urllib.parse.urlencode(params or {})
    url = f"https://api.telegram.org/bot{token}/{method}"
    if query:
        url += f"?{query}"
    with urllib.request.urlopen(url, timeout=15) as response:
        data = json.loads(response.read().decode("utf-8"))
    if not data.get("ok"):
        raise RuntimeError(data.get("description") or f"Telegram {method} failed")
    return data.get("result") or {}


class Report:
    def __init__(self) -> None:
        self.failures = 0
        self.warnings = 0

    def ok(self, message: str) -> None:
        print(f"[OK] {message}")

    def warn(self, message: str) -> None:
        self.warnings += 1
        print(f"[WARN] {message}")

    def fail(self, message: str) -> None:
        self.failures += 1
        print(f"[FAIL] {message}")


def check_rules(report: Report) -> None:
    for agent, target in install_agent_rules.default_targets().items():
        try:
            text = target.read_text(encoding="utf-8")
            current = install_agent_rules._managed_span(text) is not None
        except (OSError, ValueError):
            current = False
        if current:
            report.ok(f"{agent} managed Telegram rule: {target}")
        else:
            report.warn(f"{agent} managed Telegram rule missing: {target}")


def check_integrations(report: Report, herdr: str) -> None:
    result = run([herdr, "integration", "status"])
    if result.returncode != 0:
        report.fail("could not read Herdr integration status")
        return
    lines = result.stdout.splitlines()
    for agent in ("codex", "claude"):
        line = next((item for item in lines if item.startswith(f"{agent}:")), "")
        if "current" in line:
            report.ok(f"Herdr {agent} integration is current")
        else:
            report.warn(f"Herdr {agent} integration is not current")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", type=Path, default=BASE_DIR / ".env")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    report = Report()

    if sys.version_info >= (3, 10):
        report.ok(f"Python {sys.version.split()[0]}")
    else:
        report.fail("Python 3.10 or newer is required")
    check_daemon_python(report)

    herdr = shutil_which("herdr")
    if not herdr:
        report.fail("herdr executable not found")
    else:
        version_result = run([herdr, "--version"])
        version = parse_version(version_result.stdout + version_result.stderr)
        if version and version >= MIN_HERDR:
            report.ok(f"Herdr {'.'.join(map(str, version))}")
        else:
            report.fail("Herdr 0.7.4 or newer is required")
        status = run([herdr, "status", "server"])
        status_text = status.stdout + status.stderr
        if status.returncode == 0 and "compatible: yes" in status_text:
            report.ok("Herdr server is running and protocol-compatible")
        else:
            report.fail("Herdr server is not running or protocol-incompatible")
        check_integrations(report, herdr)

    check_rules(report)

    if not args.env_file.exists():
        report.fail(f"environment file missing: {args.env_file}")
        env: dict[str, str] = {}
    else:
        env = load_env(args.env_file)
        mode = stat.S_IMODE(args.env_file.stat().st_mode)
        if mode & 0o077:
            report.fail(f"environment file must be private (mode is {mode:o}, want 600)")
        else:
            report.ok("environment file permissions are private")
        for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "ALLOWED_USER_IDS"):
            if env.get(key):
                report.ok(f"{key} is configured")
            else:
                report.fail(f"{key} is missing")

    if not args.offline and env.get("TELEGRAM_BOT_TOKEN"):
        try:
            bot = telegram_call(env["TELEGRAM_BOT_TOKEN"], "getMe")
            report.ok(f"Telegram bot authenticated: @{bot.get('username') or 'unknown'}")
            chat_id = env.get("TELEGRAM_CHAT_ID", "")
            if chat_id:
                chat = telegram_call(
                    env["TELEGRAM_BOT_TOKEN"], "getChat", {"chat_id": chat_id}
                )
                chat_type = str(chat.get("type") or "unknown")
                report.ok(f"Telegram chat reachable ({chat_type})")
                if chat_type == "supergroup" and not chat.get("is_forum"):
                    report.warn("supergroup topics are disabled; pane topics will not be created")
                if chat_type == "supergroup" and chat.get("is_forum"):
                    membership = telegram_call(
                        env["TELEGRAM_BOT_TOKEN"],
                        "getChatMember",
                        {"chat_id": chat_id, "user_id": str(bot.get("id") or "")},
                    )
                    can_manage = (
                        membership.get("status") == "creator"
                        or membership.get("can_manage_topics") is True
                    )
                    if can_manage:
                        report.ok("Telegram bot can manage forum topics")
                    else:
                        report.fail("Telegram bot needs the Manage Topics permission")
        except Exception as exc:
            report.fail(f"Telegram API check failed: {exc}")

    print(f"\nSummary: {report.failures} failure(s), {report.warnings} warning(s)")
    return 1 if report.failures else 0


def shutil_which(name: str) -> str | None:
    from shutil import which

    return which(name)


if __name__ == "__main__":
    raise SystemExit(main())
