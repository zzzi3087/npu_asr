"""Unit checks for upgraded segmentation rules, scoring, and re-segmentation.

Pure Python standard library only; runs offline without Qt, NumPy, OpenVINO,
microphone, or network access.
"""
import json
import math
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from boundary_scoring import (align_words, choose_clause_cut, pause_score,
    score_boundary)
from final_delivery import forced_delivery
from resegmentation import can_merge, merge_groups, plan_resegment, split_long_row
from segmentation import SentenceAssembler, TextAssembler, Word
from text_rules import (complete_text, rule_language, sentence_boundary,
    sentence_spans, terminal, unit_count)


def words(text, start=0., step=.2):
    return [(w, start + i * step) for i, w in enumerate(text.split())]


def test_abbreviations_and_list_markers():
    # Without right context, U.S./etc. still stay non-terminal.
    for value in ('Dr.', 'Eq.', 'Fig.', 'U.S.', 'etc.', 'Ph.D.', 'a.m.', '3.14'):
        assert not terminal(value), value
    # With a clear independent sentence start, sentence-closing abbreviations split.
    for text, expected in (
        ('We moved to the U.S. Then we started the experiment.', 2),
        ('The lab tracks mass, charge, etc. We repeat the calibration tomorrow.', 2),
        ('She earned her Ph.D. It took four years to finish.', 2),
        ('We arrived at 9 a.m. The detector was already warm.', 2),
        ('The U.S. economy improved steadily. We observed the trend.', 2),
        ('1. First item in the protocol. We begin carefully.', 2),
        ('2. Second calibration run. Results stay consistent.', 2),
    ):
        spans = list(sentence_spans(text, 'English'))
        assert len(spans) == expected, (text, spans)
        assert ''.join(text[lo:hi] for lo, hi in spans) == text
    assert not sentence_boundary('1.', 'First item.', 'English')
    assert not sentence_boundary('2.', 'Calibration.', 'English')
    # Regression guards from real lecture audit:
    assert score_boundary(
        'what they found was they looked at the number of',
        'photons that they had in there',
        'English', mode='balanced', pause_s=2.5,
    ).score == float('-inf')
    assert complete_text('What are we looking at?', 'English')
    assert complete_text('This is what the result is.', 'English')
    assert not complete_text('what we are looking at', 'English')
    assert not complete_text("between this electron and this quark and it's", 'English')
    assert score_boundary(
        'We want to set', 'this equal to zero', 'English', mode='balanced', pause_s=0.8,
    ).score == float('-inf')
    # Comma-less "because..." utterance must still avoid cutting after "and it's".
    fd_fix = forced_delivery(
        "because this is going to tell us about the structure of the the the it's going to tell us about what is the interaction that we have between this electron and this quark and it's going to tell us about",
        'English', 35,
    )
    assert fd_fix and fd_fix.text.endswith('quark') and fd_fix.tail.startswith("and it's"), fd_fix


def test_cjk_and_multilingual_rules():
    assert unit_count('测量已经完成') == 6
    assert unit_count('我们使用English继续观察') == 9
    assert unit_count('alpha beta gamma') == 3
    for ok in ('好的。', '是的。', '不是。', '可以的。', '我在。', '没问题。'):
        assert complete_text(ok, 'Chinese'), ok
    for bad in ('这是因为。', '粒子能量大约。', '测量结果是。', '我们测量了和。'):
        assert not complete_text(bad, 'Chinese'), bad
    assert rule_language('측정이 끝났습니다.', 'auto') == 'Korean'
    assert not complete_text('측정이 끝났지만 그리고', 'Korean')
    assert complete_text('측정이 끝났습니다.', 'Korean')
    assert not complete_text('実験の準備は', 'Japanese')
    assert not complete_text('センサーを調整して', 'Japanese')
    assert complete_text('実験の準備が完了しました。', 'Japanese')


def test_monotonic_word_alignment_for_repeats():
    pending = [
        Word('many', 0.2),
        Word('many', 0.45),
        Word('many', 0.7),
        Word('small', 0.9),
    ]
    # Simulate slight timestamp drift across windows.
    hyp = [('takes', 0.0), ('many', 0.28), ('many', 0.52), ('many', 0.76), ('small', 0.95)]
    aligned = align_words(pending, hyp, max_shift=0.5)
    assert aligned == [1, 2, 3, 4], aligned
    # Ensure SentenceAssembler tracks repeat words monotonically without swap.
    asm = SentenceAssembler('balanced', language='English')
    first = [('takes', 0.0), ('many', 0.2), ('many', 0.45), ('many', 0.7)]
    asm.update(first, first, 1.0)
    second = [('takes', 0.0), ('many', 0.28), ('many', 0.52), ('many', 0.76), ('small', 0.95)]
    asm.update([('small', 0.95)], second, 1.2)
    assert asm._hyp_positions == [0, 1, 2, 3, 4], asm._hyp_positions


def test_pause_curve_and_prosody_hint():
    assert pause_score(0.0) == 0.0
    assert 0.0 < pause_score(0.18) < pause_score(0.35) < pause_score(0.7) < pause_score(1.5)


def test_boundary_scoring_and_clause_balance():
    # Hard grammar guards always block.
    assert score_boundary('The value is', 'ready.', 'English').score == float('-inf')
    assert score_boundary('We opened (test', 'more words.', 'English').score == float('-inf')
    assert score_boundary('The mass is 125', 'GeV today.', 'English').score == float('-inf')
    # Balanced clause beats tiny 2-word opener and respects punctuation strength.
    long_text = (
        'Well, the detector measures many different particles during the entire experiment; '
        'however the scientists compare these observations carefully against independent predictions'
    )
    cut = choose_clause_cut(long_text, 'English', mode='balanced')
    assert cut is not None
    left = long_text[:cut[0]].strip()
    assert left.endswith('experiment;') and len(left.split()) >= 10, left
    # Short breath pause (0.20 s) is now visible in SentenceAssembler.
    asm = SentenceAssembler('balanced', language='English', soft_chunks=True)
    text = (
        'The detector measures many different particles across all selected channels '
        'and the analysis team verifies every single calibration curve carefully before '
        'reporting the final measurement value'
    )
    h = words(text, start=0.0, step=0.4)
    # Place a 0.25 s breath right after "channels" (index 9).
    pauses = [(h[9][1] + 0.15, h[9][1] + 0.40)]
    events = asm.update(h, h, now=12.0, pauses=pauses)
    assert events and events[0]['boundary_reason'] == 'clause', events


def test_text_assembler_long_stream_and_window_tail():
    # Long unpunctuated English stream splits at a clause boundary instead of
    # buffering 2,400 characters into one unreadable cue.
    asm = TextAssembler('balanced')
    chunk = (
        'the detector measures many different particles across the beam line during each run, '
        'however the team compares every channel carefully against the theoretical model, '
        'and they check the background stability across the whole calibration sequence, '
        'while monitoring temperature drift and power supply noise inside the experimental hall, '
        'so the final dataset stays clean enough for publication without re-running the whole scan'
    )
    events = asm.update(chunk, 0.0, 25.0, now=25.0, idle=0.0, language='English')
    assert events, 'Expected soft clause cut before 2400 chars'
    assert all(len(e['text']) < 350 for e in events), [len(e['text']) for e in events]
    assert ' '.join(e['text'] for e in events + ([{'text': asm.text}] if asm.text else [])) == chunk
    # Window tail must not strip a legitimate abbreviation dot like U.S.
    asm2 = TextAssembler('balanced')
    assert not asm2.update('We moved to the U.S.', 0.0, 12.0, now=12.0, window_limit=True, language='English')
    out = asm2.update('Then we started measuring.', 12.0, 15.0, now=16.0, idle=1.5, language='English')
    assert len(out) == 2 and out[0]['text'] == 'We moved to the U.S.', out


def test_forced_delivery_clause_marks_and_tiny_prefix():
    # Semicolon/colon/dash preferred over tiny standalone comma opener ("Well,").
    text = (
        'Well, the detector measures particles continuously across the whole run; '
        'however the team still calibrates the baseline every hour'
    )
    part = forced_delivery(text, 'English', word_limit=20)
    assert part is not None and part.kind == 'comma' and part.text.endswith(';'), part
    assert 'Well,' in part.text and 'calibrates' in part.tail
    # Tiny "Well," alone must not become a forced caption when budget is normal.
    no_semi = 'Well, the detector measures particles continuously across every selected channel'
    part2 = forced_delivery(no_semi, 'English', word_limit=12)
    assert part2 is not None and part2.text != 'Well,', part2
    # Chinese short clause before comma is still allowed (not penalized as 1 dense token).
    zh = '我们先校准探测器，然后再开始第二轮长时数据采集和误差分析。'
    part3 = forced_delivery(zh, 'Chinese', word_limit=35)
    assert part3 is not None and part3.kind == 'sentence'


def test_resegmentation_gap_lowercase_split_and_backup():
    # Conjunction lowercase still merges even without gap info.
    assert can_merge('But the sloth takes a few large slow steps.', 'and the arm takes many many many')
    # Long silence blocks merging a complete sentence with a dropped-case next sentence.
    assert not can_merge('The measurement is complete.', 'the next run begins now.', gap_ms=2000)
    # Tight continuous timing still merges dropped-case continuation.
    assert can_merge('The measurement is complete.', 'the next run begins now.', gap_ms=200)
    # Oversized single row splits into balanced cues.
    long_row = {
        'id': 'r-long',
        'start_ms': 0,
        'end_ms': 24000,
        'en': (
            'The detector collects thousands of events during the first calibration scan; '
            'however the engineers pause to verify the timing offsets across all front-end boards, '
            'and the analysis software compares every spectrum against the simulated baseline curve '
            'before the team commits to the final production run for the summer conference paper.'
        ),
    }
    parts = split_long_row(long_row, 'English', max_units=25)
    assert len(parts) >= 2, parts
    assert parts[0]['start_ms'] == 0 and parts[-1]['end_ms'] == 24000
    assert all(parts[i]['end_ms'] <= parts[i + 1]['start_ms'] for i in range(len(parts) - 1))

    # Full plan + SQLite apply_resegment + restore_backup roundtrip (stdlib only).
    tmp = tempfile.TemporaryDirectory(prefix='captions-seg-backup-')
    try:
        os.environ['PARAKEET_DATA_DIR'] = tmp.name
        # Stub optional UI/runtime deps only if storage imports them.
        import types
        for name, attrs in (
            ('theme', {'DEFAULT_COLORS': {}, 'migrate_colors': lambda x: x,
                       'normalize_colors': lambda x: x, 'normalize_theme': lambda x=None: {}}),
            ('typography', {'default_typography': lambda: {}, 'normalize_typography': lambda x: x}),
            ('audio_gain', {'DEFAULT_AGC': {}, 'normalize_agc': lambda x: x}),
            ('domain_bias', {'default_domain_bias': lambda: {}, 'normalize_domain_bias': lambda x: x}),
            ('desktop_caption_config', {'default_desktop_captions': lambda: {},
                                        'normalize_desktop_captions': lambda x: x}),
            ('audio_sources', {'normalize_audio_source': lambda x=None, legacy='': {}}),
            ('caption_visibility', {'caption_visibility': lambda s: (True, True)}),
            ('languages', {'supported_language': lambda m, l: True,
                           'source_language_for_model': lambda m, l: 'auto'}),
        ):
            if name not in sys.modules:
                mod = types.ModuleType(name)
                for k, v in attrs.items():
                    setattr(mod, k, v)
                sys.modules[name] = mod
        from storage import History
        history = History(Path(tmp.name) / 'history.sqlite3')
        try:
            sid = history.create_session('Seg test', {'name': 'p', 'model': 'm'})
            r1 = history.add(sid, 'While they intrinsically have', 0, 900, 'done')
            r2 = history.add(sid, 'the same velocity.', 950, 1800, 'done')
            r3 = history.add(sid, long_row['en'], 3000, 27000, 'done')
            r4 = history.add(sid, 'The final check passed.', 28000, 29000, 'done')
            history.update(r1, 'done', '虽然它们本身具有')
            history.update(r2, 'done', '相同的速度。')
            history.update(r3, 'done', '长句原译文')
            history.update(r4, 'done', '最终检查通过。')
            history.finish(sid)

            rows = history.rows(sid)
            plan = plan_resegment(rows, 'English', max_units=25)
            assert len(plan['merges']) == 1 and len(plan['splits']) == 1, plan
            backup = history.apply_resegment(sid, plan)
            assert backup
            after = history.rows(sid)
            assert len(after) == 2 + len(plan['splits'][0]['parts']), len(after)
            assert [r['seq'] for r in after] == list(range(1, len(after) + 1))
            assert after[-1]['id'] == r4 and after[-1]['zh'] == '最终检查通过。'
            # Restore returns exact original 4 rows, seqs, and translations.
            latest = history.latest_backup(sid)
            assert latest and history.restore_backup(sid, latest['id'])
            restored = history.rows(sid)
            assert len(restored) == 4, len(restored)
            assert [r['id'] for r in restored] == [r1, r2, r3, r4]
            assert [r['seq'] for r in restored] == [1, 2, 3, 4]
            assert restored[1]['zh'] == '相同的速度。'
            assert restored[2]['zh'] == '长句原译文'
            assert restored[3]['zh'] == '最终检查通过。'
        finally:
            history.close()
    finally:
        tmp.cleanup()


if __name__ == '__main__':
    test_abbreviations_and_list_markers()
    test_cjk_and_multilingual_rules()
    test_monotonic_word_alignment_for_repeats()
    test_pause_curve_and_prosody_hint()
    test_boundary_scoring_and_clause_balance()
    test_text_assembler_long_stream_and_window_tail()
    test_forced_delivery_clause_marks_and_tiny_prefix()
    test_resegmentation_gap_lowercase_split_and_backup()
    print(json.dumps({
        'abbreviations_and_list_markers': True,
        'cjk_and_multilingual_rules': True,
        'monotonic_word_alignment': True,
        'pause_and_prosody_hint': True,
        'boundary_scoring_clause_balance': True,
        'text_assembler_long_stream': True,
        'forced_delivery_clause_marks': True,
        'resegment_merge_split_backup': True,
    }))
