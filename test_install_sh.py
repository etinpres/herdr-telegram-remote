import os
import shutil
import subprocess
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent


def _write_executable(path: Path, body: str) -> None:
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


def _clean_clone(tmp_path: Path) -> Path:
    clone = tmp_path / "clone"
    shutil.copytree(
        BASE_DIR,
        clone,
        ignore=shutil.ignore_patterns(
            ".git",
            ".env",
            ".pytest_cache",
            ".ruff_cache",
            "__pycache__",
            "*.log",
        ),
    )
    (clone / ".env").write_text("TELEGRAM_BOT_TOKEN=test\n", encoding="utf-8")
    return clone


def test_rules_only_install_and_uninstall_use_isolated_agent_homes(tmp_path):
    codex_home = tmp_path / "codex"
    claude_home = tmp_path / "claude"
    codex_home.mkdir()
    claude_home.mkdir()
    (codex_home / "AGENTS.md").write_text("# Codex existing\n", encoding="utf-8")
    (claude_home / "CLAUDE.md").write_text("# Claude existing\n", encoding="utf-8")
    env = {
        **os.environ,
        "HOME": str(tmp_path / "home"),
        "CODEX_HOME": str(codex_home),
        "CLAUDE_CONFIG_DIR": str(claude_home),
    }

    subprocess.run(
        ["bash", "install.sh", "--rules-only", "--agents", "both"],
        cwd=BASE_DIR,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )

    for target in (codex_home / "AGENTS.md", claude_home / "CLAUDE.md"):
        text = target.read_text(encoding="utf-8")
        assert "HERDR_TELEGRAM_REMOTE_START" in text
        assert str((BASE_DIR / "tg_notify.sh").resolve()) in text

    subprocess.run(
        [
            "bash",
            "install.sh",
            "--uninstall",
            "--rules-only",
            "--agents",
            "both",
        ],
        cwd=BASE_DIR,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )

    assert (codex_home / "AGENTS.md").read_text(encoding="utf-8") == (
        "# Codex existing\n"
    )
    assert (claude_home / "CLAUDE.md").read_text(encoding="utf-8") == (
        "# Claude existing\n"
    )


def test_macos_service_template_uses_actual_clone_path(tmp_path):
    clone = _clean_clone(tmp_path)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _write_executable(fake_bin / "uname", 'printf "Darwin\\n"')
    _write_executable(fake_bin / "herdr", 'printf "herdr 0.7.4\\n"')
    _write_executable(fake_bin / "launchctl", "exit 0")
    env = {
        **os.environ,
        "HOME": str(tmp_path / "home"),
        "CODEX_HOME": str(tmp_path / "codex"),
        "CLAUDE_CONFIG_DIR": str(tmp_path / "claude"),
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
    }

    subprocess.run(
        ["bash", "install.sh", "--skip-herdr-integrations"],
        cwd=clone,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )

    plist = next((tmp_path / "home/Library/LaunchAgents").glob("*.plist"))
    text = plist.read_text(encoding="utf-8")
    assert str(clone / "tg_poll.py") in text
    assert "__INSTALL_DIR__" not in text
    assert "__PYTHON__" not in text
    assert "StandardOutPath" not in text
    assert "StandardErrorPath" not in text
    assert "launchd.out.log" not in text
    assert "launchd.err.log" not in text


def test_linux_service_template_uses_actual_clone_path(tmp_path):
    clone = _clean_clone(tmp_path)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _write_executable(fake_bin / "uname", 'printf "Linux\\n"')
    _write_executable(fake_bin / "herdr", 'printf "herdr 0.7.4\\n"')
    _write_executable(fake_bin / "systemctl", "exit 0")
    _write_executable(fake_bin / "loginctl", 'printf "Linger=yes\\n"')
    env = {
        **os.environ,
        "HOME": str(tmp_path / "home"),
        "CODEX_HOME": str(tmp_path / "codex"),
        "CLAUDE_CONFIG_DIR": str(tmp_path / "claude"),
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
    }

    subprocess.run(
        ["bash", "install.sh", "--skip-herdr-integrations"],
        cwd=clone,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )

    unit = tmp_path / "home/.config/systemd/user/tg-poll.service"
    text = unit.read_text(encoding="utf-8")
    assert str(clone / "tg_poll.py") in text
    assert "__INSTALL_DIR__" not in text
    assert "__PYTHON__" not in text
    assert "StandardOutput=null" in text
    assert "StandardError=journal" in text
    assert "append:" not in text
