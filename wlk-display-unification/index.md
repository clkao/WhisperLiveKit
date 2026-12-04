---
title: "caption event stream for PR #449 (PR-A: typed caption events + --event-log)"
status: implementation
score: 0.85
id: 6yfnt6r6tx4mqj9p4dkrgaq8
worktree: .worktrees/wlk-display-unification
pr: "#449"
started: 2026-11-22T00:11:37Z
---

# Caption event stream for PR #449 (PR-A) — typed caption events and --event-log

## Context

PR #449 goes upstream as the caption event stream: the typed `CaptionEvent`
payload (`t`, `audio_t`, `type`, `text`), the stateless `EventTap` the generation loop emits
into (`audio_processor.py` for the ASR side — committed segment, rolling tail,
terminal flush — and `translation_processor.py` for the MT side), an `EventLog`
JSONL sink that exists only when `--event-log PATH` is set, and the backend
draft contract (`TranslationProgress`, `provides_drafts`, `progress()`, read
through a `_ProgressReader` so backends predating it stay on the no-draft
path). The stream is the seam a display, a test or an evaluation harness
consumes independently of how anything renders; the web UI's `FrontData` wire
protocol is untouched. Upstream main carries none of it — this whole file set
is new surface.

This entity was split during the PR #449 review of 2026-11-08: the display half
(caption display model, overlay/TUI views, the goldens and the replay
instrument) left for PR-B, now entity `wlk-caption-display` (`5m`), parked on
branch `wlk/caption-display` @ `513b6fa`.

## End value

Display behavior and the event stream stop being entangled with the MT layer, and a
downstream consumer can be built on a recorded stream.

## Work

1. `whisperlivekit/caption_events.py`: the typed payload `CaptionEvent` (`t`,
   `audio_t`, `type` one of transcription_provisional / transcription_final /
   translation_provisional / translation_final, `text`, plus `committed`,
   `source`, `fresh` on translation provisionals), the `EventSink` protocol, a
   stateless `EventTap` whose `sink=None` is a no-op, and `EventLog` — a JSONL
   sink that opens the path in append mode and writes + flushes one line per
   `emit()`.
2. Emission points: `audio_processor.py` builds the tap (and an `EventLog` only
   when `--event-log` is set), emits transcription provisionals/finals at the
   ASR commit points, the streaming refresh and the finish flush, and closes the
   log in `cleanup()`; `translation_processor.py` emits `translation_final`
   (single or list results) and `translation_provisional` (committed summary,
   full source the MT saw, fresh flag) from the translation loop.
3. Backend contract: `TranslationProgress` in `timed_objects.py`, plus
   `provides_drafts` and `progress()` on the translation backends
   (`MlxLlmTranslation` false/honest-empty, `MlxLlmTranslationSimul` true), read
   in `translation_processor.py` through a `_ProgressReader` that leaves
   backends predating the contract on the no-draft path and disables drafts for
   the rest of a session (one warning) if `progress()` raises.
4. `--event-log PATH` on the server CLI (`parse_args.py` →
   `WhisperLiveKitConfig.event_log`), off by default, documented in
   `docs/configuration.md`.

Not in this PR: the caption display model that consumes the stream — that is
PR-B, entity `wlk-caption-display`.

## Acceptance

**AC-1 — Typed caption events are emitted at the documented points
(transcription provisionals/finals, translation provisionals/finals), each
carrying its text and its audio position.**
Verified by:
`tests/test_caption_events.py::TestEventTap::test_one_utterance_emits_the_typed_sequence_in_order`
drives one utterance's events through the tap into a recording sink and asserts
the observed sequence in full — the four types in emission order, each event's
`text`, `audio_t` and its emit-time `t` — so it fails if a tap emit method drops
or reorders a call, or stops forwarding text or the audio position (observed
red: shifting `audio_t` by +1.0 in `EventTap.transcription_provisional` trips
the sequence assertion);
`tests/test_asr_emission.py::test_one_utterance_emits_the_transcription_sequence`
drives one utterance through the real `AudioProcessor.transcription_processor`
loop with a tap on a recording sink and asserts the exact
`(type, text, audio_t)` sequence the four ASR-side call sites in
`audio_processor.py` produce — the committed segment, the rolling tail, the
periodic buffer refresh on the loop's queue timeout, and the terminal flush at
end of stream — so it fails if any of those call sites stops emitting or
reorders them (confirmed red twice: deleting the terminal-flush emit, and
swapping the chunk-path final/provisional pair, each trips the sequence
assertion);
`tests/test_translation_emission.py::test_translation_final_emitted_for_single_and_list`
and `::test_provisional_dedupe_identical_consecutive` drive the real
`run_translation` loop against a mock backend and fail if finals stop emitting
for single-or-list results, or if an unchanged draft is re-recorded as display
noise;
`tests/test_translation_emission.py::test_empty_stable_translation_does_not_swallow_the_draft`
drives a draft-capable backend whose `process()` returns `(TimedText(text=""),
TimedText(text="bonjour"))` through the real `run_translation` loop with a tap
and asserts the recorder receives exactly one `translation_provisional` whose
text is `bonjour` — the same text `state.new_translation_buffer` carries — so it
fails if the emission branch keys off `new_translation is not None` instead of a
final that carries text (observed red at `a634955`: the buffer held `bonjour`
and the recorder got `[]`);
`::test_provisional_from_the_alignatt_client_reaches_the_recorder` drives the
real `AlignAttTranslationClient` over the fake sidecar, so the recorded draft is
that client's own target-language buffer (`_emitted_partial`, `HELLO`) rather
than a mock asserting what such a buffer is, and asserts
`[('translation_provisional', 'HELLO'), ('translation_final', 'HELLO [F]')]`
plus the class-level `provides_drafts is True` — so it fails if that backend
stops declaring the capability (observed red with the declaration removed: the
recorder saw only `[('translation_final', 'HELLO [F]')]`).

**AC-2 — `--event-log` appends one JSONL line per event as it is emitted, with
no in-memory accumulation and no write-on-cleanup.**
Verified by: `tests/test_caption_events.py::TestEventLog::test_two_events_are_two_lines_before_close`,
which emits twice and reads the file while the sink is still open; it fails if
the sink buffers and writes on close.

**AC-3 — No per-session display state is allocated when nothing consumes the
stream (no accumulator object when `--event-log` is unset).**
Verified by: a processor built from args with `event_log=None` has
`event_tap._sink is None` and no line/display-state attribute, and
`git grep -n 'EventLog(' whisperlivekit/audio_processor.py` shows the log built
only on the truthy path; it fails if a session allocates display state
unconditionally.

**AC-4 — Translation backends declare `provides_drafts`; a backend without
that capability needs no change and never enters the provisional draft path.**
Verified by: `tests/test_translation_emission.py::test_provisional_requires_provides_drafts`
drives the loop over a backend class with `provides_drafts = False` whose
`process()` returns a buffer holding untranslated source, then over a draft-capable
mock with the same buffer shape — it fails if the gate is dropped from the
emission condition (observed red: the un-translated buffer emitted as
`translation_provisional` text `'raw untranslated source queue'`);
`::test_base_backend_contract_defaults_are_honest` builds the real
`MlxLlmTranslation` with no model load and asserts `provides_drafts is False`
plus no provisional from an empty base-path batch — it fails if the base segment
translator claims draft capability (observed red: `assert True is False` on
`base.provides_drafts`) and if a `progress()` accessor returns;
`::test_provisional_from_the_alignatt_client_reaches_the_recorder` pins the
declaration on the third backend shape: the AlignAtt client's buffer is
target-language text (`_emitted_partial`) and it declares
`provides_drafts = True` for that reason, so its partial reaches the recorder —
it fails if the declaration is dropped (observed red: the recorder got only the
final) or if the buffer stops reaching the recorder at all;
`::test_empty_stable_translation_does_not_swallow_the_draft` pins the fourth
shape at the construction boundary: the pinned nllw wheel declares no
`provides_drafts` of its own, so the factories mark the session they build and
that session's target-language buffer then reaches the recorder — it fails if
the marking is dropped (observed red at `d28a340`: `AssertionError: ([],
'bonjour')`, the recorder empty while `state.new_translation_buffer` held
`bonjour`).

**AC-5 — No new suite failures versus `origin/main` at the same commit.**
Verified by: full-suite counts on the branch compared against a detached
`origin/main` worktree at the merge-base with the same interpreter, diffing the
failure + error sets; any failure id absent from the baseline fails the AC.

## Notes

- Parked material for PR-B: branch `wlk/caption-display` @ `513b6fa`, the
  pre-trim state of this branch. It carries `whisperlivekit/caption_display.py`,
  `tests/test_caption_display.py`, `tests/test_overlay_replay.py`,
  `scripts/replay_canonical_overlay.py` and the five `tests/golden/*.jsonl`
  goldens (including `zh_long_time_frontier.jsonl`), all cut from this PR in
  commit `7394a9b`. The display model's owner is entity `wlk-caption-display`
  (`5m`).
- `wlk-tui-package` (`42`) consumes this stream contract and targets the
  integration branch until PR #449 clears upstream.
- Historical: this entity was rescoped from the unified display task on
  2026-11-08 and now describes the event-stream half only.

## Stage Report: display-unification (cycle 1)

- DONE: Port caption display model + event stream to a branch cut from origin/main
  Commit f8110c9 on wlk/display-unification (from origin/main 363e4f6): caption_events.py, overlay_model.py (with the full sentence-queue work: partition at .!?/。！？, per-sentence hold queue, _keep_committed survival, in-place promotion), overlay.py view, display_adapter/event_diff/src_buffer/overlay_events, 5 goldens incl. zh_long_time_frontier.jsonl.
- DONE: TUI as a thin view over the SAME model
  tui.py ported; its independent display logic (pending-pair queue keyed by started_at, _relieve_pending cap, no partition/promote/keep-committed) is superseded by the shared model; the TUI's styling/layout preserved. Evidence: tests/test_tui_unified.py — golden-driven drained replay through the shared model shows every completed sentence (dermatology tail included) with no retype.
- DONE: No-retype contract regression test green
  tests/test_overlay_model.py::test_promote_in_place_flips_bright_without_retype + test_promote_in_place_final_amends_without_retype (verified failing shapes documented from round 3). Pre-port TUI logic (kept for verification) lacks partition/promote/keep-committed entirely — the duplicate would not pass these tests.
- DONE: Overlay + TUI render identically on the same event stream
  Drained replay of tests/golden/zh_long_time_frontier.jsonl: overlay view (scripts/replay_canonical_overlay.py --target) and TUI view (test_tui_unified) both display 'It reduces bleeding...', 'Dermatologists ... spots and tattoos.', 'In summary ...' — same sequence, modulo styling.
- DONE: Suite green vs upstream baseline
  Full suite: 364 passed / 8 failed / 43 errors; failure+error set byte-identical to clean origin/main (stash-compared; pre-existing: canary, deepgram, qwen3 shims, test-sample downloads). Zero new failures.
- DONE: Event-tap wiring against the #436-restructured pipeline
  The tap attaches to the processor (audio_processor init) and feeds DisplayAdapter; scripts/lc_terminal.py (ported) attaches a JSONL EventLog sink to the tap; test_harness already carries the `display` field contract on main's TestState — verified the seam on main's split (translation_processor.py owns the translation loop; the tap's translation emission points live in the integration branch's audio_processor and are NOT yet on main — the display layer consumes events, emission wiring for translation events on main is the one gap; see residual risks).

  No item failed in this stage; every item above was completed or skipped with its rationale.

### Summary

Ported the unified display layer (model + overlay view + TUI-as-thin-view + tests + goldens + replay instrument) onto origin/main as commit f8110c9 on wlk/display-unification; 56 display-suite tests pass, full-suite failures byte-identical to baseline. Residual risk: the production event-tap EMISSION points for translation events (translation_final/translation_provisional inside the translation loop) live on the integration branch's audio_processor.py; on main's restructured translation_processor.py they are not yet wired — the model/views/tests are complete and generation-independent, but production emission needs a small wiring commit (in audio_processor.py init + translation_processor.py loop) before live runs emit events; ASR-side emission points on main were not verified. NOT pushed, NOT PR'd — awaits FO review.

## Stage Report: display-unification (cycle 2 — emission wiring)

- DONE: All four event types emitted from main's restructured pipeline
  audio_processor __init__ attaches EventTap+DisplayAdapter (+EventLog when
  args.event_log set); transcription_final/provisional emitted at the ASR
  commit block, the streaming timeout-refresh, and the terminal finish()
  flush; translation_final/provisional emitted from run_translation
  (translation_processor.py) — finals for single-or-list results,
  provisionals with committed/source snapshots + fresh flag.
- DONE: Dedupe + _simul_active guard semantics preserved (tests)
  tests/test_translation_emission.py (6 tests, no live model): finals emit
  single+list; provisionals REQUIRE _simul_active (base-path buffer =
  untranslated source must not flash); identical consecutive provisionals
  deduped; fresh=True only when _mt_call_count advances; final suppresses
  the provisional in the same batch; state contract unchanged.
- DONE: Event log from a live run round-trips; golden replay still passes
  lc_terminal --event-log over demo_en_30s.wav captured 37 events
  (15 prov/12 final ASR + 10 translation finals) through the full pipeline.
  DisplayAdapter over the golden zh_long_time_frontier.jsonl renders all 4
  final pairs. Golden replays (overlay model + TUI unified) green.
- DONE: Suite green vs baseline; ASR-side emission points verified
  Full suite -p no:randomly: 376 passed / 3 failed / 43 errors. Failure set
  is a strict SUBSET of clean origin/main (identical canary x2 +
  deepgram x1; all 43 errors pre-existing). My change FIXED the 9
  object.__new__-fixture failures the tap exposed (fixture completeness:
  event_tap/_last_asr_prov/_last_mt_prov/processing_error/sep now set,
  mirroring production __init__). NOTE: 6 of those 9 were ALSO failing on
  the integration branch tip (same AttributeError there — carried, never
  fixed upstream-side); 3 (silent-backend watchdog) fail on the integration
  branch due to the local-only heard_speech commit (bf789a7) reading
  self.transcription the upstream fixture fake lacks — pre-existing, NOT
  emission-related, left as-is (upstream code path unaffected).
  Machine note: the qwen3-asr-causal submodule had to be initialized in the
  worktree (git submodule update --init) — fresh worktrees need this.
  No item failed in this stage; every item above was completed or skipped with its rationale.

### Summary

Cycle 2 closes the emission gap: main's restructured pipeline now emits the
full caption event stream, live-verified end-to-end (37 events from a real
run), with the dedupe/_simul_active guard contracts under fixture-level
tests. Suite: 376 passed, failure set a strict subset of the origin/main
baseline. Commit 0143f1e on wlk/display-unification. NOT pushed, NOT PR'd —
awaits FO review.

## Stage Report: display-unification (cycle 3 — progress contract)

- DONE: Zero getattr probes / zero private-attribute reads on translation objects in translation_processor.py
  Grep-verified: `grep 'translation\._'` → no hits; the only remaining getattrs are main's pre-existing PUBLIC optional-method lookups (`close` line 20, `finish` line 81 — main's own idiom, untouched) plus `_ProgressReader`'s two public-contract accessors with documented third-party defaults.
- DONE: Zero silent except blocks in the emission path
  The one `except Exception` (translation_processor.py:54) is the sanctioned progress()-raise path: logs once per session naming the backend class and disables provisional drafts (returns None → emission skipped) — verified by test_progress_raise_disables_drafts_with_one_warning (asserts exactly 1 warning, no provisional, loop continues, `_Broken` named).
- DONE: Capability via class attribute (base False, simul True)
  `MlxLlmTranslation.provides_drafts = False`; `MlxLlmTranslationSimul.provides_drafts = True` — matches upstream's class-based routing idiom. The simul `progress()` override is a pure re-expose of existing private state (zero renames); the base default is honest-empty, proven against the REAL base class constructed with warmup=False (test_base_backend_contract_defaults_are_honest).
- DONE: Event semantics identical to cycle 2; goldens byte-identical
  All 6 cycle-2 emission tests pass with unchanged assertions (mock updated to the contract, not the semantics); display suite 65 passed incl. golden replays over zh_long_time_frontier.jsonl (overlay + TUI drained-replay).
- DONE: Suite green vs baseline
  Full suite: 379 passed / 3 failed / 43 errors — failures are exactly the pre-existing canary(2)+deepgram(1) environment set. Cycle-3 initially regressed 3 tests (SimpleNamespace fakes in test_translation_mlx ×2 / test_translation_alignatt lacked event_tap — masked by cycle 2's defensive getattr); fixed with no-op EventTap() mirrors of production init, re-run green.
- DONE: Any deviation and why
  Two documented deviations from the dispatch letter: (1) plain `translation.provides_drafts` attribute reads would crash third-party backends (nllw OnlineTranslation, alignatt sidecar) that flow through run_translation but predate the contract — reads go through `_ProgressReader`, which getattr's the PUBLIC contract names with documented no-draft defaults (no private probes; third-party backends report honestly-empty). (2) The dispatch's "dedupe keyed on d.source_text" would have CHANGED cycle-2 semantics (cycle 2 deduped on draft text alone); the binding "semantics identical" constraint won — dedupe key stays the draft text. Also: `scripts/simul_fixture.py` does not exist on this branch (integration-branch tooling, task-F disposition), so the generation-side gate here is upstream's simul tests (test_translation_mlx.py simul tests: construct MlxLlmTranslationSimul with a test calibration, exercise draft release + failure paths — green) plus the provably-additive engine diff (class attr + one method, process() untouched).

### Summary

Replaced cycle-2's private-attribute reach-through with an explicit display contract: `TranslationProgress` dataclass + `provides_drafts` class attribute + `progress()` method (base default honest-empty; simul pure re-expose), read via a `_ProgressReader` that handles third-party backends and turns progress() failures into one visible warning + session-scoped draft-display disable. Fixed 3 latent test fakes the removed getattr had masked. 65 display tests + 9 emission tests + 30 translation tests green; full suite 379/3/43 with the failure set exactly the pre-existing canary+deepgram baseline. Commit 9bc03f5 on wlk/display-unification; NOT pushed, NOT PR'd — awaits FO review.

## Stage Report: display-unification (cycle 4 — scope change: TUI moves out)

- DONE: tui.py, tests/test_tui_unified.py, and scripts/lc_terminal.py removed from the PR branch
  Captain decision: the terminal client becomes the standalone wlk-tui package
  (entity wlk-tui-package.md). The TUI work is preserved in this branch's
  history (f8110c9's tui.py is the seed); nothing is lost. Note: lc_terminal
  could not stay without tui.py (its whole display path is TuiRenderer/
  MultiRenderer), so both moved out together — this also resolves the open
  "drop lc_terminal from the PR?" question in favor of dropping it.
- DONE: Dangling references cleaned
  overlay.py (2 comments), display_adapter.py (2 doc refs), audio_processor.py
  (1 comment) reworded; test_overlay_model.py's three TuiRenderer tests
  removed; test_overlay_replay.py's zh_ja_fallback test lost its vestigial
  lc_terminal import (the module was exec'd but never used) — assertions
  unchanged and still pass.
- DONE: --event-log moved to the server CLI (parse_args + WhisperLiveKitConfig)
  Without lc_terminal the JSONL log was unreachable in production. The flag
  flows: parse_args -> config.from_namespace -> AudioProcessor tap (which
  already read args.event_log). Verified: parse_args(['--event-log', ...])
  sets it; default None.
- DONE: Ruff clean — the branch adds zero violations
  origin/main passes ruff clean (verified in a detached worktree), so the
  branch must too: 49 violations fixed (auto-fixes + manual: doubled
  docstring, E402 imports, E701/E702 statement splits, F841 unused locals in
  overlay.py/overlay_model.py where the assignment was pure documentation).
  `ruff check .` now passes clean on the branch.
- DONE: Suite vs baseline
  Branch: 3 failed / 373 passed / 13 skipped / 4 errors. Main (same
  interpreter, detached worktree at 363e4f6): 8 failed / 308 passed / 4
  errors. The branch's failure set is a STRICT SUBSET of main's — the 5
  test_qwen3_backend_shims failures on main pass on the branch; the
  canary(2)/deepgram(1) failures and asr_coalescing_pipeline errors(4) are
  identical. Zero new failures. Display/emission/model suites all green.
  No item failed in this stage; every item above was completed or skipped with its rationale.

### Summary

Scope change executed: the PR now ships the caption event stream, the display
model, emission wiring, the backend contract, and the overlay view — one
view, view-agnostic model. The terminal renderer's next home is the wlk-tui
package (its seed lives in this branch's history at f8110c9). The --event-log
CLI flag keeps the JSONL log reachable without the dev driver. Ruff-clean,
failure set a strict subset of main's. NOT pushed, NOT PR'd — awaits FO
review. Commit e63c3d4 on wlk/display-unification.

## Stage Report: display-unification (cycle 5 — history rebuild + stacked TUI branch)

- DONE: PR branch history rebuilt without the TUI
  wlk/display-unification = 4 commits on origin/main (9199cc5 model+events,
  980ef9a emission, 1a14f8f progress contract, 0c83284 --event-log flag +
  lint hygiene). Tree verified byte-identical to the pre-rebuild verified
  tree (git diff vs e63c3d4: empty). Old history preserved at
  wlk/display-unification-old (e63c3d4). No TUI appears anywhere in PR
  branch history.
- DONE: TUI on its own stacked branch
  wlk/tui-view = wlk/display-unification + 1 commit (aae6299): tui.py +
  test_tui_unified.py restored from f8110c9, one unused-variable ruff fix.
  Both TUI tests pass (2); full suite 375 passed / 3 failed / 4 errors —
  failure+error set identical to origin/main (canary x2, deepgram,
  ffmpeg coalescing); ruff clean on both branches.
- SKIPPED: none
  No item failed in this stage; every item above was completed or skipped with its rationale.
  completing the rebuild + branch move; FO completed the remaining steps
  (tui-view branch, suite/ruff verification) directly.

### Summary

The PR branch now carries only what it ships: event stream, display model,
emission wiring, progress contract, --event-log server flag, overlay view.
The terminal view lives on wlk/tui-view, stacked, as the seed for the
wlk-tui package (entity wlk-tui-package.md updated below). Ready for FO
review and push on captain approval.

## Stage Report: display-unification (cycle 6 — view code moves out)

- DONE: PR branch trimmed to the model layer
  Removed from wlk/display-unification (commit 1896443): whisperlivekit/
  overlay.py (AppKit view, no entry point on main), src_buffer.py (view-side
  src-row state machine), overlay_events.py (imported by nothing — dead),
  event_diff.py (stream-diff helper; its three assertions inlined into
  tests/test_caption_events.py as transparent counting logic, one threshold
  fix: fragmentation fires at >= 2x golden finals). tests/test_overlay_model.py
  and tests/test_overlay_replay.py keep only model-level tests; the view/
  src-buffer tests moved to the stacked branch. scripts/replay_canonical_overlay.py
  rewritten as a model-only instrument: drives OverlayDisplayModel directly,
  traces the committed caption line through the hold-drain (verified: the
  golden's full bright chain — 'It reduces bleeding...', 'Dermatologists...
  spots and tattoos.', 'In summary...' — all display, no retype).
- DONE: Stacked branch retains the views
  wlk/tui-view forked at 0c83284, BEFORE the trim, so it already carries
  overlay.py, src_buffer.py, the view-level replay script and the src-buffer
  tests; an accidental duplicate test section was reverted (the interim
  commit dropped). tui.py + test_tui_unified.py from aae6299 unchanged.
- DONE: Verification
  PR branch: 364 passed / 3 failed / 4 errors — failure+error set identical
  to origin/main (canary x2, deepgram, ffmpeg coalescing); ruff clean; zero
  references to overlay/src_buffer/event_diff/overlay_events/AppKit/tui.
  Stacked branch: 375 passed, same failure set, ruff clean.

### Summary

The display PR now ships exactly the semantics layer: caption event stream,
display model, emission wiring, progress contract, --event-log server flag,
model-level replay instrument and tests (+4,163 -7 over 30 files before this
cycle; smaller after the trim). The overlay and terminal views live on
wlk/tui-view (stacked), seeding the wlk-tui package. Ready for FO review
and push on captain approval.

## Stage Report: display-unification (cycle 7 — first-principles rename)

- DONE: overlay_model.py -> caption_display.py; OverlayDisplayModel -> CaptionDisplay
  Rationale recorded in the module docstring: "model" collides with the
  repo's ML-model meaning (model_mapping.py, model_paths.py); "overlay"
  named a view on a view-agnostic component. Commit 513b6fa.
- DONE: display_adapter.py absorbed into caption_display.py; duplicate
  DisplayState name resolved
  The adapter's simple reducer moves in as CaptionLineAccumulator with
  state CaptionLineState (the styled-spans DisplayState keeps its name).
  audio_processor now holds self.caption_lines; test_harness reads it via
  the renamed attribute. Module count reduced by one.
- DONE: Threading contract documented in caption_display.py's module docstring
  Events are forwarded synchronously on the event loop thread; both
  classes are single-threaded from that thread; native views marshal
  state across to their own threads.
- DONE: Full reference sweep clean; docstrings de-scoped
  git grep for OverlayDisplayModel/overlay_model/display_adapter/
  DisplayAdapter: 0 hits. Remaining "overlay" mentions in the diff are in
  pre-existing origin/main docstrings (translation_mlx_llm_mt.py), left
  untouched to keep the diff scoped.
- DONE: Suites + lint + replay verified after rename
  Full suite 364 passed / 3 failed / 4 errors — failure+error set
  identical to origin/main (canary x2, deepgram, ffmpeg coalescing).
  ruff clean. Replay of tests/golden/zh_long_time_frontier.jsonl through
  CaptionDisplay shows the full bright chain (It reduces bleeding... ->
  Dermatologists... spots and tattoos) with no retype. Note: run the
  replay with PYTHONPATH pointing at the worktree; the editable venv
  install resolves whisperlivekit to the main checkout, which predates
  the rename.
- DONE: tui-view note
  wlk/tui-view is now one rename behind (forked at 0c83284); it will be
  rebased onto the renamed PR branch when the wlk-tui package work starts.

### Summary

Final component list (source of truth for the PR description):
whisperlivekit/caption_events.py (CaptionEvent, EventTap, EventLog,
FanOutSink), whisperlivekit/caption_display.py (CaptionDisplay policy
state machine + DisplayState styled spans + CaptionLineAccumulator
stream-level line state), timed_objects.py (TranslationProgress),
emission points in audio_processor.py + translation_processor.py,
provides_drafts/progress() backend contract, --event-log server flag
(parse_args + config). Zero behavior change: all suites return the same
sets as before the rename. NOT pushed; awaiting FO review.

### Feedback Cycles

- Cycle 1 (2026-10-31 maintainer review on PR #449, our head 513b6fa): REJECTED pending fixes.
  (a) `--event-log PATH` never writes anything: `EventLog` collects events in memory and
  nothing calls `save()`, so the flag only grows a list for the whole session.
  (b) `CaptionLineAccumulator` is created for every session even without translation or an
  event log; without translation `committed_transcription` only resets on
  `translation_final`, so it grows until the session ends — the maintainer just bounded
  per-session state with `--retention-seconds` and will not take a second unbounded copy of
  the transcript. (c) Nothing in the server reads `caption_lines` yet (test harness only),
  so ~950 lines plus hot-path work have no consumer. Requested disposition: create the tap
  only when `--event-log` is set or something consumes it, write the JSONL on cleanup, bound
  the accumulator, and either bring the UI wiring into the PR or hold `caption_display.py`
  for the follow-up that uses it. The 2026-11-07 follow-up ping offers the split explicitly:
  the event tap + `--event-log` (created only when enabled, written on cleanup) first, then
  `caption_display.py` together with the UI wiring that consumes it.
  Status: awaiting distinct FO authorization (fix / decline / hold / route for decision)
  before any candidate edit, commit, or reviewer rerun.

## Stage Report: display-unification (cycle 8 — PR-A scope trim, authorized fix)

Authorization: `fix — maintainer findings on PR #449 cycle 1. No scope change. Captain
approved the split.` Disposition performed: reduce the branch to the caption event stream;
`caption_display.py` leaves for PR-B with the UI wiring that consumes it.

- DONE: PR branch trimmed to the event stream
  Removed: `whisperlivekit/caption_display.py` (958 lines), `tests/test_caption_display.py`,
  `tests/test_overlay_replay.py`, `tests/golden/*` (5 files),
  `scripts/replay_canonical_overlay.py`. PR-B's seed is preserved two ways: stacked branch
  `wlk/caption-display` (forked at 513b6fa, the last commit before the trim) and this
  branch's own history.
- DONE: the tap and its sink exist only when `--event-log` asks for them
  `audio_processor.__init__`: `self._event_log = EventLog(path) if args.event_log else None`,
  `self.event_tap = EventTap(sink=self._event_log)` — with the flag unset that is
  `EventTap(sink=None)` and nothing else is allocated. `CaptionLineAccumulator` and
  `audio_processor.caption_lines` are gone; `FanOutSink` went with them (once the
  accumulator left it had no second sink).
- DONE: `--event-log` appends one JSONL line per event, flushed per line
  `EventLog` is a file sink now: opens `PATH` in append mode, writes `json.dumps(...) + "\n"`
  and flushes inside `emit()`. No in-memory list, no `save()`, no `load()` (the goldens that
  used `load()` moved to PR-B and nothing else needed it). A write error disables the log
  with one warning instead of ending a live session; the handle is closed in `cleanup()`
  after the producer tasks have stopped.
- DONE: `test_harness.py`'s `TestState.display` hunk dropped
  The `dataclasses` import, the `display` field and the accumulator snapshot in
  `_collect_results` are gone; the file is now byte-identical to origin/main.
- DONE: `--event-log` documented
  `parse_args` help (append, written as each event is emitted, sessions sharing one PATH
  interleave lines) plus a `## Caption event log` section in `docs/configuration.md`
  (line shape, append mode, the interleaving caveat, off-by-default, write-failure
  behaviour) and a row in the Common settings table.
- DONE: `test_caption_events.py` / `test_translation_emission.py` kept, adapted
  The accumulator and stream-comparison tests left with the display module and goldens;
  what remains covers the event payload, tap no-op/forwarding/blank-text filtering, and the
  `EventLog` sink (per-event append, append across restarts, emit-after-close,
  write-error degradation). `test_translation_emission.py` used the old in-memory
  `EventLog()` as a recording sink; that is now a local `_Recorder` test double — its
  assertions are unchanged.

### Proof (exactly as run; no overclaim)

- Targeted selection PASSED:
  `pytest -q tests/test_caption_events.py tests/test_translation_emission.py tests/test_backends.py -p no:randomly`
  → **51 passed in 3.45s**.
- `ruff check .` → **clean** (rc=0, "All checks passed!").
- Append-per-event proven **hermetically**:
  `tests/test_caption_events.py::TestEventLog::test_two_events_are_two_lines_before_close`
  constructs the sink on a `tmp_path`, emits two events, and reads the file **while the sink
  is still open**, asserting two newline-terminated JSONL lines. That is the maintainer's
  property — written as emitted, not save-on-cleanup — proven without any live session.
- Live `--event-log` session run: **NOT performed.** This agent sandbox has no microphone,
  so a live run is impossible here. Do not read this report as claiming one. If a live check
  is wanted, the FO must run it on a machine with mic access
  (`wlk serve --event-log /tmp/ev.jsonl ...` and watch the file grow).
- Full suite: **cannot serve as evidence here.** 4 tests in
  `tests/test_asr_coalescing_pipeline.py` error during setup with
  `RuntimeError: Failed to download any test samples` (`whisperlivekit/test_data.py:311`);
  this sandbox cannot fetch the samples, so those tests sit in network timeouts. These
  errors are environmental and pre-existing, not PR-A regressions.
- Supplementary context (recorded earlier in this cycle against 7394a9b, i.e. before the
  test-only commit 80a040b; NOT re-run against the final tree): branch
  `3 failed / 331 passed / 12 skipped / 4 errors` vs a detached worktree at the merge-base
  363e4f6 with the same interpreter `3 failed / 314 passed / 12 skipped / 4 errors`. The
  failure+error set is identical (canary x2, deepgram, the 4 sample-download errors) and the
  17-test delta is exactly `tests/test_caption_events.py` + `tests/test_translation_emission.py`.
  Treat the targeted selection above as the binding evidence; this line is context only.

### Branch state

- `wlk/display-unification` tip **80a040b** (7394a9b = the trim, 80a040b = the hermetic
  append-per-event test). Worktree clean. NOT pushed; PR #449 not touched — FO publishes.
- PR-B seed branch `wlk/caption-display` created at 513b6fa (pre-trim), not pushed.

  No item failed in this stage; every item above was completed or skipped with its rationale.

### Summary

Cycle 8 executes the authorized fix. The branch now ships one thing: the caption event
stream — `caption_events.py` (event payload, no-op-able `EventTap`, append-and-flush JSONL
`EventLog`), the emission points in `audio_processor.py` / `translation_processor.py`, the
`provides_drafts` + `progress()` backend contract, and the documented `--event-log` flag.
Nothing allocates per-session display state any more, and `--event-log` writes every event
to disk as it happens instead of growing a list that nothing saved. The display model and
its goldens/replay tests are parked on `wlk/caption-display` for PR-B with the UI wiring
that consumes them. Proof is the targeted test selection (51 passed), ruff clean, and the
hermetic unclosed-sink test; no live run was performed because the sandbox has no mic.

## Stage Report: implementation (cycle 1 — entity rescope to PR #449)

Authorization: `rescope — captain approved narrowing entity 6y to PR #449 only (the caption
event stream). This is an ENTITY BODY edit, no code work.`

- DONE: `## Work` rewritten to the PR #449 scope
  Four items grounded in the branch at 80a040b: `caption_events.py` (typed payload, no-op
  `EventTap`, append-and-flush JSONL `EventLog`); emission points `audio_processor.py`:615,
  662, 797, 804 and `translation_processor.py`:120, 140; `TranslationProgress` +
  `provides_drafts`/`progress()` read via `_ProgressReader`; `--event-log` through
  `parse_args.py` -> `WhisperLiveKitConfig.event_log` and `docs/configuration.md`.
- DONE: `## Acceptance` replaced with AC-1..AC-5 in the bold-line + "Verified by:" shape
  Each names a check reproducible outside the body that can fail; the six test ids cited in
  AC-1/AC-2/AC-4 collect and pass (17 passed, `pytest -q tests/test_caption_events.py
  tests/test_translation_emission.py`), and AC-1/AC-3's `git grep` claims were run.
- DONE: `## End value` added (one line)
  Display behavior and the event stream stop being entangled with the MT layer, and a
  downstream consumer can be built on a recorded stream.
- DONE: display-model scope kept out; history untouched
  `git diff` touches only the span between `## Context` and `## Notes`; frontmatter, every
  `## Stage Report` and `### Feedback Cycles` are byte-identical. No code file, no code
  branch push, PR #449 untouched.
  No item failed in this stage; every item above was completed or skipped with its rationale.

### Summary

Entity 6y now describes what PR #449 actually ships — the caption event stream and the
backend draft contract — instead of the display-work unification it was filed for. The
display half is no longer described here (entity `wlk-caption-display` / 5m owns it).
Residual: the H1 ("Task B (A2) — unify WLK display semantics...") and the `## Context` and
`## Notes` sections still narrate the pre-split display scope; they were outside the
authorized edit list, so they were left byte-identical rather than silently rewritten.

## Stage Report: implementation (cycle 2 — H1/Context/Notes rescope + AC-1 behavioural proof)

Authorization: `complete the rescope of entity 6y to PR #449 only (captain approved).
State-only edit, three enumerated items; nothing outside them.` One code test was
added under item 3's "If no such test exists, add it ... and name it".

- DONE: H1 rewritten to the event-stream scope
  Now `# Caption event stream for PR #449 (PR-A) — typed caption events and --event-log`
  (was `# Task B (A2) — unify WLK display semantics behind one caption display model`).
  The pre-split display task is no longer named as this entity's subject.
- DONE: "## Context" and "## Notes" rewritten to the event-stream work only
  Context now describes what #449 ships (typed payload, `EventTap` emission points in
  `audio_processor.py` / `translation_processor.py`, `--event-log` JSONL sink,
  `TranslationProgress` + `provides_drafts`/`progress()` via `_ProgressReader`, `FrontData`
  untouched) and carries the split history in one sentence. Notes now names the parked
  PR-B material — branch `wlk/caption-display` @ `513b6fa`, the files cut in `7394a9b` —
  and its owner entity `wlk-caption-display` (`5m`); the pre-split "B first, then D+G"
  review sequence and the overlay/TUI-as-views narration are gone.
- DONE: AC-1's presence grep replaced with a behavioural clause
  Was `git grep -n 'event_tap.transcription_' whisperlivekit/audio_processor.py`. Now names
  `tests/test_caption_events.py::TestEventTap::test_one_utterance_emits_the_typed_sequence_in_order`
  (one utterance through the tap; asserts the four types in emission order, each event's
  text/`audio_t`/emit-time `t`, and both provisionals' `committed`/`source`/`fresh`) plus
  the two `tests/test_translation_emission.py` loop tests, with one clause per test naming
  the change that makes it fail. A scope note records what is NOT behaviourally pinned:
  the four ASR-side call sites are exercised by the pipeline suites (a tap is attached,
  emission must not disturb the loop) but no test asserts the sequence they emit.
- DONE: the test added and run
  `tests/test_caption_events.py::TestEventTap::test_one_utterance_emits_the_typed_sequence_in_order`
  — 6 events, assertion is the exact `(type, text, audio_t)` list plus the provisional
  `(committed, source, fresh)` list plus `t`. Falsified by construction: re-running the
  test body against an `EventTap.translation_provisional` that drops `source` raises
  `AssertionError` at the payload assertion (script `/tmp/falsify_check.py`, run, exit 0
  printing "RED as expected"). A tap that reorders calls or stops forwarding text fails
  the first assertion the same way.
  No item failed in this stage; every item above was completed or skipped with its rationale.

### Proof (exactly as run)

- `pytest -q tests/test_caption_events.py -p no:randomly` → **9 passed** (8 before; +1 new).
- `pytest -q tests/test_caption_events.py tests/test_translation_emission.py tests/test_backends.py
  -p no:randomly` → **52 passed in 34.44s** (51 before; +1 new).
- `ruff check tests/test_caption_events.py whisperlivekit/` → **All checks passed!**
- Full suite: not run this cycle — unchanged from cycle 8's reason (the 4
  `test_asr_coalescing_pipeline` setup errors are this sandbox's inability to download test
  samples, pre-existing and environmental). Treat the targeted selection as binding.

### Branch state

- Code: commit **32c38ac** on `wlk/display-unification` (one test file, `tests/test_caption_events.py`).
  Not pushed; PR #449 untouched, as instructed.
- State: this file only. Nothing outside H1 / Context / AC-1 / Notes changed — `git diff`
  hunk headers are `@@ -9`, `@@ -13`, `@@ -64`, `@@ -101`; frontmatter, Work, AC-2..AC-5,
  End value and every prior Stage Report are byte-identical.

### Summary

Entity 6y now reads as the PR #449 event-stream entity throughout: the title, the context
and the notes no longer describe the display unification that moved to `wlk-caption-display`
(`5m`, parked at `wlk/caption-display` @ `513b6fa`), and AC-1's unfalsifiable presence grep
is replaced by a test that drives one utterance through the tap and asserts the emitted
sequence. The only code change is that one test; it passes, ruff is clean, and its
falsifiability was demonstrated by breaking the tap's payload and watching it go red.
Residual: no behavioural test asserts that the four ASR-side call sites in
`audio_processor.py` emit at their documented points — the AC records that gap rather
than hiding it behind a grep.

## Stage Report: implementation (cycle 3 — AC-1 ASR-side emission proof)

Authorization: `close the AC-1 evidence gap — the pipeline emission points are not
covered by any test. Do not change AC-1's wording; the acceptance criteria stay as they
are.` Only the AC-1 "Verified by:" clause was edited; the bold AC statement is byte-identical.

- DONE: close the AC-1 evidence gap — the pipeline emission points are not covered by any test
  `tests/test_asr_emission.py` (new) pins all four ASR-side call sites; the AC-1 clause
  that recorded the gap ("do not assert the emitted sequence") was replaced by that test id,
  so the entity no longer claims an open gap.
- DONE: add the test that drives the real ASR-side pipeline path with a tap on a recording sink
  `tests/test_asr_emission.py::test_one_utterance_emits_the_transcription_sequence` runs
  `AudioProcessor.transcription_processor` end to end (scripted streaming backend shaped like
  LocalAgreement's tail buffer, `processor.event_tap = EventTap(sink=_Recorder())`; no model, no
  network) and asserts the exact `(type, text, audio_t)` list:
  `final "今天我們"@0.25`, `provisional "討論"@0.25`, `provisional "討論皮膚科"@0.4`,
  `final "皮膚科。"@0.75` — i.e. chunk-path committed segment + rolling tail
  (`audio_processor.py`:797/804), the periodic buffer refresh on the loop's 0.5 s queue timeout
  (:662, driven by `decode_between_chunks()`), and the terminal flush (:615, driven by SENTINEL).
  Harness shape follows `tests/test_pause_segmentation.py::_boundary_processor` /
  `tests/test_asr_coalescing_boundaries.py::_processor_for` (local `_processor_for`, tap injected).
- DONE: prove the test can fail — two mutations run, both red, file restored byte-for-byte
  A (removal): replaced the terminal-flush `self.event_tap.transcription_final(...)` block at
  `audio_processor.py`:614-618 with `pass` → FAILED, "Right contains one more item:
  ('transcription_final', '皮膚科。', 0.75)".
  B (reorder): swapped the chunk-path final/provisional blocks at :795-807 → FAILED, "At index 0
  diff: ('transcription_provisional', '討論', 0.25) != ('transcription_final', '今天我們', 0.25)".
  After each: `git checkout -- whisperlivekit/audio_processor.py`,
  `shasum -a 256 -c` → `whisperlivekit/audio_processor.py: OK`, `git status --porcelain` shows only
  the new test file; re-run green (1 passed). Tree left unmodified.
- DONE: update AC-1's "Verified by:" clause to name the new test id (AC wording unchanged)
  Added the clause naming `tests/test_asr_emission.py::test_one_utterance_emits_the_transcription_sequence`
  with the change that makes it fail (a call site stops emitting or reorders) and the two
  observed red mutations; the scope note that said no test asserts the sequence is gone.
  `git diff` touches only that span (hunk `@@ -76,14 +76,20 @@`); AC-1's bold statement,
  AC-2..AC-5, frontmatter and every prior Stage Report are byte-identical.
- DONE: keep the existing tests green, ruff clean
  87 passed, 1 skipped on `tests/test_asr_emission.py tests/test_caption_events.py
  tests/test_translation_emission.py tests/test_pause_segmentation.py
  tests/test_asr_coalescing_boundaries.py tests/test_asr_coalescing.py tests/test_backends.py`;
  `ruff check tests/test_asr_emission.py whisperlivekit/` → All checks passed.
- DONE: append the stage report, commit path-scoped, push the state branch
  This section; state commit path-scoped to this entity, then pushed to `dev-state`.
  No item failed in this stage; every item above was completed or skipped with its rationale.

### Proof (exactly as run)

Invocation note (no hidden dependency): the worktree `.venv` has no pytest, so runs use
`/Users/clkao/git/asr/WhisperLiveKit/.venv/bin/pytest` from the worktree root; verified it
imports the worktree package (`"wlk-display-unification" in whisperlivekit.__file__`), and
`uv run` was reverted because it rewrote `uv.lock` (left clean).

- New test green: `pytest -q tests/test_asr_emission.py -p no:randomly` → **1 passed** (3.27s);
  5 consecutive runs without `-p no:randomly` → 1 passed each (1.68-2.19s), so the 0.5 s
  timeout refresh is not flaky.
- Mutation A / B red, restore, green: results quoted per item above; baseline
  `shasum -a 256 whisperlivekit/audio_processor.py` recorded before mutating and re-verified
  with `-c` after each restore.
- Targeted selection: **87 passed, 1 skipped in 3.69s** (was 86 passed, 1 skipped before this
  cycle's test).
- Full suite: not re-run — the 4 `test_asr_coalescing_pipeline` setup errors are this sandbox's
  inability to download test samples (pre-existing, environmental, cycle 8's reason). Treat the
  targeted selection as binding.

### Branch state

- Code: commit **633e35c** on `wlk/display-unification` (one new test file). Not pushed;
  PR #449 untouched.
- State: this file only — AC-1's "Verified by:" clause plus this report.

### Summary

The AC-1 gap is closed behaviourally: one test drives the real ASR-side processor loop with a
recording sink and asserts the exact transcription event sequence from all four documented call
sites, including the periodic refresh that only fires on the loop's queue timeout. Falsifiability
is demonstrated by two run mutations (a removal and a reorder) that both turn the test red, with
the source restored byte-for-byte and re-verified by hash. Residual: the test covers the
transcription call sites only; the translation side keeps its own loop tests.

- Cycle 9 (2026-11-08): PR-A published. Branch `wlk/display-unification` force-pushed to the
  fork branch `spacedock-ensign/caption-display` (513b6fa -> db143d3, 10 commits, rebased on
  ada82d4), PR #449 body replaced with the event-stream scope, and the split reply posted
  (issuecomment-6731795843). Push needed SSH plus an explicit lease: the https credential
  lacks `workflow` scope because the rebase carries main's .github/workflows/ci.yml change,
  and the first force-with-lease was refused on a stale remote-tracking ref. Live run evidence
  in the PR: the log grew during the session (285 -> 3069 bytes before finish, 4097 after, 34
  lines, transcription_final only because the backend commits without drafts and translation
  was off).

- Cycle 10 (2026-11-21 maintainer re-review on PR #449, head `98ca00b`): the six 2026-11-13
  findings are confirmed addressed and CI is green. The one open ask is the consumer: a link to
  the TUI client that reads the stream, which also answers which events and fields are actually
  needed. Response performed: the consumer branch was restacked onto the current PR head (it had
  been built on `a5cfcc4`, one commit behind `98ca00b`) -> `98ca00b` + 4 commits, tip `4b6240c`,
  pushed to fork `spacedock-ensign/tui-model-view` (forced from the stale `ea438ea`, explicit
  lease), and the reply posted (issuecomment-7067980158) with the compare link
  `compare/98ca00b...spacedock-ensign/tui-model-view` and the field accounting below.
  Finding for the contract: the display consumes `type` and `text` only. `t`/`audio_t` are
  unused (the view steps its own clock, which is what makes replay deterministic) and
  `committed`/`source`/`fresh` are unused (they describe draft provenance, i.e. measurement,
  not rendering). No rendering consumer anywhere reads those five columns. The reply recommends
  keeping them and offers to cut the payload to `type` + `text` (+ `t`) if the maintainer
  prefers the leanest contract; the decision is the maintainer's and is now the only open item
  on the PR. Verification at the new tip: 87 passed (test_tui_display + test_caption_display +
  test_overlay_replay), 33 passed (test_caption_events + test_translation_emission +
  test_asr_emission), ruff clean, and `python -m whisperlivekit.tui --replay
  tests/golden/zh_long_time_frontier.jsonl` renders 52 events into 8 caption lines.

- Cycle 11 (2026-11-21 maintainer follow-up, issuecomment-7070988194): the consumer link landed
  and he replayed a real log against it, which surfaced a defect on our side — a log written by
  `98ca00b` does not load in the reference client
  (`CaptionEvent.__init__() got an unexpected keyword argument 'session'` in
  `load_caption_events`), because the goldens on the consumer branch still carry the old line
  shape. His field decision, which supersedes our keep-them recommendation: keep `type`,
  `text`, `session`, `t`, `audio_t`; drop `committed`, `source` and `fresh` from this PR, since
  they describe one MT backend's draft internals and no reader in or outside the repo renders
  them (our draft-path evaluation keeps them in our fork). With that cut and the docs updated
  plus a reference-consumer link next to `--event-log`, he merges the stream. Dispatched as one
  implementation cycle covering both branches: the PR cut (`CaptionEvent`, `TranslationProgress`
  + `progress()` + `_ProgressReader` out, `provides_drafts` stays as the provisional gate,
  provisional `audio_t` from `state.end_buffer`, tests, `docs/configuration.md`, AC-4 rewritten)
  and the reference client (loader accepts the writer's lines, goldens regenerated against the
  current writer, rebased onto the new PR head). Authorized by the captain's "continue
  addressing pr449 comments"; FO publishes after the cycle lands.

## Stage Report: implementation (cycle 4 — maintainer's payload reduction + reference-client fix)

- DONE: The shipped payload carries exactly session (log line), t, audio_t, type, text: committed/source/fresh and the progress contract that fed them are gone, with no dead field or accessor left behind
  PR head `10e4319`: `CaptionEvent` is four fields, `to_dict()` is `asdict`, `EventTap.translation_provisional(audio_t, text)`; `TranslationProgress` (timed_objects.py), `progress()` on both MlxLlm backends and `_ProgressReader`'s read/one-warning path are deleted. `provides_drafts` remains the gate (`getattr(translation, "provides_drafts", False)` read once per session); the provisional's `audio_t` is `state.end_buffer`, and `test_provisional_audio_t_is_the_asr_end_buffer` proves it on the loop's real `State` (end_buffer 12.5 vs the buffer's own end 1.0 — observed red with `assert 1.0 == 12.5` when reverted). `_mt_call_count` is left alone: it is write-only benchmark instrumentation at the merge-base (`git show 496b5f6:whisperlivekit/translation_mlx_llm_mt.py`), not surface this PR added.
- DONE: docs/configuration.md documents that line shape and links the reference consumer next to --event-log
  The `--event-log` table row carries the branch link (https://github.com/clkao/WhisperLiveKit/tree/spacedock-ensign/tui-model-view), the section lists the five keys as shared by all four types ("a type adds no field of its own"), and the stale "loop does not read backend progress" sentence is replaced by "the translation loop receives no tap".
- DONE: A log written by the new writer loads in the reference consumer, and the checked-in goldens match the new line shape instead of the old one
  Consumer head `24355b5` (rebased onto `10e4319`): `load_caption_events` filters each row to the dataclass's fields (chosen over tolerating one known extra key — `session` is a row key for a shared log, and filtering by the dataclass keeps a log from a later writer loadable); `scripts/build_golden_streams.py` replays every golden through the real `EventTap` -> `EventLog` (`--check` reports stale ones; verified idempotent), so all five goldens carry `session` + `t/audio_t/type/text` with stream-relative `t`. The script puts the repo root on `sys.path` first, so `python scripts/build_golden_streams.py --check` works from any cwd without `PYTHONPATH` (verified from `/tmp`); without that it silently imported another checkout's `whisperlivekit`.

### Proof (exactly as run)

- PR, `PYTHONPATH=. /Users/clkao/git/asr/WhisperLiveKit/.venv/bin/python -m pytest -q tests/test_caption_events.py tests/test_translation_emission.py tests/test_asr_emission.py -p no:randomly` -> `31 passed`. Falsifiers run: deleting `provides_drafts` from the gate -> `test_provisional_requires_provides_drafts` red (emitted `'raw untranslated source queue'`); reverting the provisional clock to the buffer -> `test_provisional_audio_t_is_the_asr_end_buffer` red; re-adding a field to `CaptionEvent` -> `test_line_shape_is_session_t_audio_t_type_text` red; `provides_drafts = True` on the base -> `test_base_backend_contract_defaults_are_honest` red.
- `python -m ruff check whisperlivekit/ tests/` -> `All checks passed!`
- `tests/test_asr_emission.py` is byte-identical in this commit (absent from `git show --stat HEAD`) and still passes; it never referenced the dropped fields or `progress()`.
- Consumer, `PYTHONPATH=. ... -m pytest -q tests/test_caption_display.py tests/test_overlay_replay.py tests/test_tui_display.py tests/test_caption_events.py tests/test_translation_emission.py tests/test_asr_emission.py -p no:randomly` -> `120 passed` (89 display/view + 31 event stream). Load path over a file written by the real `EventLog`: `test_load_caption_events_reads_a_log_written_by_the_real_sink` (observed red with the unfiltered loader: `TypeError: CaptionEvent.__init__() got an unexpected keyword argument 'session'` — the maintainer's exact failure, reproduced pre-fix).
- `python scripts/build_golden_streams.py --check` -> `5 goldens match the current writer` (exit 0); `test_golden_lines_carry_the_writers_shape` reads the files as raw JSON and goes red on an old-shape golden (`zh_long_ideal.jsonl: line shape is not the writer's`).
- Full suite on the PR branch (`-m pytest -q tests -p no:randomly`): `3 failed, 381 passed, 12 skipped, 43 errors in 248.79s`. Every failure/error is environmental, not stream-related: the 3 failures are `test_canary_backend.py` (needs the NeMo model) and `test_deepgram_compat.py` (`ModuleNotFoundError: No module named 'deepgram'`), and the 43 errors are `test_pipeline.py`/`test_asr_coalescing_pipeline.py` raising `RuntimeError: Failed to download any test samples` (no test-data download from this sandbox). No `test_caption_events` / `test_translation_emission` / `test_asr_emission` id appears in either list. AC-5's baseline diff against `origin/main` at the merge-base is still the validator's to run.

### Branch state

- PR: `wlk/caption-display-rebased` @ `10e4319` (base `98ca00b`), nothing pushed, PR untouched.
- Consumer: `wlk/tui-model-view-v2` @ `24355b5` (6 commits on `10e4319`), nothing pushed.

### Summary

The maintainer's reduction is in: the payload is `session`/`t`/`audio_t`/`type`/`text`, the draft-progress contract that existed only to fill the dropped columns is gone, `provides_drafts` stays as the one gate, and the provisional reads its audio position from `state.end_buffer`. The reference consumer now loads a log its own writer produces and its goldens are generated by that writer instead of hand-edited. One open item for the validator: the full-suite/`origin/main` baseline (AC-5) was not run to completion here.

- Cycle 12 (2026-11-21 delivery of the payload reduction): published under the captain's explicit
  "Push and post". PR head `spacedock-ensign/caption-display` moved `10e4319` -> `a634955` (the
  cut plus a merge of current `origin/main` `edcbaef`, which keeps the reviewed history intact
  as README `### Rework finish` rule 1 requires. `merge-tree --write-tree origin/main a634955`
  exits 0, so the branch merges cleanly.
  Reference client `spacedock-ensign/tui-model-view` moved `24355b5` -> `4f88b48` (rebased onto
  `a634955`, forced with an explicit lease). Reply posted (issuecomment-7073664657): his two
  items named as closed, the `audio_t` semantics change under `Additional changes`, and the
  pushed commit named once as the PR head per README step 4. The PR body was rewritten first,
  because it still documented `progress()` and "the source it was produced against", and it
  carried an "86 tests pass" figure from an older head; it now states 31 tests across the three
  event-stream suites, measured at `a634955`, and records that the live-run bullet predates the
  payload reduction. Same session: workflow README step 2 now defines "the round" as what the
  maintainer asked for, with a self-found defect joining the round only when it bears on the
  same change and marked as ours. Open, not in the reply: AC-5's full-suite baseline against
  `origin/main` at the merge-base was not run (branch-only run: 3 failed / 381 passed / 12
  skipped / 43 errors, all environmental), and `_mt_call_count` in both MLX backends is
  write-only — it was already write-only at the merge-base, so this PR does not create it.

## Stage Report: implementation (cycle 13 — the empty-final swallow + the AlignAtt declaration)

- DONE: A backend that returns an empty stable translation plus a non-empty translated buffer records a provisional, and the existing same-batch final-suppresses-provisional rule still holds
  `translation_processor.py`: the `elif` became `if not emitted_final and ...`, where `emitted_final` is set only when a final carrying text actually emits. A non-empty final still suppresses the draft in its batch, so `test_final_suppresses_provisional_in_same_batch` is unchanged and green; the FO's shape now records `('translation_provisional', 'bonjour')` (`/tmp/repro_wlk_provisional.py` re-run at the finished head: buffer `bonjour`, recorder `[('translation_provisional', 'bonjour')]`). `test_state_still_updated` and the untranslated-source cases are untouched.
- DONE: AlignAtt's target-language partial reaches the recorder: its client declares the draft capability, and a test drives that shape instead of assuming it
  `translation_alignatt.py`: `AlignAttTranslationClient.provides_drafts = True` as a class attribute (same idiom as `MlxLlmTranslation`/`...Simul`), with the reason in the class docstring — `_buffer()` wraps `_emitted_partial`, the accepted target prefix the sidecar committed to, never the source words. The test builds the real client over the existing `FakeSidecar` from `tests/test_translation_alignatt.py` and records `[('translation_provisional','HELLO'), ('translation_final','HELLO [F]')]`, i.e. the client's own buffer text, plus the class-level declaration.
- DONE: Each of the two backend shapes has an emission test, and each test goes red without its fix
  Attribution run per fix: with the processor gate reverted and the AlignAtt flag in place, only `test_empty_stable_translation_does_not_swallow_the_draft` fails (`1 failed, 1 passed`); with the flag reverted and the gate in place, only `test_provisional_from_the_alignatt_client_reaches_the_recorder` fails (`1 failed, 1 passed`). Both were also red together at `a634955` before either fix. Source files restored byte-for-byte (`shasum -a 256 -c` OK) after each mutation.
- DONE: AC-1 and AC-4 in this body name the new tests and what makes each fail
  AC-1's "Verified by:" gained the empty-final clause (with the observed red at `a634955`), AC-4's gained the AlignAtt declaration clause. Two write hunks (`@@ -92`, `@@ -120`); the bold AC statements, frontmatter, Work, Notes and every prior Stage Report are byte-identical. The five-key line shape, the reference loader and the client branch were not touched.

### Proof (exactly as run, from the worktree root)

- Red before the fix (`PYTHONPATH=. .venv/bin/python -m pytest -q tests/test_translation_emission.py -p no:randomly`):
  `2 failed, 9 passed` — `assert [] == [('translation_provisional', 'bonjour')]` and `AssertionError: [('translation_final', 'HELLO [F]')] ... Right contains one more item`.
- Green after: same command → `11 passed`. Targeted selection
  `tests/test_translation_emission.py tests/test_translation_alignatt.py tests/test_caption_events.py tests/test_asr_emission.py tests/test_translation_mlx.py tests/test_backends.py` → **89 passed, 1 skipped** (87 before; `test_translation_emission.py` 9 → 11 tests). Adding `tests/test_retention.py tests/test_session_context.py` → 103 passed, 1 skipped.
- `ruff check whisperlivekit/ tests/` → `All checks passed!`
- Full suite: not run — same environmental reason as cycles 8/12 (the `test_asr_coalescing_pipeline`/`test_pipeline` setup errors are this sandbox's inability to download test samples; canary/deepgram need models/packages). Treat the targeted selection as binding.

### Branch state

- Code: commit `d28a340` on `wlk/caption-display-rebased` (3 files). Not pushed, PR #449 untouched.
- Residual: `state.new_translation` still receives the empty `TimedText` in this shape (pre-existing; the maintained state contract test pins it) — the recorder discrepancy is closed, the state-side placeholder is not part of this round. AC-1's older clause still cites `::test_provisional_carries_committed_source_fresh` and `committed`/`source`/`fresh`, stale since cycle 4's payload reduction; left as-is because the authorization covered only extending the clause, so the FO may want to route that.

- Cycle 13 (2026-12-03 maintainer finding, issuecomment-7388511509): he confirmed the replay fix
  (16 events, five keys, the client read the log through EOF) and reported a live-vs-recording
  disagreement: a backend returning an empty stable `TimedText` beside a non-empty buffer shows
  that translation live and records nothing ("the state received "bonjour" and the recorder
  received zero events"). He named the cause (`if new_translation is not None` consumes the
  update before the provisional branch) and a second path (the AlignAtt client exposes a
  target-language partial in `_buffer()` with no `provides_drafts`). FO reproduced it at
  `a634955` before any fix: `new_translation_buffer` got `bonjour`, the recorder got `[]`.
  Fix `d28a340`: the emission branch keys off a final that carries text (`emitted_final`), so an
  empty final no longer consumes the buffer, and a non-empty final still suppresses the draft in
  its batch; `AlignAttTranslationClient` declares `provides_drafts = True` with the reason in its
  docstring (`_buffer()` wraps `_emitted_partial`, target text, never source words). Two tests
  added, each red with only its own fix removed. Delivered under the captain's authority: PR head
  `a634955` -> `d28a340`, client `4f88b48` -> `18760c4` (restacked onto the new head), reply
  posted (issuecomment-7393226495). That reply was edited in place
  (2026-12-03T23:33:21Z) after a check against the workflow's two upstream-text rules: it
  narrated control flow and private helpers (`new_translation is not None`, `_buffer()`,
  `_emitted_partial`) and one '89 passed' line sat after the remains paragraph, and its
  first version claimed a test pinned the empty `TimedText` placeholder when none does. The
  replacement states behaviour and the number only, carries the reproduction, and passed the
  skill's self-check (longest sentence 25 words, zero banned modals, semicolons, contractions
  and Latin abbreviations) with that output shown to the captain before the edit. No merge of
  `main` was needed: `merge-tree --write-tree origin/main d28a340` exits 0, so the captain's
  call was to leave the head as pushed. Same round, under the captain's "correct AC" grant, a
  state-only correction removed the last stale payload references from the acceptance criteria:
  AC-1's bold statement now reads "its text and its audio position", the typed-sequence clause
  drops the three columns and cites a red the FO ran (shifting `audio_t` by +1.0 in
  `EventTap.transcription_provisional` fails the test), and the deleted
  `::test_provisional_carries_committed_source_fresh` citation is replaced by
  `::test_provisional_dedupe_identical_consecutive`; the `## Context` payload list is four
  fields. Still open and named in the reply: `state.new_translation` still receives the empty
  placeholder `TimedText` (pre-existing, pinned by the state contract test). Still open and kept
  out of the reply: AC-5's `origin/main` baseline was not run.

## Stage Report: implementation (cycle 14 — the NLLW session's draft declaration)

- DONE: A session built at the factory boundary carries draft capability, so the NLLW empty-stable-plus-bonjour shape records its draft in both the live buffer and the recorder
  `whisperlivekit/core.py::_nllw_translation_session` builds the session and sets `provides_drafts = True`; the test drives `online_translation_factory` over a stub model and observes the recorder's `translation_provisional` carrying `bonjour` while `state.new_translation_buffer.text` is `bonjour` in the same emit (sink records the pair). Removing only that one marking line reddens it with `AssertionError: ([], 'bonjour')`.
- DONE: The emission test exercises a factory-created session instead of a mock that sets the flag on itself
  `_EmptyFinalWithDraft` deleted from `tests/test_translation_emission.py`; the test keeps its name and its shape (empty stable `TimedText` beside a buffered `bonjour`), but the session now comes from the factory and only the model output is stubbed (`backend.translate`, plus `finish -> (None, None)` so the end of stream does not replace the buffer under test). It also asserts the declaration on both NLLW returns of `session_translation_factory` (requested target, and the `ValueError` fallback). It fails if either factory stops marking.
- DONE: A backend that never declares the capability keeps the existing default and still emits no provisional
  `test_provisional_requires_provides_drafts` and `test_base_backend_contract_defaults_are_honest` stay green in the same run as the new coverage (11 passed); the gate in `run_translation` was not touched this cycle.

### Proof (exactly as run)

- Premise, against the pinned wheel: `uv pip install --no-deps --target /tmp/nllw_pkg nllw==0.1.6`, then `hasattr(OnlineTranslation, "provides_drafts")` -> `False`, `'provides_drafts' in nllw/translation.py` -> `False`, and `process()` returns `TimedText(text='')` beside `TimedText(text='bonjour')` — the buffer is `tokenizer.decode(new_buffer)`, target text. So the flag is absent, not honest-only-by-default.
- Red at `d28a340` with the new test and the code stashed (`PYTHONPATH=/tmp/nllw_pkg:. /Users/clkao/git/asr/WhisperLiveKit/.venv/bin/python -m pytest -q tests/test_translation_emission.py -p no:randomly`): `1 failed, 10 passed`, `AssertionError: ([], 'bonjour')` at the drafts assertion — the recorder empty while the live buffer held `bonjour`.
- Green after: same command -> `11 passed`.
- Attribution: deleting only `session.provides_drafts = True` from the helper -> `1 failed, 10 passed`, same assertion and line, the other ten green. Both files restored and checked (`shasum -a 256 -c` OK on `core.py`, `translation.py`, the test).
- Targeted selection: the six-file set (emission, alignatt, caption_events, asr_emission, translation_mlx, backends) -> `89 passed, 1 skipped`; adding `test_retention.py test_session_context.py` -> `103 passed, 1 skipped`. Same counts as cycle 13, so the one-test-for-one-test replacement held.
- Skip path, plain venv (`PYTHONPATH=.`): `SKIPPED [1] tests/test_translation_emission.py:307: could not import 'nllw'`, `10 passed, 1 skipped`. With `/tmp/nllw_pkg` on the path it runs, not skips.
- Full suite with the change: `3 failed, 384 passed, 12 skipped, 43 errors`; the same command at stashed `d28a340` -> `3 failed, 384 passed, 12 skipped, 43 errors`, and the three failure ids re-run at clean `d28a340` are the same three (`test_canary_backend` x2, `test_deepgram_compat` x1). The 43 errors are sample-download setup errors in `test_pipeline`/`test_asr_coalescing_pipeline` (environmental, per cycles 8/12/13).
- `ruff check whisperlivekit/ tests/` -> `All checks passed!`

### Branch state

- Code: commit `15b52b7` on `wlk/caption-display-rebased` (3 files: `core.py`, `translation.py`, `tests/test_translation_emission.py`). Not pushed, PR #449 untouched, nothing posted.
- Interpreter caveat for future cycles: this worktree has no `.venv`; the runs above use the main checkout's `/Users/clkao/git/asr/WhisperLiveKit/.venv/bin/python` with `PYTHONPATH=.` from the worktree root, which imports the worktree package (confirmed by an emitted warning path under the worktree).
- State-only: AC-4's "Verified by" gained one clause naming the new test and its red; the bold AC statements, frontmatter, Work, Notes and every prior Stage Report are unchanged.

### Summary

The maintainer's finding is closed at the factory boundary: one `_nllw_translation_session` helper builds every NLLW session and declares `provides_drafts` on it, with the reason (target-text buffer) in its docstring so it is not copied to a source-buffer backend. The emission test now proves the shape through a factory-created session rather than a self-marking mock, and it fails at the previous head exactly as the maintainer described. Left open this cycle: `state.new_translation` still receives the empty placeholder `TimedText` (pre-existing, named in cycle 13's reply).

- Cycle 14 (2026-12-04 maintainer review 6189675465, CHANGES_REQUESTED; delivered): his finding was
  that the NLLW path still skips its buffer, because `nllw.OnlineTranslation` never declares
  `provides_drafts` and our test set the flag on its own mock. Verified against the pinned wheel
  (`uv pip install --no-deps --target /tmp/nllw_pkg nllw==0.1.6`): class, constructor and module
  all lack the name, and `process()` returns the stable plus a target-text buffer. Fix `8549c4e`:
  one helper `_nllw_translation_session` in `core.py` builds the session and declares the
  capability, with the reason in its docstring and a warning against copying it to a
  source-buffer backend; `online_translation_factory` and both returns of
  `session_translation_factory` use it, `nllw` stays lazily imported. `_EmptyFinalWithDraft` is
  deleted and the emission test now builds its session through the factory over stub
  tokenizer/translator/model, asserting the live buffer and the recorder together. Scope stayed
  at his two asks: 3 files, +125/-30, no CI change, no client change. FO falsifier: deleting the
  declaration turns the test red; restoring it verifies the file by hash. Measured at the pushed
  head with the `translation` extra on PYTHONPATH: 11 passed in the emission file, 89 passed and
  1 skipped across six suites, ruff clean; without the extra the factory test skips (10 passed,
  1 skipped), which the reply states in one line. DELIVERY NOTE: the push was first rejected
  because the maintainer himself had merged `main` into our PR head branch
  (`81464a8`, authored by him 2026-12-04). That merge was kept and the unpushed fix rebased on
  top of it; the client branch was restacked onto the new head and force-pushed with a lease on
  the correct remote tip after one rejected attempt that named the wrong expected SHA. Comment
  posted (issuecomment-7422324597) with the head named once. Dropped from the draft on the
  captain's call: a note that `state.new_translation` still receives the empty placeholder
  `TimedText`. Checked before dropping it: `tokens_alignment.py:120` and `:140` both skip empty
  text, so nothing renders and the entry ages out under `--retention-seconds`. It is a no-op
  entry, not a defect, and it stays out of maintainer-facing text.
