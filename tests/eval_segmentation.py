"""Offline segmentation evaluation benchmark (pure Python stdlib, zero ML).

Measures boundary precision/recall/F1, premature cuts, missed cuts, short
fragment rate and oversized cue rate across synthetic multilingual scenarios.
Run directly to verify regression thresholds when tuning boundary weights.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from resegmentation import can_merge, merge_groups, plan_resegment
from segmentation import SentenceAssembler, TextAssembler
from text_rules import is_cjk_text, sentence_spans, unit_count

# Each case lists expected complete cues in order. Joining them reproduces the
# test input; boundary offsets are computed against normalized text without
# trailing/leading whitespace.
BENCHMARK_CASES = [
    ('en_tech_abbrev', 'English', [
        'Dr. Green measured 3.14 GeV at the lab.',
        'We moved to the U.S.',
        'Then we repeated the experiment.',
        'The team tracks voltage, current, etc.',
        'We verify Eq. (2) next.',
    ]),
    ('en_list_and_explanation', 'English', [
        '1. First calibrate the sensor.',
        'Should we publish this?',
        'You know.',
    ]),
    ('en_spoken_because', 'English', [
        'because the noise floor is low.',
        'And the signal stays clear.',
    ]),
    ('en_negatives', 'English', [
        'We visit the National. Research Laboratory.',
        'The measured energy is approximately. One hundred GeV.',
        'We measured the response. With care.',
    ]),
    ('zh_meeting', 'Chinese', [
        '第一轮测量已经结束。',
        '好的。',
        '接下来检查探测器。',
        '这是因为。探测器还需要校准。',
    ]),
    ('zh_en_mixed', 'auto', [
        '我们使用English继续观察。',
        '粒子能量约为 125 GeV。',
        '然后开始第二轮实验。',
    ]),
    ('de_subordinate', 'German', [
        'Die Messung zeigt, dass die Probe stabil ist.',
        'Wir verwenden z.B. einen Sensor.',
        'Danach messen wir erneut.',
    ]),
    ('fr_es', 'auto', [
        'La mesure est terminée.',
        'Nous continuons demain.',
    ]),
    ('ja_ko', 'auto', [
        '測定が終わりました。',
        '次の実験を始めます。',
    ]),
    ('ko_basic', 'Korean', [
        '측정이 끝났습니다.',
        '다음 실험을 시작합니다.',
    ]),
]


def _boundary_offsets(chunks):
    """Return character offsets of internal boundaries after collapsing spaces."""
    joined = ''
    offsets = set()
    for idx, chunk in enumerate(chunks):
        compact = ''.join(chunk.split())
        joined += compact
        if idx < len(chunks) - 1:
            offsets.add(len(joined))
    return offsets, joined


def evaluate_sentence_spans():
    tp = fp = fn = 0
    short_fragments = oversized = total_cues = total_units = 0
    details = []
    for name, language, expected in BENCHMARK_CASES:
        sep = '' if language in ('Chinese', 'Japanese') else ' '
        text = sep.join(expected)
        predicted = [text[lo:hi].strip() for lo, hi in sentence_spans(text, language) if text[lo:hi].strip()]
        gold_bounds, gold_compact = _boundary_offsets(expected)
        pred_bounds, pred_compact = _boundary_offsets(predicted)
        assert gold_compact == pred_compact, (name, gold_compact, pred_compact)
        case_tp = len(gold_bounds & pred_bounds)
        case_fp = len(pred_bounds - gold_bounds)
        case_fn = len(gold_bounds - pred_bounds)
        tp += case_tp; fp += case_fp; fn += case_fn
        for cue in predicted:
            u = unit_count(cue)
            cjk = is_cjk_text(cue)
            total_cues += 1
            total_units += u
            # Exclude intentional 1-word replies like "好的。" from fragment count.
            if u < (3 if not cjk else 2):
                short_fragments += 1
            if u > (45 if not cjk else 80):
                oversized += 1
        if case_fp or case_fn:
            details.append({'case': name, 'fp': case_fp, 'fn': case_fn, 'predicted': predicted})
    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 1.0
    return {
        'precision': round(precision, 4),
        'recall': round(recall, 4),
        'f1': round(f1, 4),
        'premature_cut_rate': round(fp / max(1, tp + fp), 4),
        'missed_cut_rate': round(fn / max(1, tp + fn), 4),
        'short_fragment_rate': round(short_fragments / max(1, total_cues), 4),
        'oversized_rate': round(oversized / max(1, total_cues), 4),
        'avg_units_per_cue': round(total_units / max(1, total_cues), 2),
        'mismatches': details,
    }


def evaluate_streaming_and_resegment():
    # Repeated words in sliding hypotheses must stay aligned.
    asm = SentenceAssembler('balanced', language='English')
    h1 = [(w, i * 0.2) for i, w in enumerate('it takes many many many small steps.'.split())]
    asm.update(h1, h1, 2.0)
    h2 = [(w, 0.05 + i * 0.22) for i, w in enumerate('it takes many many many small steps. We continue.'.split())]
    events = asm.update(h2[7:], h2, 3.0)
    repeat_ok = len(events) == 1 and events[0]['text'].endswith('small steps.')

    # Long unpunctuated TextAssembler stream should emit readable chunks.
    tasm = TextAssembler('balanced')
    long_stream = (
        'the detector measures many different particles across the beam line during each run, '
        'however the team compares every channel carefully against the theoretical model, '
        'and they check the background stability across the whole calibration sequence, '
        'while monitoring temperature drift and power supply noise inside the experimental hall, '
        'so the final dataset stays clean enough for publication without re-running the whole scan'
    )
    t_events = tasm.update(long_stream, 0.0, 25.0, now=25.0, language='English')
    long_max_chars = max(len(e['text']) for e in t_events) if t_events else len(tasm.text)

    # Resegmentation: gap blocks false merge; oversized row splits.
    rows = [
        {'id': 'a', 'start_ms': 0, 'end_ms': 1000, 'en': 'The measurement is complete.'},
        {'id': 'b', 'start_ms': 3000, 'end_ms': 4000, 'en': 'the next run begins.'},
        {'id': 'c', 'start_ms': 5000, 'end_ms': 25000, 'en': (
            'The detector collects thousands of events during the first scan; '
            'however the engineers pause to verify timing offsets across all front-end boards, '
            'and the software compares every spectrum against the simulated baseline curve '
            'before the team commits to the final production run for the conference paper.'
        )},
    ]
    plan = plan_resegment(rows, 'English', max_units=25)
    return {
        'repeat_alignment_ok': repeat_ok,
        'text_long_stream_max_chars': long_max_chars,
        'text_long_stream_emitted': len(t_events),
        'resegment_merges': len(plan['merges']),
        'resegment_splits': len(plan['splits']),
        'gap_blocks_lowercase_merge': not can_merge(rows[0]['en'], rows[1]['en'], gap_ms=2000),
    }


def main():
    spans = evaluate_sentence_spans()
    stream = evaluate_streaming_and_resegment()
    report = {'spans': spans, 'streaming_and_resegment': stream}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    assert spans['f1'] >= 0.90, report
    assert stream['repeat_alignment_ok'], report
    assert stream['text_long_stream_emitted'] >= 1 and stream['text_long_stream_max_chars'] < 350, report
    assert stream['resegment_merges'] == 0 and stream['resegment_splits'] == 1, report
    assert stream['gap_blocks_lowercase_merge'], report


if __name__ == '__main__':
    main()
