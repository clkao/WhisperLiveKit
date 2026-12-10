"""Streaming adapter scenarios without a model download.

The ``native`` fixture stands in for ``mlx_qwen3_asr.streaming`` and keeps the
0.4.x contract: a rolling window text that is re-decoded per chunk, a
``stable_text`` prefix that stays empty for the first ``unfixed_chunk_num``
chunks, and a finalize path that re-decodes the window with the pending tail.
Handing it a window below the mel floor raises, as the real
``compute_features()`` does.
"""
import asyncio
import sys
from time import time
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

from whisperlivekit.asr_mlx_qwen3 import (
    MlxQwen3ASR,
    MlxQwen3AsrOnlineProcessor,
)
from whisperlivekit.audio_processor import SENTINEL, AudioProcessor
from whisperlivekit.caption_events import EventTap
from whisperlivekit.config import WhisperLiveKitConfig
from whisperlivekit.core import online_factory
from whisperlivekit.metrics_collector import SessionMetrics
from whisperlivekit.timed_objects import Silence, State

# compute_features() needs more than n_fft // 2 samples; the adapter keeps a
# margin over that floor.
MEL_FLOOR_SAMPLES = 400


@pytest.fixture
def native(monkeypatch):
    module = ModuleType('mlx_qwen3_asr.streaming')
    module.states = []
    module.calls = []
    module.script = []   # (window_text, stable_text) per successive decode
    module.finals = []   # window text each finish_streaming call re-decodes

    def init_streaming(**kwargs):
        state = SimpleNamespace(
            text='', stable_text='', window_text='', committed_text='',
            language=kwargs['language'], context=kwargs['context'],
            chunk_size_samples=int(kwargs['chunk_size_sec'] * 16_000),
            audio_accum=np.array([], dtype=np.float32),
            buffer=np.array([], dtype=np.float32),
        )
        module.states.append(state)
        return state

    def feed_audio(audio, state, *, model):
        module.calls.append(('feed', state.language, len(audio)))
        state.buffer = np.concatenate([state.buffer, np.asarray(audio, dtype=np.float32)])
        while len(state.buffer) >= state.chunk_size_samples:
            chunk = state.buffer[:state.chunk_size_samples]
            state.buffer = state.buffer[state.chunk_size_samples:]
            state.audio_accum = np.concatenate([state.audio_accum, chunk])
            if module.script:
                state.window_text, state.stable_text = module.script.pop(0)
                state.text = state.committed_text + state.window_text
        return state

    def finish_streaming(state, *, model):
        module.calls.append(('finish', state.language))
        decodable = len(state.audio_accum) + len(state.buffer)
        if decodable < MEL_FLOOR_SAMPLES:
            raise ValueError(
                f'Audio too short for STFT: {decodable} samples, need more than 200.'
            )
        state.audio_accum = np.concatenate([state.audio_accum, state.buffer])
        state.buffer = np.array([], dtype=np.float32)
        if module.finals:
            state.window_text = module.finals.pop(0)
        state.text = state.committed_text + state.window_text
        state.stable_text = state.text
        return state

    module.init_streaming = init_streaming
    module.feed_audio = feed_audio
    module.finish_streaming = finish_streaming
    monkeypatch.setitem(sys.modules, 'mlx_qwen3_asr', ModuleType('mlx_qwen3_asr'))
    monkeypatch.setitem(sys.modules, 'mlx_qwen3_asr.streaming', module)
    tokenizer = ModuleType('mlx_qwen3_asr.tokenizer')
    languages = {'fr': 'French', 'en': 'English', 'zh': 'Chinese'}
    tokenizer.canonicalize_language = lambda value: languages.get(value, value)
    tokenizer.language_is_known = lambda value: value in languages or value in languages.values()
    monkeypatch.setitem(sys.modules, tokenizer.__name__, tokenizer)
    return module


def shared_asr():
    return SimpleNamespace(model=object(), model_id='test', language='French', hotwords='WLK',
                           chunk_size_sec=2, max_context_sec=30, finalization_mode='accuracy',
                           backend_choice='mlx-qwen3-asr')


def text(tokens):
    return ''.join(token.text for token in tokens)


def test_pause_eof_and_new_speaker_preserve_spaces_and_commit_once(native):
    online = MlxQwen3AsrOnlineProcessor(shared_asr())
    online.insert_audio_chunk(np.zeros(32000), 2.0)
    assert native.calls == []  # Feeding PCM on the event loop does no inference.
    online.process_iter()
    native.script.append(('Bonjour le monde', 'Bonjour'))
    native.finals.append('Bonjour le monde.')
    online.insert_audio_chunk(np.zeros(32000), 4.0)
    committed, _ = online.process_iter()
    assert text(committed) == ''
    assert online.get_buffer().text == 'Bonjour le monde'
    tokens, _ = online.start_silence()
    committed += tokens
    assert text(tokens) == 'Bonjour le monde.'
    assert online.finish()[0] == []
    assert online.get_buffer().text == ''
    online.end_silence(1, 4)
    online.insert_audio_chunk(np.zeros(16000), 6.0)
    online.process_iter()
    native.finals.append('Dernière phrase sans ponctuation')
    tokens, _ = online.new_speaker()
    committed += tokens
    assert text(committed) == 'Bonjour le monde. Dernière phrase sans ponctuation'
    # One token per utterance boundary: the pause and the speaker change.
    assert [(t.start, t.end) for t in committed] == [(0, 4), (5, 6)]
    assert online.finish()[0] == []


def _install_fake_loader(monkeypatch):
    """Replace the native loader so MlxQwen3ASR records the id it would load."""
    loaded = []

    def load_model(path_or_hf_repo, *args, **kwargs):
        loaded.append(path_or_hf_repo)
        return object(), None

    monkeypatch.setattr(sys.modules['mlx_qwen3_asr'], 'load_model', load_model, raising=False)
    return loaded


def test_model_size_selects_the_weights(native, monkeypatch):
    """`--model`/`model_size` picks the weights for this backend too.

    The benchmark runner passes it in kwargs while forbidding the model id in
    --config, so ignoring it runs the configured default under the requested
    model's name; a 1.7B arm scored byte-identically to the 0.6B default.
    """
    for model_size, expected in [
        ('mlx-community/Qwen3-ASR-1.7B-8bit', 'mlx-community/Qwen3-ASR-1.7B-8bit'),
        ('/models/qwen3-asr-1.7b', '/models/qwen3-asr-1.7b'),
        ('1.7B', 'Qwen/Qwen3-ASR-1.7B'),
        ('base', 'Qwen/Qwen3-ASR-0.6B'),
        ('', 'Qwen/Qwen3-ASR-0.6B'),
    ]:
        loaded = _install_fake_loader(monkeypatch)
        config = WhisperLiveKitConfig(backend='mlx-qwen3-asr', lan='en', model_size=model_size)
        asr = MlxQwen3ASR(config)
        assert asr.model_id == expected
        assert loaded == [expected]


def test_unknown_model_size_fails_instead_of_running_the_default(native, monkeypatch):
    loaded = _install_fake_loader(monkeypatch)
    with pytest.raises(ValueError, match='Unknown mlx-qwen3-asr model_size'):
        MlxQwen3ASR(WhisperLiveKitConfig(backend='mlx-qwen3-asr', lan='en',
                                        model_size='medium-en'))
    assert loaded == []


def test_sessions_keep_their_language_context_and_cjk_boundaries(native):
    args = SimpleNamespace(backend='mlx-qwen3-asr', backend_policy='simulstreaming')
    shared = shared_asr()
    chinese = online_factory(args, shared, language='zh', context='术语')
    automatic = online_factory(args, shared, language='auto', context='terms')
    for session in (chinese, automatic):
        session.insert_audio_chunk(np.zeros(16000), 1)
        session.process_iter()
    assert [(s.language, s.context) for s in native.states] == [
        ('Chinese', 'WLK\n术语'), (None, 'WLK\nterms')]
    native.finals += ['你好', '世界']
    committed, _ = chinese.start_silence()
    chinese.insert_audio_chunk(np.zeros(16000), 2)
    chinese.process_iter()
    final, _ = chinese.finish()
    assert text(committed + final) == '你好世界'
    assert automatic.get_buffer().text == ''
    with pytest.raises(ValueError, match='Unsupported Qwen3 ASR language'):
        online_factory(args, shared, language='sw')
    assert shared.language == 'French' and shared.hotwords == 'WLK'


def test_window_text_stays_provisional_until_the_boundary(native):
    online = MlxQwen3AsrOnlineProcessor(shared_asr())
    online.insert_audio_chunk(np.zeros(32000), 2.0)
    online.process_iter()
    native.script.append(('fish and chips are ready', 'fish and chips'))
    online.insert_audio_chunk(np.zeros(32000), 4.0)
    committed, _ = online.process_iter()
    # Committed text is append-only downstream, so a mid-utterance commit would
    # freeze text the finalize decode is allowed to rewrite.
    assert text(committed) == ''
    assert online.get_buffer().text == 'fish and chips are ready'
    native.finals.append('Fish and chips are ready.')
    tokens, _ = online.start_silence()
    assert text(tokens) == 'Fish and chips are ready.'
    assert online.get_buffer().text == ''


def test_finalize_correction_replaces_the_provisional_numeral(native):
    """The frozen-prefix defect: streamed "eight", finalize "802.11a".

    Asserted on the token stream a client receives, because that is what the
    append-only repair damages; with a per-tick commit the client ends at
    "the number is eight802.11a".
    """
    online = MlxQwen3AsrOnlineProcessor(shared_asr())
    online.insert_audio_chunk(np.zeros(32000), 2.0)
    online.process_iter()
    # The library reports the numeral as stable mid-utterance, which is what a
    # per-tick commit would freeze.
    native.script.append(('the number is eight', 'the number is eight'))
    online.insert_audio_chunk(np.zeros(32000), 4.0)
    committed, _ = online.process_iter()
    native.finals.append('the number is 802.11a')
    tokens, _ = online.finish()
    client_text = text(committed + tokens)
    assert 'eight802' not in client_text, client_text
    assert client_text == 'the number is 802.11a'
    assert committed == []


def test_finalize_rewrite_of_a_committed_prefix_is_not_duplicated(native):
    online = MlxQwen3AsrOnlineProcessor(shared_asr())
    online.insert_audio_chunk(np.zeros(32000), 2.0)
    online.process_iter()
    native.script.append(('我们去了Co', '我们去了Co'))
    online.insert_audio_chunk(np.zeros(32000), 4.0)
    assert text(online.process_iter()[0]) == ''
    native.finals.append('我们去了科蒂纳。')
    tokens, _ = online.start_silence()
    assert text(tokens) == '我们去了科蒂纳。'


# Upstream issue #31's pure-string reproduction pairs, in the order the library
# reports them: the stable_text of the previous chunk, the new full text, and the
# stable_text mlx-qwen3-asr 0.4.4 returns for it.
ISSUE_31_SPLIT = [
    # Case 1: the reported prefix is the previous one and is not a prefix of the
    # new text, so the adapter may only append what follows the shared part.
    ('我们去了Co', '我们去了科蒂纳。', '我们去了Co'),
    # Case 2: already-stable text is rewritten; the length fallback keeps the
    # longer value, which the new text no longer contains.
    ('甲乙', '甲丙丁戊己庚辛壬癸', '甲丙丁戊'),
    # Case 3: stable + unstable need not reproduce the text (the boundary
    # duplicates a character).
    ('甲乙丙', '甲乙丙丁戊己庚', '甲乙丙'),
    # Case 4: the joiner between stable and unstable is dropped.
    ('', 'one two three four five six', 'one'),
]


@pytest.mark.parametrize(("held", "candidate"), [
    ("very", "very very good"),
    ("人", "人人都知道"),
])
def test_repetitions_survive_preview_and_final_commit(native, held, candidate):
    online = MlxQwen3AsrOnlineProcessor(shared_asr())
    native.script.append((candidate, held))
    online.insert_audio_chunk(np.zeros(32000), 2.0)
    committed, _ = online.process_iter()
    assert text(committed) == ''
    # The whole window is provisional, repeated words included: nothing the
    # finalize decode can still rewrite has reached a client yet.
    assert online.get_buffer().text == candidate
    final, _ = online.finish()
    assert text(committed + final) == candidate


def test_issue_31_revision_neither_raises_nor_repeats_at_a_pause(native):
    online = MlxQwen3AsrOnlineProcessor(shared_asr())
    online.insert_audio_chunk(np.zeros(32000), 2.0)
    online.process_iter()
    native.script.append(('我们去了科蒂纳', '我们去了Co'))
    online.insert_audio_chunk(np.zeros(32000), 4.0)
    committed, _ = online.process_iter()
    assert text(committed) == ''
    assert online.get_buffer().text == '我们去了科蒂纳'
    native.finals.append('我们去了科蒂纳。')
    tokens, _ = online.start_silence()
    assert text(committed + tokens) == '我们去了科蒂纳。'
    assert online.get_buffer().text == ''


def test_issue_31_rewrite_reaches_the_client_once_at_the_pause(native):
    online = MlxQwen3AsrOnlineProcessor(shared_asr())
    online.insert_audio_chunk(np.zeros(32000), 2.0)
    online.process_iter()
    native.script.append(('甲乙丙丁戊己庚', '甲乙'))
    online.insert_audio_chunk(np.zeros(32000), 4.0)
    assert text(online.process_iter()[0]) == ''
    # The library rewrites the already-stable prefix (issue #31, case 2).
    native.script.append(('甲丙丁戊己庚辛壬癸', '甲丙丁戊'))
    online.insert_audio_chunk(np.zeros(32000), 6.0)
    committed, _ = online.process_iter()
    assert text(committed) == ''
    assert online.get_buffer().text == '甲丙丁戊己庚辛壬癸'
    native.finals.append('甲丙丁戊己庚辛壬癸')
    tokens, _ = online.start_silence()
    # The rewrite reaches the client once, as the finalize text; neither the
    # abandoned window nor the reported prefix is appended to it.
    assert text(committed + tokens) == '甲丙丁戊己庚辛壬癸'


@pytest.mark.parametrize(('previous_stable', 'new_text', 'candidate'), ISSUE_31_SPLIT)
def test_issue_31_split_values_match_the_installed_library(
    previous_stable, new_text, candidate
):
    # The recorded candidates are the upstream reproduction; this fails if a
    # dependency bump changes the contract the repair is written against.
    streaming = pytest.importorskip('mlx_qwen3_asr.streaming')
    split = getattr(streaming, '_split_stable_unstable', None)
    if split is None:
        pytest.skip('the installed mlx-qwen3-asr has no _split_stable_unstable')
    stable, _ = split(previous_stable, new_text)
    assert stable == candidate


def test_pause_before_a_full_chunk_does_not_raise(native):
    online = MlxQwen3AsrOnlineProcessor(shared_asr())
    online.insert_audio_chunk(np.zeros(160), 0.01)
    tokens, end_time = online.start_silence()
    assert tokens == [] and end_time == pytest.approx(0.01)
    assert online.finish()[0] == []


def test_short_tail_pause_against_the_installed_library():
    # The real library buffers a sub-chunk tail and finish_streaming() would try
    # to decode it. The sentinel model in shared_asr() cannot load weights, so a
    # missing guard fails here instead of downloading anything.
    pytest.importorskip('mlx_qwen3_asr.streaming')
    online = MlxQwen3AsrOnlineProcessor(shared_asr())
    online.insert_audio_chunk(np.zeros(160, dtype=np.float32), 0.01)
    assert online.start_silence() == ([], pytest.approx(0.01))
    assert online._state is None


@pytest.mark.asyncio
async def test_pause_with_a_short_tail_does_not_raise(native):
    processor = _audio_processor(MlxQwen3AsrOnlineProcessor(shared_asr()))
    await _drive(processor, [
        np.zeros(160, dtype=np.float32),
        Silence(start=0.01, is_starting=True),
    ])
    assert processor.processing_error is None
    assert processor.state.tokens == []


@pytest.mark.asyncio
async def test_pause_in_audio_commits_each_sentence_once(native):
    online = MlxQwen3AsrOnlineProcessor(shared_asr())
    processor = _audio_processor(online)
    native.script += [
        ('Bonjour le monde', ''),
        ('Bonjour le monde.', 'Bonjour'),
        ('Bonjour le monde. Il fait beau.', 'Bonjour le monde.'),
        ('Comment allez-vous?', ''),
        ('Comment allez-vous? Très bien.', 'Comment allez-vous?'),
    ]
    native.finals += ['Bonjour le monde. Il fait beau.', 'Comment allez-vous? Très bien.']
    await _drive(processor, [
        np.zeros(2 * 16000, dtype=np.float32),
        np.zeros(2 * 16000, dtype=np.float32),
        np.zeros(2 * 16000, dtype=np.float32),
        Silence(start=6.0, is_starting=True),
        Silence(start=6.0, end=7.5, duration=1.5, has_ended=True),
        np.zeros(2 * 16000, dtype=np.float32),
        np.zeros(2 * 16000, dtype=np.float32),
    ])

    assert processor.processing_error is None
    assert text(processor.state.tokens) == (
        'Bonjour le monde. Il fait beau. Comment allez-vous? Très bien.'
    )
    assert processor.state.buffer_transcription.text == ''


@pytest.mark.asyncio
async def test_a_case_only_redecode_keeps_a_repeated_word_through_finalization(native):
    """A finalize decode that changes only capitalization keeps a repeated word.

    provisional = 'The report measures that'
    finalize    = 'the report measures that that committee'

    Read as an append onto the provisional text, the second `that` looks like a
    repeat of the last unit a client holds and is dropped: the per-tick commit
    path ended at `The report measures that committee`. The utterance is the
    finalize decode, so both `that` reach the client.
    """
    processor = _audio_processor(MlxQwen3AsrOnlineProcessor(shared_asr()))
    native.script += [('The report measures that', 'The report measures that')]
    native.finals += ['the report measures that that committee']
    await _drive(processor, [
        np.zeros(2 * 16000, dtype=np.float32),
        Silence(start=2.0, is_starting=True),
    ])

    assert processor.processing_error is None
    # The finalize decode's own casing, which the frozen-prefix path used to take
    # from the provisional text a client already held.
    assert text(processor.state.tokens) == 'the report measures that that committee'
    assert processor.state.buffer_transcription.text == ''


@pytest.mark.asyncio
async def test_an_insertion_inside_the_held_text_is_not_sent_twice(native):
    """A finalize decode that inserts words mid-utterance reaches the client once.

    provisional = 'alpha beta delta echo'
    finalize    = 'alpha beta xray yankee delta echo foxtrot'

    A per-tick commit froze `alpha beta delta echo`, and appending the finalize
    text's tail re-stated `delta echo`: the client read it twice and could not
    take it back. One commit of the finalize decode shows the inserted words and
    the re-stated tail once.
    """
    processor = _audio_processor(MlxQwen3AsrOnlineProcessor(shared_asr()))
    native.script += [('alpha beta delta echo', 'alpha beta delta echo')]
    native.finals += ['alpha beta xray yankee delta echo foxtrot']
    await _drive(processor, [
        np.zeros(2 * 16000, dtype=np.float32),
        Silence(start=2.0, is_starting=True),
    ])

    assert processor.processing_error is None
    client = text(processor.state.tokens)
    assert client == 'alpha beta xray yankee delta echo foxtrot'
    assert client.count('delta echo') == 1
    assert processor.state.buffer_transcription.text == ''


def _audio_processor(transcription) -> AudioProcessor:
    processor = object.__new__(AudioProcessor)
    processor.args = SimpleNamespace(asr_coalesce_min_s=0.0, diarization=False)
    processor.pause_segmentation_seconds = 0.0
    processor.transcription = transcription
    processor.transcription_queue = asyncio.Queue()
    processor.translation_queue = None
    processor.translation = None
    processor.translate_on_complete = False
    processor._pending_translation_tokens = []
    processor.diarization_queue = None
    processor.metrics = SessionMetrics()
    processor.state = State()
    processor.lock = asyncio.Lock()
    processor.sample_rate = 16_000
    processor.beg_loop = time()
    processor.sep = transcription.sep
    processor.is_stopping = False
    processor._any_asr_output = False
    processor._silent_backend_warned = False
    processor.event_tap = EventTap()  # no-op sink; emission must not fail
    processor._last_asr_prov = ''
    processor.processing_error = None
    processor._prune_state_tokens = lambda: None
    return processor


async def _drive(processor, items):
    for item in items:
        await processor.transcription_queue.put(item)
    await processor.transcription_queue.put(SENTINEL)
    await processor.transcription_processor()


@pytest.mark.parametrize("size", ["0.6b", "1.7b"])
def test_catalog_pull_and_run_select_the_same_qwen_weights(size):
    from whisperlivekit.asr_mlx_qwen3 import _resolve_model_id
    from whisperlivekit.cli import MODEL_CATALOG, _resolve_pull_target, _resolve_run_spec

    backend = "mlx-qwen3-asr"
    spec = f"{backend}:{size}"
    assert any(row["name"] == spec for row in MODEL_CATALOG)
    assert _resolve_run_spec(spec) == (backend, size)
    [(family, repo, _)] = _resolve_pull_target(spec)
    assert family == backend
    assert repo == _resolve_model_id(size, None)
    if size == "0.6b":
        assert _resolve_pull_target(backend) == _resolve_pull_target(spec)
