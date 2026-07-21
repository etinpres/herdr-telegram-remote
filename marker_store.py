"""Concurrent-safe delivery marker rotation and lookup."""
from __future__ import annotations

import fcntl
import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


DEFAULT_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_KEEP = 3
DEFAULT_TAIL_LINES = 200


@contextmanager
def _marker_lock(path: Path, *, exclusive: bool) -> Iterator[None]:
    lock_path = path.with_suffix(path.suffix + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as handle:
        lock_path.chmod(0o600)
        operation = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        fcntl.flock(handle.fileno(), operation)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _rotate(path: Path, *, keep: int) -> None:
    oldest = path.with_suffix(path.suffix + f".{keep}")
    oldest.unlink(missing_ok=True)
    for index in range(keep - 1, 0, -1):
        source = path.with_suffix(path.suffix + f".{index}")
        target = path.with_suffix(path.suffix + f".{index + 1}")
        if source.exists():
            os.replace(source, target)
    os.replace(path, path.with_suffix(path.suffix + ".1"))


def append_marker(
    path: Path,
    entry: dict,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    keep: int = DEFAULT_KEEP,
) -> None:
    """Rotate and append one JSON marker while holding a cross-process lock."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with _marker_lock(path, exclusive=True):
        if path.exists() and path.stat().st_size >= max_bytes:
            _rotate(path, keep=max(1, keep))
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        path.chmod(0o600)


def _tail_lines(path: Path, limit: int) -> list[str]:
    """Read at most the last `limit` lines without loading a 5 MB marker file."""
    if limit <= 0:
        return []
    block_size = 8192
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        position = handle.tell()
        chunks: list[bytes] = []
        newline_count = 0
        while position > 0 and newline_count <= limit:
            size = min(block_size, position)
            position -= size
            handle.seek(position)
            chunk = handle.read(size)
            chunks.append(chunk)
            newline_count += chunk.count(b"\n")
    return b"".join(reversed(chunks)).decode("utf-8", errors="replace").splitlines()[-limit:]


def marker_sent_since(
    path: Path,
    pane_id: str,
    since_epoch: float,
    *,
    keep: int = DEFAULT_KEEP,
    tail_lines: int = DEFAULT_TAIL_LINES,
) -> bool:
    """Search current and rotated markers under a shared rotation lock."""
    with _marker_lock(path, exclusive=False):
        candidates = [path] + [
            path.with_suffix(path.suffix + f".{index}")
            for index in range(1, max(0, keep) + 1)
        ]
        for candidate in candidates:
            try:
                lines = _tail_lines(candidate, tail_lines)
            except (FileNotFoundError, OSError):
                continue
            for line in reversed(lines):
                try:
                    entry = json.loads(line)
                    timestamp = float(entry.get("timestamp", 0))
                except (json.JSONDecodeError, TypeError, ValueError):
                    continue
                if timestamp >= since_epoch and entry.get("pane_id") == pane_id:
                    return True
    return False
