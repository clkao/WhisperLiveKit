"""The one helper left in ``src_buffer.py`` (the source-row sentence test).

``ends_sentence`` answers "does this text end a sentence?" for either script.
The terminal driver's print sink used it to decide when a grown cumulative source
line had landed a whole sentence, so its suffix could print on its own; that sink
is gone (``scripts/lc_terminal.py`` now renders the display model's rows), which
makes these tests the predicate's only caller. The overlay's reading buffer — the
second copy of the source row rule, with its own promote/freeze bookkeeping — was
removed earlier for the same reason: the caption display model owns that rule
now (``DisplayState.partial``, ``tests/test_caption_display.py``, and the overlay
layout tests).
"""


def test_ends_sentence_latin_and_cjk_terminators():
    """A finished sentence in either script ends the line; an in-flight clause
    does not (the terminal prints the suffix only when this is true)."""
    from whisperlivekit.src_buffer import ends_sentence
    assert ends_sentence("and I will give a short overview of the paper.")
    assert ends_sentence("镭射在现代医学中扮演着越来越重要的角色。")
    assert ends_sentence("真的吗？")
    assert ends_sentence("太棒了！")
    assert ends_sentence('He called it "the laser age."')
    assert not ends_sentence("and I will give")
    assert not ends_sentence("镭射在医学上的应用")


def test_ends_sentence_ignores_trailing_whitespace():
    """The ASR fragment carries trailing spaces; they are not the last character
    the test looks at."""
    from whisperlivekit.src_buffer import ends_sentence
    assert ends_sentence("of the paper.  ")
    assert not ends_sentence("")
