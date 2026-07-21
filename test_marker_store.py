from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from marker_store import append_marker, marker_sent_since


ROOT = Path(__file__).resolve().parent


def test_marker_lookup_reads_recent_rotated_file(tmp_path):
    marker = tmp_path / "outbound.jsonl"
    marker.write_text(
        json.dumps({"timestamp": 130.0, "pane_id": "w1:p2"}) + "\n",
        encoding="utf-8",
    )
    marker.with_suffix(".jsonl.1").write_text(
        json.dumps({"timestamp": 120.0, "pane_id": "w1:p1"}) + "\n",
        encoding="utf-8",
    )

    assert marker_sent_since(marker, "w1:p1", 110.0) is True
    assert marker_sent_since(marker, "w1:p1", 125.0) is False


def test_concurrent_rotation_and_append_are_serialized(tmp_path):
    marker = tmp_path / "outbound.jsonl"
    marker.write_bytes(b"x" * 1024)
    code = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from marker_store import append_marker
append_marker(
    Path(sys.argv[2]),
    {"timestamp": float(sys.argv[3]), "pane_id": f"w1:p{sys.argv[3]}"},
    max_bytes=1024,
)
"""
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", code, str(ROOT), str(marker), str(index)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for index in range(1, 9)
    ]
    results = [process.communicate(timeout=10) for process in processes]

    assert all(process.returncode == 0 for process in processes), results
    entries = [
        json.loads(line)
        for line in marker.read_text(encoding="utf-8").splitlines()
    ]
    assert {entry["pane_id"] for entry in entries} == {
        f"w1:p{index}" for index in range(1, 9)
    }
    assert marker.with_suffix(".jsonl.1").stat().st_size == 1024
    assert marker.stat().st_mode & 0o777 == 0o600
    assert marker.with_suffix(".jsonl.lock").stat().st_mode & 0o777 == 0o600


def test_append_marker_rotates_three_generations(tmp_path):
    marker = tmp_path / "briefings.jsonl"
    for generation in range(1, 4):
        marker.with_suffix(f".jsonl.{generation}").write_text(
            str(generation), encoding="utf-8"
        )
    marker.write_bytes(b"x" * 10)

    append_marker(
        marker,
        {"timestamp": 100.0, "pane_id": "w1:p1"},
        max_bytes=10,
        keep=3,
    )

    assert marker.with_suffix(".jsonl.1").read_bytes() == b"x" * 10
    assert marker.with_suffix(".jsonl.2").read_text(encoding="utf-8") == "1"
    assert marker.with_suffix(".jsonl.3").read_text(encoding="utf-8") == "2"
