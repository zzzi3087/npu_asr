"""Re-join captions that an earlier cut split in the middle of a sentence."""
from text_rules import complete_text, rule_language, sentence_boundary, terminal

MAX_WORDS = 45


def can_merge(left, right, language='auto'):
    """True when ``right`` continues the sentence ``left`` was cut out of."""
    left = left.strip()
    right = right.strip()
    if not left or not right:
        return False
    if len((left + ' ' + right).split()) > MAX_WORDS:
        return False
    guards = rule_language(left + ' ' + right, language)
    if not complete_text(left, guards):
        return True
    if not terminal(left.split()[-1], language=language):
        return True
    if not sentence_boundary(left, right, guards):
        return True
    first = right.split()[0]
    # A lowercase continuation after a full stop is almost always a false cut.
    return bool(first) and first[0].islower()


def merge_groups(rows, language='auto'):
    """Group consecutive rows that belong to one sentence.

    Returns only groups with more than one row; each group carries the joined
    text, its rows and whether the result still looks unfinished.
    """
    groups = []
    for row in rows:
        text = (row.get('en') or '').strip()
        if groups and can_merge(groups[-1]['text'], text, language):
            group = groups[-1]
            group['rows'].append(row)
            group['text'] = (group['text'] + ' ' + text).strip()
        else:
            groups.append({'rows': [row], 'text': text})
    result = []
    for group in groups:
        if len(group['rows']) < 2:
            continue
        group['uncertain'] = not complete_text(group['text'], rule_language(group['text'], language))
        result.append(group)
    return result
