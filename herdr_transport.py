"""Herdr CLI transport for Telegram remote control.

All pane identifiers are treated as opaque values returned by Herdr.  The
transport never falls back to the UI-focused pane: every operation requires an
explicit pane id so a Telegram command cannot jump to a different agent when
the desktop focus changes.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class HerdrError(RuntimeError):
    """A Herdr CLI request failed or returned an invalid response."""


class PaneNotFound(HerdrError):
    """The requested pane no longer exists."""


class PaneAmbiguous(HerdrError):
    """A human label matched more than one pane."""


class PaneHasNoAgent(HerdrError):
    """Plain chat input was aimed at a pane without a detected agent."""


def resolve_herdr_binary() -> str:
    found = shutil.which("herdr")
    if found:
        return found
    for candidate in (
        "/opt/homebrew/bin/herdr",
        "/usr/local/bin/herdr",
        str(Path.home() / ".local/bin/herdr"),
    ):
        if Path(candidate).is_file():
            return candidate
    return "herdr"


@dataclass(frozen=True)
class PaneChoice:
    pane_id: str
    label: str
    agent: str
    status: str
    workspace_id: str
    tab_id: str


class HerdrTransport:
    def __init__(self, session: str = "default", binary: str | None = None,
                 timeout: float = 5.0) -> None:
        self.session = session or "default"
        self.binary = binary or resolve_herdr_binary()
        self.timeout = timeout

    def _command(self, *args: str) -> list[str]:
        return [self.binary, "--session", self.session, *args]

    def _run(self, *args: str, timeout: float | None = None) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(
                self._command(*args),
                check=True,
                capture_output=True,
                text=True,
                timeout=self.timeout if timeout is None else timeout,
            )
        except FileNotFoundError as exc:
            raise HerdrError(f"herdr 실행 파일을 찾을 수 없음: {self.binary}") from exc
        except subprocess.TimeoutExpired as exc:
            raise HerdrError("Herdr 응답 시간 초과") from exc
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or exc.stdout or str(exc)).strip()
            try:
                parsed = json.loads(detail)
                error = parsed.get("error", parsed)
                if error.get("code") == "pane_not_found":
                    raise PaneNotFound(error.get("message", detail)) from exc
                detail = error.get("message", detail)
            except (json.JSONDecodeError, AttributeError):
                pass
            raise HerdrError(detail or "Herdr 명령 실패") from exc

    def _json(self, *args: str) -> dict[str, Any]:
        proc = self._run(*args)
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise HerdrError("Herdr가 올바른 JSON을 반환하지 않음") from exc
        if "error" in data:
            error = data["error"] or {}
            if error.get("code") == "pane_not_found":
                raise PaneNotFound(error.get("message", "pane not found"))
            raise HerdrError(error.get("message", str(error)))
        return data

    def snapshot(self) -> dict[str, Any]:
        data = self._json("api", "snapshot")
        try:
            return data["result"]["snapshot"]
        except (KeyError, TypeError) as exc:
            raise HerdrError("Herdr snapshot 응답 형식이 예상과 다름") from exc

    @staticmethod
    def _agent_name(pane: dict[str, Any]) -> str:
        direct = str(pane.get("agent") or "").strip()
        if direct:
            return direct
        session = pane.get("agent_session") or {}
        return str(session.get("agent") or "").strip()

    @staticmethod
    def _agent_name_from_process_info(process_info: dict[str, Any]) -> str:
        """Detect a known interactive agent from the foreground executable.

        Herdr can briefly omit ``agent_session`` immediately after ``resume``.
        Checking only the executable (not arbitrary command-line arguments)
        preserves the shell-pane safety boundary while covering that gap.
        """
        known_agents = ("codex", "claude", "pi", "opencode", "omp")
        for process in process_info.get("foreground_processes") or []:
            argv = process.get("argv") or []
            candidates = [process.get("name")]
            if argv:
                candidates.append(argv[0])
            for value in candidates:
                executable = Path(str(value or "")).name.casefold()
                for agent in known_agents:
                    if executable == agent or executable.startswith(f"{agent}-"):
                        return agent
        return ""

    @staticmethod
    def _display_label(pane: dict[str, Any]) -> str:
        for key in ("label", "terminal_title_stripped", "terminal_title"):
            value = str(pane.get(key) or "").strip()
            if value:
                return " ".join(value.split())[:80]
        cwd = str(pane.get("foreground_cwd") or pane.get("cwd") or "").strip()
        if cwd:
            return Path(cwd).name or cwd
        return str(pane.get("pane_id") or "pane")

    def panes(self) -> list[PaneChoice]:
        panes = self.snapshot().get("panes") or []
        result = []
        for pane in panes:
            pane_id = str(pane.get("pane_id") or "").strip()
            if not pane_id:
                continue
            result.append(PaneChoice(
                pane_id=pane_id,
                label=self._display_label(pane),
                agent=self._agent_name(pane) or "shell",
                status=str(pane.get("agent_status") or "unknown"),
                workspace_id=str(pane.get("workspace_id") or ""),
                tab_id=str(pane.get("tab_id") or ""),
            ))
        return sorted(result, key=lambda p: (p.workspace_id, p.tab_id, p.pane_id))

    def get_pane(self, pane_id: str) -> dict[str, Any]:
        data = self._json("pane", "get", pane_id)
        try:
            return data["result"]["pane"]
        except (KeyError, TypeError) as exc:
            raise HerdrError("Herdr pane 응답 형식이 예상과 다름") from exc

    def resolve_pane(self, selector: str) -> PaneChoice:
        selector = (selector or "").strip()
        if not selector:
            raise PaneNotFound("pane 선택자가 비어 있음")
        choices = self.panes()
        for choice in choices:
            if choice.pane_id == selector:
                return choice
        matches = [p for p in choices if p.label.casefold() == selector.casefold()]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            ids = ", ".join(p.pane_id for p in matches)
            raise PaneAmbiguous(f"같은 라벨의 pane이 여러 개임: {ids}")
        raise PaneNotFound(f"pane을 찾을 수 없음: {selector}")

    def send_prompt(self, pane_id: str, text: str) -> None:
        pane = self.get_pane(pane_id)
        agent = self._agent_name(pane)
        if not agent:
            try:
                agent = self._agent_name_from_process_info(
                    self.process_info(pane_id)
                )
            except HerdrError:
                agent = ""
        if not agent:
            raise PaneHasNoAgent(
                f"{pane_id}에는 감지된 에이전트가 없어 평문을 보내지 않음"
            )
        self._run("pane", "run", pane_id, text)

    def send_keys(self, pane_id: str, *keys: str) -> None:
        if not keys:
            return
        self._run("pane", "send-keys", pane_id, *keys)

    def read(self, pane_id: str, source: str = "visible", lines: int = 120) -> str:
        proc = self._run(
            "pane", "read", pane_id,
            "--source", source,
            "--lines", str(max(1, lines)),
        )
        return proc.stdout or ""

    def process_info(self, pane_id: str) -> dict[str, Any]:
        data = self._json("pane", "process-info", "--pane", pane_id)
        try:
            return data["result"]["process_info"]
        except (KeyError, TypeError) as exc:
            raise HerdrError("Herdr process-info 응답 형식이 예상과 다름") from exc

    def run(self, pane_id: str, command: str) -> None:
        self._run("pane", "run", pane_id, command)
