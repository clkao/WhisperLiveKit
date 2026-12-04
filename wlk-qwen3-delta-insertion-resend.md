---
title: Qwen3 MLX delta re-sends held text when a re-decode inserts words inside it
status: backlog
source: PR #425 validation cycle 9 finding — an append-only gap found by our own review, outside the maintainer's items
score: 0.5
id: 3vtzbjxwnnc9xbxcp89t66n8
---

The mlx-qwen3-asr adapter appends only the text a client does not already hold. It measures that
gap by unit count, so a re-decode that inserts words inside the held region shifts the index and
the client receives part of the held text a second time. Clients cannot take text back, so the
duplicate stays visible.

## Problem

`_append_only_delta(held, candidate)` splits both strings into units and appends the candidate's
units from `len(held_units)` onward. That is correct when the candidate extends or rewrites text
after the held end. It is wrong when the candidate inserts units before the held end: the count is
unchanged or grows in the middle, and the slice starts inside text the client already has.

Reproducer, from PR #425 validation cycle 9:

    held      alpha beta delta echo
    candidate alpha beta xray yankee delta echo foxtrot
    delta     ' delta echo foxtrot'      -> client 'alpha beta delta echo delta echo foxtrot'

A seeded fuzz of single mid-utterance re-decodes re-sends a held span in 82 of 200 trials at the
PR head `b057eea`, and in 200 of 200 before the unit-aligned change. The defect is older than
that change and the change narrows it; both numbers are the rule's behaviour, not an observed
caption. No run has produced it yet: 0 genuine duplicated spans in 1547 French client snapshots,
0 in 943 updates of the 180 s English proxy, 0 in 30 French hypotheses.

Why it matters now: PR #425 is under review with the append-only property as its central claim,
and a maintainer who finds a duplicated caption after merge costs more than this task.

## Proposed approach

Backlog: the direction is unselected. The two candidates a design round should weigh:

- Align against what the client holds rather than a unit count: track the emitted text separately
  from the decode source and compute the delta as the candidate minus the emitted prefix, on
  units, so an insertion before the held end extends the tail instead of repeating the middle.
- Emit the candidate in full whenever the client's held text is not a prefix of it, accepting a
  longer delta rather than a repeated span.

## Risk evidence

The check that decides whether design should start: whether a real streaming re-decode can insert
words inside the held region at all. The fuzz shows the rule's gap, not an occurrence. Run the
client-snapshot audit over multi-speaker audio in English and Chinese, at least 10 minutes each,
and look for a duplicated span a human can see. If none appears, this becomes a latent correctness
task with a design cost and no observed harm, and the maintainer's own priority decides it.

## Expected surface and tolerance

Estimate: +30 net LOC across 1-2 files, tolerance ±40%.
Semantics this may change: caption text on a re-decode that inserts words (client-visible); no
command grammar, stored format or authority change.

## Acceptance criteria

**AC-1 — A re-decode that inserts words inside the held text never repeats held text.**
Verified by: a test that drives the adapter's commit seam with the pair above and a seeded fuzz
corpus, asserting that the client's held text plus each emitted delta rebuilds the candidate with
no held unit sent twice. Must fail on the commit that ships this task's fix reverted.

**AC-2 — The seam-repeat class stays fixed.**
Verified by: the existing French trace tests and the repeated-word and CJK tests from the
maintainer's `b2e5eed`, all passing, plus 0 glued joins and 0 retractions on the French snapshot
audit.

## Test plan

Unit tests on the delta function and through `AudioProcessor`, with the validation cycle 9 fuzz
harness as the generator. Estimated cost: under an hour on CPU, no model run needed for AC-1 and
one cached-model run for AC-2.

## Out of scope

Recognition quality. A re-decode that only changes letter case at a seam and still drops the
repeated word: that one sits with the maintainer on PR #425 and is not ours to spend here.
