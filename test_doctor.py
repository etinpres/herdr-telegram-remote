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
