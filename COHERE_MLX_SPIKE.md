# Branch notes: `spike/cohere-mlx-driver`

Cohere Transcribe 2 on MLX as a WhisperLiveKit ASR backend, wired so
`scripts/lc_terminal.py` can run it. Branched off `wlk/integration-4`
(`0b977e9`, the footer-readout commit). **Spike branch: not for merging.**

## What is here

| File | What it does |
|---|---|
| `whisperlivekit/asr_cohere_mlx.py` | `CohereMLXASR` + `_Window`: whole-buffer `generate()` on mlx-audio's `cohere_asr_v2`, `ts_words()` → one `ASRToken` per aligned word. `sep = ""`. |
| `whisperlivekit/local_agreement/whisper_online.py` | `backend_factory` branch for `cohere-mlx` (the funasr pattern: build, warm up, hand it the LocalAgreement knobs). |
| `whisperlivekit/config.py` | `cohere_mlx_model` field; `cohere-mlx` joins `LOCAL_AGREEMENT_ONLY_BACKENDS`, so the policy is forced to LocalAgreement with a warning (it has no SimulStreaming decoder). |
| `whisperlivekit/parse_args.py` | `--backend cohere-mlx`, `--cohere-mlx-model`. |
| `whisperlivekit/core.py` | passes `cohere_mlx_model` on the LocalAgreement call only. |
| `whisperlivekit/cli.py` | `BACKENDS` / `MODEL_CATALOG` / pull target entries, so `wlk models`, `wlk run cohere-mlx`, `wlk pull cohere-mlx` know it. |
| `whisperlivekit/session_asr_proxy.py` | `cohere-mlx` in `_NON_PROMPT_BACKENDS`: the prompt has no conditioning-text slot, so session context is refused rather than silently ignored. |
| `scripts/lc_terminal.py` | `--cohere-mlx-model`, the engine kwarg, and the banner's model line. |
| `tests/test_cohere_mlx_backend.py` | Adapter tests with a stub `generate` (no model load) plus the config/CLI/policy seams. |

## The environment: mlx-audio 0.6.10 is NOT pinned

`cohere_asr_v2` landed in **mlx-audio 0.6.10** (released 2026-12-07). The project
pins `mlx-audio>=0.5.1,<0.6` (the `nemotron-mlx-asr` extra) and `mlx>=0.31.2,<0.32`
(for `mlx-llm-mt`), and 0.6.x declares `mlx>=0.32.4`. **No pin in
`pyproject.toml` was changed on this branch.** Instead an unpacked 0.6.10 sits
beside the tree and goes first on `PYTHONPATH`:

```
PYTHONPATH=/Users/clkao/git/asr/_work/vendor/mlx-audio-0.6.10:. \
    .venv/bin/python scripts/lc_terminal.py \
      --source file --audio /Users/clkao/git/asr/_work/demo_en_30s.wav \
      --backend cohere-mlx --language en --mem
```

That combination runs on the pinned `mlx 0.31.2`. Reconciling the pins (bumping
mlx for 0.6.x, re-checking the simultaneous-MT Q/K capture afterwards) is the
real merge blocker, and it is a decision for whoever owns the pins.

If 0.6.10 is absent, the adapter raises at load naming the version and why the
project does not pin it, rather than failing later on an ImportError.

## Measured on this Mac (M4)

`_work/demo_en_30s.wav`, `mlx-community/cohere-transcribe-2.0-nano-8bit`:

- model load 0.29 s warm (cached, `HF_HUB_OFFLINE=1`); whole-clip decode 0.21 s
  for 3 s of audio, 0.43 s for 30 s (rtf ≈ 0.014).
- 30 s through `lc_terminal --backend cohere-mlx`: 39 commit events, `lag`
  readout 0.45–0.96 s (EWMA settles ≈ 0.55–0.8 s). Committed text is word-aligned:
  `audio_t` on each commit is the last committed word's end from the CTC head.
- `--language zh` on `_work/mandarin.wav`: Simplified characters, Taiwan
  vocabulary (`雷射`). One `zh` prompt token, no `zh-Hant`/`zh-TW`, so OpenCC
  (`--opencc s2twp`) remains the step that makes the display Traditional.

## Known gaps

- **No incremental decode**: every LocalAgreement iteration re-encodes the whole
  buffer (0.13 s at 2 s, 0.42 s at 30 s). Cost grows with the window; there is no
  `stable_text`-style revisable tail.
- **Commits arrive as short fragments** under LocalAgreement (`' Aid'`,
  `' Villar and I will'`) because the timestamp head's word starts shift as the
  window grows, so prefix agreement lands late. The raw commit stream is clean;
  `scripts/lc_terminal.py`'s terminal view then re-prints a commit as the live
  partial, which makes the on-screen `[en]` rows repeat at seams. The driver's
  display of commit fragments is a display-policy question, untouched here.
- `verbatim` vs `clean`: `clean` is hard-coded (no filler words). No flag yet.
- A window the word aligner cannot place (silence does it every time) yields no
  tokens and logs a warning instead of failing the session.
