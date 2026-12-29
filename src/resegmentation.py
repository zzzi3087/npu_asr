"""Re-join falsely split captions and split oversized rows with shared scoring."""
from boundary_scoring import choose_clause_cut
from text_rules import (MERGE_CONJUNCTIONS, complete_text, is_cjk_text,
    join_text, plain, rule_language, sentence_boundary, sentence_spans,
    terminal, unit_count)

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
