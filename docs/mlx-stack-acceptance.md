# MLX stack 0.6 — acceptance status

`mlx 0.32.5` / `mlx-lm 0.32.2` / `mlx-audio 0.6.10` / `mlx-qwen3-asr 0.4.4` /
`transformers 5.15.0` on `mlx/stack-0.6`. The move exists so the `cohere-mlx`
backend can run on real pins: it needs `mlx-audio 0.6.10`, the first release with
`cohere_asr_v2`, which asks for `mlx>=0.32.4`.

## Status

Static acceptance passes. Runtime acceptance has **not** been run, because the
agent sandbox cannot run MLX 0.32.5 at all (below). Until the five commands here
have numbers, treat this stack as unvalidated.

What was measured, on this tree with the interpreter and environment below:

| check | result |
|---|---|
| `uv pip check` | 124 packages, all compatible |
| `python -m pytest tests/ -q` | 758 passed, 18 skipped, 1 failed, 50 errors |
| `mlx_lm.load('mlx-community/Hy-MT2-1.8B-8bit')` | returns `mlx_lm.models.hunyuan_v1_dense.Model` — `mlx-lm 0.32.2` still ships the model class and the weights load |
| `mlx_audio.stt.models.cohere_asr_v2` | importable; `mlx-audio 0.4.8` has only `cohere_asr`, no `cohere_asr_v2` |

The 50 errors are all offline fixture downloads (`HF_HUB_OFFLINE=1` cuts off
librispeech and AMI); they are not test failures. The 1 failure is
`tests/test_translation_mlx.py::test_capture_cached_prefill_isolation_and_missing_attention`,
which is the sandbox boundary below.

## Why the runtime cannot be validated in a sandbox

`mlx` 0.32.5 JIT-compiles some kernels from `.metal` source at runtime; `mx.take`
is one of them, and 0.31.2 served it from its prebuilt `mlx.metallib`. The Metal
compiler writes `monolithic_metal.pcm` under
`/var/folders/<user>/<id>/C/com.apple.metalfe/`, and that write is denied under
`agent-safehouse`, so every MLX model run fails with:

```
RuntimeError: [metal::Device] Unable to build metal library from source
error: unable to open output file '.../C/com.apple.metalfe/<id>/monolithic_metal.pcm':
       'Operation not permitted'
```

Reproducer, no model needed — fails on 0.32.5, succeeds on 0.31.2:

```
python -c "import mlx.core as mx; print(mx.take(mx.zeros((32,32)), mx.array([1,2])))"
```

Widening the directory permissions does not help; the denial is the sandbox profile
applied to the Metal compiler service, not a filesystem permission. The same clip
does transcribe end to end on `mlx 0.31.2` in the same sandbox, so this is a
boundary of the environment, not of the stack.

## Running the acceptance

Environment: `PYTHONPATH=.` from the worktree root, `HF_HUB_OFFLINE=1
TRANSFORMERS_OFFLINE=1`, Python 3.13 with the extras
`mlx-qwen3-asr,nemotron-mlx-asr,mlx-llm-mt,test,tui`. No vendored `mlx-audio` on
`PYTHONPATH` — the installed wheel is the one under test.

Do not `uv sync` this tree against the machine default: `exclude-newer = "7 days"`
in `uv.toml` cuts the index off before the `test` extra's `openai[realtime]==3.65.0`
pin, so the project does not resolve at all. That window is the machine's setting,
not this repository's.

Use a 30 s English speech clip. Each command ends at end of file; `--mem` draws the
status footer on the last terminal row.

```
# 1. the suite — expect 758 passed, 18 skipped, 1 failed, 50 download errors
python -m pytest tests/ -q

# 2. qwen3-asr — expect transcript rows and a footer with `lag <x.xx>s`
python scripts/lc_terminal.py --source file --audio <clip> \
  --backend mlx-qwen3-asr --mlx-qwen3-asr-model mlx-community/Qwen3-ASR-0.6B-8bit \
  --language en --mem

# 3. nemotron — a transducer, so its text differs; content is the check
python scripts/lc_terminal.py --source file --audio <clip> \
  --backend nemotron-mlx-asr \
  --nemotron-mlx-asr-model mlx-community/nemotron-3.5-asr-streaming-0.6b-8bit \
  --language en --mem

# 4. cohere-mlx — the point of the move: rows, a `lag` figure, and per-word
#    start/end times out of ts_words (the timestamps are why it exists)
python scripts/lc_terminal.py --source file --audio <clip> \
  --backend cohere-mlx --cohere-mlx-model mlx-community/cohere-transcribe-2.0-nano-8bit \
  --language en --mem

# 5. simultaneous MT — proves Hy-MT2 generates under mlx-lm 0.32.2;
#    footer gains `mt <x.xx>s`
python scripts/lc_terminal.py --source file --audio <clip> \
  --backend mlx-qwen3-asr --mlx-qwen3-asr-model mlx-community/Qwen3-ASR-0.6B-8bit \
  --language en --target-language en --simultaneous \
  --mlx-llm-mt-model hy-mt2-1.8b-8bit --mem
```

A `lag n/a (unpaced feed)` footer means the feed was not paced, not that the run
passed. A `RuntimeError: ASR warmup transcription failed` is the warmup guard
refusing to serve a backend whose inference is broken — it is a loud failure by
design rather than an empty transcript, and it is not an acceptance result.

If a backend fails on an unsandboxed machine, name it. Do not drop it from the
matrix and do not patch around it.
