from telegram_format import _utf16_units, format_text


def test_pane_prefix_moves_to_own_paragraph():
    assert format_text("[w1:p1 · herdr] 적용 완료.") == (
        "[w1:p1 · herdr]\n\n적용 완료."
    )


def test_literal_newline_escapes_become_real_blank_lines():
    assert format_text("[w1:p1 · herdr] 첫 문단.\\n\\n둘째 문단.") == (
        "[w1:p1 · herdr]\n\n첫 문단.\n\n둘째 문단."
    )


def test_double_escaped_newline_stays_literal():
    assert format_text(r"코드 표기는 \\n 그대로") == r"코드 표기는 \n 그대로"


def test_long_single_line_prose_splits_at_sentence_boundary():
    first = "첫 번째 설명이야. " * 12
    second = "두 번째 설명이야. " * 12
    formatted = format_text(f"[w1:p4 · Romance Chat] {first}{second}")
    assert formatted.startswith("[w1:p4 · Romance Chat]\n\n")
    assert "\n\n" in formatted.removeprefix("[w1:p4 · Romance Chat]\n\n")


def test_three_sentences_do_not_stay_in_one_paragraph():
    formatted = format_text(
        "[w1:p1 · herdr] 첫 문장으로 결과를 설명해. "
        "두 번째 문장으로 원인을 알려줘. "
        "세 번째 문장으로 다음 행동을 안내해."
    )
    body = formatted.removeprefix("[w1:p1 · herdr]\n\n")
    assert "\n\n" in body


def test_existing_multiline_layout_is_preserved():
    text = "[w1:p5 · Smartstore]\n\n요약\n\n- 첫째\n- 둘째"
    assert format_text(text) == text


def test_briefing_puts_each_sentence_in_its_own_paragraph():
    formatted = format_text(
        "[w1:p5 · Smartstore] 작업 방향을 확인할게. 구현을 시작하겠어.",
        briefing=True,
    )
    assert formatted == (
        "[w1:p5 · Smartstore]\n\n"
        "작업 방향을 확인할게.\n\n구현을 시작하겠어."
    )


def test_message_kind_is_placed_immediately_after_pane_id():
    assert format_text(
        "[w1:p5 · Smartstore] 작업을 시작할게.",
        message_kind="briefing",
    ) == "[w1:p5 · 브리핑 · Smartstore]\n\n작업을 시작할게."


def test_existing_message_kind_is_replaced_not_duplicated():
    assert format_text(
        "[w1:p5 · 브리핑 · Smartstore] 수정 결과야.",
        message_kind="completion",
    ) == "[w1:p5 · 완료 · Smartstore]\n\n수정 결과야."


def test_utf16_limit_truncates_without_splitting_emoji():
    formatted = format_text("[w1:p1 · herdr] " + "😀" * 100, max_units=80)
    assert _utf16_units(formatted) <= 80
    assert formatted.endswith("…(Telegram 길이 제한으로 잘림)")
    formatted.encode("utf-16-le")
