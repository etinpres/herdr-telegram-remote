import plistlib
import subprocess

import doctor


def test_parse_version():
    assert doctor.parse_version("herdr 0.7.4") == (0, 7, 4)
    assert doctor.parse_version("version: 1.2.30\nprotocol: 18") == (1, 2, 30)
    assert doctor.parse_version("unknown") is None


def test_load_env_does_not_execute_shell(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "TOKEN=value\nIGNORED=$(touch should-not-exist)\n# COMMENT=x\n",
        encoding="utf-8",
    )

    values = doctor.load_env(env_file)

    assert values["TOKEN"] == "value"
    assert values["IGNORED"] == "$(touch should-not-exist)"
    assert not (tmp_path / "should-not-exist").exists()


def test_load_env_supports_inline_comments_without_truncating_hashes(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "TOKEN=value # local comment\n"
        "URL=https://example.test/a#fragment\n"
        'QUOTED="value # preserved" # comment\n',
        encoding="utf-8",
    )

    values = doctor.load_env(env_file)

    assert values == {
        "TOKEN": "value",
        "URL": "https://example.test/a#fragment",
        "QUOTED": "value # preserved",
    }


def test_daemon_python_from_launchd_plist(tmp_path):
    plist_path = (
        tmp_path / "Library" / "LaunchAgents" / "com.tester.tg-poll.plist"
    )
    plist_path.parent.mkdir(parents=True)
    with plist_path.open("wb") as handle:
        plistlib.dump({
            "ProgramArguments": ["/usr/bin/python3", "/repo/tg_poll.py"],
        }, handle)

    assert doctor.daemon_python_from_service(
        platform_name="darwin",
        home=tmp_path,
        username="tester",
    ) == "/usr/bin/python3"


def test_daemon_python_from_systemd_unit(tmp_path):
    unit_path = tmp_path / ".config" / "systemd" / "user" / "tg-poll.service"
    unit_path.parent.mkdir(parents=True)
    unit_path.write_text(
        "[Service]\nExecStart=/opt/python 3/bin/python3 /repo/tg_poll.py\n",
        encoding="utf-8",
    )

    assert doctor.daemon_python_from_service(
        platform_name="linux",
        home=tmp_path,
    ) == "/opt/python"


def test_check_daemon_python_warns_for_configured_python39(tmp_path, monkeypatch):
    plist_path = (
        tmp_path / "Library" / "LaunchAgents" / "com.tester.tg-poll.plist"
    )
    plist_path.parent.mkdir(parents=True)
    with plist_path.open("wb") as handle:
        plistlib.dump({"ProgramArguments": ["/usr/bin/python3"]}, handle)
    monkeypatch.setattr(
        doctor,
        "run",
        lambda command: subprocess.CompletedProcess(
            command, 0, stdout="Python 3.9.6\n", stderr=""
        ),
    )
    report = doctor.Report()

    doctor.check_daemon_python(
        report,
        platform_name="darwin",
        home=tmp_path,
        username="tester",
    )

    assert report.warnings == 1


def test_check_daemon_python_accepts_configured_python310(tmp_path, monkeypatch):
    plist_path = (
        tmp_path / "Library" / "LaunchAgents" / "com.tester.tg-poll.plist"
    )
    plist_path.parent.mkdir(parents=True)
    with plist_path.open("wb") as handle:
        plistlib.dump({"ProgramArguments": ["/opt/homebrew/bin/python3"]}, handle)
    monkeypatch.setattr(
        doctor,
        "run",
        lambda command: subprocess.CompletedProcess(
            command, 0, stdout="Python 3.10.9\n", stderr=""
        ),
    )
    report = doctor.Report()

    doctor.check_daemon_python(
        report,
        platform_name="darwin",
        home=tmp_path,
        username="tester",
    )

    assert report.warnings == 0


def test_check_daemon_python_warns_when_interpreter_is_missing(tmp_path, monkeypatch):
    plist_path = (
        tmp_path / "Library" / "LaunchAgents" / "com.tester.tg-poll.plist"
    )
    plist_path.parent.mkdir(parents=True)
    with plist_path.open("wb") as handle:
        plistlib.dump({"ProgramArguments": ["/missing/python3"]}, handle)
    monkeypatch.setattr(
        doctor,
        "run",
        lambda command: (_ for _ in ()).throw(FileNotFoundError(command[0])),
    )
    report = doctor.Report()

    doctor.check_daemon_python(
        report,
        platform_name="darwin",
        home=tmp_path,
        username="tester",
    )

    assert report.warnings == 1
