"""Re-join falsely split captions and split oversized rows with shared scoring."""
from boundary_scoring import choose_clause_cut
from text_rules import (MERGE_CONJUNCTIONS, complete_text,
    incomplete_english_clause, is_cjk_text, is_english_predicate_continuation,
    join_text, plain, rule_language, sentence_boundary, sentence_spans,
    suspicious_terminal, terminal, unit_count)

MAX_WORDS = 45
MAX_CJK_UNITS = 80
_HARD_GAP_MS = 1500
_FORCED_GAP_MS = 2500
_SOFT_GAP_MS = 600
_FORCED_REASONS = frozenset(('limit', 'final_delivery_time', 'final_delivery_words'))


def _max_units_for(text, max_units=None):
    if max_units is not None:
        return max_units
    return MAX_CJK_UNITS if is_cjk_text(text) else MAX_WORDS


def can_merge(left, right, language='auto', gap_ms=None, left_reason=None):
    """True when ``right`` continues the sentence ``left`` was cut out of."""
    left = (left or '').strip()
    right = (right or '').strip()
    if not left or not right:
        return False
    joined = join_text(left, right)
    if unit_count(joined) > _max_units_for(joined):
        return False
    forced = left_reason in _FORCED_REASONS
    if gap_ms is not None and gap_ms > (_FORCED_GAP_MS if forced else _HARD_GAP_MS):
        # A long silence indicates a new utterance even if punctuation is absent
        # or casing dropped. Still merge only when left is syntactically broken.
        guards = rule_language(joined, language)
        if complete_text(left, guards) and not forced:
            return False
    guards = rule_language(joined, language)
    if not complete_text(left, guards):
        return True
    if guards == 'English':
        if incomplete_english_clause(left, 'English'):
            return True
        if is_english_predicate_continuation(right, 'English'):
            return True
    if suspicious_terminal(left, right, guards):
        return True
    left_tokens = left.split()
    right_tokens = right.split()
    if not left_tokens or not right_tokens:
        return False
    if not terminal(left_tokens[-1], right_tokens[0], language=guards):
        if not terminal(left_tokens[-1], right, language=guards):
            return True
    if not sentence_boundary(left, right, guards):
        return True
    first = right_tokens[0]
    if first and first[0].islower():
        # Do not blindly glue every lowercase-initial ASR sentence together.
        # Merge on conjunctions, forced cuts, or tight continuous timing only.
        if plain(first) in MERGE_CONJUNCTIONS or forced:
            return True
        if gap_ms is None or gap_ms <= _SOFT_GAP_MS:
            return True
    return False


def merge_groups(rows, language='auto'):
    """Group consecutive rows that belong to one sentence.

    Returns only groups with more than one row; each group carries the joined
    text, its rows and whether the result still looks unfinished.
    """
    groups = []
    for row in rows:
        text = (row.get('en') or '').strip()
        if groups:
            prev = groups[-1]['rows'][-1]
            gap_ms = None
            if prev.get('end_ms') is not None and row.get('start_ms') is not None:
                gap_ms = int(row['start_ms']) - int(prev['end_ms'])
            reason = prev.get('boundary_reason')
            if can_merge(groups[-1]['text'], text, language, gap_ms=gap_ms, left_reason=reason):
                group = groups[-1]
                group['rows'].append(row)
                group['text'] = join_text(group['text'], text).strip()
                continue
        groups.append({'rows': [row], 'text': text})
    result = []
    for group in groups:
        if len(group['rows']) < 2:
            continue
        group['uncertain'] = not complete_text(group['text'], rule_language(group['text'], language))
        result.append(group)
    return result


def split_long_row(row, language='auto', max_units=None):
    """Split an oversized caption into balanced sub-cues with proportional timing."""
    text = (row.get('en') or '').strip()
    if not text:
        return []
    limit = _max_units_for(text, max_units)
    if unit_count(text) <= limit:
        return []
    guards = rule_language(text, language)
    pieces = []
    # First split on genuine full-sentence boundaries.
    spans = list(sentence_spans(text, guards))
    work = [text[lo:hi].strip() for lo, hi in spans if text[lo:hi].strip()] or [text]
    for segment in work:
        remainder = segment
        while unit_count(remainder) > limit:
            choice = choose_clause_cut(remainder, guards, mode='sentence', hard=False, max_units=limit)
            if not choice:
                choice = choose_clause_cut(remainder, guards, mode='sentence', hard=True, max_units=limit)
            if not choice:
                break
            cut = choice[0]
            left = remainder[:cut].strip()
            right = remainder[cut:].strip()
            if not left or not right:
                break
            pieces.append(left)
            remainder = right
        if remainder:
            pieces.append(remainder)
    if len(pieces) < 2:
        return []
    start_ms = int(row.get('start_ms', 0))
    end_ms = max(start_ms + len(pieces), int(row.get('end_ms', start_ms + 1000)))
    total_chars = max(1, sum(len(part) for part in pieces))
    cursor = start_ms
    consumed = 0
    parts = []
    for idx, part in enumerate(pieces):
        consumed += len(part)
        if idx == len(pieces) - 1:
            finish = end_ms
        else:
            finish = start_ms + int((end_ms - start_ms) * consumed / total_chars)
            finish = max(cursor + 1, min(end_ms - (len(pieces) - idx - 1), finish))
        parts.append({
            'text': part,
            'start_ms': cursor,
            'end_ms': max(cursor + 1, finish),
            'uncertain': not complete_text(part, guards),
            'timing': 'approximate',
        })
        cursor = max(cursor + 1, finish)
    return parts


def plan_resegment(rows, language='auto', max_units=None):
    """Return both merge groups and split plans for a completed session."""
    merges = merge_groups(rows, language)
    merged_ids = {row['id'] for group in merges for row in group['rows'] if 'id' in row}
    splits = []
    for row in rows:
        if row.get('id') in merged_ids:
            continue
        parts = split_long_row(row, language, max_units=max_units)
        if parts:
            splits.append({'row': row, 'parts': parts})
    return {'merges': merges, 'splits': splits}


def resegment_session_algorithm(rows, language='auto', max_units=None, silence_gap_ms=3500):
    """Strip existing false periods and fully re-segment a completed session.

    Used when the optional Intel NPU punctuation model is unavailable or on CJK text.
    """
    import re
    from text_rules import find_unpunctuated_english_split, is_strong_abbreviation
    if not rows:
        return []
    # 1. Join consecutive rows across soft gaps while stripping suspicious/false periods.
    runs = []
    cur = []
    for row in rows:
        txt = (row.get('en') or '').strip()
        if not txt:
            continue
        if cur:
            gap = int(row.get('start_ms', 0)) - int(cur[-1].get('end_ms', 0))
            if gap > silence_gap_ms:
                runs.append(cur)
                cur = []
        cur.append(row)
    if cur:
        runs.append(cur)
    result = []
    for run in runs:
        # Build flat word/unit timeline without existing terminal periods so old
        # premature splits cannot bias the new boundaries.
        flat_tokens = []
        meta = []
        cjk = is_cjk_text(' '.join((r.get('en') or '') for r in run))
        for rw in run:
            txt = (rw.get('en') or '').strip()
            s_ms = int(rw.get('start_ms', 0))
            e_ms = max(s_ms + 1, int(rw.get('end_ms', s_ms + 500)))
            if cjk:
                cleaned = re.sub(r'[。！？.!?]+$', '', txt).strip()
                if cleaned:
                    flat_tokens.append(cleaned)
                    meta.append((s_ms, e_ms))
            else:
                ws = txt.split()
                for j, w in enumerate(ws):
                    cw = w if is_strong_abbreviation(w) or re.search(r'\d\.\d', w) else re.sub(r'[.,!?;:]+$', '', w)
                    flat_tokens.append(cw or w)
                    ts = s_ms + int((e_ms - s_ms) * j / max(1, len(ws)))
                    te = s_ms + int((e_ms - s_ms) * (j + 1) / max(1, len(ws)))
                    meta.append((ts, max(ts + 1, te)))
        if not flat_tokens:
            continue
        joined = (''.join(flat_tokens) if cjk else ' '.join(flat_tokens)).strip()
        guards = rule_language(joined, language)
        limit = 56 if cjk else (max_units or 28)
        # Re-split by unpunctuated English clause cues first, then balanced cuts.
        pieces = [joined]
        if not cjk and guards == 'English':
            next_pieces = []
            for seg in pieces:
                rem = seg
                while len(rem.split()) >= 10:
                    found = find_unpunctuated_english_split(rem)
                    if not found:
                        break
                    cut, conf = found
                    if conf < 0.72:
                        break
                    left = rem[:cut].strip()
                    right = rem[cut:].strip()
                    if len(left.split()) < 4 or len(right.split()) < 3:
                        break
                    next_pieces.append(left)
                    rem = right
                if rem:
                    next_pieces.append(rem)
            pieces = next_pieces
        final_pieces = []
        for seg in pieces:
            rem = seg
            while unit_count(rem) > limit:
                choice = choose_clause_cut(rem, guards, mode='sentence', hard=False, max_units=limit)
                if not choice:
                    choice = choose_clause_cut(rem, guards, mode='sentence', hard=True, max_units=limit)
                if not choice:
                    break
                cut = choice[0]
                left = rem[:cut].strip()
                right = rem[cut:].strip()
                if not left or not right:
                    break
                final_pieces.append(left)
                rem = right
            if rem:
                final_pieces.append(rem)
        # Map pieces back to proportional timestamps inside the run.
        run_start = int(run[0].get('start_ms', 0))
        run_end = max(run_start + len(final_pieces), int(run[-1].get('end_ms', run_start + 1000)))
        total_len = max(1, sum(len(p) for p in final_pieces))
        cursor = run_start
        consumed = 0
        for idx, part in enumerate(final_pieces):
            consumed += len(part)
            if idx == len(final_pieces) - 1:
                finish = run_end
            else:
                finish = run_start + int((run_end - run_start) * consumed / total_len)
                finish = max(cursor + 1, min(run_end - (len(final_pieces) - idx - 1), finish))
            text = part
            if not cjk and text and text[0].islower():
                text = text[0].upper() + text[1:]
            result.append({
                'text': text,
                'start_ms': cursor,
                'end_ms': max(cursor + 1, finish),
                'uncertain': not complete_text(text, guards),
                'timing': 'approximate',
            })
            cursor = max(cursor + 1, finish)
    return result
