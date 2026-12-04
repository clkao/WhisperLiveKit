---
commissioned-by: spacedock@detached
entity-type: task
entity-label: task
entity-label-plural: tasks
id-style: sd-b32
state: .spacedock-state
state-branch: dev-state
stages:
  defaults:
    worktree: false
    concurrency: 2
  states:
    - name: backlog
      initial: true
      gate: true
    - name: ideation
      gate: true
    - name: implementation
      worktree: true
      context-sections:
        - Review-finding disposition
    - name: validation
      worktree: true
      fresh: true
      feedback-to: implementation
      gate: true
      context-sections:
        - Review-finding disposition
    - name: done
      terminal: true
---

# Drive WhisperLiveKit upstream contributions through spacedock

Tasks move from a captain-curated backlog through ideation, get built in a
dedicated worktree (landed in the WhisperLiveKit code repo via the FindGitRoot
climb — see DETACH.md), are independently validated against the acceptance
criteria, and land via PR review. The repo-mutation layer is active on
`implementation` and `validation`; the `pr-merge` mod handles the PR lifecycle.

The work in flight: Apple-Silicon backends for WLK — `mlx-qwen3-asr` (pure-MLX
Qwen3-ASR, avoids the qwen3-asr-causal/transformers pin) and `mlx-llm-mt`
(in-process decoder-LLM MT via mlx-lm, Hunyuan-MT as the first config) — plus
the native macOS overlay client and a terminal CLI driver. These are the
contributions that make zh->en captioning work on Apple Silicon without the
AlignAtt CUDA sidecar.

## File Naming

Each task lives as a folder `{slug}/` (lowercase, hyphens, no spaces)
containing everything for that task:

- `{slug}/index.md` — the entity file (frontmatter + stage reports)
  Folder-form entities MUST be named `index.md`: `spacedock new --folder {slug}`
  writes that path, and the tool discovers only `{slug}/index.md` (folder form)
  or `{slug}.md` (flat form). A `{slug}/{slug}.md` file is silently invisible to
  `spacedock status` — that misnaming hid 25 of this workflow's entities until
  2026-11-08.
- `{slug}/pr.md`, `{slug}/issue.md` — PR / issue drafts when they exist
- other artifacts alongside (`validation_artifact.md`, ...)
- `{slug}/review/<stage>/briefing-N/` — gate-room packages

## Schema

Every task file has YAML frontmatter.

### Field Reference

| Field | Type | Description |
|-------|------|-------------|
| `id` | string | Unique identifier; SD-B32 for collaborative cross-branch creation |
| `title` | string | Human-readable task name |
| `status` | enum | One of: backlog, ideation, implementation, validation, done |
| `source` | string | Where this task came from (issue, captain note, retrospective) |
| `started` | ISO 8601 | When active work began |
| `completed` | ISO 8601 | When the task reached terminal status |
| `verdict` | enum | PASSED or REJECTED — set at validation |
| `score` | number | Priority score, 0.0–1.0 (optional) |
| `worktree` | string | Worktree path while a dispatched agent is active, empty otherwise |
| `issue` | string | GitHub issue reference (e.g., `#42`) — optional |
| `pr` | string | GitHub PR reference (e.g., `#57`) — set when a PR is opened |
| `mod-block` | string | Pending mod-declared blocking action, format `{lifecycle_point}:{mod_name}` |

## Stages

### backlog

A task enters backlog when it is first proposed: a seed description, no design
work. Captain-curated holding stage — the gate decides which tasks advance to
ideation.

- **Gate content:** Show the seed outcome, included and excluded scope, and
  the proof needed to decide whether design should start.

### ideation

The captain greenlights a task for design: flesh out the problem, propose an
approach, define acceptance criteria as entity-level end-state properties with
`Verified by:` clauses, and write a test plan.

- **Gate content:** Show the selected approach, risk evidence, expected files
  and lines with tolerance, semantic changes, and proposed proof for each
  acceptance criterion.

### implementation

The design is approved and the deliverable is built in a dedicated worktree on
a feature branch — minimal changes that satisfy the AC, self-contained for
validation.

- When a finding arrives, follow `## Review-finding disposition`: investigate
  read-only, preserve its evidence, propose materiality/ownership/disposition,
  and obtain distinct FO authorization before any candidate edit, commit, or
  reviewer rerun.
- A round that answers a review on an upstream PR follows
  `## Upstream PR feedback follow-up` in full, including its `### Rework finish`
  steps, and dispatches with that finding as feedback context.

### validation

A `fresh` agent independently verifies the deliverable against the ideation AC,
reproducing each `Verified by:` clause rather than trusting the implementation's
self-report. The validator checks what was produced; it does not produce it.
Either gate-approval to `done` or rejection back to `implementation` with
concrete fixes.

- **Small-change fast path.** Scale the validation checks to the diff's blast
  radius. A routine, low-blast-radius change does not need the full checklist or
  the detached adversarial audit — match the rigor to the change.
- **Gate content:** Show non-empty Stage Report results, checks run, evidence
  for each acceptance criterion, reviewer findings, and whether delivery can
  proceed.
- **Rework finish:** Before presenting or acting on a gate that will deliver to
  an upstream PR, read `## Upstream PR feedback follow-up` and its
  `### Rework finish` steps. The reply text and the push are bound by them.

### done

Terminal state: the task's PR is merged (tracked via the `pr` field and the
`pr-merge` mod), `completed` set, `verdict: PASSED`, entity archived. Reached
via real merge, not a manual flag flip.

## Review-finding disposition

Every finding enters this checkpoint when it arrives during implementation,
validation, a detached audit, consequential FO quick work, or a correction
routed from a rejected gate.

1. The reviewer owns observation, not task ownership or authorization.
2. The worker preserves the finding, investigates without candidate mutation,
   records the four evidence fields, and proposes materiality, task ownership,
   and disposition separately.
3. The FO sends a distinct `fix`, `decline`, `hold`, or `route for decision`
   authorization through the runtime's addressable-worker boundary.
4. The validator recommends `PASSED` or `REJECTED`; a new finding re-enters
   step 1.
5. Only the captain changes approved scope, accepted value, thresholds,
   tolerance, or acceptance criteria.
6. After revise is selected, rejection routing transports the evidence,
   workflow classifications, authorized dispositions, and concrete assignment
   unchanged; it never re-triages.

Before FO authorization, candidate bytes and Git HEAD stay unchanged, no
candidate commit is made, and no reviewer rerun starts. Read-only
file/history inspection, non-mutating reproductions, existing tests, and
adversarial work in a throwaway checkout are allowed. After authorization,
perform only that disposition; `hold` and `route for decision` forbid mutation
and rerun. Changed evidence re-enters the checkpoint.

- **Material:** all four evidence fields establish supported-workflow harm to a
  value AC or protected boundary.
- **Deferred risk:** the trigger is hypothetical, unsupported, unobserved, or
  outside current promises; record its promote-to-material condition.
- **Polish:** no current user-visible loss or protected boundary is at risk.
- **Needs decision:** the task cannot own the required scope, product, or
  compatibility decision.

Materiality and task ownership are independent.

## Upstream PR feedback follow-up

An open PR keeps producing findings. A maintainer review on the PR enters
`## Review-finding disposition` like any other finding, and the work re-enters
`implementation` as a new cycle. No gate opens for it.

Each follow-up round does these steps:

1. Reproduce the reported case at the commit the reviewer named, before any
   fix. Quote their strings beside your hypothesis. A fix claim without the
   reproduction is not evidence.
2. Name what the round fixes and what it leaves broken, separately. The round is
   what the maintainer asked for, so the two lists are about their items: which
   are closed, and which are still open. A defect we find ourselves can join the
   round when it bears on the same change, and the reply marks it as ours rather
   than theirs. A defect that concatenates a stale fragment with its replacement
   is not a recognition error, and the score does not improve when only the first
   one is fixed. Say which one you fixed.
3. Measure at the head you will push. Carry no number forward across a commit
   that changes what the number depends on.
4. Reply with the result first, the new mechanism as short bullets, then what
   remains unfixed. The pushed commit appears once, as the PR head. Every other
   reference reads `before this change`.
5. Keep the round's own instrument caveats out of the reply. Sequential arms,
   unmeasured languages, and a CI run that has not happened are internal debts:
   measure them, or leave them out. A change that rides in the push is named in
   the reply, including a default-off flag.

Check each noun in the reply against the artefact before you write it. A counter
named `n_tokens` counts backend flushes, not caption lines, and `n_lines` stays
1 per clip in every arm. A label copied out of a stage report into a maintainer
reply states a fact nobody checked.

Push and comment only with the captain's explicit authority for that push. The
PR head branch lives in the fork remote; `origin` in the worktree is the
upstream repository, and you do not push to it. Set the `pr` field to `#N` on
the first push so the `pr-merge` startup and idle hooks can track the merge;
without it `merge guard` cannot finalize, and a guard run without it terminalizes
the task on a PR that is still open. Push the exact candidate commit to the PR
head branch, then re-run `merge guard`. It stays blocked with `mod-block`
intact until the maintainer merges.

### Rework finish

When a rework round reaches delivery, read this whole section again before you
write the reply or push: steps 1 to 5, the noun check, and the rules below.

1. Do not merge upstream `main` unless the captain asks for it. Confirm the
   result is mergeable with `git -C {worktree} merge-tree --write-tree origin/main HEAD`
   and report that evidence instead. A branch that reads `BEHIND` is normal —
   upstream moves after every push, so being up to date is not a state we can
   hold. Do not rebase a branch the maintainer has already reviewed.
2. Resolve a `uv.lock` conflict by regenerating it: `UV_NO_CONFIG=1 uv lock`,
   then `uv lock --check`. Never edit the lock by hand and never let a conflict
   marker reach the commit. `uv lock` needs free disk; it fails with
   `No space left on device` rather than a resolution error.
3. Force-push is the expected delivery when the round rewrote history, and only
   with the captain's word. Use `--force-with-lease`, never a bare `--force`.
4. Transcribe any recording you pick as a measurement proxy before you build a
   brief on it. A file name and a file size are not evidence that it contains
   speech.

## Workflow-specific rules

- **Upstream text is written in Simplified Technical English.** PR bodies, PR replies and
  issue comments go through the `simple-english` skill (ASD-STE100): one fact per
  sentence, 25 words per sentence at most, active voice, simple tenses, no semicolons, no
  banned modals (should, would, may, might, could), and one word for one meaning. Run the
  skill's self-check on the draft bytes before presenting them — the three longest
  sentences, then a scan for those modals, semicolons, contractions and `e.g.`/`i.e.`/`etc.`
  — and show its output beside the draft. The captain's push authority reads the bytes, so
  that self-check is what makes the read cheap; the standard is not satisfied by this rule
  existing here.
- **Upstream text states the result, not the diff.** A reply, PR body or issue comment gives
  the behaviour change and the number that moved. It does not narrate the code: a fact a
  reader sees by opening the changed file does not earn a sentence. Keep private helpers,
  function names, count layout and control flow out unless the reviewer cannot judge the
  change without them.
- **Every task carries user-visible value.** A task earns a backlog slot only when
  its outcome changes something a person sees or uses: caption text, caption timing,
  speaker labels, an operator readout, a client. A measurement, a metric definition,
  or a disposition about internal files is not a task — it is how a value task proves
  its claim. Put it in that task's acceptance criteria or in a finding, not in the
  backlog. When a proposal's only output is a number or an internal decision, name the
  value task it serves and file it there, or archive it.
- **Repo-mutation worktree layer.** `implementation` and `validation` run in a
  worktree against the codebase, and `validation` is `fresh` so an independent
  agent checks the AC. PR state lives on the `pr` field, managed by the
  `pr-merge` mod — there is no `pr_open` or `awaiting_merge` stage.
- **Never write a `- FAILED:` item in a stage report.** The status guard treats
  every `- FAILED:` line as an unresolved item, so the entity can never leave
  that stage, whatever the text or the rationale line says
  (`internal/status/entered_stage.go:110`, categorical:
  `case item.status == "FAILED"`). When nothing failed, say so as a `- DONE:`
  item or as prose; never as a `- FAILED:` item. A run that was attempted and
  genuinely failed is not resolvable in-place either: fix it, or carry it into
  a finding, before the stage advances.
- **No prose-grep over instruction files.** A string match over an instruction
  file the model reads never proves a behavioral claim; the matched text was
  written by the same implementer the check polices.
- **Evidence must be able to fail.** Each AC's cited evidence names the
  concrete change that would flip it — the falsifying edit.

## Workflow State

View the workflow overview:

```bash
spacedock status --workflow-dir {dir}
```

Find dispatchable tasks ready for their next stage:

```bash
spacedock status --workflow-dir {dir} --next
```

## Task Template

```yaml
---
id:
title: Task title here
status: backlog
source:
started:
completed:
verdict:
score:
worktree:
issue:
pr:
mod-block:
---

Brief description of this task and what it aims to achieve.

## Problem

{What is broken or missing, why it matters now, and what a fix must cover.}

## Proposed approach

{Ideation: the direction chosen, and the simplest alternative rejected with the
reason it cannot deliver the value.}

## Risk evidence

{Backlog: the check, artifact, or observation that decides whether design
should start.}
{Ideation: the riskiest unverified mechanism and what exercising it showed.}

## Expected surface and tolerance

Estimate: {+NNN} net LOC across {M} files, tolerance {±NN%}.
Semantics this may change: {command grammar, stored formats, authority, runtime
behavior, or `none`}.

## Acceptance criteria

Each AC names a property of the finished task and how it is verified. At least
one measures the end-value against a baseline that can move the wrong way.

**AC-1 — {End-state property.}**
Verified by: {test / command output / file the change produces / on-disk state
— something outside this task body that a future reader can reproduce and that
can fail.}

## Test plan

{What tests verify the implementation, estimated cost, whether E2E is needed.}

### Feedback Cycles

{First officer appends one `- Cycle {N}: ...` line per correction round.}

## Out of scope

{What this task deliberately does not address.}
```

## Commit Discipline

- Commit status changes at dispatch and merge boundaries
- Commit task body updates when substantive
- Implementation commits land on the worktree branch; merge to main happens via
  the `pr-merge` mod after PR review

## Seed backlog

- `mlx-qwen3-asr` ASR backend + generalized ASR wrapper layer: the
  `asr_mlx_qwen3.py` module + registration + the `mlx-qwen3-asr` extra.
  Two-pass re-decode at finalization; warmup at init. Built through a
  generalized wrapper layer (factor `stable_commit` + `asr_timestamps` into
  WLK core); prove with a second provider.
- `mlx-llm-mt` translation backend: the generic decoder-LLM translator (prompt
  / EOS / model-registry as config), Hunyuan-MT as the first config. Tier A
  (translate-on-close) first; Tier B (simultaneous MT via `CapturedAttention`
  + calibrated heads) as a flag. The `mlx-lm` extra.
- native overlay client: `whisperlivekit/overlay.py` (ported from livecaption)
  + a client driver consuming the WLK stream.
