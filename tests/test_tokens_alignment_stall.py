"""A stalled diarizer must not swallow the rest of the transcript.

A streaming diarizer can stop emitting speaker segments while transcription
continues. The line builder holds text past the last diarization end waiting for
coverage; without a bound that text never reaches the output and the transcript
silently ends mid-speech (exit code 0, no error). These tests pin the fallback
that emits the remaining text unattributed instead.
"""

from types import SimpleNamespace

import pytest

from whisperlivekit.timed_objects import ASRToken, SpeakerSegment
from whisperlivekit.tokens_alignment import TokensAlignment


def make_aligner(stall_seconds: float) -> TokensAlignment:
    args = SimpleNamespace(
        diarization=True,
        diarization_stall_fallback_seconds=stall_seconds,
    )
    return TokensAlignment(state=SimpleNamespace(), args=args, sep="")


def tokens(*spans: tuple[float, float]) -> list[ASRToken]:
    return [
        ASRToken(start=start, end=end, text=f"t{int(start)}")
        for start, end in spans
    ]


def refresh(aligner: TokensAlignment) -> tuple[list, str]:
    return aligner.build_token_speaker_segments(aligner.concatenate_diar_segments())


def test_tail_is_emitted_unattributed_after_diarization_stalls():
    aligner = make_aligner(30.0)
    aligner.all_diarization_segments = [SpeakerSegment(start=0.0, end=100.0, speaker=0)]
    aligner.all_tokens = tokens((10.0, 40.0), (45.0, 95.0))

    segments, buffer = refresh(aligner)
    assert buffer == ""
    assert [segment.speaker for segment in segments] == [1]  # 1-based

    # Speech continues well past the diarizer's last segment.
    aligner.all_tokens += tokens((100.0, 130.0), (130.0, 160.0))
    segments, buffer = refresh(aligner)

    assert buffer == ""
    tail = [segment for segment in segments if segment.start >= 100.0]
    assert tail, "text past the stalled diarizer must not be dropped"
    assert {segment.speaker for segment in tail} == {-1}
    assert "t100" in "".join(segment.text for segment in tail)


def test_no_fallback_while_diarization_lags_only_briefly():
    aligner = make_aligner(30.0)
    aligner.all_diarization_segments = [SpeakerSegment(start=0.0, end=100.0, speaker=0)]
    aligner.all_tokens = tokens((10.0, 40.0), (45.0, 95.0))
    refresh(aligner)

    # 20 s of speech past the diarizer end: still inside the grace window.
    aligner.all_tokens += tokens((100.0, 120.0))
    segments, buffer = refresh(aligner)

    assert buffer, "text inside the grace window stays in the volatile buffer"
    assert not [segment for segment in segments if segment.start >= 100.0]


def test_diarization_recovery_clears_the_stall():
    aligner = make_aligner(30.0)
    aligner.all_diarization_segments = [SpeakerSegment(start=0.0, end=100.0, speaker=0)]
    aligner.all_tokens = tokens((10.0, 40.0), (45.0, 95.0))
    refresh(aligner)

    aligner.all_tokens += tokens((100.0, 140.0))
    segments, _ = refresh(aligner)
    assert {segment.speaker for segment in segments if segment.start >= 100.0} == {-1}

    # The diarizer comes back with coverage for the following stretch.
    aligner.all_diarization_segments.append(
        SpeakerSegment(start=140.0, end=200.0, speaker=1)
    )
    aligner.all_tokens += tokens((140.0, 190.0))
    segments, _ = refresh(aligner)

    assert {segment.speaker for segment in segments if segment.start >= 140.0} == {2}


@pytest.mark.parametrize("disabled", [0.0, -1.0])
def test_zero_disables_the_fallback(disabled):
    aligner = make_aligner(disabled)
    aligner.all_diarization_segments = [SpeakerSegment(start=0.0, end=100.0, speaker=0)]
    aligner.all_tokens = tokens((10.0, 40.0), (45.0, 95.0))
    refresh(aligner)

    aligner.all_tokens += tokens((100.0, 300.0))
    segments, buffer = refresh(aligner)

    assert buffer
    assert not [segment for segment in segments if segment.start >= 100.0]
