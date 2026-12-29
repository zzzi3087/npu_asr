"""Unit checks for v0.3.20 English syntax guards, prosody scoping,
two-tier acoustic context retention, and bounded tail-window reboundary.
"""
import os
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from boundary_scoring import choose_word_boundary
from segmentation import SentenceAssembler, Word
from tail_reboundary import plan_tail_revision
from text_rules import (
    find_unpunctuated_english_split,
    incomplete_english_clause,
    is_english_predicate_continuation,
    suspicious_terminal,
)


def test_english_syntax_guards():
    # Dangling bare subject NP waiting for a main predicate.
    assert incomplete_english_clause('So the reason we actually decided to postpone the launch', 'English')
    assert incomplete_english_clause('The problem that we ran into during testing', 'English')
    assert incomplete_english_clause('What we really need for this release', 'English')
    # Legitimate complete English sentences must NOT be flagged.
    assert not incomplete_english_clause('The reason is simple.', 'English')
    assert not incomplete_english_clause('So the reason we delayed it is clear.', 'English')
    assert not incomplete_english_clause('What we really need is a better plan.', 'English')
    assert not incomplete_english_clause('Yes.', 'English')
    assert not incomplete_english_clause('I think we should ship it tomorrow.', 'English')
    # Predicate continuation on the right side.
    assert is_english_predicate_continuation("is that the testing wasn't finished yet", 'English')
    assert is_english_predicate_continuation('was actually caused by a driver bug.', 'English')
    assert is_english_predicate_continuation('Is that the testing failed.', 'English')
    assert not is_english_predicate_continuation('Is it ready?', 'English')
    assert not is_english_predicate_continuation('Next week we will revisit the schedule.', 'English')
    # Suspicious decoder-inserted period at thinking pause.
    assert suspicious_terminal(
        'So the reason we actually decided to postpone the launch.',
        "is that the testing wasn't finished yet",
        'English',
    )
    assert not suspicious_terminal(
        'We decided to postpone the launch.',
        'Next week we will revisit the schedule.',
        'English',
    )


def test_unpunctuated_english_split():
    s = "is that the testing wasn't finished yet Next week we will revisit the schedule"
    found = find_unpunctuated_english_split(s)
    assert found is not None, s
    cut, conf = found
    assert conf >= 0.74
    assert s[:cut].strip() == "is that the testing wasn't finished yet"
    assert s[cut:].strip() == 'Next week we will revisit the schedule'

    # Even without capitalization on "next week".
    s_low = "is that the testing wasn't finished yet next week we will revisit the schedule"
    found_low = find_unpunctuated_english_split(s_low)
    assert found_low is not None, s_low
    assert s_low[found_low[0]:].strip().startswith('next week')

    # Single coherent sentence must NOT be split.
    assert find_unpunctuated_english_split('we decided to postpone the launch because testing was incomplete') is None


def test_prosody_not_broadcast_to_unrelated_earlier_breath():
    # Prosody autocorrelation was removed in v1.0.0; verify choose_word_boundary
    # still cleanly picks the later strong pause over an earlier short breath.
    words = [
        Word(w, i * 0.4)
        for i, w in enumerate((
            'the team checked every single metric today '
            'and everyone reviewed all remaining issues carefully '
            'then we prepared a short summary note for tomorrow'
        ).split())
    ]
    pauses = [(2.50, 2.75), (5.30, 5.75)]
    choice = choose_word_boundary(words, 'English', mode='balanced', pauses=pauses, hard=False)
    assert choice is not None and choice[0] >= 12, choice


def test_suspicious_period_not_committed_immediately():
    asm = SentenceAssembler('balanced', language='English')
    first = [
        (w, i * 0.3)
        for i, w in enumerate('So the reason we actually decided to postpone the launch.'.split())
    ]
    second = [
        (w, 3.8 + i * 0.3)
        for i, w in enumerate("is that the testing wasn't finished yet.".split())
    ]
    hyp = first + second
    # Even with acoustic_end=True, suspicious period before "is that..." must not split S1_a.
    out = asm.update(first + second[:3], hyp, now=4.8, acoustic_end=True)
    assert not any(ev['text'].endswith('launch.') for ev in out), out


def test_tail_reboundary_shift_merge_and_limits():
    # 1. Classic Shift Boundary: [S1_a] + [S1_b + S2] -> [S1_a + S1_b] + [S2]
    rows = [
        {
            'id': 'r1', 'start_ms': 0, 'end_ms': 3000, 'revision': 0,
            'en': 'So the reason we actually decided to postpone the launch.',
        },
        {
            'id': 'r2', 'start_ms': 3800, 'end_ms': 7600, 'revision': 0,
            'en': "is that the testing wasn't finished yet Next week we will revisit the schedule.",
        },
    ]
    act = plan_tail_revision(rows, language='English')
    assert act is not None and act['kind'] == 'shift', act
    assert act['new_texts'][0] == "So the reason we actually decided to postpone the launch is that the testing wasn't finished yet"
    assert act['new_texts'][1] == 'Next week we will revisit the schedule.'
    assert act['timings'][0][1] == act['timings'][1][0]

    # 2. Merge when right contains only S1_b.
    rows_merge = [
        {'id': 'm1', 'start_ms': 0, 'end_ms': 3000, 'revision': 0,
         'en': 'So the reason we actually decided to postpone the launch'},
        {'id': 'm2', 'start_ms': 3800, 'end_ms': 6000, 'revision': 0,
         'en': "is that the testing wasn't finished yet."},
    ]
    act_m = plan_tail_revision(rows_merge, language='English')
    assert act_m is not None and act_m['kind'] == 'merge', act_m
    assert "postpone the launch is that the testing" in act_m['new_texts'][0]

    # 3. Respects max_revisions, max_age_ms, and pinned rows.
    rows_capped = [dict(r, revision=2) for r in rows]
    assert plan_tail_revision(rows_capped, language='English', max_revisions=2) is None
    rows_old = [dict(rows[0], end_ms=1000), dict(rows[1], start_ms=20000, end_ms=23000)]
    assert plan_tail_revision(rows_old, language='English', max_age_ms=15000) is None
    rows_pinned = [dict(rows[0], pinned=True), rows[1]]
    assert plan_tail_revision(rows_pinned, language='English') is None

    # 4. SQLite apply_tail_revision roundtrip for both merge & shift.
    tmp = tempfile.TemporaryDirectory(prefix='captions-tail-rev-')
    try:
        os.environ['PARAKEET_DATA_DIR'] = tmp.name
        for name, attrs in (
            ('theme', {'DEFAULT_COLORS': {}, 'migrate_colors': lambda x: x,
                       'normalize_colors': lambda x: x, 'normalize_theme': lambda x=None: {}}),
            ('typography', {'default_typography': lambda: {}, 'normalize_typography': lambda x=None, strict=False: {}}),
            ('audio_gain', {'DEFAULT_AGC': {}, 'normalize_agc': lambda x=None, strict=False: {}}),
            ('domain_bias', {'default_domain_bias': lambda: {}, 'normalize_domain_bias': lambda x=None, strict=False: {}}),
            ('desktop_caption_config', {'default_desktop_captions': lambda: {}, 'normalize_desktop_captions': lambda x=None, strict=False: {}}),
            ('audio_sources', {'normalize_audio_source': lambda x=None, strict=False, legacy='': {}}),
            ('caption_visibility', {'caption_visibility': lambda x=None: (True, True)}),
            ('progressive_captions', {'preview_limit': lambda x=2: 2, 'preview_interval': lambda x=1.: 1.}),
        ):
            if name not in sys.modules:
                mod = types.ModuleType(name)
                for k, v in attrs.items():
                    setattr(mod, k, v)
                sys.modules[name] = mod
        from storage import History
        h = History(Path(tmp.name) / 'test.sqlite3')
        sid = h.create_session('tail-test', {'name': 'p', 'model': 'm'})
        id1 = h.add(sid, rows[0]['en'], 0, 3000, 'done', False)
        id2 = h.add(sid, rows[1]['en'], 3800, 7600, 'queued', False)
        shift_act = plan_tail_revision(h.rows(sid), language='English')
        assert shift_act and shift_act['kind'] == 'shift'
        updated = h.apply_tail_revision(sid, shift_act)
        assert len(updated) == 2 and all(rev == 1 for _, rev in updated)
        after = h.rows(sid)
        assert len(after) == 2
        assert after[0]['en'] == shift_act['new_texts'][0]
        assert after[1]['en'] == shift_act['new_texts'][1]
        assert after[0]['revision'] == 1 and after[1]['revision'] == 1

        # Merge roundtrip
        m1 = h.add(sid, rows_merge[0]['en'], 10000, 13000, 'done', False)
        m2 = h.add(sid, rows_merge[1]['en'], 13800, 16000, 'queued', False)
        merge_act = plan_tail_revision(h.rows(sid), language='English')
        assert merge_act and merge_act['kind'] == 'merge' and merge_act['row_ids'] == [m1, m2]
        m_upd = h.apply_tail_revision(sid, merge_act)
        assert m_upd == [(m1, 1)]
        final_rows = h.rows(sid)
        assert len(final_rows) == 3 and final_rows[-1]['id'] == m1
        assert final_rows[-1]['revision'] == 1
        # Atomic multi-row replace (used by optional NPU punctuate-all engine)
        rep_act = {
            'kind': 'replace',
            'row_ids': [id1, id2],
            'new_texts': ['First complete sentence.'],
            'timings': [(0, 7600)],
            'uncertain': [False],
        }
        r_upd = h.apply_tail_revision(sid, rep_act)
        assert r_upd == [(id1, 2)]
        rep_rows = h.rows(sid)
        assert len(rep_rows) == 2 and rep_rows[0]['en'] == 'First complete sentence.'
        assert rep_rows[0]['revision'] == 2 and rep_rows[0]['seq'] == 1 and rep_rows[1]['seq'] == 2

        # Atomic 2 -> 3 and 3 -> 2 replace (used by plan_npu_tail_revision max_back=2)
        exp_act = {
            'kind': 'replace',
            'row_ids': [id1, m1],
            'new_texts': ['One sentence.', 'Two sentence.', 'Three sentence.'],
            'timings': [(0, 2000), (2000, 4000), (4000, 6000)],
            'uncertain': [False, False, False],
        }
        e_upd = h.apply_tail_revision(sid, exp_act)
        assert len(e_upd) == 3
        exp_rows = h.rows(sid)
        assert len(exp_rows) == 3 and [r['seq'] for r in exp_rows] == [1, 2, 3]
        col_act = {
            'kind': 'replace',
            'row_ids': [r['id'] for r in exp_rows],
            'new_texts': ['Combined first and second.', 'Third sentence.'],
            'timings': [(0, 4000), (4000, 6000)],
            'uncertain': [False, False],
        }
        c_upd = h.apply_tail_revision(sid, col_act)
        assert len(c_upd) == 2
        col_rows = h.rows(sid)
        assert [r['en'] for r in col_rows] == ['Combined first and second.', 'Third sentence.']
        assert [r['seq'] for r in col_rows] == [1, 2]
        h.db.close()
    finally:
        tmp.cleanup()


def main():
    test_english_syntax_guards()
    test_unpunctuated_english_split()
    test_prosody_not_broadcast_to_unrelated_earlier_breath()
    test_suspicious_period_not_committed_immediately()
    test_tail_reboundary_shift_merge_and_limits()
    print('{"ok": true, "english_syntax_guards": true, "unpunctuated_split": true, '
          '"prosody_scoping": true, "suspicious_period_guard": true, "tail_reboundary_sqlite": true}')


if __name__ == '__main__':
    main()
