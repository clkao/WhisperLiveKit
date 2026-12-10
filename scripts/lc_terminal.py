#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = [
#   "whisperlivekit @ git+https://github.com/clkao/WhisperLiveKit@mlx/stack-0.6",
#   "mlx==0.32.5",
#   "mlx-lm==0.32.2",
#   "mlx-audio==0.6.10",
#   "mlx-qwen3-asr==0.4.4",
#   "sounddevice",
#   "opencc-python-reimplemented",
# ]
# ///
"""In-process captioning on WhisperLiveKit — terminal output OR native overlay.

In-process: no server, no WebSocket. Builds the pipeline through
``TestHarness`` with the in-process MLX backends:

  --backend                  any ASR backend this base ships; the MLX one is
                             nemotron-mlx-asr (default)
  --translation-backend      mlx-llm-mt (generic decoder-LLM MT via mlx-lm)

Two display paths, one display model. ``--overlay`` decides whether there is a
window as well as the terminal:

  --overlay OFF  the terminal view (``TerminalView``) is the only consumer of
                 the caption event stream: it owns a ``CaptionDisplay``, the
                 pipeline's event tap feeds it, and it prints
                 ``overlay.layout()``'s rows marked with the model's own styles,
                 plus a ``--mem`` readout on stderr.
  --overlay ON   the native macOS caption window (``OverlayRenderer``, which
                 owns its own ``CaptionDisplay``) draws the same stream, and the
                 terminal view runs beside it over the same events
                 (``--overlay-mode target`` keeps the window to the target rows).

The terminal has no other source for a caption row: it never reads the FrontData
snapshot's lines or translations, so a row it prints is evidence that the
caption event stream carried it.

Either way the terminal rows and the ``--mem`` readout share one terminal, so
both go through one line discipline (``TerminalLines``): on a terminal the
readout is a footer line — the transcript row is written as an ordinary line
with the readout erased first and redrawn underneath it — so a caption row is
never overwritten and never covers the readout; when the output is not a
terminal, no escape is written at all and the readout becomes an occasional
plain line.

The overlay path is the production target:

    uv run --frozen --extra opencc --extra listen --extra mlx-llm-mt \\
      --extra overlay --extra nemotron-mlx-asr scripts/lc_terminal.py \\
      --backend nemotron-mlx-asr --source mic --no-second-pass \\
      --mlx-llm-mt-model hy-mt2-1.8b-8bit --simultaneous --simul-commit mass \\
      --overlay --overlay-mode target \\
      --opencc s2twp --target-language en --mem

Flags that this base cannot support fail loudly rather than silently doing
nothing: ``--second-pass`` (this ASR backend has no two-pass re-decode, so
``--no-second-pass`` is the honest default), ``--opencc-mt`` (MT-input
conversion is a pipeline change, not a display one) and ``--hotwords`` (only
``--backend mlx-qwen3-asr`` carries a hotword context).
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
import shutil
import signal
import sys
import threading
import time

# Silence startup noise BEFORE importing anything that pulls HF/transformers/mlx:
#  - transformers prints rope warnings for Hy-MT2's dynamic rope.
#  - mlx_audio prints "MLX Whisper not found" (a harmless optional-dep notice).
import warnings as _warnings

_warnings.filterwarnings("ignore", message=".*Unrecognized keys in .rope_parameters.*")
_warnings.filterwarnings("ignore", message=".*clean_up_tokenization_spaces.*")
_warnings.filterwarnings("ignore", message=".*destructive for BPE.*")
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")
os.environ.setdefault("TRANSFORMERS_NO_ADVISORY_WARNINGS", "1")
logging.getLogger("transformers").setLevel(logging.ERROR)
logging.getLogger("transformers.modeling_rope_utils").setLevel(logging.ERROR)
logging.getLogger("transformers.tokenization_utils_tokenizers").setLevel(logging.ERROR)
logging.getLogger("huggingface_hub").setLevel(logging.ERROR)
# The optional-dep notice from backend_support ("MLX Whisper not found ...") fires
# on every startup via the simul_whisper import; irrelevant for the backends used
# here, so silence that one logger without hiding real whisperlivekit warnings.
logging.getLogger("whisperlivekit.backend_support").setLevel(logging.ERROR)

from whisperlivekit.caption_display import (  # noqa: E402
    FINAL_ADD,
    FINAL_SAME,
    PROVISIONAL,
    CaptionDisplay,
)
from whisperlivekit.overlay import layout  # noqa: E402
from whisperlivekit.test_harness import TestHarness  # noqa: E402

# ---------------------------------------------------------------------------
# OpenCC converter helpers
# ---------------------------------------------------------------------------

def _make_opencc(config_name):
    """Create an OpenCC converter, or None if the package is missing."""
    try:
        import opencc
        return opencc.OpenCC(config_name)
    except Exception as e:  # noqa: BLE001 -- reported, then the driver exits
        print(f"OpenCC '{config_name}' failed: {e}", file=sys.stderr)
        return None


def _fix_sentence_spacing(text: str) -> str:
    """Insert a space between a sentence terminator and a following Latin letter.

    Hunyuan MT joins consecutive sentences without one ("...tissue.Reduce
    damage..."). Display-path only; the transcript keeps the raw MT bytes."""
    return re.sub(r"([.!?])([A-Z])", r"\1 \2", text)


def _convert_source(converter, text: str) -> str:
    """--opencc on the display path: ASR text as the reader should see it.

    MT keeps the raw ASR output: the calibration heads were measured against it,
    and converting MT input is a pipeline change, not a display one (see
    ``main``)."""
    return converter.convert(text) if (converter and text) else text


def _convert_target(converter, text: str) -> str:
    """--opencc for a zh-family target, plus the sentence-spacing repair."""
    if not text:
        return text
    return _fix_sentence_spacing(converter.convert(text) if converter else text)


# ---------------------------------------------------------------------------
# Engine kwargs builder
# ---------------------------------------------------------------------------

def _make_engine_kwargs(args) -> dict:
    kw = {
        "lan": args.language,
        "pcm_input": True,
        "backend": args.backend,
        "target_language": args.target_language,
        # WLK defaults to 5s pause-segmentation (too long — utterances merge into
        # one growing line). The VAD fires short silence events (0.1-0.3s), so the
        # threshold must be low to split at natural speech pauses.
        "pause_segmentation_seconds": float(os.environ.get("LC_PAUSE", "0.35")),
        # Single-presenter use case: no speaker diarization, so no [S1] markers.
        "diarization": False,
    }
    # No --target-language means transcription only. The engine builds a
    # translator only when target_language is set, and the config rejects an
    # unknown backend name, so the MT keys are omitted rather than blanked.
    if args.target_language:
        kw.update({
            "translation_backend": "mlx-llm-mt",
            "mlx_llm_mt_model": args.mlx_llm_mt_model,
            "mlx_llm_mt_simul_soft_max_s": float(os.environ.get("LC_SOFT_MAX", "4.0")),
            "mlx_llm_mt_simul_hard_max_s": float(os.environ.get("LC_HARD_MAX", "20.0")),
            # Simultaneous MT: AlignAtt commit policy over the calibrated heads.
            "mlx_llm_mt_simultaneous": bool(args.simultaneous),
            "mlx_llm_mt_simul_commit": args.simul_commit,
            "mlx_llm_mt_simul_frontier": args.simul_frontier,
            "mlx_llm_mt_simul_hold_back_s": args.simul_hold_back,
        })
    # ASR model selection is per backend and each backend's id is its own config
    # field, so only the selected backend's key is passed: an unknown key fails
    # inside WhisperLiveKitConfig.
    if args.backend == "mlx-qwen3-asr":
        kw["mlx_qwen3_asr_model"] = args.mlx_qwen3_asr_model
        # Hotwords: a static --hotwords list becomes the recognizer's initial
        # context (see ``main``: rejected for backends without one).
        if args.hotwords:
            kw["mlx_qwen3_asr_context"] = args.hotwords
    elif args.backend == "nemotron-mlx-asr":
        # The nemotron backend reads only its own config field and ignores
        # model_size, so the quant is selected here or not at all.
        kw["nemotron_mlx_asr_model"] = args.nemotron_mlx_asr_model
    elif args.backend == "cohere-mlx":
        # Same rule: the Cohere backend reads its own config field, so the model
        # id reaches the engine here or nowhere.
        kw["cohere_mlx_model"] = args.cohere_mlx_model
    # --event-log: the AudioProcessor opens the JSONL sink itself and fans the
    # caption event stream out to it alongside the display consumer.
    if args.event_log:
        kw["event_log"] = args.event_log
    return kw


# ---------------------------------------------------------------------------
# Sinks (terminal print + overlay)
# ---------------------------------------------------------------------------

# The one sequence the driver writes, and only on a terminal: erase the readout
# line before writing over it. No scroll region, no cursor save/restore.
_ERASE_ROW = "\033[K"

# How often the readout may be printed when the output is not a terminal: a log
# gets an occasional plain line, not one per frame.
PLAIN_STATUS_INTERVAL_S = 5.0


def _isatty(stream) -> bool:
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError, OSError):
        return False


class TerminalLines:
    """The driver's terminal-line discipline: transcript rows and one readout.

    The readout used to be drawn with ``\\r`` on stderr, which put it wherever
    the cursor happened to be and let the next caption row scroll it away — the
    flashing line. The scroll-region form that replaced it was worse: a caption
    row that wrapped at the region's bottom row scrolled the transcript under
    the readout and text disappeared. It is a footer now: the readout is the
    last line of ordinary output, erased (``\\r`` + ``ESC[K``) before a caption
    row is written and drawn again under it. That needs no terminal state, so
    there is nothing the transcript can be drawn under. Nothing is redrawn
    wholesale and no alternate screen is entered: every caption row stays in
    scrollback.

    When either stream is not a terminal (piped, redirected, a test's
    ``StringIO``) not one escape sequence is written, and the readout becomes an
    ordinary line at most once per ``PLAIN_STATUS_INTERVAL_S`` so a log stays
    readable.

    ``begin``/``end`` bracket a session: ``end`` — the driver's ``finally``, so
    Ctrl-C included — clears the readout and leaves the cursor on a fresh line.
    """

    def __init__(self, out=None, status_out=None, clock=None, size=None) -> None:
        # Streams are resolved on write, not captured here: a test that swaps
        # ``sys.stdout`` after this object exists still reaches the right one.
        self._out = out
        self._status_out = status_out
        self._clock = clock if clock is not None else time.monotonic
        # ``size`` answers (columns, rows); None asks the streams' own terminal.
        # Injected by tests, which have no terminal to ask.
        self._size = size
        self._lock = threading.Lock()
        self._pinned = False
        self._rows = 0
        self._columns = 0
        self._status_text = ""
        self._last_plain_status = float("-inf")
        self._resize_pending = False
        self._prev_winch = None
        self._winch_watched = False

    # ---- session ----
    def begin(self) -> None:
        """Take the last row for the readout, or stay out of the way entirely."""
        with self._lock:
            if not self._on_one_terminal():
                return
            size = self._terminal_size()
            if size is None:
                return
            self._columns, rows = size
            self._pin(rows)
            self._install_resize_watch()

    def end(self) -> None:
        """Give the terminal back: clear the readout, restore the whole scroll
        region, leave the cursor on a fresh line. Safe to call twice."""
        with self._lock:
            if self._pinned:
                status_out = self._status_stream()
                status_out.write("\r" + _ERASE_ROW + "\n")
                status_out.flush()
                self._pinned = False
        self._uninstall_resize_watch()

    # ---- the two writers ----
    def row(self, text: str, stream=None) -> None:
        """Write one transcript row, keeping the footer below it.

        A caption row is never overwritten and never written over the readout:
        the readout line is erased first, the row goes out as an ordinary line,
        and the readout is drawn again underneath it."""
        with self._lock:
            self._check_resize()
            out = stream if stream is not None else (self._out or sys.stdout)
            footer = self._pinned
            if footer:
                status_out = self._status_stream()
                status_out.write("\r" + _ERASE_ROW)
                status_out.flush()
            out.write(text.rstrip("\n") + "\n")
            out.flush()
            if footer and self._status_text:
                self._draw_pinned(self._status_text)

    def status(self, text: str) -> None:
        """Draw the readout on the footer line, or print it as a plain line."""
        with self._lock:
            self._status_text = text
            self._check_resize()
            if self._pinned:
                self._draw_pinned(text)
            else:
                self._draw_plain(text)

    def clear_status(self) -> None:
        """Clear the footer line without redrawing. A plain run has nothing to
        clear: its readout lines are ordinary lines."""
        with self._lock:
            if not self._pinned:
                return
            status_out = self._status_stream()
            status_out.write("\r" + _ERASE_ROW)
            status_out.flush()

    # ---- the terminal's own state ----
    def on_resize(self, *_args) -> None:
        """SIGWINCH: flag the resize and let the next draw re-read the size.

        A handler that wrote to the stream would interleave with whatever the
        main thread was writing; the flag is all this sets."""
        self._resize_pending = True

    def _check_resize(self) -> None:
        """Re-pin at the new size after a resize; a size that cannot hold the
        readout falls back to plain output."""
        if not self._resize_pending:
            return
        self._resize_pending = False
        if not self._pinned:
            return  # plain output does not depend on the size
        size = self._terminal_size()
        if size is None:
            self._unpin()
            return
        self._columns, rows = size
        if rows != self._rows:
            self._pin(rows)

    def _pin(self, rows: int) -> None:
        """Take the footer convention: no scroll region, the readout is a line.

        A scroll region was the first attempt and it made the transcript
        unreadable: a caption row that wrapped at the region's bottom row
        scrolled the transcript under the readout. The footer form needs no
        terminal state at all — the readout is the last line of ordinary output,
        erased and redrawn around each caption row."""
        self._pinned = True
        self._rows = rows

    def _unpin(self) -> None:
        """Fall back to plain output: clear the footer, then write no escapes."""
        self._status_text = ""
        self._pinned = False

    def _draw_pinned(self, text: str) -> None:
        # A readout wider than the terminal would wrap, and a wrapped footer line
        # takes two rows the next caption row then has to survive: cut it to the
        # row.
        if self._columns > 0:
            text = text[: max(1, self._columns - 1)]
        status_out = self._status_stream()
        # Carriage return + erase: the readout is the current line, redrawn where
        # the cursor already is. No terminal state, so nothing can be unreadable
        # because of it.
        status_out.write("\r" + _ERASE_ROW + text)
        status_out.flush()

    def _draw_plain(self, text: str) -> None:
        now = self._clock()
        if now - self._last_plain_status < PLAIN_STATUS_INTERVAL_S:
            return
        self._last_plain_status = now
        status_out = self._status_stream()
        status_out.write(text.rstrip("\n") + "\n")
        status_out.flush()

    def _on_one_terminal(self) -> bool:
        """Both streams on one terminal: the footer is the terminal's own last
        line, so keeping a caption row clear of it only means anything when the
        transcript is on that same terminal."""
        return _isatty(self._out if self._out is not None else sys.stdout) and _isatty(
            self._status_stream())

    def _terminal_size(self):
        """``(columns, rows)`` the terminal offers, or None if it cannot be used."""
        if self._size is not None:
            try:
                columns, rows = self._size()
            except (TypeError, ValueError, IndexError, OSError):
                return None
            columns, rows = int(columns), int(rows)
            return (columns, rows) if rows >= 2 and columns >= 1 else None
        stream = self._status_stream()
        try:
            size = os.get_terminal_size(stream.fileno())
            columns, rows = size.columns, size.lines
        except (OSError, ValueError, AttributeError):
            columns = rows = 0
        if rows < 2 or columns < 1:
            # A pty with no window size of its own — a captured pty, e.g. under
            # ``script`` with its own output redirected — reports 0x0. That is an
            # unknown size, not an unusable one, so the standard default fills in
            # rather than dropping the pinned row.
            fallback = shutil.get_terminal_size((80, 24))
            rows = fallback.lines if rows < 2 else rows
            columns = fallback.columns if columns < 1 else columns
        return (columns, rows) if rows >= 2 and columns >= 1 else None

    def _install_resize_watch(self) -> None:
        if not hasattr(signal, "SIGWINCH"):
            return
        try:
            self._prev_winch = signal.signal(signal.SIGWINCH, self.on_resize)
            self._winch_watched = True
        except (ValueError, OSError):
            self._winch_watched = False  # not this thread's signal to own

    def _uninstall_resize_watch(self) -> None:
        if not self._winch_watched:
            return
        self._winch_watched = False
        if self._prev_winch is None:
            return  # the previous handler was not installed from Python
        try:
            signal.signal(signal.SIGWINCH, self._prev_winch)
        except (ValueError, OSError):
            pass

    def _status_stream(self):
        return self._status_out or sys.stderr


# The process's one terminal. A module-level object rather than a parameter
# threaded through every notice: there is exactly one terminal, and the
# discipline only means anything if every writer shares it.
LINES = TerminalLines()


class FeedClock:
    """Seconds of audio handed to the pipeline so far — the recognition-lag anchor.

    In real-time feeding the audio at position ``p`` reached the pipeline
    ``fed - p`` seconds ago, so a commit whose last committed text ends at
    ``audio_t_end`` spent ``fed - audio_t_end`` seconds between end of speech and
    final text. That needs no per-chunk clock and no provisional to start from,
    so it measures every backend — including one that emits only finals.

    ``paced`` is False when the feed did not hold the audio back to real time
    (``speed=0``: written as fast as it decodes). The audio at ``p`` was never
    waiting then, so ``lag`` answers None and the readout says so instead of
    printing a number that means nothing.

    Each feeder binds the clock to its own count in the only way it can see it:
    the microphone callback counts the chunks it hands over, the file feeder
    reads the harness's fed-audio position.
    """

    def __init__(self, paced: bool = True) -> None:
        self.paced = paced
        self._fed = None
        self._lock = threading.Lock()

    def bind(self, fed) -> None:
        """Point the clock at a callable returning the seconds fed so far."""
        with self._lock:
            self._fed = fed

    def lag(self, audio_t_end: float | None) -> float | None:
        """Recognition lag for text ending at ``audio_t_end``; None if unmeasurable.

        Negative values clamp to 0: a commit may name a text position past the
        feed count (the last token's end can be the segment end, which the
        pipeline knows before the feeder has counted every sample).
        """
        if not self.paced or audio_t_end is None:
            return None
        with self._lock:
            fed = self._fed
        if fed is None:
            return None
        return max(0.0, float(fed()) - float(audio_t_end))


class StatsTracker:
    """Live status line on stderr: recognition lag, MT latency EWMA, MLX memory,
    commit/emit counts.

    Prints one readout per second through the terminal's line discipline
    (``TerminalLines.status``) so it is pinned instead of sharing a line with a
    caption row. Enabled by ``--stats`` or ``--mem``; off by default (no output,
    no thread).

    Two figures, both in seconds and both an exponential moving average
    (alpha 0.3, the same semantics as ``overlay.py``):

      ``lag``  recognition lag: end of speech -> final text. From ``FeedClock``:
               how long the audio had been waiting when its text was committed.
      ``mt``   commit -> first emitted target text.
    """

    def __init__(self, feed=None, lines=None) -> None:
        self._lines = lines if lines is not None else LINES
        self._feed = feed
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        # MLX unified-memory readout (optional — degrades to latency-only if mlx absent)
        self._mx = None
        try:
            import mlx.core as mx
            self._mx = mx
        except Exception:  # noqa: BLE001
            self._mx = None
        # latency EWMA (exponential moving average, same semantics as overlay.py)
        self._lat_lag: float | None = None
        self._lat_mt: float | None = None
        self._lat_alpha = 0.3
        # commit -> first target text anchor (monotonic seconds)
        self._commit_time: float | None = None
        # counters
        self._commits = 0
        self._emits = 0

    # ---- lifecycle ----
    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True, name="stats")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
        # clear the readout so the shell prompt lands on a fresh line
        self._lines.clear_status()

    def erase_line(self) -> None:
        """Erase the readout without joining the thread.

        For leaving the process before the thread can be joined (a second
        Ctrl-C on a wedged shutdown)."""
        self._lines.clear_status()

    # ---- hooks (called from the sink on each state update) ----
    def on_commit(self, audio_t_end: float | None = None) -> None:
        """One ASR commit whose last committed text ends at ``audio_t_end``."""
        with self._lock:
            if self._feed is not None:
                lag = self._feed.lag(audio_t_end)
                if lag is not None:
                    self._lat_lag = (lag if self._lat_lag is None
                                     else self._lat_lag + self._lat_alpha * (lag - self._lat_lag))
            self._commit_time = time.monotonic()
            self._commits += 1

    def on_emit(self) -> None:
        with self._lock:
            if self._commit_time is not None:
                lat = time.monotonic() - self._commit_time
                self._lat_mt = lat if self._lat_mt is None else self._lat_mt + self._lat_alpha * (lat - self._lat_mt)
                self._commit_time = None
            self._emits += 1

    # ---- status line ----
    def line(self) -> str:
        """The readout as it would be drawn, for the loop and for tests."""
        with self._lock:
            lat_lag = self._lat_lag
            lat_mt = self._lat_mt
            commits = self._commits
            emits = self._emits
        parts: list[str] = []
        if self._mx is not None:
            g = 1 / 1e9
            parts.append(
                f"MLX active {self._mx.get_active_memory() * g:.2f}G"
                f" cache {self._mx.get_cache_memory() * g:.2f}G"
                f" peak {self._mx.get_peak_memory() * g:.2f}G"
            )
        if self._feed is not None and not self._feed.paced:
            parts.append("lag n/a (unpaced feed)")
        elif lat_lag is not None:
            parts.append(f"lag {lat_lag:.2f}s")
        if lat_mt is not None:
            parts.append(f"mt {lat_mt:.2f}s")
        parts.append(f"commit {commits} emit {emits}")
        return " · ".join(parts)

    def _loop(self) -> None:
        while not self._stop.wait(1.0):
            self._lines.status(self.line())


# The model's three style tags as terminal markers. The window collapses the
# last two to one tone in its palette; a terminal has room for the third, which
# is the "filtered view" difference between the two renderers.
_STYLE_MARKERS = {PROVISIONAL: "[en*]", FINAL_SAME: "[en]", FINAL_ADD: "[en+]"}


def _marked_row(runs) -> str:
    """One target row: each run prefixed with the marker for its model style.

    ``layout()`` carries the style tags verbatim, so the terminal maps three
    tags onto three markers with no second read of the model state.
    """
    parts = []
    for run in runs:
        sep = "" if run.text[:1].isspace() else " "
        parts.append(f"{_STYLE_MARKERS[run.style]}{sep}{run.text}")
    return "".join(parts).strip()


class TerminalView:
    """The terminal view over the caption display model.

    The same seam the window uses, one screen down: it owns a
    ``CaptionDisplay`` (hold-drain, draft-to-final promotion, sentence
    partitioning, monotonic source) and prints ``overlay.layout()``'s four parts
    as append-only rows, because a terminal scrollback cannot rewrite a line:

      history  committed source lines       -> ``[<src>] <line>``
      source   the live ASR partial         -> ``[<src>*] <partial>``
      prev     the previous target line     -> marked runs
      current  the active target line       -> marked runs

    The target rows carry the model's own style as a marker:

      ``[en*]`` PROVISIONAL  a dim draft, not committed
      ``[en]``  FINAL_SAME   committed
      ``[en+]`` FINAL_ADD    committed after a correction

    A row changes in place in the model, but a printed row cannot: the view
    remembers what it printed and prints a row again only when its text changed.
    ``emit`` is the ``EventSink`` entry point; the frame clock (``start``) advances
    the model on its own thread, so emit/state/pump share one lock — the model is
    single-threaded.
    """

    FRAME_SEC = 0.1

    def __init__(self, lines=None, stats=None, opencc_conv=None,
                 target_opencc=None, hold_sec=3.5, clock=None, source_lang="zh"):
        self._lines = lines if lines is not None else LINES
        # Row tag for the source column. The configured source language, not a
        # literal: a run with --language en printed every line as "[zh]".
        self._source_lang = source_lang or "auto"
        self._stats = stats
        self._opencc = opencc_conv
        self._target_opencc = target_opencc
        self._model = (CaptionDisplay(hold_sec=hold_sec) if clock is None
                       else CaptionDisplay(hold_sec=hold_sec, clock=clock))
        # The source lines already printed, oldest first: a commit retires the
        # model's live row into this list (what ``OverlayRenderer.final`` does
        # for the window). ``layout()`` reports it as the history part.
        self._history: list[str] = []
        self._printed_history = 0
        self._printed_source = ""
        self._printed_prev = ""
        self._printed_current = ""
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---- lifecycle ----
    def start(self) -> None:
        self._thread = threading.Thread(target=self._drain, daemon=True,
                                        name="lc-terminal-view")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)

    def _drain(self) -> None:
        """Frame clock: advance the model and print the rows that changed."""
        while not self._stop.wait(self.FRAME_SEC):
            self.pump()

    # ---- event feed (the EventSink contract) ----
    def emit(self, event) -> None:
        """Route one caption event to the model, as text.

        The source commit retires the row the reader was watching into the
        printed history and clears the model's live row (the model owns the
        partial; the event's own text is one ASR segment of it).
        """
        kind = event.type
        if kind == "transcription_provisional":
            text = _convert_source(self._opencc, event.text)
            with self._lock:
                self._model.set_partial(text)
        elif kind == "transcription_final":
            committed = _convert_source(self._opencc, event.text or "").strip()
            with self._lock:
                current = self._model.state().partial.strip()
                # The source row comes from the live partial when the backend
                # emits one, and from the commit's own text when it does not:
                # a chunk-committing backend (an RNNT such as nemotron) sends no
                # transcription_provisional events at all, so keying the printed
                # line off the partial alone silently printed nothing.
                line = current or committed
                if line:
                    self._history.append(line)
                self._model.clear_partial()
                if line and not current:
                    # No partial existed, so the model is not dirty and no frame
                    # would follow: a chunk-committing backend emits only finals,
                    # and its line would sit in the history unprinted. Render the
                    # frame here; _print_frame keeps the printed-history index, so
                    # a later frame does not print the line twice.
                    self._print_frame(layout(self._model.state(), self._history))
            if self._stats is not None:
                # ``audio_t`` of a commit is the end of its last committed token:
                # the end-of-speech anchor the recognition lag is measured from.
                self._stats.on_commit(event.audio_t)
        elif kind == "translation_provisional":
            text = _convert_target(self._target_opencc, event.text)
            if self._stats is not None:
                self._stats.on_emit()
            with self._lock:
                self._model.preview(text)
        elif kind == "translation_final":
            text = _convert_target(self._target_opencc, event.text)
            if self._stats is not None:
                self._stats.on_emit()
            with self._lock:
                self._model.translation(text)

    def state(self):
        """The model's current state without advancing its clock (a snapshot:
        ``TestHarness`` attaches it to every ``TestState`` it publishes)."""
        with self._lock:
            return self._model.state()

    # ---- the frame ----
    def pump(self):
        """Advance the model one frame and print what changed; None if nothing.

        The drain thread calls it on a timer; a test calls it directly."""
        with self._lock:
            state = self._model.tick()
            if state is None:
                return None
            self._print_frame(layout(state, self._history))
            return state

    def _print_frame(self, frame) -> None:
        """Print the rows this frame changed, oldest first (caller holds the lock)."""
        for line in frame.history[self._printed_history:]:
            self._lines.row(f"[{self._source_lang}] {line}")
        self._printed_history = len(frame.history)
        source = f"[{self._source_lang}*] {frame.source}" if frame.source else ""
        if source != self._printed_source:
            if source:
                self._lines.row(source)
            self._printed_source = source
        prev = _marked_row(frame.prev)
        if prev != self._printed_prev:
            if prev:
                self._lines.row(prev)
            self._printed_prev = prev
        current = _marked_row(frame.current)
        if current != self._printed_current:
            if current:
                self._lines.row(current)
            self._printed_current = current


class OverlaySink:
    """``EventSink``: feed the overlay renderer from the caption event stream.

    The renderer owns a ``CaptionDisplay`` and takes plain text, so this adapter
    flattens each event's payload to text and routes it to the renderer's
    call-shaped API. OpenCC conversion happens here, on the display path only:
    the window shows Taiwan Traditional while MT still reads the raw ASR output
    (``--opencc-mt`` would be a pipeline change, not a display one — see
    ``main``). ``TestHarness`` reads ``state()`` off whatever object it was
    given as the display consumer.
    """

    def __init__(self, renderer, opencc_conv=None, target_opencc=None):
        self._r = renderer
        self._opencc = opencc_conv
        self._target_opencc = target_opencc

    def _cc_src(self, text):
        return _convert_source(self._opencc, text)

    def _cc_target(self, text):
        return _convert_target(self._target_opencc, text)

    def emit(self, event) -> None:
        if event.type == "transcription_provisional":
            self._r.partial("", self._cc_src(event.text))
        elif event.type == "transcription_final":
            self._r.final("", [(None, self._cc_src(event.text))])
        elif event.type == "translation_provisional":
            self._r.preview("", [(None, self._cc_target(event.text))])
        elif event.type == "translation_final":
            self._r.translation("", [(None, self._cc_target(event.text))])

    def state(self):
        """The renderer's display state (snapshot, no clock advance)."""
        return self._r.state()


class _EventFanOut:
    """``EventSink``: deliver each caption event to more than one display.

    ``AudioProcessor``'s tap carries ONE display consumer (its own fan-out
    composes that consumer with the optional ``--event-log`` recording), and
    ``--overlay`` wants two views of the same stream: the window and the
    terminal. Each owns a ``CaptionDisplay`` and is fed the same events, so
    neither reads a second source and either can be removed without the other
    noticing. ``state()`` answers with the first consumer's state, which is what
    ``TestHarness`` attaches to each ``TestState``; the caller orders the
    consumers so the primary one (the window in ``--overlay``) answers.
    """

    def __init__(self, *displays) -> None:
        self._displays = displays

    def emit(self, event) -> None:
        for display in self._displays:
            display.emit(event)

    def state(self):
        return self._displays[0].state()


# ---------------------------------------------------------------------------
# Runners
# ---------------------------------------------------------------------------

async def _await_thread_stop(stop_event):
    """Wait for the thread-side stop event on the loop thread.

    ``asyncio.to_thread(stop_event.wait)`` was the obvious bridge and the wrong
    one: ``Event.wait`` is not interruptible, so the waiter outlived the loop and
    the executor's shutdown joined it for ~300s (see ``run_file``). Polling costs
    one wakeup per interval and exits with the loop, so Ctrl-C reaches the sink
    in well under a second.
    """
    while not stop_event.is_set():
        await asyncio.sleep(0.02)


# The file feeder's playback speed. 1.0 is real time; anything else would have to
# change ``FeedClock.paced`` with it, because the recognition lag is only
# meaningful for audio that was actually made to wait.
FILE_FEED_SPEED = 1.0


async def run_file(args, caption_display=None, stop_event=None, feed=None):
    import contextlib
    kwargs = _make_engine_kwargs(args)
    async with TestHarness(caption_display=caption_display, **kwargs) as h:
        if feed is not None:
            # The harness already counts the seconds it has handed over; that
            # count is the feed clock's ``fed``.
            feed.bind(lambda: h.audio_position)
        feed_task = asyncio.ensure_future(h.feed(args.audio, speed=FILE_FEED_SPEED))
        # ^C-clean without a helper thread: poll the stop event while the feed
        # runs. A to_thread(Event.wait) waiter would outlive the loop (Event.wait
        # is not interruptible), and the executor's shutdown then joined it for
        # 300s — the process never exited after a normal completion.
        while not feed_task.done():
            if stop_event is not None and stop_event.is_set():
                LINES.row("[file] interrupt: flushing and exiting", stream=sys.stderr)
                feed_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await feed_task
                await h.drain(1.0)
                await h.finish(timeout=15)
                return
            await asyncio.wait({feed_task}, timeout=0.1)
        await feed_task
        await h.drain(8.0)
        await h.finish(timeout=180)


async def run_mic(args, caption_display=None, stop_event=None, feed=None):
    import sounddevice as sd

    SAMPLE_RATE = 16000
    CHUNK = int(SAMPLE_RATE * 0.5)
    kwargs = _make_engine_kwargs(args)
    loop = asyncio.get_event_loop()
    stop = asyncio.Event()

    # Pause toggle: 'space' pauses the ASR feed (drops audio chunks; the
    # recognizer keeps its state). A daemon thread reads stdin in cbreak mode so
    # a single space keypress toggles without Enter.
    paused = threading.Event()
    key_reader_stop = threading.Event()

    def _key_reader():
        import termios
        import tty
        try:
            fd = sys.stdin.fileno()
        except (ValueError, OSError):
            return  # stdin is not a tty (e.g. piped); no key controls
        old = None
        try:
            old = termios.tcgetattr(fd)
            tty.setcbreak(fd)
            while not key_reader_stop.is_set():
                ch = sys.stdin.read(1)
                if ch == " ":
                    if paused.is_set():
                        paused.clear()
                        LINES.row("[asr] resumed")
                    else:
                        paused.set()
                        LINES.row("[asr] paused (press space to resume)")
        except Exception:  # noqa: BLE001 -- key controls are best-effort
            pass
        finally:
            if old is not None:
                try:
                    termios.tcsetattr(fd, termios.TCSADRAIN, old)
                except Exception:  # noqa: BLE001
                    pass

    key_thread = threading.Thread(target=_key_reader, daemon=True, name="lc-keys")
    key_thread.start()

    _mic_chunks = [0]  # diagnostic: count chunks reaching the processor
    if feed is not None:
        # A microphone hands over real time by definition: the chunks it has
        # delivered are the seconds of audio the pipeline has.
        feed.bind(lambda: _mic_chunks[0] * CHUNK / SAMPLE_RATE)

    def audio_cb(indata, frames, time_info, status):
        if stop.is_set():
            raise sd.CallbackStop
        if paused.is_set():
            return  # drop the chunk; ASR keeps its state, nothing is fed
        _mic_chunks[0] += 1
        pcm = (indata[:, 0] * 32767).astype("int16").tobytes()
        loop.call_soon_threadsafe(
            lambda: asyncio.ensure_future(h._processor.process_audio(pcm))
        )
        if status:
            LINES.row(f"[mic-diag] stream status: {status}", stream=sys.stderr)
        # Amplitude probe: silent input (wrong device / missing TCC) delivers
        # chunks that never trigger VAD -> zero tokens with a live heartbeat.
        if _mic_chunks[0] % 10 == 0:
            peak = float(abs(indata).max()) if indata.size else 0.0
            LINES.row(f"[mic-diag] chunk {_mic_chunks[0]} peak={peak:.3f}",
                      stream=sys.stderr)

    async def _heartbeat():
        # Event-loop liveness probe: if this stops printing, the loop is
        # blocked (not the mic). Prints every 5s to stderr.
        for i in range(1, 100000):
            await asyncio.sleep(5)
            LINES.row(f"[hb] loop alive {i*5}s · mic_cb={_mic_chunks[0]} chunks",
                      stream=sys.stderr)

    async with TestHarness(caption_display=caption_display, **kwargs) as h:
        interrupted = False
        with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                           blocksize=CHUNK, callback=audio_cb):
            # Ready signal on stderr so the StatsTracker readout (also stderr)
            # doesn't clobber it, and so it's unambiguous that the mic stream is
            # open and accepting audio.
            _dev_idx = sd.default.device[0]
            _dev = sd.query_devices(_dev_idx)
            LINES.row(f"[mic-diag] default input device: {_dev['name']} "
                      f"(host API: {sd.query_hostapis(_dev['hostapi'])['name']}, "
                      f"{_dev['default_samplerate']:.0f}Hz)", stream=sys.stderr)
            LINES.row("✓ Ready — speak now.", stream=sys.stderr)
            LINES.row(
                f"Listening ({args.language} -> {args.target_language or 'no translation'}). "
                      "Ctrl-C to stop.")
            hb_task = asyncio.ensure_future(_heartbeat())
            if stop_event is not None:
                # Bridge the threading stop_event (set by the signal handler on
                # the main thread) so Ctrl-C wakes this coro. Polling, not a
                # to_thread waiter: see ``_await_thread_stop``.
                await _await_thread_stop(stop_event)
                stop.set()
                interrupted = True
            else:
                try:
                    await stop.wait()
                except KeyboardInterrupt:
                    stop.set()
                    interrupted = True
            hb_task.cancel()
        # An interrupted session gets a brief flush, not the 3s drain a mic
        # session that ended on its own earns: Ctrl-C means the operator wants
        # out (the measured exit was ~4s: the waiter plus this drain).
        await h.drain(0.2 if interrupted else 3.0)
        await h.finish(timeout=60)
        key_reader_stop.set()


def _run_source(args, caption_display, stop_event, feed=None):
    """The coro for the selected --source."""
    if args.source == "file":
        return run_file(args, caption_display, stop_event, feed)
    return run_mic(args, caption_display, stop_event, feed)


def _print_banner(args, src_config, tgt_config) -> None:
    """Print a compact one-time config summary to stderr before the pipeline starts."""
    lines: list[str] = []
    lines.append(f"ASR: {args.backend}")
    if args.backend == "mlx-qwen3-asr":
        lines.append(f"ASR model: {args.mlx_qwen3_asr_model}")
    elif args.backend == "nemotron-mlx-asr":
        lines.append(f"ASR model: {args.nemotron_mlx_asr_model}")
    elif args.backend == "cohere-mlx":
        lines.append(f"ASR model: {args.cohere_mlx_model}")
    lines.append("ASR finalize: streaming only (this base has no two-pass re-decode)")
    if args.target_language:
        mt_mode = "simultaneous" if args.simultaneous else "serial"
        lines.append(f"MT: {args.mlx_llm_mt_model} \u00b7 {mt_mode}")
    else:
        lines.append("MT: off (no --target-language: transcription only)")
    if args.simultaneous:
        lines.append(f"Simul commit policy: {args.simul_commit} \u00b7 frontier: {args.simul_frontier}")

    # Simul availability: the engine hard-fails without a bundled calibration
    # for the (model, direction); detect that here and warn early instead.
    from whisperlivekit.translation_profiles import MT_MODEL_PROFILES
    mt_cfg = MT_MODEL_PROFILES.get(args.mlx_llm_mt_model)
    cal = None
    if mt_cfg is not None:
        try:
            from whisperlivekit.simul_mt_calibration import load_calibration
            cal = load_calibration(None, mt_cfg.repo, args.language, args.target_language)
        except (FileNotFoundError, ValueError):
            cal = None
    if cal is not None:
        top_l, top_h = cal.heads[0]
        lines.append(f"Simul: available ({len(cal.heads)} heads, top L{top_l} H{top_h})")
    else:
        if args.simultaneous:
            print("WARNING: --simultaneous passed but no calibration exists for "
                  f"({args.mlx_llm_mt_model}, {args.language}, {args.target_language}). "
                  "The engine will fail at startup.", file=sys.stderr)
        model_repr = mt_cfg.repo if mt_cfg else args.mlx_llm_mt_model
        lines.append(f"Simul: unavailable \u2014 no calibration for ({model_repr}, "
                     f"{args.language}, {args.target_language})")

    if src_config is not None and tgt_config is not None:
        lines.append(f"OpenCC: source {src_config} \u00b7 target {tgt_config}")
    elif src_config is not None:
        lines.append(f"OpenCC: source {src_config}")
    elif tgt_config is not None:
        lines.append(f"OpenCC: target {tgt_config}")
    else:
        lines.append("OpenCC: off")

    if args.source == "file":
        lines.append(f"Source: file \u00b7 {args.audio}")
    else:
        lines.append("Source: microphone")
    if args.stats or args.mem:
        lines.append("Status: lag = recognition lag: end of speech \u2192 final text "
                     "(fed \u2212 audio_t_end; n/a on an unpaced feed) \u00b7 "
                     "mt = commit \u2192 first target text")
    print("\n".join(lines), file=sys.stderr, flush=True)


def _backend_choices() -> list[str]:
    """The pipeline's own ``--backend`` choices, so the driver offers exactly the
    backends the engine can build — no more, no less."""
    from whisperlivekit.parse_args import build_parser as build_engine_parser

    for action in build_engine_parser()._actions:
        if action.dest == "backend":
            return list(action.choices)
    raise RuntimeError("whisperlivekit's parser no longer declares --backend")


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="in-process captioning on WhisperLiveKit")
    p.add_argument("--audio", help="audio file path (--source file)")
    p.add_argument("--source", choices=["mic", "file"], default="file")
    p.add_argument("--language", default="zh", help="ASR source language (default zh)")
    p.add_argument(
        "--target-language",
        default="",
        help="MT target language. Empty (the default) means transcription only.",
    )
    p.add_argument("--backend",
                   choices=_backend_choices(),
                   default="nemotron-mlx-asr",
                   help="ASR backend (default nemotron-mlx-asr, the in-process MLX "
                        "transducer; the choice list is whisperlivekit's own --backend "
                        "surface)")
    p.add_argument("--nemotron-mlx-asr-model",
                   default="mlx-community/nemotron-3.5-asr-streaming-0.6b",
                   help="Nemotron MLX model id or local path, e.g. "
                        "mlx-community/nemotron-3.5-asr-streaming-0.6b-8bit")
    p.add_argument("--cohere-mlx-model",
                   default="mlx-community/cohere-transcribe-2.0-nano-8bit",
                   help="Cohere Transcribe 2 model id, passed only for "
                        "--backend cohere-mlx, the adapter that reads it")
    p.add_argument("--mlx-qwen3-asr-model", default="mlx-community/Qwen3-ASR-0.6B-8bit",
                   help="ASR model id, passed only for --backend mlx-qwen3-asr, the "
                        "adapter that reads it")
    p.add_argument("--mlx-llm-mt-model", default="hy-mt2-1.8b-8bit",
                   help="in-process MLX MT model (default hy-mt2-1.8b-8bit)")
    p.add_argument("--hotwords", default="", metavar="TERMS",
                   help="static hotword list (space-separated) for ASR biasing; "
                        "requires --backend mlx-qwen3-asr, the only backend with a "
                        "hotword context")

    # --- display ---
    p.add_argument("--overlay", action="store_true",
                   help="display captions in a native always-on-top macOS overlay window")
    p.add_argument("--overlay-mode", choices=["both", "target", "source"], default="both",
                   help="overlay only: which rows to show. 'both' = source + target, "
                        "'target' = translation only, 'source' = source only")
    p.add_argument("--overlay-hold", type=float, default=3.5,
                   help="minimum seconds a finalized target caption stays before "
                        "replacement (default 3.5)")

    # --- OpenCC ---
    p.add_argument("--opencc", default=None, metavar="CONFIG",
                   help="convert ASR text via OpenCC before display (e.g. s2twp for "
                        "Simplified -> Taiwan Traditional). Values: s2t, s2twp, s2hk, t2s, ...")
    p.add_argument("--opencc-mt", action="store_true", default=False,
                   help="also feed OpenCC-converted text to MT (not supported: the MT "
                        "input is built from ASR tokens inside the pipeline)")

    # --- stats ---
    p.add_argument("--stats", action="store_true",
                   help="print a live status line to stderr: recognition lag "
                        "(end of speech -> final text), MT latency (commit -> first "
                        "target text), MLX memory and commit/emit counts. On a "
                        "terminal the line is pinned to the bottom row; when output "
                        "is redirected it is a plain line at most every 5s. The lag "
                        "reads 'n/a' when the feed is not real-time paced.")
    p.add_argument("--mem", action="store_true",
                   help="alias for --stats (MLX memory readout + latency EWMA)")

    # --- ASR finalization ---
    p.add_argument("--second-pass", action=argparse.BooleanOptionalAction, default=False,
                   help="two-pass re-decode at utterance finalization. NOT AVAILABLE on "
                        "this backend: --no-second-pass (the default) states the fact; "
                        "--second-pass fails")

    # --- simultaneous MT ---
    p.add_argument("--simultaneous", action="store_true", default=False,
                   help="use the simultaneous-MT variant (AlignAtt commit policy over the "
                        "calibrated zh->en heads)")
    p.add_argument("--simul-commit", choices=["argmax", "mass", "paper"], default="paper",
                   help="simul commit policy: argmax (brittle on the unstable tail), "
                        "mass (commit once the majority of attention mass is on committed "
                        "source), or paper (stabilized argmax; the engine default)")
    p.add_argument("--simul-frontier", choices=["auto", "text", "time"], default="auto",
                   help="accessible-frontier source: time (source words behind the audio "
                        "cursor; resolves from auto), text (ASR-committed prefix), or auto")
    p.add_argument("--simul-hold-back", type=float, default=0.0,
                   help="hold-back for the time frontier, in seconds (0 = the paper's 0ms)")

    p.add_argument("--event-log", default=None, metavar="PATH",
                   help="record the canonical caption event stream (JSONL) for replay")
    return p


def main() -> None:
    # Pre-import modules that call logger.setLevel(DEBUG) at import time, so the
    # WARNING override below runs AFTER their module-level setup.
    import whisperlivekit.audio_processor  # noqa: F401

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s:%(name)s:%(message)s")
    logging.getLogger().setLevel(logging.WARNING)
    for h in logging.getLogger().handlers:
        h.setLevel(logging.WARNING)
    for _noisy in ("transformers", "mlx_lm", "tokenizers", "httpx", "openai", "urllib3",
                   "whisperlivekit.audio_processor"):
        logging.getLogger(_noisy).setLevel(logging.WARNING)

    p = _build_parser()
    args = p.parse_args()

    if args.source == "file" and not args.audio:
        p.error("--audio is required for --source file")
    if args.second_pass:
        p.error("--second-pass is not available: this ASR backend has no "
                "two-pass re-decode. Drop the flag (--no-second-pass is the honest default).")
    if args.hotwords and args.backend != "mlx-qwen3-asr":
        p.error("--hotwords is not available on --backend " + args.backend +
                ": only the mlx-qwen3-asr adapter carries a hotword context. "
                "Drop the flag.")
    if args.opencc_mt:
        p.error("--opencc-mt is not available: the MT input is built from ASR tokens "
                "inside the pipeline, so there is no display-side MT-input conversion "
                "hook. Drop the flag; --opencc still converts the display path.")

    show_stats = args.stats or args.mem

    # OpenCC: the display path converts source (and target when the target is zh).
    # MT keeps the raw ASR text — that is what the calibration heads were measured
    # against, and converting MT input is a pipeline change, not a display one.
    tgt_lang = (args.target_language or "").lower()
    opencc_conv = None
    target_opencc = None
    src_config = args.opencc
    if src_config is not None:
        opencc_conv = _make_opencc(src_config)
        if opencc_conv is None:
            sys.exit(1)
        print(f"OpenCC {src_config} on source: ASR display -> Taiwan Traditional",
              file=sys.stderr)
    tgt_config = args.opencc if (args.opencc is not None and tgt_lang.startswith("zh")) else None
    if tgt_config is not None:
        target_opencc = _make_opencc(tgt_config)
        if target_opencc is not None:
            print(f"OpenCC {tgt_config} on target: MT output -> Taiwan Traditional",
                  file=sys.stderr)

    _print_banner(args, src_config, tgt_config)

    # --mem's readout is the same StatsTracker in both modes: the window has no
    # status line of its own. Its ``lag`` figure is end-of-speech -> final text,
    # measured against the feed clock, so it needs no per-utterance start time
    # from the caption stream and works on a backend that emits only finals.
    feed = FeedClock(paced=args.source == "mic" or FILE_FEED_SPEED > 0)
    stats = None
    if show_stats:
        stats = StatsTracker(feed=feed)
        # Pin the readout to the terminal's footer line for the whole session; the
        # ``finally`` below clears it on every exit, Ctrl-C included.
        LINES.begin()
        stats.start()

    try:
        if not args.overlay:
            # Terminal-only: the terminal is a view over the caption display model,
            # fed by the same caption event stream the window consumes. Building
            # the model is what makes the tap exist (``caption_display=None``
            # allocates no consumer, so no event would reach this view).
            stop_event = threading.Event()

            def on_sigint(*_args):
                """Ctrl-C: stop the session, and say so; a second one leaves now.

                The first interrupt has to be visible — the shutdown drains the
                pipeline, and the operator needs to see the signal landed. A
                second one means that shutdown is wedged, so it raises
                ``KeyboardInterrupt`` instead of waiting again.
                """
                if stop_event.is_set():
                    raise KeyboardInterrupt
                LINES.row("stopping…", stream=sys.stderr)
                stop_event.set()

            view = TerminalView(stats=stats, opencc_conv=opencc_conv, source_lang=args.language,
                                target_opencc=target_opencc,
                                hold_sec=args.overlay_hold)
            _prev = signal.signal(signal.SIGINT, on_sigint)
            view.start()
            try:
                asyncio.run(_run_source(args, view, stop_event, feed))
            except KeyboardInterrupt:
                # Second Ctrl-C: leave rather than wait for the drain again, but
                # clear the terminal's footer line first.
                if stats is not None:
                    stats.erase_line()
                LINES.end()
                os._exit(130)
            finally:
                signal.signal(signal.SIGINT, _prev)
                view.stop()
            return

        # Overlay: the NSWindow run loop must own the main thread, so the pipeline
        # asyncio loop runs in a worker thread and the caption event stream feeds
        # the window through OverlaySink. The terminal is a second consumer of the
        # same stream (its own model, its own frame clock), so the driver fans the
        # tap out to both: ``AudioProcessor``'s tap carries one display sink.
        from whisperlivekit.overlay import OverlayRenderer
        renderer = OverlayRenderer(overlay_mode=args.overlay_mode,
                                   hold_sec=args.overlay_hold)
        terminal_view = TerminalView(stats=stats, opencc_conv=opencc_conv, source_lang=args.language,
                                     target_opencc=target_opencc,
                                     hold_sec=args.overlay_hold)
        caption_display = _EventFanOut(
            OverlaySink(renderer, opencc_conv=opencc_conv, target_opencc=target_opencc),
            terminal_view)
        stop_event = threading.Event()     # Ctrl-C: stop the session
        session_done = threading.Event()   # the session ended on its own (file EOF)
        exit_event = threading.Event()     # what the AppKit pump loop waits on
        coro = _run_source(args, caption_display, stop_event, feed)
        worker_error: list = []

        def worker():
            try:
                asyncio.run(coro)
            except Exception as exc:  # noqa: BLE001 -- re-raised on the main thread
                worker_error.append(exc)
            finally:
                session_done.set()

        def watch_session():
            session_done.wait()
            exit_event.set()

        def on_sigint(*_args):
            stop_event.set()
            exit_event.set()

        with renderer:  # creates the NSWindow on the main thread
            terminal_view.start()
            try:
                t = threading.Thread(target=worker, daemon=True, name="wlk-asr")
                t.start()
                threading.Thread(target=watch_session, daemon=True,
                                 name="lc-session").start()
                _prev = signal.signal(signal.SIGINT, on_sigint)
                try:
                    renderer.run_until(exit_event)  # pumps the AppKit run loop (main thread)
                finally:
                    signal.signal(signal.SIGINT, _prev)
                # Give the pipeline its drain/finish time before the window closes (a
                # file run ends here, and its last translations land during the drain);
                # the daemon thread plus a short join is enough. If it hangs, force-exit.
                session_done.wait(timeout=15)
                t.join(timeout=5)
                if t.is_alive():
                    LINES.end()  # give the terminal its last row back before leaving
                    os._exit(0)
            finally:
                terminal_view.stop()
        if worker_error:
            raise worker_error[0]
    finally:
        if stats is not None:
            stats.stop()
        LINES.end()


if __name__ == "__main__":
    main()
