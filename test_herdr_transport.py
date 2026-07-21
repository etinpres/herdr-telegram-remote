from __future__ import annotations

import json
import subprocess

import pytest

import herdr_transport as ht


def _completed(stdout: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], 0, stdout=stdout, stderr="")


def _snapshot(*panes: dict) -> str:
    return json.dumps({
        "id": "test",
        "result": {"snapshot": {"panes": list(panes)}},
    })


def _pane(pane_id: str, label: str, agent: str = "codex") -> dict:
    pane = {
        "pane_id": pane_id,
        "label": label,
        "workspace_id": pane_id.split(":", 1)[0],
        "tab_id": f"{pane_id.split(':', 1)[0]}:t1",
        "agent_status": "idle",
    }
    if agent:
        pane["agent_session"] = {"agent": agent, "value": "session-id"}
    return pane


def test_lists_every_open_pane(monkeypatch):
    payload = _snapshot(
        _pane("w1:p1", "main", "codex"),
        _pane("w1:p2", "review", "claude"),
        _pane("w2:p1", "logs", ""),
    )
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _completed(payload))
    transport = ht.HerdrTransport(binary="/fake/herdr")
    choices = transport.panes()
    assert [p.pane_id for p in choices] == ["w1:p1", "w1:p2", "w2:p1"]
    assert [p.agent for p in choices] == ["codex", "claude", "shell"]


def test_resolves_exact_id_and_unique_label(monkeypatch):
    payload = _snapshot(
        _pane("w1:p1", "main"),
        _pane("w1:p2", "Romance Chat"),
    )
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _completed(payload))
    transport = ht.HerdrTransport(binary="/fake/herdr")
    assert transport.resolve_pane("w1:p2").label == "Romance Chat"
    assert transport.resolve_pane("romance chat").pane_id == "w1:p2"


def test_duplicate_label_fails_closed(monkeypatch):
    payload = _snapshot(_pane("w1:p1", "same"), _pane("w1:p2", "same"))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _completed(payload))
    with pytest.raises(ht.PaneAmbiguous):
        ht.HerdrTransport(binary="/fake/herdr").resolve_pane("same")


def test_missing_pane_fails_closed(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _completed(_snapshot()))
    with pytest.raises(ht.PaneNotFound):
        ht.HerdrTransport(binary="/fake/herdr").resolve_pane("w9:p9")


def test_send_prompt_uses_explicit_session_and_pane(monkeypatch):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        if argv[-3:] == ["pane", "get", "w1:p4"]:
            return _completed(json.dumps({
                "result": {"pane": _pane("w1:p4", "chat", "codex")}
            }))
        return _completed("{}")

    monkeypatch.setattr(subprocess, "run", fake_run)
    transport = ht.HerdrTransport(session="default", binary="/fake/herdr")
    transport.send_prompt("w1:p4", "hello")
    assert calls[-1] == [
        "/fake/herdr", "--session", "default",
        "pane", "run", "w1:p4", "hello",
    ]


def test_plain_prompt_refuses_shell_pane(monkeypatch):
    def fake_run(argv, **kwargs):
        if argv[-4:] == ["pane", "process-info", "--pane", "w1:p3"]:
            return _completed(json.dumps({
                "result": {"process_info": {
                    "foreground_processes": [{
                        "name": "zsh",
                        "argv": ["zsh", "-c", "echo codex"],
                    }],
                }}
            }))
        return _completed(json.dumps({
            "result": {"pane": _pane("w1:p3", "shell", "")}
        }))

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(ht.PaneHasNoAgent):
        ht.HerdrTransport(binary="/fake/herdr").send_prompt("w1:p3", "ls")


def test_send_prompt_allows_resumed_codex_before_metadata_catches_up(monkeypatch):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        if argv[-3:] == ["pane", "get", "w1:p1"]:
            return _completed(json.dumps({
                "result": {"pane": _pane("w1:p1", "main", "")}
            }))
        if argv[-4:] == ["pane", "process-info", "--pane", "w1:p1"]:
            return _completed(json.dumps({
                "result": {"process_info": {
                    "foreground_processes": [{
                        "name": "codex-0.144.5",
                        "argv": ["/opt/codex-0.144.5", "resume", "session-id"],
                    }],
                }}
            }))
        return _completed("{}")

    monkeypatch.setattr(subprocess, "run", fake_run)
    transport = ht.HerdrTransport(session="default", binary="/fake/herdr")
    transport.send_prompt("w1:p1", "hello after resume")

    assert calls[-1] == [
        "/fake/herdr", "--session", "default",
        "pane", "run", "w1:p1", "hello after resume",
    ]


def test_read_uses_requested_source_and_line_count(monkeypatch):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        if argv[-3:] == ["pane", "get", "w1:p1"]:
            return _completed(json.dumps({
                "result": {"pane": _pane("w1:p1", "main")}
            }))
        return _completed("pane output")

    monkeypatch.setattr(subprocess, "run", fake_run)
    out = ht.HerdrTransport(binary="/fake/herdr").read(
        "w1:p1", source="recent-unwrapped", lines=75,
    )
    assert out == "pane output"
    assert calls[-1][-7:] == [
        "pane", "read", "w1:p1", "--source", "recent-unwrapped", "--lines", "75",
    ]
