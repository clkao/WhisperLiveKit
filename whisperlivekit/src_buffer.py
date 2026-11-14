"""The source-row sentence test (no AppKit, no display policy).

``ends_sentence`` is a text predicate: does this text end a sentence? The
terminal driver's print sink used it to tell a landed sentence from the in-flight
tail of the cumulative source line it was printing. That sink is gone — the
terminal renders the display model's rows, so the model's
``set_partial``/``clear_partial`` own the source row — which leaves this
predicate with no production reader; these tests are now its only caller.

The overlay's source reading buffer (accumulate committed clauses, freeze at a
terminator, promote at the next sentence, monotonic within a sentence) is gone
for the same reason: ``CaptionDisplay`` owns that rule and the window renders the
model's ``DisplayState.partial`` directly (``overlay.layout``), so a second copy
of it had no reader left.
"""
from __future__ import annotations


def ends_sentence(text: str) -> bool:
    """True when the text ends a sentence (CJK/Latin/quote-final terminators)."""
    return text.rstrip().endswith(
        ("。", "！", "？", ".", "!", "?", '."', '!"', '?"'))
