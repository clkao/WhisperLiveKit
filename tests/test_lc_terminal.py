"""The caption driver's display plumbing (``scripts/lc_terminal.py``).

Three seams are covered here, all without loading a model or touching audio:

  - the flag surface: the production command line parses, and the flags this
    base cannot honour are stated rather than silently accepted;
  - the overlay adapter: caption events reach the display model as TEXT (the
    overlay owns a ``CaptionDisplay``; it renders ``DisplayState`` and holds no
    display policy of its own);
  - the terminal view: the same model one screen down, printing
    ``overlay.layout()``'s rows with the model's own styles as markers;
  - the two readout seams: the recognition-lag figure (``FeedClock`` fed the
    audio position and the commit's text end) and the footer line discipline
    that keeps the readout under the transcript row without a terminal to draw
    on.

The terminal has no other source for a caption row — the FrontData snapshot path
is gone from the driver — so these tests are also the record that the display
consumers read the caption event stream and nothing else.

``overlay`` imports AppKit lazily, so the renderer is exercised headless: the
model updates, the field writes are no-ops.
"""
from __future__ import annotations

import asyncio
import importlib.util
import io
import pathlib
import re
import threading
import time

import pytest
from rich.console import Console

from whisperlivekit.caption_display import PROVISIONAL, CaptionDisplay, load_caption_events
from whisperlivekit.caption_events import CaptionEvent
from whisperlivekit.tui import _is_reword, replay

DRIVER = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "lc_terminal.py"


def _driver():
    spec = importlib.util.spec_from_file_location("lc_terminal", DRIVER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The captain's production command line, minus the program name and the extras
# (which are ``uv run``'s business, not the parser's).
PRODUCTION_ARGV = [
    "--backend", "nemotron-mlx-asr", "--source", "mic", "--no-second-pass",
    "--mlx-llm-mt-model", "hy-mt2-1.8b-8bit", "--simultaneous",
    "--simul-commit", "mass", "--overlay", "--overlay-mode", "target",
    "--opencc", "s2twp", "--target-language", "en", "--mem",
]


def test_production_command_line_parses():
    args = _driver()._build_parser().parse_args(PRODUCTION_ARGV)
    assert args.backend == "nemotron-mlx-asr"
    assert args.source == "mic"
    assert args.second_pass is False
    assert args.mlx_llm_mt_model == "hy-mt2-1.8b-8bit"
    assert args.simultaneous is True
    assert args.simul_commit == "mass"
    assert args.overlay is True
    assert args.overlay_mode == "target"
    assert args.opencc == "s2twp"
    assert args.target_language == "en"
    assert args.mem is True


def test_backend_choices_are_the_engine_choices():
    """The driver offers exactly the backends this base can build.

    A choice the engine does not have (the PR #425 ``mlx-qwen3-asr`` adapter this
    driver was ported from) fails only at model load, so the two lists must
    agree."""
    from whisperlivekit.parse_args import build_parser as build_engine_parser

    driver = {a.dest: a for a in _driver()._build_parser()._actions}
    engine = {a.dest: a for a in build_engine_parser()._actions}
    assert list(driver["backend"].choices) == list(engine["backend"].choices)
    assert driver["backend"].default in engine["backend"].choices
    assert driver["backend"].default == "nemotron-mlx-asr"


def test_second_pass_defaults_off_and_is_only_offered_as_optional():
    """This ASR backend has no two-pass re-decode: the honest default is off.

    ``--second-pass`` exists only so the flag can be rejected with a message
    instead of being silently ignored (see ``main``)."""
    parser = _driver()._build_parser()
    assert parser.parse_args(["--audio", "a.wav"]).second_pass is False
    assert parser.parse_args(["--audio", "a.wav", "--no-second-pass"]).second_pass is False
    assert parser.parse_args(["--audio", "a.wav", "--second-pass"]).second_pass is True


def test_simul_commit_offers_mass():
    """``mass`` is reachable through the merged simul engine's policy selector."""
    parser = _driver()._build_parser()
    actions = {a.dest: a for a in parser._actions}
    assert set(actions["simul_commit"].choices) == {"argmax", "mass", "paper"}


class _Upper:
    """Stand-in for an OpenCC converter (the extra is not needed to test wiring)."""

    def convert(self, text: str) -> str:
        return text.upper()


def _event(kind: str, text: str) -> CaptionEvent:
    return CaptionEvent(t=0.0, audio_t=0.0, type=kind, text=text)


def test_overlay_sink_feeds_the_model_text():
    """Every caption event kind lands on the model's text API: the source
    partial, the source commit, the target draft and the target final."""
    driver = _driver()
    from whisperlivekit.overlay import OverlayRenderer

    renderer = OverlayRenderer(overlay_mode="target", hold_sec=0.0)
    sink = driver.OverlaySink(renderer)
    display = renderer.state()
    assert display.current == [] and display.partial == ""

    sink.emit(_event("transcription_provisional", "我們今天來討論"))
    assert renderer.state().partial == "我們今天來討論"

    sink.emit(_event("transcription_final", "我們今天來討論鐳射。"))
    # the commit clears the live row (the model owns it) and retires what the
    # reader was reading into the source history — the segment text is not
    # re-assembled into a line
    assert renderer.state().partial == ""
    assert renderer.layout().history == ("我們今天來討論",)

    sink.emit(_event("translation_provisional", "Today we discuss laser."))
    renderer.pump()  # the frame clock releases the draft onto the line
    draft = renderer.state().current
    assert [span.text for span in draft] == ["Today we discuss laser."]
    assert draft[0].style == PROVISIONAL

    sink.emit(_event("translation_final", "Today, we discuss lasers."))
    renderer.pump()
    final = renderer.state().current
    assert [span.text for span in final] == ["Today, we discuss lasers."]
    assert final[0].style != PROVISIONAL


def test_overlay_sink_converts_the_display_text():
    """--opencc converts what the window shows; the model sees converted text."""
    driver = _driver()
    from whisperlivekit.overlay import OverlayRenderer

    renderer = OverlayRenderer(overlay_mode="target", hold_sec=0.0)
    sink = driver.OverlaySink(renderer, opencc_conv=_Upper())
    sink.emit(_event("transcription_provisional", "网络"))
    assert renderer.state().partial == "网络".upper()


def test_overlay_sink_state_is_the_model_state():
    """The harness attaches ``sink.state()`` to every TestState it publishes."""
    driver = _driver()
    from whisperlivekit.overlay import OverlayRenderer

    renderer = OverlayRenderer(overlay_mode="target", hold_sec=0.0)
    sink = driver.OverlaySink(renderer)
    sink.emit(_event("transcription_provisional", "镭射"))
    assert sink.state() == renderer.state()
    assert isinstance(renderer.state(), type(CaptionDisplay(hold_sec=0.0).state()))


# ---------------------------------------------------------------------------
# The terminal view (the no-overlay path's display consumer)
# ---------------------------------------------------------------------------

class _Clock:
    """Deterministic seconds counter: the test pumps frames, nothing else moves.

    Frozen between pumps, so no hold expires and each ``pump()`` is one frame of
    the model the assertion is about.
    """

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _terminal_view(hold_sec: float = 3.5):
    """A terminal view on capture streams, with the model's clock under test control."""
    driver = _driver()
    out, status_out = io.StringIO(), io.StringIO()
    lines = driver.TerminalLines(out=out, status_out=status_out)
    view = driver.TerminalView(lines=lines, hold_sec=hold_sec, clock=_Clock())
    return view, out, status_out


def _rows(stream) -> list[str]:
    return stream.getvalue().splitlines()


def test_terminal_view_prints_the_model_rows_in_order():
    """The terminal prints ``overlay.layout()``'s four parts as rows: the live
    source partial, a committed source line out of the history, and the target
    line as the model styles it — draft first, then committed."""
    view, out, _ = _terminal_view()

    view.emit(_event("transcription_provisional", "我們今天"))
    view.pump()
    assert _rows(out) == ["[zh*] 我們今天"]

    view.emit(_event("transcription_final", "我們今天"))
    view.pump()
    # the commit retires the row the reader was watching into the history; the
    # model owns the live row, so no second partial is printed
    assert _rows(out) == ["[zh*] 我們今天", "[zh] 我們今天"]

    view.emit(_event("translation_provisional", "Today we discuss laser."))
    view.pump()
    view.emit(_event("translation_final", "Today we discuss laser."))
    view.pump()
    rows = _rows(out)
    assert rows[-2] == "[en*] Today we discuss laser."
    assert rows[-1] == "[en] Today we discuss laser."


def test_terminal_view_marks_a_corrected_target_run():
    """``FINAL_ADD`` gets its own marker: the model's third style survives in the
    terminal even though the window's projection collapses it to ``COMMITTED``."""
    view, out, _ = _terminal_view()

    view.emit(_event("translation_provisional", "Today we discuss laser. And more"))
    view.pump()
    view.emit(_event("translation_provisional", "Today, we discuss lasers. And more"))
    view.pump()

    row = _rows(out)[-1]
    assert row.startswith("[en+]")
    assert "[en]" in row
    # the unchanged words keep the committed marker; the correction is flagged
    assert row == "[en+] Today,[en] we discuss[en+] lasers."


def test_terminal_view_prints_from_its_own_frame_clock():
    """A live session has no FrontData callback driving it: the view's frame clock
    advances the model and prints the rows."""
    view, out, _ = _terminal_view()
    view.start()
    try:
        view.emit(_event("translation_final", "Today we discuss laser."))
        deadline = time.monotonic() + 2.0
        while "[en]" not in out.getvalue() and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        view.stop()
    assert "[en] Today we discuss laser." in out.getvalue()


# ---------------------------------------------------------------------------
# The recognition-lag figure (end of speech -> final text)
# ---------------------------------------------------------------------------

def test_recognition_lag_is_the_fed_clock_minus_the_end_of_speech():
    """The audio at position ``p`` was handed over ``fed - p`` seconds ago, so a
    commit whose text ends at ``audio_t_end`` took ``fed - audio_t_end``."""
    driver = _driver()
    feed = driver.FeedClock(paced=True)
    feed.bind(lambda: 12.5)
    assert feed.lag(11.0) == pytest.approx(1.5)
    assert feed.lag(12.5) == pytest.approx(0.0)


def test_recognition_lag_clamps_rather_than_going_negative():
    """A commit can name a text end past the fed count — the last token's end can
    be the segment end, which the pipeline knows before the feeder has counted
    every sample. That is not negative latency, it is zero."""
    driver = _driver()
    feed = driver.FeedClock(paced=True)
    feed.bind(lambda: 4.0)
    assert feed.lag(4.6) == 0.0


def test_an_unpaced_feed_has_no_recognition_lag():
    """An unpaced feed races ahead, so the audio was never waiting: the number
    would be wrong, and the clock says so instead of answering."""
    driver = _driver()
    feed = driver.FeedClock(paced=False)
    feed.bind(lambda: 100.0)
    assert feed.lag(1.0) is None
    unbound = driver.FeedClock(paced=True)
    assert unbound.lag(1.0) is None  # no feeder has reported yet


def test_the_readout_reports_a_smoothed_recognition_lag():
    driver = _driver()
    fed = [3.0]
    feed = driver.FeedClock(paced=True)
    feed.bind(lambda: fed[0])
    stats = driver.StatsTracker(feed=feed)
    stats.on_commit(2.0)  # 1.0s
    assert "lag 1.00s" in stats.line()
    fed[0] = 5.0
    stats.on_commit(2.0)  # 3.0s, EWMA alpha 0.3: 1.0 + 0.3 * (3.0 - 1.0) = 1.6
    assert "lag 1.60s" in stats.line()


def test_the_readout_marks_the_lag_unmeasurable_on_an_unpaced_feed():
    driver = _driver()
    feed = driver.FeedClock(paced=False)
    feed.bind(lambda: 100.0)
    stats = driver.StatsTracker(feed=feed)
    stats.on_commit(1.0)
    assert "lag n/a (unpaced feed)" in stats.line()
    assert "lag 0" not in stats.line()


def test_a_final_only_commit_carries_the_recognition_lag():
    """The figure rides the commit event's ``audio_t``, not a provisional seen
    earlier: a backend that emits only finals (nemotron) reports it too."""
    driver = _driver()
    feed = driver.FeedClock(paced=True)
    feed.bind(lambda: 6.0)
    stats = driver.StatsTracker(feed=feed)
    view = driver.TerminalView(
        lines=driver.TerminalLines(out=io.StringIO(), status_out=io.StringIO()),
        stats=stats, hold_sec=0.0, clock=_Clock())
    view.emit(CaptionEvent(t=0.0, audio_t=4.0, type="transcription_final",
                           text="我們今天"))
    assert "lag 2.00s" in stats.line()


# ---------------------------------------------------------------------------
# The readout footer
# ---------------------------------------------------------------------------

class _Tty(io.StringIO):
    """A stream that claims to be a terminal; every write stays readable."""

    def isatty(self) -> bool:
        return True


_ESCAPE_RE = re.compile(r"\033\[[0-9;?]*[A-Za-z]")


def _escapes(written: str) -> set[str]:
    return set(_ESCAPE_RE.findall(written))


def _assert_footer_only(written: str) -> None:
    """The footer convention writes one sequence, and it is the row erase.

    ``ESC[s``/``ESC[u`` (cursor save/restore) and ``ESC[1;Nr`` (scroll region)
    belong to the removed pin form: either one lets a caption row that already
    reached the screen be moved or scrolled under the readout, which is the bug
    that made the transcript unreadable."""
    assert _escapes(written) <= {"\033[K"}, written


def _footer_lines(rows: int = 24, columns: int = 80):
    """A line discipline on two fake terminals, with the size under test control."""
    driver = _driver()
    out, status_out = _Tty(), _Tty()
    size = [columns, rows]
    lines = driver.TerminalLines(out=out, status_out=status_out, clock=_Clock(),
                                 size=lambda: tuple(size))
    lines.begin()
    return lines, out, status_out, size


def _one_terminal(rows: int = 24, columns: int = 80):
    """Transcript and readout on ONE terminal, as in a real run: a single stream,
    so the write order the assertions read is the order the terminal saw."""
    driver = _driver()
    terminal = _Tty()
    size = [columns, rows]
    lines = driver.TerminalLines(out=terminal, status_out=terminal, clock=_Clock(),
                                 size=lambda: tuple(size))
    lines.begin()
    return lines, terminal, size


def test_the_readout_is_drawn_under_the_transcript_row():
    """``begin`` takes no terminal state at all; the readout is one line, erased
    and redrawn where the cursor already is, so there is nothing to give back."""
    lines, _out, status_out, _size = _footer_lines(rows=24)
    try:
        assert status_out.getvalue() == ""  # pinning writes nothing
        lines.status("lag 0.42s · mt 0.31s")
        assert status_out.getvalue() == "\r\033[Klag 0.42s · mt 0.31s"
        _assert_footer_only(status_out.getvalue())
    finally:
        lines.end()


def test_a_caption_row_erases_the_readout_and_redraws_it_underneath():
    """One caption row: the footer line is erased, the row goes out as an
    ordinary terminated line, and the readout is drawn again below it — so the
    transcript keeps every row it printed and the readout sits under the last of
    them."""
    lines, out, status_out, _size = _footer_lines(rows=24)
    try:
        lines.status("lag 0.42s")
        lines.row("[en] Today we discuss laser.")
        lines.row("[en] And more.")
        assert out.getvalue() == "[en] Today we discuss laser.\n[en] And more.\n"
        assert "\r" not in out.getvalue() and "\033" not in out.getvalue()
        # per row: erase the footer, the row itself, the footer drawn again
        assert status_out.getvalue() == "\r\033[Klag 0.42s" + (
            "\r\033[K" + "\r\033[Klag 0.42s") * 2
        _assert_footer_only(status_out.getvalue())
    finally:
        lines.end()


def test_a_caption_row_keeps_its_own_line_when_the_readout_is_empty():
    """No readout has been drawn yet: the row is a plain line and the erase is
    still written, so a row can never land on a stale footer."""
    lines, out, status_out, _size = _footer_lines(rows=24)
    try:
        lines.row("[en] Today.")
        assert out.getvalue() == "[en] Today.\n"
        assert status_out.getvalue() == "\r\033[K"
    finally:
        lines.end()


def test_a_wrapped_caption_row_is_never_drawn_over():
    """CL's bug, in test form: with a scroll region a caption row that wrapped at
    the region's bottom row scrolled the transcript under the readout and text
    that had been read disappeared.

    On one stream the footer convention has no way to do that: what follows a
    wrapping caption row is the next line's erase and the readout, and nothing
    that moves the cursor back onto the row."""
    lines, terminal, _size = _one_terminal(rows=2)  # 2 rows: no room for a region
    try:
        lines.status("lag 0.42s")
        wrapped = "[en] " + "Today we discuss laser. " * 8
        assert len(wrapped) > 80 * 2  # wraps twice in an 80-column terminal
        lines.row(wrapped)
        written = terminal.getvalue()
        # what the row cost the terminal: erase, the row, then erase + readout on
        # the line the row's newline opened — the wrapped row is left intact
        assert written == ("\r\033[Klag 0.42s" + "\r\033[K" + wrapped + "\n"
                           + "\r\033[Klag 0.42s")
        _assert_footer_only(written)
        # and specifically no cursor movement of any kind after the row
        assert not re.search(r"\033\[[0-9;]*[ABCDEFGHJKSTfhlmrsu]", written.replace("\033[K", ""))
    finally:
        lines.end()


def test_leaving_the_session_clears_the_readout():
    """``end`` is the driver's ``finally`` (Ctrl-C included): it erases the footer
    and leaves the cursor on a fresh line, so a shell prompt does not land on the
    readout."""
    lines, _out, status_out, _size = _footer_lines(rows=24)
    lines.status("lag 0.42s")
    lines.end()
    written = status_out.getvalue()
    assert written == "\r\033[Klag 0.42s\r\033[K\n"
    _assert_footer_only(written)
    lines.end()  # idempotent: nothing left to clear
    assert status_out.getvalue() == written


def test_a_readout_wider_than_the_terminal_is_cut_to_the_row():
    """A readout that wrapped would take two rows, and the next caption row would
    erase the top of it and print over the rest, so it is cut to the terminal's
    width: at 20 columns, 19 characters, never a wrap at the last column."""
    driver = _driver()
    out, status_out = _Tty(), _Tty()
    lines = driver.TerminalLines(out=out, status_out=status_out, clock=_Clock(),
                                 size=lambda: (20, 24))
    lines.begin()
    try:
        lines.status("MLX active 1.01G cache 0.75G peak 1.56G · lag 0.96s · commit 1")
        assert status_out.getvalue() == "\r\033[KMLX active 1.01G ca"
    finally:
        lines.end()


def test_a_resize_cuts_the_readout_to_the_new_width():
    """A resize re-reads the size: the footer needs no terminal state redrawn,
    only the new width, so the next readout is cut to it."""
    lines, _out, status_out, size = _footer_lines(rows=24, columns=80)
    try:
        size[0], size[1] = 20, 40
        lines.on_resize()  # what SIGWINCH sets
        lines.status("lag 0.42s · mt 0.31s")
        assert status_out.getvalue() == "\r\033[Klag 0.42s · mt 0.31"
        _assert_footer_only(status_out.getvalue())
    finally:
        lines.end()


def test_a_resize_to_an_unusable_size_falls_back_to_plain_lines():
    """A height that cannot hold a footer (or cannot be read) degrades to the
    non-terminal path: an ordinary line, then no escape at all."""
    lines, out, status_out, size = _footer_lines(rows=24)
    size[1] = 1
    lines.on_resize()
    lines.status("lag 0.42s")
    written = status_out.getvalue()
    assert written == "lag 0.42s\n"
    lines.row("[en] Today.")
    lines.end()
    assert status_out.getvalue() == written  # no further escape, no clear
    assert out.getvalue() == "[en] Today.\n"


def test_the_readout_is_a_plain_line_when_output_is_not_a_terminal():
    """Piped, redirected or a test's StringIO: not one escape sequence, and the
    readout is an ordinary line."""
    driver = _driver()
    out, status_out = io.StringIO(), io.StringIO()
    lines = driver.TerminalLines(out=out, status_out=status_out, clock=_Clock())
    lines.begin()
    lines.status("lag 0.42s · mt 0.31s")
    lines.row("[en] Today.")
    lines.clear_status()
    lines.end()
    assert status_out.getvalue() == "lag 0.42s · mt 0.31s\n"
    assert out.getvalue() == "[en] Today.\n"
    assert "\033" not in status_out.getvalue() + out.getvalue()


def test_a_plain_readout_is_written_at_most_every_five_seconds():
    driver = _driver()
    clock = _Clock()
    out, status_out = io.StringIO(), io.StringIO()
    lines = driver.TerminalLines(out=out, status_out=status_out, clock=clock)
    lines.status("lag 0.10s")
    clock.advance(1.0)
    lines.status("lag 0.20s")
    clock.advance(3.9)
    lines.status("lag 0.30s")
    assert status_out.getvalue() == "lag 0.10s\n"
    clock.advance(0.1)
    lines.status("lag 0.40s")
    assert status_out.getvalue() == "lag 0.10s\nlag 0.40s\n"


def test_the_mic_stop_bridge_polls_the_event_on_the_loop_thread():
    """Ctrl-C reaches the mic session through a polled event, not a pool thread:
    ``Event.wait`` is not interruptible and its waiter outlived the loop."""
    driver = _driver()
    stop_event = threading.Event()
    threading.Timer(0.05, stop_event.set).start()
    started = time.monotonic()
    asyncio.run(driver._await_thread_stop(stop_event))
    assert time.monotonic() - started < 1.0


# ---------------------------------------------------------------------------
# View parity: one model state, two renderers
# ---------------------------------------------------------------------------

GOLDEN_DIR = pathlib.Path(__file__).parent / "golden"
GOLDENS = sorted(GOLDEN_DIR.glob("*.jsonl"))

# The pacing the TUI and overlay tests use, so all three views look at the same
# model frames for the same stream.
HOLD = 3.5
PACE = 0.3
DRAIN = 30.0

# A target row's markers. Peeling them leaves the model's text.
_TARGET_MARKER_RE = re.compile(r"\[en\*\]|\[en\+\]|\[en\]")


def _replay_through_the_terminal(path):
    """Every row the terminal view printed for a golden, same pacing as the TUI."""
    clock = _Clock()
    out = io.StringIO()
    view = _driver().TerminalView(lines=_driver().TerminalLines(out=out, status_out=io.StringIO()),
                                 hold_sec=HOLD, clock=clock)
    for event in load_caption_events(path):
        clock.advance(PACE)
        view.emit(event)
        view.pump()
    for _ in range(int(DRAIN / 0.1)):
        clock.advance(0.1)
        view.pump()
    return out.getvalue().splitlines()


def _target_text(rows):
    """The target text the terminal showed, folded the way a reader keeps it.

    A terminal scrollback is append-only, so the rows are the model's line
    history: a committed row is one caption, a draft row (any ``[en*]``) is not a
    caption yet, an in-place reword amends the line it reworded (``_is_reword``,
    the same heuristic the TUI uses for the line identity ``DisplayState`` does
    not carry), and a repeat of a line already shown is not a second caption.
    """
    lines = []
    for row in rows:
        if not row.startswith("[en"):
            continue
        if "[en*]" in row:
            continue  # a dim draft is not a caption the reader keeps
        text = _TARGET_MARKER_RE.sub("", row).strip()
        if lines and _is_reword(lines[-1], text):
            lines[-1] = text
        elif text not in lines and (not lines or lines[-1] != text):
            lines.append(text)
    return lines


@pytest.mark.parametrize("golden", GOLDENS, ids=lambda path: path.stem)
def test_terminal_target_text_matches_the_tui_scrollback(golden):
    """View parity: the terminal and the TUI render the same model state, so they
    carry the same target text in the same order for the same stream.

    This is what makes the display model an abstraction rather than one view's
    private helper: both views are fed the same ``CaptionEvent`` stream into
    their own ``CaptionDisplay``, and a disagreement here is a view or layout
    defect, not a difference of taste.
    """
    terminal = _target_text(_replay_through_the_terminal(golden))
    tui = replay(load_caption_events(golden),
                 Console(file=io.StringIO(), force_terminal=False, width=120),
                 hold=HOLD, pace=PACE, drain_seconds=DRAIN).history_lines()
    assert terminal, f"{golden.stem}: the terminal should show a caption"
    assert terminal == tui


def test_the_driver_has_no_frontdata_display_path():
    """The driver's only terminal renderer is the event-driven view: the deleted
    ``TerminalSink`` read ``TestState.lines``/``buffer_transcription`` and would
    let the terminal work with the caption event tap severed, which is exactly
    the fallback that makes the demonstration worthless."""
    driver = _driver()
    assert not hasattr(driver, "TerminalSink")
    assert hasattr(driver.TerminalView, "emit")
    assert hasattr(driver.TerminalView, "state")


def test_a_severed_tap_leaves_the_terminal_with_nothing_to_print():
    """Sabotage proof, in test form: ``caption_display=None`` gives the pipeline's
    tap no sink, so the events never leave the pipeline and the terminal view —
    which reads the model and nothing else — prints no row at all. There is no
    FrontData fallback left to rescue the display."""
    from whisperlivekit.caption_events import EventTap

    tap = EventTap(sink=None)
    tap.translation_final(1.0, "Today we discuss lasers.")
    tap.transcription_provisional(1.1, "镭射")

    view, out, _ = _terminal_view()
    view.pump()
    assert out.getvalue() == ""
    assert view.state().current == [] and view.state().partial == ""
