"""Deterministic multi-feature boundary scoring shared across segmenters.

Zero neural text models, zero I/O. Keeps display readability, clause balance,
continuous pause evidence and optional lightweight PCM prosody cues in one
place so SentenceAssembler, TextAssembler, final_delivery and resegmentation
share consistent boundary preferences.
"""
from dataclasses import dataclass
import math
import re

from text_rules import (CLAUSE_STARTERS, CLOSERS, CONTINUATIONS, DEPENDENT,
    END_MARKS, UNIT_RE, complete_text, independent_sentence_start,
    is_cjk_char, is_cjk_text, is_strong_abbreviation, joins_continuation,
    normalized, number_part, open_delimiters, plain, rule_language,
    sentence_boundary, unit_count, UNITS)

STRONG_CLAUSE_MARKS = frozenset((';', ':', '；', '：', '—', '–'))
SOFT_CLAUSE_MARKS = frozenset((',', '，', '、'))
ALL_CLAUSE_MARKS = STRONG_CLAUSE_MARKS | SOFT_CLAUSE_MARKS


@dataclass(frozen=True)
class BoundaryProfile:
    target_units: int
    cjk_target_units: int
    min_clause_units: int
    min_cjk_clause_units: int
    max_units: int
    max_cjk_units: int
    clause_threshold: float
    hard_threshold: float


PROFILES = {
    'balanced': BoundaryProfile(16, 26, 4, 6, 36, 60, 0.75, -0.8),
    'sentence': BoundaryProfile(22, 34, 6, 8, 48, 80, 0.95, -0.8),
    'fast': BoundaryProfile(11, 18, 3, 5, 24, 42, 0.55, -0.8),
    'record': BoundaryProfile(24, 40, 6, 10, 60, 100, 1.1, -0.8),
}


@dataclass(frozen=True)
class BoundaryScore:
    score: float
    kind: str
    reason: str
    components: dict


def profile_for(mode='balanced'):
    return PROFILES.get(mode, PROFILES['balanced'])


def pause_score(pause_s):
    """Smooth piecewise-linear pause evidence including 0.15-0.31 s breaths."""
    if not pause_s or pause_s <= 0:
        return 0.0
    if pause_s < 0.12:
        return 0.0
    if pause_s < 0.25:
        return 0.25 * (pause_s - 0.12) / 0.13
    if pause_s < 0.45:
        return 0.25 + 0.50 * (pause_s - 0.25) / 0.20
    if pause_s < 0.75:
        return 0.75 + 0.50 * (pause_s - 0.45) / 0.30
    return min(1.55, 1.25 + 0.30 * (pause_s - 0.75) / 0.50)


def best_pause_for_word(stamp, next_stamp, pauses):
    """Largest recorded silence falling between a word and its follower."""
    if not pauses:
        return 0.0
    return max((end - start for start, end in pauses
                if start >= stamp + 0.05 and end <= next_stamp + 0.18), default=0.0)


def align_words(words, hypothesis_words, max_shift=0.5):
    """Monotonic ordered alignment from pending words into a hypothesis.

    Unlike isolated nearest-neighbor lookup, advancing a cursor and checking
    immediate neighbors prevents repeated tokens ('many many many') from
    matching the wrong occurrence across sliding windows.
    """
    if not words or not hypothesis_words:
        return [None] * len(words)
    index = {}
    hyp_norm = []
    for pos, (text, stamp) in enumerate(hypothesis_words):
        key = normalized(text)
        hyp_norm.append((key, stamp))
        index.setdefault(key, []).append(pos)
    matches = []
    cursor = 0
    for idx, word in enumerate(words):
        key = normalized(word.text)
        candidates = index.get(key, ())
        best_pos = None
        best_cost = float('inf')
        prev_key = normalized(words[idx - 1].text) if idx > 0 else None
        next_key = normalized(words[idx + 1].text) if idx + 1 < len(words) else None
        for pos in candidates:
            if pos < cursor:
                continue
            dt = abs(hyp_norm[pos][1] - word.stamp)
            if dt > max_shift:
                continue
            cost = dt * 2.0
            # Small bonus when local neighbors match, disambiguating repeats.
            if prev_key is not None and pos > 0 and hyp_norm[pos - 1][0] == prev_key:
                cost -= 0.18
            if next_key is not None and pos + 1 < len(hyp_norm) and hyp_norm[pos + 1][0] == next_key:
                cost -= 0.18
            # Mildly favor the earliest consistent occurrence to preserve order.
            cost += (pos - cursor) * 0.015
            if cost < best_cost:
                best_cost = cost
                best_pos = pos
        matches.append(best_pos)
        if best_pos is not None:
            cursor = best_pos + 1
    return matches


def _rms(samples):
    n = len(samples)
    if not n:
        return 0.0
    if hasattr(samples, 'dtype'):
        return float(math.sqrt(float((samples * samples).mean())))
    return math.sqrt(sum(float(x) * float(x) for x in samples) / n)


def _estimate_f0_autocorr(frame, sr):
    """Lightweight pitch estimate (80-350 Hz) via normalized autocorrelation."""
    n = len(frame)
    min_lag = max(1, int(sr / 350))
    max_lag = min(n // 2, int(sr / 80))
    if max_lag <= min_lag:
        return None
    # Subsample by 2 for low CPU overhead (<100 us per long utterance check).
    step = 2
    sub = frame[::step]
    if hasattr(sub, 'tolist'):
        sub = sub.tolist()
    s_min = max(1, min_lag // step)
    s_max = min(len(sub) // 2, max_lag // step)
    if s_max <= s_min:
        return None
    zero = sum(float(x) * float(x) for x in sub)
    if zero < 1e-6 * len(sub):
        return None
    best_lag = 0
    best_corr = 0.0
    for lag in range(s_min, s_max + 1):
        num = 0.0
        for i in range(len(sub) - lag):
            num += float(sub[i]) * float(sub[i + lag])
        corr = num / zero
        if corr > best_corr:
            best_corr = corr
            best_lag = lag
    if best_corr < 0.42 or best_lag <= 0:
        return None
    return sr / (best_lag * step)


def prosody_hint(audio, start_s, end_s, sr=16000):
    """Return ``(energy_drop, pitch_fall)`` in ``[0, 1]`` near a candidate end.

    Best-effort pure numeric cue from already-captured PCM; returns ``(0, 0)``
    when audio is unavailable, short, or unvoiced. Never calls any ML model.
    """
    try:
        total = len(audio)
    except TypeError:
        return 0.0, 0.0
    if total < sr // 2 or end_s <= start_s:
        return 0.0, 0.0
    lo = max(0, min(total, int(start_s * sr)))
    hi = max(lo, min(total, int(end_s * sr)))
    if hi - lo < int(0.45 * sr):
        return 0.0, 0.0
    tail_len = min(int(0.18 * sr), (hi - lo) // 3)
    head_len = min(int(0.60 * sr), hi - lo - tail_len)
    if tail_len < int(0.06 * sr) or head_len < int(0.12 * sr):
        return 0.0, 0.0
    head = audio[hi - tail_len - head_len:hi - tail_len]
    tail = audio[hi - tail_len:hi]
    head_rms = _rms(head)
    tail_rms = _rms(tail)
    if not (math.isfinite(head_rms) and math.isfinite(tail_rms)) or head_rms < 1e-4:
        return 0.0, 0.0
    energy_drop = max(0.0, min(1.0, (head_rms - tail_rms) / head_rms))
    # Compare median-ish representative pitch of two voiced frames.
    frame_len = min(int(0.04 * sr), len(tail))
    if frame_len < 160:
        return energy_drop, 0.0
    head_f0s = []
    for offset in range(0, len(head) - frame_len + 1, max(frame_len, len(head) // 4)):
        f0 = _estimate_f0_autocorr(head[offset:offset + frame_len], sr)
        if f0 is not None:
            head_f0s.append(f0)
    tail_f0s = []
    for offset in range(0, len(tail) - frame_len + 1, max(frame_len // 2, len(tail) // 3)):
        f0 = _estimate_f0_autocorr(tail[offset:offset + frame_len], sr)
        if f0 is not None:
            tail_f0s.append(f0)
    pitch_fall = 0.0
    if head_f0s and tail_f0s:
        h_med = sorted(head_f0s)[len(head_f0s) // 2]
        t_med = sorted(tail_f0s)[len(tail_f0s) // 2]
        if h_med > 0:
            pitch_fall = max(0.0, min(1.0, (h_med - t_med) / h_med * 3.0))
    return energy_drop, pitch_fall


def _length_balance(left_units, right_units, total_units, prof, cjk):
    target = prof.cjk_target_units if cjk else prof.target_units
    min_u = prof.min_cjk_clause_units if cjk else prof.min_clause_units
    if left_units < min_u:
        return -1.4 * (min_u - left_units) / max(1, min_u)
    if right_units is not None and right_units < max(2, min_u - 1):
        return -0.75 * (max(2, min_u - 1) - right_units) / max(1, min_u)
    # Peak near target_units; gentle push as buffered speech grows beyond target.
    deviation = abs(left_units - target) / max(1, target)
    bonus = 0.45 * max(0.0, 1.0 - deviation)
    if total_units is not None and total_units > target * 1.4:
        if left_units >= target * 0.65:
            bonus += min(0.65, (total_units - target * 1.4) / max(1, target) * 0.4)
    return bonus


def _clause_mark(left):
    stripped = left.rstrip().rstrip(CLOSERS)
    if not stripped:
        return ''
    if stripped.endswith('——') or stripped.endswith('--'):
        return '—'
    return stripped[-1]


def score_boundary(left, right='', language='auto', mode='balanced',
                   pause_s=0.0, energy_drop=0.0, pitch_fall=0.0,
                   left_units=None, right_units=None, total_units=None,
                   stable_terminal=False, stable_context=False, agreed=False,
                   hard=False):
    """Score a candidate cut between ``left`` and ``right``."""
    left_s = (left or '').strip()
    right_s = (right or '').strip()
    if not left_s:
        return BoundaryScore(float('-inf'), 'invalid', 'empty', {})
    guards = rule_language((left_s + ' ' + right_s).strip(), language)
    cjk = is_cjk_text(left_s)
    prof = profile_for(mode)

    if left_units is None:
        left_units = unit_count(left_s)
    if right_units is None and right_s:
        right_units = unit_count(right_s)
    if total_units is None:
        total_units = left_units + (right_units or 0)

    # Hard lexical safety guards never get overridden by pause/prosody/length.
    if open_delimiters(left_s):
        return BoundaryScore(float('-inf'), 'blocked', 'open_delimiter', {})
    mark = _clause_mark(left_s)
    sent_mark = sentence_boundary(left_s, right_s, guards) if right_s or mark in END_MARKS else ''
    if sent_mark:
        kind = 'sentence'
        punct = 2.2
    elif mark in STRONG_CLAUSE_MARKS:
        if not complete_text(left_s, guards):
            return BoundaryScore(float('-inf'), 'blocked', 'incomplete', {})
        # Guard against "12:30" or "3:2" ratios.
        if mark in (':', '：') and right_s and left_s.rstrip()[-2:-1].isdigit() and right_s[:1].isdigit():
            return BoundaryScore(float('-inf'), 'blocked', 'ratio_or_time', {})
        kind = 'semicolon'
        punct = 1.15
    elif mark in SOFT_CLAUSE_MARKS:
        # Allow a dependent lead followed by a real comma only under hard pressure.
        if not complete_text(left_s, guards):
            tokens = [t for t in left_s.split() if plain(t)]
            allow_dep = hard and guards == 'English' and bool(tokens) and plain(tokens[0]) in DEPENDENT
            if not allow_dep:
                return BoundaryScore(float('-inf'), 'blocked', 'incomplete', {})
        if right_s and left_s.rstrip()[-2:-1].isdigit() and right_s[:1].isdigit():
            return BoundaryScore(float('-inf'), 'blocked', 'numeric_comma', {})
        kind = 'comma'
        punct = 0.72
    else:
        if not complete_text(left_s, guards):
            return BoundaryScore(float('-inf'), 'blocked', 'incomplete', {})
        last_tok = left_s.split()[-1] if left_s.split() else ''
        if is_strong_abbreviation(last_tok):
            return BoundaryScore(float('-inf'), 'blocked', 'abbreviation', {})
        if right_s:
            first_tok = right_s.split()[0]
            if number_part(last_tok) and (number_part(first_tok) or plain(first_tok) in UNITS):
                return BoundaryScore(float('-inf'), 'blocked', 'number_unit', {})
            if joins_continuation(left_s, right_s, guards):
                # Allow cutting before a coordinating starter when backed by a
                # breath pause or hard pressure; still protect prepositions and
                # relative pronouns ("of", "to", "that", "which").
                first_plain = plain(first_tok)
                coordinating = first_plain in {'and', 'but', 'or', 'so', 'yet', 'however', 'meanwhile', 'therefore'}
                if not (coordinating and (hard or pause_s >= 0.20)):
                    return BoundaryScore(float('-inf'), 'blocked', 'continuation', {})
        kind = 'pause' if pause_s >= 0.16 else 'limit'
        punct = 0.0

    p_score = pause_score(pause_s)
    # Prosody only helps weak/unpunctuated boundaries; never breaks valid grammar.
    prosody = 0.0
    if kind != 'sentence':
        prosody = 0.35 * max(0.0, min(1.0, energy_drop)) + 0.35 * max(0.0, min(1.0, pitch_fall))

    syntax = 0.0
    if right_s:
        first_tok = right_s.split()[0]
        first_plain = plain(first_tok)
        if first_plain in CLAUSE_STARTERS:
            syntax += 0.38 if mark in ALL_CLAUSE_MARKS else (0.30 if pause_s >= 0.20 else 0.18)
        if independent_sentence_start(right_s, guards):
            syntax += 0.35
        elif guards == 'English' and first_tok[:1].islower() and mark in ('.', '') and pause_s < 0.25:
            # Lowercase non-starter right after an unpunctuated break is risky.
            if first_plain not in CLAUSE_STARTERS:
                syntax -= 0.15
        if mark in SOFT_CLAUSE_MARKS and first_plain in CONTINUATIONS and first_plain not in CLAUSE_STARTERS:
            syntax -= 0.25

    balance = _length_balance(left_units, right_units, total_units, prof, cjk)
    stability = (0.35 if agreed else 0.0) + (0.25 if stable_terminal else 0.0) + (0.2 if stable_context else 0.0)
    total = punct + p_score + prosody + syntax + balance + stability
    reason = kind if kind in ('sentence', 'semicolon', 'comma') else ('pause' if pause_s >= 0.16 else 'limit')
    return BoundaryScore(
        total, kind, reason,
        {'punctuation': round(punct, 3), 'pause': round(p_score, 3),
         'prosody': round(prosody, 3), 'syntax': round(syntax, 3),
         'balance': round(balance, 3), 'stability': round(stability, 3)},
    )


def _text_unit_spans(text):
    """Return ``(start, end)`` spans of boundary units in original text."""
    return [(m.start(), m.end()) for m in UNIT_RE.finditer(text or '')]


def _word_boundaries(text):
    """Return safe character split positions matching whitespace tokens (or CJK units)."""
    cjk = is_cjk_text(text)
    if cjk:
        spans = _text_unit_spans(text)
        # Keep trailing punctuation attached to the preceding CJK unit.
        merged = []
        for lo, hi in spans:
            if merged and text[lo:hi].strip() and all(not (ch.isalnum() or is_cjk_char(ch)) for ch in text[lo:hi]):
                merged[-1] = (merged[-1][0], hi)
            else:
                merged.append((lo, hi))
        return merged
    return [(m.start(), m.end()) for m in re.finditer(r'\S+', text)]


def choose_clause_cut(text, language='auto', mode='balanced', pauses=None,
                      word_stamps=None, min_units=None, max_units=None,
                      energy_drop=0.0, pitch_fall=0.0, hard=False):
    """Choose the highest-scoring safe cut inside ``text``.

    Returns ``(char_cut, unit_index, kind)`` where ``text[:char_cut].strip()``
    is the left chunk and ``text[char_cut:].strip()`` is the remainder, or
    ``None`` when no candidate satisfies the threshold.
    """
    raw = (text or '').strip()
    if not raw:
        return None
    spans = _word_boundaries(raw)
    total = len(spans)
    if total < 2:
        return None
    guards = rule_language(raw, language)
    cjk = is_cjk_text(raw)
    prof = profile_for(mode)
    lo_u = min_units if min_units is not None else (prof.min_cjk_clause_units if cjk else prof.min_clause_units)
    hi_u = max_units if max_units is not None else (prof.max_cjk_units if cjk else prof.max_units)
    upper = min(total - 1, hi_u)
    if upper < lo_u:
        if not hard:
            return None
        lo_u = max(1, min(lo_u, total - 1))
    threshold = prof.hard_threshold if hard else prof.clause_threshold
    # Map raw offset if caller passed padded text.
    leading = len(text) - len(text.lstrip())
    best = None
    for idx in range(lo_u, upper + 1):
        cut = spans[idx - 1][1]
        left = raw[:cut].strip()
        right = raw[spans[idx][0]:].strip()
        if not left or not right:
            continue
        p_s = 0.0
        if pauses and word_stamps and idx < len(word_stamps):
            p_s = best_pause_for_word(word_stamps[idx - 1], word_stamps[idx], pauses)
        result = score_boundary(
            left, right, guards, mode=mode, pause_s=p_s,
            energy_drop=energy_drop if idx == upper or p_s >= 0.16 else 0.0,
            pitch_fall=pitch_fall if idx == upper or p_s >= 0.16 else 0.0,
            left_units=idx, right_units=total - idx, total_units=total, hard=hard,
        )
        if result.score == float('-inf'):
            continue
        # Only a real clause mark, pause, sentence end or hard pressure justifies cutting.
        if not hard and result.kind == 'limit':
            continue
        if result.score < threshold:
            continue
        candidate = (result.score, idx, leading + cut, result.kind)
        if best is None or candidate[0] > best[0]:
            best = candidate
    if best is None:
        return None
    _, idx, char_cut, kind = best
    return char_cut, idx, kind


def choose_word_boundary(words, language='auto', mode='balanced', pauses=None,
                         energy_drop=0.0, pitch_fall=0.0, hard=False,
                         min_units=None, max_units=None):
    """Choose ``(count, kind)`` for a ``SentenceAssembler`` word buffer."""
    if len(words) < 2:
        return None
    texts = [w.text for w in words]
    joined = ' '.join(texts)
    guards = rule_language(joined, language)
    cjk = is_cjk_text(joined)
    prof = profile_for(mode)
    total_units = unit_count(joined)
    lo_u = min_units if min_units is not None else (prof.min_cjk_clause_units if cjk else prof.min_clause_units)
    hi_u = max_units if max_units is not None else len(words) - 1
    threshold = prof.hard_threshold if hard else prof.clause_threshold
    best = None
    left_parts = []
    left_u = 0
    for count in range(1, min(len(words), hi_u + 1)):
        left_parts.append(texts[count - 1])
        left_u += unit_count(texts[count - 1])
        if left_u < lo_u:
            continue
        left = ' '.join(left_parts)
        right = ' '.join(texts[count:count + 10])
        right_u = max(0, total_units - left_u)
        pause_s = best_pause_for_word(words[count - 1].stamp, words[count].stamp, pauses)
        result = score_boundary(
            left, right, guards, mode=mode, pause_s=pause_s,
            energy_drop=energy_drop if pause_s >= 0.16 else 0.0,
            pitch_fall=pitch_fall if pause_s >= 0.16 else 0.0,
            left_units=left_u, right_units=right_u, total_units=total_units,
            stable_terminal=words[count - 1].stable_terminal,
            stable_context=words[count - 1].stable_context,
            agreed=words[count - 1].agreed,
            hard=hard,
        )
        if result.score == float('-inf'):
            continue
        # Preserve strict contract: plain word count without mark or pause does
        # not cut in soft mode.
        if not hard and result.kind == 'limit':
            continue
        if result.kind == 'comma' and not hard:
            following = plain(texts[count])
            if pause_s < 0.20 and following not in CLAUSE_STARTERS and not independent_sentence_start(right, guards):
                continue
        if result.score < threshold:
            continue
        candidate = (result.score, count, result.kind)
        if best is None or candidate[0] > best[0]:
            best = candidate
    if best is None:
        return None
    return best[1], best[2]
