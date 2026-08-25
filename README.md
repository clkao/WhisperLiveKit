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

Each task ships a WhisperLiveKit improvement through PR review: a captain-curated
backlog, design at ideation, a build in a dedicated worktree (landed in the
WhisperLiveKit code repo via the FindGitRoot climb — see DETACH.md), independent
validation against acceptance criteria, and a merge to `main` tracked by the
`pr-merge` mod.

The work in flight: two new Apple-Silicon backends for WLK — `mlx-qwen3-asr`
(pure-MLX Qwen3-ASR, avoids the qwen3-asr-causal/transformers pin) and
`hunyuan-mlx` (in-process Tencent Hy-MT2 via mlx-lm, fills the qwen3+NLLB
guard gap) — plus the native macOS overlay client. These are the contributions
that make zh->en captioning work on Apple Silicon without the AlignAtt sidecar.

## Seed backlog

- `mlx-qwen3-asr` ASR backend: the `asr_mlx_qwen3.py` module + registration
  (core.py / config.py / parse_args.py / backend_support.py / cli.py) + the
  `mlx-qwen3-asr` extra. Two-pass re-decode at finalization; warmup at init.
- `hunyuan-mlx` translation backend: the `translation_hunyuan_mlx.py` module
  + the `core.py` dispatch + config/parse_args flags + the `mlx-lm` extra.
  Chat-template prompt; sampling params from the model card.
- native overlay client: `whisperlivekit/overlay.py` (ported from livecaption)
  + a client driver consuming the WLK stream.

## implementation

The worker builds in a dedicated worktree branched from the active feature
branch (`feat/apple-silicon-backends`). The worktree is the code repo checkout;
FindGitRoot climbs to the WLK root, so changes land in the code repo, not the
spec repo. Work against the acceptance criteria in the task body and the
dispatch checklist. Commit on the worktree branch. Do not rebase or merge to
`main` from the worktree — the validation gate and the `pr-merge` mod own that.

## validation

A fresh agent reviews the build against the acceptance criteria. Findings
disposition under `## Review-finding disposition` on the task body. Zero
unresolved accepted findings before `done`.

## done

The terminal stage. The `pr-merge` mod tracks the PR merge to `main`.

## Review-finding disposition

Validation is a fresh-agent review against the acceptance criteria. Findings
disposition to one of:
- **accepted** — the finding is correct; the worker fixes it at implementation.
- **rejected** — the finding is wrong; the reviewer records why.
- **deferred** — the finding is real but out of scope; filed to the backlog.

A finding's disposition is recorded on the task body under this section, not
in the review artifact. The validation gate consumes the dispositions: zero
unresolved accepted findings before `done`.
