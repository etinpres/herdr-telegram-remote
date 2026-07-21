import pytest

import install_agent_rules as rules


TEMPLATE = """<!-- HERDR_TELEGRAM_REMOTE_START -->
notify: __TG_NOTIFY_PATH__
<!-- HERDR_TELEGRAM_REMOTE_END -->"""


def test_install_is_idempotent_and_preserves_existing_content(tmp_path):
    target = tmp_path / "AGENTS.md"
    target.write_text("# Existing\n\nKeep me.\n", encoding="utf-8")
    rendered = rules.render_rule(TEMPLATE, tmp_path / "tg_notify.sh")

    assert rules.install_rule(target, rendered) is True
    first = target.read_text(encoding="utf-8")
    assert "# Existing" in first
    assert str((tmp_path / "tg_notify.sh").resolve()) in first
    assert first.count(rules.START_MARKER) == 1
    assert rules.install_rule(target, rendered) is False
    assert target.read_text(encoding="utf-8") == first
    backups = list(tmp_path.glob("AGENTS.md.herdr-tg-backup-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "# Existing\n\nKeep me.\n"


def test_install_updates_only_managed_block(tmp_path):
    target = tmp_path / "CLAUDE.md"
    old = TEMPLATE.replace("__TG_NOTIFY_PATH__", "/old/path")
    target.write_text(f"before\n\n{old}\n\nafter\n", encoding="utf-8")
    new = rules.render_rule(TEMPLATE, tmp_path / "new-notify")

    assert rules.install_rule(target, new) is True
    text = target.read_text(encoding="utf-8")
    assert text.startswith("before\n")
    assert text.rstrip().endswith("after")
    assert "/old/path" not in text
    assert str((tmp_path / "new-notify").resolve()) in text
    assert not list(tmp_path.glob("CLAUDE.md.herdr-tg-backup-*"))


def test_remove_deletes_only_managed_block(tmp_path):
    target = tmp_path / "AGENTS.md"
    rendered = rules.render_rule(TEMPLATE, tmp_path / "notify")
    target.write_text(f"before\n\n{rendered}\n\nafter\n", encoding="utf-8")

    assert rules.remove_rule(target) is True
    assert target.read_text(encoding="utf-8") == "before\n\nafter\n"
    assert rules.remove_rule(target) is False


def test_incomplete_markers_fail_closed(tmp_path):
    target = tmp_path / "AGENTS.md"
    target.write_text(rules.START_MARKER + "\nbroken\n", encoding="utf-8")

    with pytest.raises(ValueError):
        rules.install_rule(target, TEMPLATE)
