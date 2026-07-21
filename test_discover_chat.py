import io
import urllib.error

import pytest

import discover_chat
from discover_chat import summarize_updates


def test_summarize_updates_omits_message_body():
    updates = [{
        "message": {
            "chat": {"id": -100123, "type": "supergroup", "title": "Remote"},
            "from": {"id": 456, "first_name": "Owner"},
            "text": "secret message body",
        }
    }]

    rows = summarize_updates(updates)

    assert rows == [("-100123", "supergroup", "Remote", "456")]
    assert "secret" not in repr(rows)


def test_fetch_updates_explains_getupdates_conflict(monkeypatch):
    error = urllib.error.HTTPError(
        "https://api.telegram.org/redacted/getUpdates",
        409,
        "Conflict",
        {},
        io.BytesIO(b"{}"),
    )
    monkeypatch.setattr(
        discover_chat.urllib.request,
        "urlopen",
        lambda *args, **kwargs: (_ for _ in ()).throw(error),
    )

    with pytest.raises(SystemExit) as exc_info:
        discover_chat.fetch_updates("redacted-token")

    message = str(exc_info.value)
    assert "tg_poll daemon is already running" in message
    assert "systemctl --user stop tg-poll" in message
    assert "redacted-token" not in message
