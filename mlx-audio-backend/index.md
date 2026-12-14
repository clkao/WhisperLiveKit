---
title: "L14: one mlx-audio backend — cohere profile, nemotron ported, capability declaration"
status: implementation
score: 0.8
id: 3yh8m5wt0wctn5ea9qv4sgw5
source: "CL, 2026-12-10: 'let us actually do the mlx-audio cleanup to bring in cohere and port the nemotron wiring, since we were the original author'. Ledger row L14 in _work/wave-ledger.toml; settlement order 03, after L12 (#516) and L11 (#517, draft)."
branch: wave/mlx-audio-backend @ 1bfa76d (worker); delivery candidate deliver/L14-mlx-audio-backend @ 81e6b11, tree 61382db
base: wave/fleet-516 @ e0689fb, which contains 0818d06 (#516) and the driver work
receipt: "none yet; local checks: pytest 782 passed / 0 failed / 18 skipped / 50 offline errors; three backends and the legacy alias produce the same text on a 30 s clip"
---

# L14 — one mlx-audio backend

## Requirement

Two MLX ASR backends instead of four. `nemotron-mlx-asr` and `cohere-mlx` share a
loader, so they become entries in a profile table of one backend
`mlx-audio-asr`, selected with `--asr-model <repo-id>`. The legacy backend names
and model flags stay as aliases.

## What the change contains

- `whisperlivekit/asr_mlx_audio.py`: the loader and the profile table
  (`streaming_shape` rnnt or windowed, language prompt, word separator, timestamp
  source, `emits_provisionals`).
- `whisperlivekit/asr_capabilities.py`: `AsrCapabilities` with
  `emits_provisionals`, `has_word_timestamps`, `commit_shape`, read by config,
  core, session_asr_proxy, deepgram_compat, openai_realtime, wyoming_server, cli
  and the terminal display, instead of matching backend names.
- Deleted: `asr_nemotron_mlx.py` and `asr_cohere_mlx.py`. Nemotron's RNNT
  behaviour and its three space fixes must survive the move.
- `mlx-qwen3-asr`, `voxtral-mlx` and `mlx-whisper` are untouched.

## Open structural question for settlement

The delivery candidate was cut from the fleet, so it contains the terminal driver
(`scripts/lc_terminal.py`), which is **not upstream** — it is our local keep (L3).
An upstream pull request for L14 therefore has two possible shapes:

1. backend, capabilities, adapters and tests only; the `--asr-model` driver wiring
   stays local with L3; or
2. the driver ships too, which makes this a different, larger decision.

The task settles shape 1 unless CL decides otherwise.

## Acceptance

- `pytest tests/ -q`: 782 passed, 0 failed, 18 skipped, 50 offline download errors.
- `lc_terminal --backend mlx-audio-asr --asr-model <nemotron 8bit>` → 7 rows.
- the same with `<cohere nano 8bit>` → 71 rows.
- `--backend cohere-mlx` still works and gives the same 71 rows.
- nemotron text is byte-identical to the pre-port tree (`/tmp/fidelity` diff was
  empty before the display change; recheck after the split).
