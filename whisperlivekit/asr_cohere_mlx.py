"""Cohere Transcribe 2 on MLX, committed by the LocalAgreement policy.

mlx-audio's ``cohere_asr_v2`` model re-encodes the whole window on every call and
keeps no revisable tail of its own, so the LocalAgreement policy does the
committing: it calls ``transcribe()`` on the growing buffer again and again and
keeps the longest common prefix of consecutive hypotheses. This adapter is the
model call plus the word projection — nothing incremental, by construction.

The timestamps are why the backend exists. mlx-audio aligns a CTC head on
encoder layer 8 and a word-boundary head (Viterbi, ``alignment.py``) and returns
one entry per word, so ``ts_words`` hands the policy words with real start and
end times. That is the frontier the simultaneous-MT seam needs and the
``mlx-qwen3-asr`` path cannot give: that backend emits no timestamps at all.

mlx-audio >= 0.6.10 is required — 0.5.x predates ``cohere_asr_v2``. This project
does not pin it (0.6.x declares ``mlx>=0.32.4`` while ``mlx-llm-mt`` pins
``mlx<0.32``), so an unpacked 0.6.10 goes first on ``PYTHONPATH``; it runs on the
pinned 0.31.2.
"""
from __future__ import annotations

import logging
import sys
import unicodedata
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from whisperlivekit.timed_objects import ASRToken

logger = logging.getLogger(__name__)

# MLX graphs retain the stream IDs of the thread that built them, so model
# loading and every decode stay on one thread across sessions.
_MLX_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wlk-cohere-mlx")

DEFAULT_COHERE_MLX_MODEL = "mlx-community/cohere-transcribe-2.0-nano-8bit"

# The languages the decoder prompt has tokens for. There is one ``zh`` and no
# ``zh-Hant``/``zh-TW``: Mandarin comes back in Simplified characters, so the
# OpenCC step stays the thing that makes the display Traditional.
COHERE_LANGUAGES = (
    "ar", "de", "el", "en", "es", "fr", "it", "ja", "ko", "nl", "pl", "pt", "vi", "zh",
)

# The prompt's own no-space languages: a word separator would space every
# character of the transcript.
_NO_SPACE_LANGUAGES = ("ja", "zh")

# LocalAgreement re-transcribes the buffer from the VAD boundary, and a pause can
# leave a fragment behind. Below this the buffer cannot hold words to align, so
# there is nothing to decode.
_MIN_DECODE_SAMPLES = 400

_SAMPLING_RATE = 16_000


def _resolve_language(language):
    """The model's prompt code for a WLK language; ``None`` for auto.

    ``zh-TW``/``zh-Hant`` normalize to ``zh`` — the prompt has one Mandarin
    token, and Traditional characters are the display step's job, not the
    model's.
    """
    if not language or str(language).strip().casefold() == "auto":
        return None
    primary = str(language).strip().replace("_", "-").casefold().split("-")[0]
    if primary in COHERE_LANGUAGES:
        return primary
    raise ValueError(
        f"Cohere Transcribe 2 does not support language {language!r}; available: "
        f"{', '.join(COHERE_LANGUAGES)} or auto"
    )


def _is_cjk_majority(text):
    letters = [char for char in text if char.isalpha()]
    if not letters:
        return False
    cjk = sum(
        unicodedata.name(char, "").startswith(("CJK", "HIRAGANA", "KATAKANA"))
        for char in letters
    )
    return 2 * cjk > len(letters)


def _word_separator(language, text):
    """The separator each word carries, so ``sep=""`` does not glue words.

    LocalAgreement joins tokens with ``asr.sep``, which has to be ``""``: a
    Chinese or Japanese transcript must join with nothing. mlx-audio strips the
    space from the words it returns, so every other script's word has to carry
    its own — including the first word of a window, because a window that starts
    mid-utterance (after buffer trimming) would otherwise glue onto the text
    already committed.
    """
    if language in _NO_SPACE_LANGUAGES:
        return ""
    if language is None and _is_cjk_majority(text):
        return ""
    return " "


class _Window:
    """One decode's segments and the language they were decoded in.

    The language rides the result because ``SessionASRProxy`` restores the shared
    ``original_language`` as soon as ``transcribe`` returns, so ``ts_words`` —
    which the LocalAgreement policy calls next — cannot read it back off the
    adapter without seeing another session's language.
    """

    __slots__ = ("segments", "language")

    def __init__(self, segments, language):
        self.segments = segments
        self.language = language


class CohereMLXASR:
    """The shared Cohere model, transcribed window by window for LocalAgreement."""

    sep = ""
    backend_choice = "cohere-mlx"

    def __init__(self, lan="auto", model_id=DEFAULT_COHERE_MLX_MODEL, logfile=sys.stderr):
        self.logfile = logfile
        self.model_id = model_id
        self.original_language = _resolve_language(lan)
        _MLX_EXECUTOR.submit(self._load_model).result()

    def _load_model(self):
        try:
            import mlx_audio.stt.models.cohere_asr_v2  # noqa: F401
        except ImportError as exc:
            raise RuntimeError(
                "The cohere-mlx backend needs mlx-audio >= 0.6.10, which ships "
                "mlx_audio.stt.models.cohere_asr_v2; the installed mlx-audio does "
                "not have it. This project does not pin that version (0.6.x asks "
                f"for mlx>=0.32.4, mlx-llm-mt pins mlx<0.32), so put an unpacked "
                f"0.6.10 first on PYTHONPATH. Cause: {exc}"
            ) from exc
        from mlx_audio.stt import load

        self.model = load(self.model_id, strict=True)

    def transcribe(self, audio, init_prompt=""):
        """Transcribe the whole buffer; returns the window the policy projects.

        ``init_prompt`` has no Cohere counterpart: the decoder prompt is
        ``<|startofcontext|><|startoftranscript|><|pnc|><|{mode}|><|{lang}|>``
        with no conditioning-text slot. It is also redundant here — the buffer is
        re-decoded in full on every call, so rolling words add nothing.
        """
        audio = np.asarray(audio, dtype=np.float32)
        # Normalized at decode time, not just at construction: a session's
        # language override arrives raw ('zh-tw'), and the prompt has one token
        # per language.
        language = _resolve_language(self.original_language)
        if len(audio) < _MIN_DECODE_SAMPLES:
            return _Window([], language)
        return _MLX_EXECUTOR.submit(
            self._transcribe_on_model_thread, audio, language
        ).result()

    def _transcribe_on_model_thread(self, audio, language):
        try:
            out = self.model.generate(
                audio,
                language=language or "auto",
                # The reference frontend's "clean" mode: no filler words or
                # disfluencies. "verbatim" keeps them, which is a transcript, not
                # a caption.
                transcript_mode="clean",
                sample_rate=_SAMPLING_RATE,
                word_timestamps=True,
            )
        except ValueError as exc:
            # The Viterbi word alignment has no feasible path for some windows —
            # a silence-only buffer does it every time. Such a window holds no
            # words to commit; it is not a session failure.
            logger.warning("cohere-mlx: no word alignment for this window: %s", exc)
            return _Window([], language)
        return _Window(list(out.segments or []), language)

    def ts_words(self, window):
        """One token per word — the timestamp heads' own granularity."""
        tokens = []
        for segment in window.segments:
            text = (segment.get("text") or "").strip()
            separator = _word_separator(window.language, text)
            words = segment.get("words") or []
            if not words:
                # The aligner returned no words for a window that still decoded
                # text. Commit the segment once over its own span rather than
                # dropping what was said; there are no word times to report.
                if text:
                    tokens.append(ASRToken(segment["start"], segment["end"],
                                           separator + text,
                                           detected_language=window.language))
                continue
            for word in words:
                tokens.append(ASRToken(word["start"], word["end"],
                                       separator + word["word"],
                                       detected_language=window.language))
        return tokens

    def segments_end_ts(self, window):
        return [segment["end"] for segment in window.segments]
