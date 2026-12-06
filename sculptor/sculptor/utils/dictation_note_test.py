from sculptor.utils.dictation_note import without_dictation_notes

_NOTE = "<dictation-note>\nParts of the message above were dictated.\n</dictation-note>"


def test_takes_a_note_out_with_the_blank_line_that_set_it_off() -> None:
    assert without_dictation_notes(f"rename the parser module\n\n{_NOTE}") == "rename the parser module"


def test_leaves_text_without_a_note_untouched() -> None:
    text = "nothing dictated here\n\nnot even in <angle brackets>"
    assert without_dictation_notes(text) == text


def test_removes_every_note_from_text_that_joins_several_messages() -> None:
    block = f"first, dictated\n\n{_NOTE}\nsecond, typed\nthird, dictated\n\n{_NOTE}"
    assert without_dictation_notes(block) == "first, dictated\nsecond, typed\nthird, dictated"
