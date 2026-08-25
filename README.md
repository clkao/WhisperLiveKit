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

## Review-finding disposition

Validation is a fresh-agent review against the acceptance criteria. Findings
disposition to one of:
- **accepted** — the finding is correct; the worker fixes it at implementation.
- **rejected** — the finding is wrong; the reviewer records why.
- **deferred** — the finding is real but out of scope; filed to the backlog.

A finding's disposition is recorded on the task body under this section, not
in the review artifact. The validation gate consumes the dispositions: zero
unresolved accepted findings before `done`.
