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
