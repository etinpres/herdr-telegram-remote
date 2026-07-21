"""Small, non-executing parser for the project's dotenv-style files."""
from __future__ import annotations

import re
from pathlib import Path


_INLINE_COMMENT = re.compile(r"\s+#")


def parse_env_value(raw: str) -> str:
    """Parse one value without executing shell syntax.

    A ``#`` starts an inline comment only when it is preceded by whitespace.
    Quoted values may contain whitespace and ``#`` characters.
    """
    value = raw.strip()
    if not value:
        return ""
    if value[0] in {"'", '"'}:
        quote = value[0]
        escaped = False
        for index in range(1, len(value)):
            char = value[index]
            if quote == '"' and char == "\\" and not escaped:
                escaped = True
                continue
            if char == quote and not escaped:
                return value[1:index]
            escaped = False
        return value[1:]
    match = _INLINE_COMMENT.search(value)
    if match:
        value = value[:match.start()]
    return value.strip()


def load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = parse_env_value(value)
    return values
