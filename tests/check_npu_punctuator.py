"""Checks for optional Intel NPU punctuate-all-fp16 integration."""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))


def test_unit_guards_and_fallback():
    tmp = tempfile.TemporaryDirectory(prefix='captions-npu-punct-')
    try:
        os.environ['PARAKEET_DATA_DIR'] = tmp.name
        import npu_punctuator as npu_mod

        assert npu_mod._is_known_abbrev('Dr.')
        assert npu_mod._is_known_abbrev('Mr.')
        assert npu_mod._is_known_abbrev('Fig.')
        assert npu_mod._is_known_abbrev('Eq.')
        assert npu_mod._is_known_abbrev('vs.')
        assert npu_mod._is_known_abbrev('U.S.')
        assert npu_mod._is_known_abbrev('e.g.')
        assert not npu_mod._is_known_abbrev('today.')

        assert npu_mod._guard_allows_split(
            ['We', 'finished', 'the', 'report'],
            ['Next', 'week', 'we', 'will', 'review', 'it.'],
            'English',
        )
        assert not npu_mod._guard_allows_split(
            ['So', 'the', 'reason', 'we', 'delayed'],
            ['is', 'that', 'tests', 'failed.'],
            'English',
        )

        # Fake punctuator predicting clean sentence end inside 2 rows -> replace action
        class FakePunct:
            def predict(self, words):
                out = []
                for w in words:
                    if w.lower().startswith('today'):
                        out.append(('today.', True))
                    elif w.lower().startswith('tomorrow'):
                        out.append(('tomorrow.', True))
                    else:
                        out.append((w, False))
                return out

        rows = [
            {'id': 'a', 'start_ms': 0, 'end_ms': 2500, 'revision': 0, 'en': 'We checked the system'},
            {'id': 'b', 'start_ms': 2600, 'end_ms': 5500, 'revision': 0, 'en': 'today We deploy tomorrow'},
        ]
        act = npu_mod.plan_npu_tail_revision(rows, FakePunct(), language='English')
        assert act is not None and act['kind'] == 'replace', act
        assert act['new_texts'] == ['We checked the system today.', 'We deploy tomorrow.'], act

        # CJK rows skip the English-oriented punctuator cleanly.
        cjk_rows = [
            {'id': 'c1', 'start_ms': 0, 'end_ms': 2000, 'revision': 0, 'en': '今天天气很好'},
            {'id': 'c2', 'start_ms': 2100, 'end_ms': 4000, 'revision': 0, 'en': '我们去公园散步'},
        ]
        assert npu_mod.plan_npu_tail_revision(cjk_rows, FakePunct(), language='auto') is None

        # Missing explicit directory gracefully fails closed (no crash).
        missing = npu_mod.NPUPunctuator(directory=Path(tmp.name) / 'does-not-exist')
        assert not missing._ensure_loaded()
        assert missing.predict(['Hello', 'world']) is None
        assert npu_mod.plan_npu_tail_revision(rows, missing, language='English') is None

        # Acoustic pause-aware thresholds stay strict in continuous speech and relax only at real pauses.
        assert npu_mod._pause_adjusted_threshold(0, 0.58) == 0.58
        assert npu_mod._pause_adjusted_threshold(799, 0.58) == 0.58
        assert npu_mod._pause_adjusted_threshold(1000, 0.58) == 0.44
        assert npu_mod._pause_adjusted_threshold(2000, 0.58) == 0.35
        assert npu_mod._pause_adjusted_threshold(2600, 0.58) == 0.28
        # Verify _decode_probs splits at >=1.2s pause even when ',' slightly edges out '.'
        import numpy as np
        dec = npu_mod.NPUPunctuator(directory=Path(tmp.name) / 'does-not-exist')
        dec._id2label = {0: '0', 1: '.', 2: ',', 3: '?', 4: '-', 5: ':'}
        probs = np.array([[0.99, 0.0, 0.0, 0.0, 0.0, 0.0], [0.05, 0.45, 0.50, 0.0, 0.0, 0.0]], dtype=np.float32)
        assert dec._decode_probs(['hello', 'okay'], probs, threshold=0.58, pauses_after=[0, 0])[1][1] is False
        assert dec._decode_probs(['hello', 'okay'], probs, threshold=0.58, pauses_after=[0, 1200])[1][1] is True

        # Sentence-final demonstratives after gerunds and colloquial "Might be" openers must split cleanly.
        assert npu_mod._guard_allows_split(
            ['Many', 'advantages', 'to', 'doing', 'this.'],
            ['This', 'is', 'a', 'type', 'that', 'is', 'used', 'often.'],
            'English',
        )
        assert npu_mod._guard_allows_split(
            ['In', 'this', 'pottery', 'pool.'],
            ['Might', 'be', 'we', 'have', 'more', 'current.'],
            'English',
        )
        # _asr_break_flags marks non-abbrev terminals & capitalized clause openers, not proper nouns.
        flags = npu_mod._asr_break_flags(['Dr.', 'Smith', 'said', 'done.', 'And', 'next', 'Dirac', 'left'])
        assert flags == [False, False, False, True, False, False, False, False], flags
    finally:
        tmp.cleanup()


def test_real_npu_if_present(model_dir: Path):
    import npu_punctuator as npu_mod

    p = npu_mod.NPUPunctuator(directory=model_dir, device='NPU')
    assert p._ensure_loaded(), p.last_error
    rows = [
        {'id': 'r1', 'start_ms': 0, 'end_ms': 2800, 'revision': 0,
         'en': 'So the reason we delayed the release'},
        {'id': 'r2', 'start_ms': 2900, 'end_ms': 6200, 'revision': 0,
         'en': 'is that Dr. Smith found a bug Next week we ship'},
    ]
    act = npu_mod.plan_npu_tail_revision(rows, p, language='English')
    assert act is not None, 'expected real NPU revision'
    joined = ' '.join(act['new_texts'])
    assert 'Dr.' in joined, f'abbreviation stripped: {joined}'
    # Overlong sequence (>128 subwords) must return None rather than truncating.
    assert p.predict(['extraordinary'] * 140) is None
    return {'exec_device': p.exec_device, 'new_texts': act['new_texts']}


def main():
    test_unit_guards_and_fallback()
    report = {'ok': True, 'unit_guards_and_fallback': True}
    if len(sys.argv) > 1:
        report['real_npu'] = test_real_npu_if_present(Path(sys.argv[1]))
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
