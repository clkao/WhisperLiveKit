"""Adapt mlx-qwen3-asr's incremental stream to WLK's audio clock.

The native stream keeps a bounded decode window and re-decodes it on every
chunk, so its text stays revisable until the window is committed. This adapter
drains the stream at pauses, speaker changes and EOF and commits the finalize
decode's text for the whole utterance. Timestamps bound decode chunks; this
backend does not provide word alignment.

Between boundaries the window text is provisional and reaches clients only
through ``get_buffer()``. Committing it earlier would be irreversible: WLK
tokens are append-only downstream, so a per-tick commit freezes text the
finalize decode is allowed to rewrite, and a correction can then only be glued
onto the frozen prefix ("the number is eight" + "802.11a" reaching the client
as "the number is eight802.11a"). The finalize decode re-decodes the whole
window, so its text is the utterance.
"""
from __future__ import annotations

import threading

import numpy as np

from whisperlivekit.backend_support import QWEN_LANGUAGES
from whisperlivekit.session_asr_proxy import merge_session_context
from whisperlivekit.timed_objects import ASRToken, Transcript

_MLX_LOCK = threading.RLock()

# compute_features() reflect-pads by n_fft // 2 = 200 samples and needs two STFT
# frames, so a shorter window raises instead of decoding. Measured on
# mlx-qwen3-asr 0.4.4: stft() rejects 200 samples, 201 samples already decode. A
# pause can arrive with only a fragment of audio left over, so keep the decoded
# window at twice that floor rather than handing the library audio it cannot
# transcribe.
_MIN_DECODE_SAMPLES = 400

# Model specs to Hub ids for this backend. `model_size` reaches the adapter from
# `--model` and from the benchmark runner, and a spec that is set has to select
# the weights: an unhonoured `--model` runs the configured default while the
# report claims the requested model. "base" is the runner's generic default and
# means "not set".
MLX_QWEN3_ASR_MODEL_MAPPING = {
    "tiny": "Qwen/Qwen3-ASR-0.6B",
    "small": "Qwen/Qwen3-ASR-0.6B",
    "0.6b": "Qwen/Qwen3-ASR-0.6B",
    "qwen3-asr-0.6b": "Qwen/Qwen3-ASR-0.6B",
    "qwen3-0.6b": "Qwen/Qwen3-ASR-0.6B",
    "medium": "Qwen/Qwen3-ASR-1.7B",
    "large": "Qwen/Qwen3-ASR-1.7B",
    "large-v3": "Qwen/Qwen3-ASR-1.7B",
    "1.7b": "Qwen/Qwen3-ASR-1.7B",
    "qwen3-asr-1.7b": "Qwen/Qwen3-ASR-1.7B",
    "qwen3-1.7b": "Qwen/Qwen3-ASR-1.7B",
}


def _resolve_model_id(model_size, configured_model):
    """Model id to load: a set ``model_size`` selects the weights, else config.

    A repo id or a local path is used as given. An unknown non-path spec raises
    rather than falling back to the configured model, because the fallback is
    silent: the run reports one model and decodes another.
    """
    spec = (model_size or "").strip()
    if not spec or spec == "base":
        return configured_model
    if "/" in spec or spec.startswith((".", "/")):
        return spec
    mapped = MLX_QWEN3_ASR_MODEL_MAPPING.get(spec.lower())
    if mapped is None:
        raise ValueError(
            f"Unknown mlx-qwen3-asr model_size {spec!r}: pass a Hugging Face repo "
            f"id or a local path, or set mlx_qwen3_asr_model"
        )
    return mapped


def _resolve_language(language):
    if not language or language.strip().lower() == "auto":
        return None
    from mlx_qwen3_asr.tokenizer import canonicalize_language, language_is_known

    from whisperlivekit.whisper.tokenizer import LANGUAGES, TO_LANGUAGE_CODE

    # The native alias table covers fewer languages than the Qwen model. Reuse
    # WLK's names for the remaining ISO codes instead of sending "Cs" or "Pl".
    if language_is_known(language):
        return canonicalize_language(language)
    key = language.strip().lower().replace("_", "-")
    if key in {"fil", "filipino"}:
        return "Filipino"
    key = TO_LANGUAGE_CODE.get(key, key.split("-")[0])
    if key in QWEN_LANGUAGES and key in LANGUAGES:
        return LANGUAGES[key].title()
    raise ValueError(f"Unsupported Qwen3 ASR language: {language!r}")


class MlxQwen3ASR:
    sep = ""
    backend_choice = "mlx-qwen3-asr"

    def __init__(self, config):
        from mlx_qwen3_asr import load_model
        from mlx_qwen3_asr.streaming import feed_audio, finish_streaming

        self.model_id = _resolve_model_id(config.model_size, config.mlx_qwen3_asr_model)
        self.language = _resolve_language(config.lan)
        self.hotwords = config.mlx_qwen3_asr_context
        self.chunk_size_sec = config.mlx_qwen3_asr_chunk_sec
        self.max_context_sec = config.mlx_qwen3_asr_max_context_sec
        self.finalization_mode = config.mlx_qwen3_asr_finalization_mode
        # Load and compile once at engine startup, not on every connection.
        with _MLX_LOCK:
            self.model, _ = load_model(self.model_id)
            online = MlxQwen3AsrOnlineProcessor(self)
            state = online._new_state()
            state = feed_audio(np.zeros(8000, dtype=np.float32), state, model=self.model)
            finish_streaming(state, model=self.model)


class MlxQwen3AsrOnlineProcessor:
    SAMPLING_RATE = 16_000

    def __init__(self, asr, logfile=None):
        self.asr = asr
        self.sep = ""
        language = (asr._session_language if getattr(asr, "_override_language", False)
                    else asr.language)
        self.language = _resolve_language(language)
        self.context = merge_session_context(asr.hotwords, getattr(asr, "_session_context", None))
        self._state = None
        self._pending = []
        self._audio_end = 0.0
        self._token_start = 0.0
        self._previous_text = ""

    def _new_state(self):
        from mlx_qwen3_asr.streaming import init_streaming

        state = init_streaming(
            model=self.asr.model_id, context=self.context,
            chunk_size_sec=self.asr.chunk_size_sec,
            max_context_sec=self.asr.max_context_sec,
            language=self.language, finalization_mode=self.asr.finalization_mode,
        )
        return state

    def insert_audio_chunk(self, audio, audio_stream_end_time):
        audio = np.asarray(audio, dtype=np.float32)
        if not len(audio):
            return
        if self._state is None and not self._pending:
            self._token_start = max(0.0, audio_stream_end_time - len(audio) / self.SAMPLING_RATE)
        self._pending.append(audio.copy())
        self._audio_end = audio_stream_end_time

    def _pending_samples(self) -> int:
        return int(sum(len(chunk) for chunk in self._pending))

    def _window_samples(self) -> int:
        """Samples the next decode would cover: the live window plus its tail."""
        state = self._state
        if state is None:
            return 0
        return int(len(state.audio_accum) + len(state.buffer))

    def _feed_pending(self):
        from mlx_qwen3_asr.streaming import feed_audio

        if not self._pending:
            return
        if self._state is None:
            self._state = self._new_state()
        audio = np.concatenate(self._pending)
        self._pending.clear()
        self._state = feed_audio(audio, self._state, model=self.asr.model)

    def _boundary_prefix(self, text):
        # Native text includes spaces within an utterance. Only a reset between
        # utterances needs a separator; never insert one inside a CJK phrase.
        if self._previous_text and text:
            language = self.language or getattr(self._state, "language", "")
            if (language or "").lower() not in {"chinese", "cantonese", "japanese", "korean"}:
                return " "
        return ""

    def _commit(self, final_text):
        text = (final_text or "").strip()
        if not text:
            return []
        token = ASRToken(
            start=self._token_start, end=self._audio_end,
            text=self._boundary_prefix(text) + text,
            detected_language=self.language or getattr(self._state, "language", None),
        )
        self._previous_text = text
        self._token_start = self._audio_end
        return [token]

    def process_iter(self, is_last=False):
        # AudioProcessor runs this in its counted inference executor. Inserting
        # PCM on the event loop must not launch a decode.
        if is_last:
            return self.finish()
        with _MLX_LOCK:
            self._feed_pending()
            # Nothing is committed on an inference tick. Committed text is
            # append-only downstream, so committing a window decode mid-utterance
            # freezes provisional text: the finalize decode re-decodes the whole
            # window and its corrections can then only be glued onto the frozen
            # prefix ("the number is eight" + "802.11a" reaches the client as
            # "the number is eight802.11a"). The window text stays visible as the
            # revisable tail through get_buffer(); the utterance is committed
            # once, from the finalize decode, at the boundary in finish().
            return [], self._audio_end

    def finish(self):
        from mlx_qwen3_asr.streaming import finish_streaming

        with _MLX_LOCK:
            if self._state is None and self._pending_samples() < _MIN_DECODE_SAMPLES:
                # Nothing decodable: a pause opened before a full chunk arrived.
                self._pending.clear()
                return [], self._audio_end
            self._feed_pending()
            if self._state is None:
                return [], self._audio_end
            if self._window_samples() < _MIN_DECODE_SAMPLES:
                # The live window is below the mel floor. Keep the text earlier
                # chunks produced instead of asking for an impossible decode.
                final_text = self._state.text
            else:
                # The window re-decode with the pending tail is the finalize
                # path in 0.4.x; there is no separate tail-refinement pass.
                self._state = finish_streaming(self._state, model=self.asr.model)
                final_text = self._state.text
            tokens = self._commit(final_text)
            self._state = None
            return tokens, self._audio_end

    def start_silence(self):
        return self.finish()

    def new_speaker(self, *args, **kwargs):
        return self.finish()

    def end_silence(self, silence_duration, offset):
        self._audio_end += silence_duration

    def get_buffer(self):
        # Nothing is committed inside an utterance, so the whole window text is
        # revisable and is what the translator seam reads as the unstable tail.
        text = (self._state.text if self._state else "") or ""
        return Transcript(start=self._token_start, end=self._audio_end,
                          text=self._boundary_prefix(text) + text if text else "")
