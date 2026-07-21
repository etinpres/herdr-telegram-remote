#!/usr/bin/env python3
"""Conservative readability formatting for Telegram agent replies."""
from __future__ import annotations

import re
import sys


PANE_PREFIX_RE = re.compile(r"^(\[[^\]\n]+\s+·\s+[^\]\n]+\])(?:[ \t]*)(.*)$", re.S)
PANE_HEADER_RE = re.compile(r"^\[([^\]\s]+)\s+·\s+(.+)\]$")
MESSAGE_KIND_LABELS = {
    "briefing": "브리핑",
    "progress": "중간",
    "completion": "완료",
}
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?。])\s+")
LITERAL_NEWLINE_SENTINEL = "\0TG_LITERAL_NEWLINE\0"
TRUNCATION_NOTE = "\n\n…(Telegram 길이 제한으로 잘림)"


def _expand_newline_escapes(text: str) -> str:
    """Turn shell-safe ``\n`` into newlines; ``\\n`` preserves a literal."""
    return (
        text.replace(r"\\n", LITERAL_NEWLINE_SENTINEL)
        .replace(r"\r\n", "\n")
        .replace(r"\n", "\n")
        .replace(LITERAL_NEWLINE_SENTINEL, r"\n")
    )


def _wrap_long_prose(text: str, target: int = 180) -> str:
    """Split long or 3+-sentence single-line prose at sentence boundaries."""
    if "\n" in text:
        return text

    # Common inline bullets become one item per line even if the caller sent
    # them as a single shell argument.
    bulletized = re.sub(r"\s+[•▪]\s+", "\n• ", text)
    if "\n" in bulletized:
        return bulletized

    sentences = [part.strip() for part in SENTENCE_SPLIT_RE.split(text) if part.strip()]
    if len(sentences) < 2 or (len(text) <= target and len(sentences) < 3):
        return text

    effective_target = target
    if len(sentences) >= 3:
        effective_target = min(target, max(40, len(text) // 2))

    paragraphs: list[str] = []
    current = ""
    for sentence in sentences:
        candidate = f"{current} {sentence}".strip()
        if current and len(candidate) > effective_target:
            paragraphs.append(current)
            current = sentence
        else:
            current = candidate
    if current:
        paragraphs.append(current)
    return "\n\n".join(paragraphs)


def _format_briefing(text: str) -> str:
    """Keep a short pre-work briefing scannable on a phone."""
    if "\n" in text:
        return text

    bulletized = re.sub(r"\s+[•▪]\s+", "\n• ", text)
    if "\n" in bulletized:
        return bulletized

    sentences = [part.strip() for part in SENTENCE_SPLIT_RE.split(text) if part.strip()]
    if len(sentences) < 2:
        return text
    return "\n\n".join(sentences)


def _annotate_pane_prefix(prefix: str, message_kind: str) -> str:
    """Place a short message kind immediately after the pane id."""
    label = MESSAGE_KIND_LABELS.get(message_kind)
    if not label:
        return prefix
    match = PANE_HEADER_RE.match(prefix)
    if not match:
        return prefix
    pane_id, remainder = match.groups()
    for existing in MESSAGE_KIND_LABELS.values():
        marker = f"{existing} · "
        if remainder.startswith(marker):
            remainder = remainder[len(marker):]
            break
    return f"[{pane_id} · {label} · {remainder}]"


def _utf16_units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _truncate_utf16(text: str, max_units: int) -> str:
    if max_units <= 0 or _utf16_units(text) <= max_units:
        return text
    budget = max_units - _utf16_units(TRUNCATION_NOTE)
    kept: list[str] = []
    used = 0
    for char in text:
        units = 2 if ord(char) > 0xFFFF else 1
        if used + units > budget:
            break
        kept.append(char)
        used += units
    return "".join(kept).rstrip() + TRUNCATION_NOTE


def format_text(
    text: str,
    max_units: int = 0,
    briefing: bool = False,
    message_kind: str = "",
) -> str:
    formatted = _expand_newline_escapes(text).strip()
    match = PANE_PREFIX_RE.match(formatted)
    if not match:
        return _truncate_utf16(formatted, max_units)

    prefix, body = match.groups()
    prefix = _annotate_pane_prefix(prefix, message_kind)
    body = body.lstrip(" \t\n")
    if not body:
        return _truncate_utf16(prefix, max_units)
    body = _format_briefing(body) if briefing else _wrap_long_prose(body)
    result = f"{prefix}\n\n{body}"
    return _truncate_utf16(result, max_units)


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3, 4, 5):
        raise SystemExit(
            "usage: telegram_format.py <text> [max-utf16-units] "
            "[briefing-0-or-1] [briefing|progress|completion]"
        )
    limit = int(sys.argv[2]) if len(sys.argv) >= 3 else 0
    briefing = bool(int(sys.argv[3])) if len(sys.argv) >= 4 else False
    message_kind = sys.argv[4] if len(sys.argv) == 5 else ""
    if message_kind and message_kind not in MESSAGE_KIND_LABELS:
        raise SystemExit(f"unknown message kind: {message_kind}")
    print(
        format_text(
            sys.argv[1],
            max_units=limit,
            briefing=briefing,
            message_kind=message_kind,
        ),
        end="",
    )
