"""Bounded rolling tail-window re-boundary (merge & shift) for live captions.

Pure Python, zero I/O, zero ML. Designed to fix the hardest English streaming
failure mode: a brief thinking pause inside sentence 1 followed by a tight
transition into sentence 2:

    Row A: "So the reason we actually decided to postpone the launch"
    Row B: "is that the testing wasn't finished yet Next week we will revisit."

A single pass over the last <=2 committed rows (within ``max_age_ms`` and
``max_revisions``) can atomically:
  1. ``shift`` the misplaced boundary from A|B to the real S1|S2 boundary, or
  2. ``merge`` A + B back into one complete sentence.

Older rows outside the tail window are strictly frozen so history never jumps.
"""
from text_rules import (
    complete_text,
    find_unpunctuated_english_split,
    incomplete_english_clause,
    is_cjk_text,
    is_english_predicate_continuation,
    join_text,
    plain,
    rule_language,
    sentence_boundary,
    sentence_spans,
    suspicious_terminal,
    terminal,
    unit_count,
)
from resegmentation import _FORCED_REASONS, can_merge

DEFAULT_MAX_BACK = 2
DEFAULT_MAX_AGE_MS = 15000
DEFAULT_MAX_REVISIONS = 2
DEFAULT_MAX_UNITS = 36
DEFAULT_MAX_CJK_UNITS = 72
_SHIFT_GAP_MS = 3500


def _strip_suspicious_dot(text):
    stripped = (text or '').strip()
    if stripped.endswith('.') and not stripped.endswith('..'):
        return stripped[:-1].rstrip()
    return stripped


def _proportional_split_ms(start_ms, end_ms, left_text, right_text):
    lo = int(start_ms)
    hi = max(lo + 2, int(end_ms))
    total = max(1, len(left_text) + len(right_text))
    mid = lo + int((hi - lo) * len(left_text) / total)
    mid = max(lo + 1, min(hi - 1, mid))
    return mid


def _find_right_sentence_split(right, language='auto'):
    """Return ``(char_offset, reason, confidence)`` inside ``right``, or None."""
    text = (right or '').strip()
    if not text:
        return None
    guards = rule_language(text, language)
    # 1. Explicit reliable sentence boundary inside right (S1_b. S2).
    spans = list(sentence_spans(text, guards))
    if len(spans) >= 2:
        cut = spans[0][1]
        head = text[:cut].strip()
        tail = text[cut:].strip()
        if head and tail and not suspicious_terminal(head, tail, guards):
            return cut, 'punctuated_shift', 0.95
    # 2. Unpunctuated English run-on boundary (S1_b Next week we will...).
    if guards == 'English':
        found = find_unpunctuated_english_split(text)
        if found is not None:
            cut, conf = found
            return cut, 'semantic_shift', conf
    return None


def _left_needs_continuation(left, right, guards, left_reason=None):
    """True when ``left`` is strongly incomplete or ``right`` continues it."""
    if not left or not right:
        return False
    if left_reason in _FORCED_REASONS:
        return True
    if not complete_text(left, guards):
        return True
    if guards == 'English' and incomplete_english_clause(left, 'English'):
        return True
    if guards == 'English' and is_english_predicate_continuation(right, 'English'):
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
    return False


def _pair_revision(left_row, right_row, language='auto', max_units=None):
    """Return a single ``shift`` or ``merge`` action dict for adjacent rows."""
    left_text = (left_row.get('en') or '').strip()
    right_text = (right_row.get('en') or '').strip()
    if not left_text or not right_text:
        return None
    l_start = int(left_row.get('start_ms', 0))
    l_end = max(l_start + 1, int(left_row.get('end_ms', l_start + 500)))
    r_start = int(right_row.get('start_ms', l_end))
    r_end = max(r_start + 1, int(right_row.get('end_ms', r_start + 500)))
    gap_ms = r_start - l_end
    left_reason = left_row.get('boundary_reason')
    combined = join_text(left_text, right_text)
    guards = rule_language(combined, language)
    limit = max_units if max_units is not None else (
        DEFAULT_MAX_CJK_UNITS if is_cjk_text(combined) else DEFAULT_MAX_UNITS
    )
    # 1. Try Shift Boundary first when right carries >=2 clauses/sentences.
    #    This handles [S1_a] + [S1_b + S2] -> [S1_a + S1_b] + [S2] without
    #    creating an oversized merged row.
    if gap_ms <= _SHIFT_GAP_MS and _left_needs_continuation(left_text, right_text, guards, left_reason):
        split_info = _find_right_sentence_split(right_text, guards)
        if split_info is not None:
            cut, shift_reason, conf = split_info
            prefix = right_text[:cut].strip()
            remainder = right_text[cut:].strip()
            if prefix and remainder:
                base_left = _strip_suspicious_dot(left_text) if suspicious_terminal(left_text, prefix, guards) else left_text
                # Double-check prefix genuinely continues base_left.
                if (not complete_text(base_left, guards)
                        or (guards == 'English' and incomplete_english_clause(base_left, 'English'))
                        or (guards == 'English' and is_english_predicate_continuation(prefix, 'English'))
                        or suspicious_terminal(left_text, prefix, guards)
                        or left_reason in _FORCED_REASONS
                        or (not terminal(base_left.split()[-1], prefix.split()[0], language=guards)
                            and (gap_ms <= 2000 or plain(prefix.split()[0]) in {'and','but','or','so','that','which'}))):
                    new_left = join_text(base_left, prefix).strip()
                    if unit_count(new_left) <= limit and unit_count(remainder) >= 2:
                        mid = _proportional_split_ms(r_start, r_end, prefix, remainder)
                        return {
                            'kind': 'shift',
                            'row_ids': [left_row.get('id'), right_row.get('id')],
                            'new_texts': [new_left, remainder],
                            'timings': [(l_start, mid), (mid, r_end)],
                            'uncertain': [
                                not complete_text(new_left, guards),
                                not complete_text(remainder, guards),
                            ],
                            'reason': shift_reason,
                            'confidence': conf,
                            'gap_ms': gap_ms,
                        }
    # 2. Otherwise try conservative Merge (S1_a + S1_b -> S1).
    if unit_count(combined) <= limit:
        base_left = left_text
        if suspicious_terminal(left_text, right_text, guards):
            base_left = _strip_suspicious_dot(left_text)
        merged_text = join_text(base_left, right_text).strip()
        strong_english = guards == 'English' and (
            incomplete_english_clause(_strip_suspicious_dot(left_text), 'English')
            or is_english_predicate_continuation(right_text, 'English')
        )
        if strong_english and gap_ms <= _SHIFT_GAP_MS:
            return {
                'kind': 'merge',
                'row_ids': [left_row.get('id'), right_row.get('id')],
                'new_texts': [merged_text],
                'timings': [(l_start, max(r_end, l_start + 1))],
                'uncertain': [not complete_text(merged_text, guards)],
                'reason': 'english_continuation_merge',
                'confidence': 0.90,
                'gap_ms': gap_ms,
            }
        if can_merge(left_text, right_text, guards, gap_ms=gap_ms, left_reason=left_reason):
            # Live tail auto-merge must be stricter than offline resegmentation:
            # do NOT glue a brand-new capitalized independent sentence onto a
            # complete clause that merely missed a trailing period.
            right_first = right_text.split(maxsplit=1)[0]
            strong_signal = (
                left_reason in _FORCED_REASONS
                or not complete_text(left_text, guards)
                or suspicious_terminal(left_text, right_text, guards)
                or (right_first and right_first[0].islower())
                or (guards == 'English' and incomplete_english_clause(left_text, 'English'))
                or (guards == 'English' and is_english_predicate_continuation(right_text, 'English'))
            )
            if not strong_signal:
                return None
            return {
                'kind': 'merge',
                'row_ids': [left_row.get('id'), right_row.get('id')],
                'new_texts': [merged_text],
                'timings': [(l_start, max(r_end, l_start + 1))],
                'uncertain': [not complete_text(merged_text, guards)],
                'reason': 'rule_merge',
                'confidence': 0.80,
                'gap_ms': gap_ms,
            }
    return None


def plan_tail_revision(rows, language='auto', max_back=DEFAULT_MAX_BACK,
                       max_age_ms=DEFAULT_MAX_AGE_MS,
                       max_revisions=DEFAULT_MAX_REVISIONS,
                       max_units=None):
    """Inspect only the last ``max_back`` committed rows plus the newest row.

    Returns a single revision action dict (or ``None``). Keeping each pass to
    at most one atomic edit avoids cascading UI flicker and duplicate retries.
    """
    if not rows or len(rows) < 2:
        return None
    tail = list(rows[-(max_back + 1):])
    newest_end = int(tail[-1].get('end_ms', 0))
    # Check newest adjacent pair first, then one step further back (N-2 | N-1).
    for idx in range(len(tail) - 2, -1, -1):
        left = tail[idx]
        right = tail[idx + 1]
        if int(left.get('revision', 0)) >= max_revisions or int(right.get('revision', 0)) >= max_revisions:
            continue
        if left.get('pinned') or right.get('pinned'):
            continue
        left_end = int(left.get('end_ms', 0))
        if newest_end - left_end > max_age_ms:
            continue
        action = _pair_revision(left, right, language=language, max_units=max_units)
        if action is not None:
            action['pair_index'] = idx
            return action
    return None
