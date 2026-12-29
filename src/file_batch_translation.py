"""Bounded, durable batch translation for completed local-file transcripts.

Planning is deterministic over the raw cue order. A batch carries only target
cue IDs; surrounding natural sentences and approved prior translations are
read-only context. No timing values are ever sent to or accepted from a model.
"""
import json
import math
import queue
import re
import threading
import time
import uuid

import requests
from PySide6.QtCore import QThread, Signal

from domain_bias import active_domain, domain_translation_glossary
from physical_quantities import quantities
from storage import batch_fingerprint, text_fingerprint
from translation import (TranslationResponseError, TruncatedTranslation, MissingTranslations,
    _retry_after_delay, http_error_message, parse_structured_translations, reasoning_capability,
    structured_request_payload)

# Approved source-side batch budgets. These caps are independent: an unused
# target or side allowance is never reused to exceed another cap. Only source
# text counts here; approved translations, glossary, system prompt, JSON
# envelope and model output are separate provider-context overhead.
PRECEDING_SOURCE_TOKENS = 500
TARGET_SOURCE_TOKENS = 2000
FOLLOWING_SOURCE_TOKENS = 300
VISIBLE_SOURCE_TOKENS = (PRECEDING_SOURCE_TOKENS + TARGET_SOURCE_TOKENS
                         + FOLLOWING_SOURCE_TOKENS)
PRIOR_TRANSLATION_TOKENS = 600
MAX_PRIOR_TRANSLATIONS = 6
# Conservative allowance for system prompt, glossary, prior translations and
# the JSON envelope when deciding how much source text a provider can accept.
CONTEXT_OVERHEAD_TOKENS = 1600
MAX_REQUESTS_PER_BATCH = 5
MAX_STRICT_RETRIES = 1
MAX_SPLIT_DEPTH = 2
RETRYABLE_HTTP = {408, 429, 500, 502, 503, 504, 529}


class _HttpSlot:
    """One real billable HTTP request at a time across all batch translators.

    Waiters are FIFO and cooperative: a canceled waiter leaves the queue and
    never starts a helper. The helper releases the slot only after the socket
    call returns/fails, so a canceled in-flight request keeps the next run
    waiting instead of charging another provider request.
    """
    def __init__(self):
        self._condition = threading.Condition(threading.Lock())
        self._queue = []
        self._next_ticket = 0
        self._in_flight = False

    @staticmethod
    def _stopped(cancel, shutdown):
        return shutdown.is_set() or (cancel is not None and cancel.is_set())

    def acquire(self, cancel, shutdown):
        ticket = None
        with self._condition:
            while True:
                if self._stopped(cancel, shutdown):
                    if ticket is not None and ticket in self._queue:
                        self._queue.remove(ticket)
                        self._condition.notify_all()
                    raise BatchCancelled('批量翻译已取消')
                if ticket is None:
                    ticket = self._next_ticket
                    self._next_ticket += 1
                    self._queue.append(ticket)
                if not self._in_flight and self._queue and self._queue[0] == ticket:
                    self._queue.pop(0)
                    self._in_flight = True
                    return
                self._condition.wait(0.2)

    def release(self):
        with self._condition:
            self._in_flight = False
            self._condition.notify_all()


_HTTP_SLOT = _HttpSlot()

_CJK_RE = re.compile(r'[぀-ヿ㐀-䶿一-鿿가-힯฀-๿]')
_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['’\-][A-Za-z0-9]+)*")
_SENTENCE_END_RE = re.compile(r'[.!?。！？…](?:["\'”’)\]}」』〉》]*)$')
_NEGATION_RE = re.compile(
    r"\b(?:not|no|never|none|neither|nor|cannot|can't|don't|doesn't|didn't|isn't|aren't|"
    r"won't|without)\b|不|没|無|无|未|非", re.I)
_UPPER_BOUND = re.compile(r'\bupper (?:limits?|bounds?)\b|上限|上界', re.I)
_LOWER_BOUND = re.compile(r'\blower (?:limits?|bounds?)\b|下限|下界', re.I)


class BatchTranslationError(ValueError):
    pass


class BatchCancelled(BatchTranslationError):
    pass


class BatchRequestError(BatchTranslationError):
    def __init__(self, message, retryable=False):
        super().__init__(message)
        self.retryable = bool(retryable)


def estimate_tokens(text):
    """Conservative multilingual estimate without model tokenizers."""
    text = str(text or '')
    if not text:
        return 0
    cjk = len(_CJK_RE.findall(text))
    words = len(_WORD_RE.findall(text))
    remainder = _WORD_RE.sub('', _CJK_RE.sub('', text))
    remainder = re.sub(r'\s+', '', remainder)
    # Non-Latin alphabetic scripts (Cyrillic, Arabic, Indic, ...) are
    # conservatively near one token per character; punctuation is cheaper.
    other_letters = sum(1 for char in remainder if ord(char) > 127 and char.isalpha())
    other = len(remainder) - other_letters
    return max(1, math.ceil(words * 1.35 + cjk * 1.15 + other_letters + other * 0.5))


def _ends_sentence(text):
    return bool(_SENTENCE_END_RE.search(str(text or '').strip()))


def sentence_units(rows):
    """Natural sentence units while preserving original cue identity and order."""
    units, current, current_tokens = [], [], 0
    for row in sorted(rows, key=lambda item: item['seq']):
        if current:
            gap = int(row['start_ms']) - int(current[-1]['end_ms'])
            if gap > 1500:
                units.append({'rows': current, 'tokens': current_tokens})
                current, current_tokens = [], 0
        row_text = str(row.get('en', '')).strip()
        row_tokens = estimate_tokens(row.get('en', ''))
        current.append(row)
        current_tokens += row_tokens
        if _ends_sentence(row_text) or current_tokens >= 600:
            units.append({'rows': current, 'tokens': current_tokens})
            current, current_tokens = [], 0
    if current:
        units.append({'rows': current, 'tokens': current_tokens})
    return units


def _unit_text(unit):
    return ' '.join(str(row.get('text', row.get('en', ''))).strip() for row in unit['rows'] if str(row.get('text', row.get('en', ''))).strip())


def _context_budgets(context_budget):
    """Reserve preceding context first without borrowing across side caps."""
    available = max(0, min(PRECEDING_SOURCE_TOKENS + FOLLOWING_SOURCE_TOKENS,
                           int(context_budget)))
    before = min(PRECEDING_SOURCE_TOKENS, available)
    after = min(FOLLOWING_SOURCE_TOKENS, available - before)
    return before, after


def provider_budgets(profile):
    cap = reasoning_capability(profile)
    planning_reserve = int(cap.get('planning_reserve', cap.get('response_reserve', 0)))
    usable = max(1024, int(cap['max_output']) - planning_reserve)
    output_target = max(1, int((usable - 256) / 2.4))
    # Prompt, prior translations and output are reserved outside the source window.
    source = min(VISIBLE_SOURCE_TOKENS, max(0, int(cap['context_tokens'])
                 - int(cap['max_output']) - CONTEXT_OVERHEAD_TOKENS))
    target = min(TARGET_SOURCE_TOKENS, output_target, source)
    before, after = _context_budgets(max(0, source - target))
    return {'source': source, 'visible': source, 'target': target,
            'before': before, 'after': after, 'prior': before,
            'prior_translation': PRIOR_TRANSLATION_TOKENS,
            'max_output': int(cap['max_output']), 'output_limit': usable,
            'capability': cap}


def _term_present(term, text):
    term = str(term or '').strip()
    if not term:
        return False
    if all(ord(char) < 128 for char in term):
        pattern = r'(?<![A-Za-z0-9])' + re.escape(term) + r'(?![A-Za-z0-9])'
        return re.search(pattern, text, re.I) is not None
    return term.casefold() in text.casefold()


def relevant_glossary(domain_bias, text, limit=24, max_chars=1200):
    """Only configured terms that actually occur in the visible source window."""
    try:
        _config, profile = active_domain(domain_bias)
    except (ValueError, TypeError, KeyError):
        return [], ''
    found, used = [], 0
    for term in profile.get('terms', []):
        if not _term_present(term, text):
            continue
        if used + len(term) > max_chars or len(found) >= limit:
            break
        found.append(term); used += len(term)
    topic = profile.get('background', '').strip()[:600] if found else ''
    return found, topic


def _select_context(units, start, end, before_budget, after_budget):
    before, used = [], 0
    for unit in reversed(units[:start]):
        if used + unit['tokens'] > before_budget:
            break
        before.insert(0, unit); used += unit['tokens']
    after, used = [], 0
    for unit in units[end:]:
        if used + unit['tokens'] > after_budget:
            break
        after.append(unit); used += unit['tokens']
    return before, after


def _prior_translations(before_units, limit=PRIOR_TRANSLATION_TOKENS):
    """Prior pairs omit source text already present in the preceding window."""
    collected, used = [], 0
    for unit in reversed(before_units):
        for row in reversed(unit['rows']):
            translation = str(row.get('zh', '') or '').strip()
            if not translation:
                continue
            cost = estimate_tokens(translation)
            if used + cost > limit or len(collected) >= MAX_PRIOR_TRANSLATIONS:
                break
            collected.append({'id': row['id'], 'translation': translation})
            used += cost
        if used >= limit or len(collected) >= MAX_PRIOR_TRANSLATIONS:
            break
    return list(reversed(collected))


def _pending(row, only_pending):
    if not only_pending:
        return True
    return not str(row.get('zh', '') or '').strip() and row.get('status') != 'done'


def plan_batches(rows, profile, domain_bias=None, source_language='auto',
                 target_language='简体中文', only_pending=True, cue_id=None):
    """Plan contiguous natural-sentence batches covering each pending ID once."""
    if cue_id is not None:
        index = next((i for i,row in enumerate(rows) if row['id']==cue_id),None)
        if index is None:return []
        units = sentence_units(rows[:index])+sentence_units(rows[index:index+1])+sentence_units(rows[index+1:])
    else:
        units = sentence_units(rows)
    def wanted(row):
        return row['id']==cue_id if cue_id is not None else _pending(row,only_pending)
    budget = provider_budgets(profile)
    batches = []
    index = 0
    while index < len(units):
        if not any(wanted(row) for row in units[index]['rows']):
            index += 1
            continue
        selected, token_total = [], 0
        while index < len(units):
            pending_rows = [row for row in units[index]['rows'] if wanted(row)]
            if not pending_rows:
                break
            addition = sum(estimate_tokens(row.get('en', '')) for row in pending_rows)
            if selected and token_total + addition > budget['target']:
                break
            selected.append((index, pending_rows)); token_total += addition; index += 1
            if token_total >= budget['target']:
                break
        if not selected:
            index += 1; continue
        first_unit, last_unit = selected[0][0], selected[-1][0]
        # Oversized indivisible cues reduce context, never truncate target text.
        remaining = max(0, budget['source'] - token_total)
        before_budget = min(budget['before'], remaining)
        after_budget = min(budget['after'], max(0, remaining - before_budget))
        before_units, after_units = _select_context(units, first_unit, last_unit + 1, before_budget, after_budget)
        target_items, groups = [], []
        for local, (_unit_index, pending_rows) in enumerate(selected):
            ids = []
            for row in pending_rows:
                target_items.append({'id': row['id'], 'seq': int(row['seq']),
                    'hash': text_fingerprint(row.get('en', '')), 'unit': local})
                ids.append(row['id'])
            groups.append(ids)
        prior = _prior_translations([{'rows':[r for r in unit['rows'] if
            (not r.get('target_language') or r['target_language']==target_language)]} for unit in before_units])
        visible_text = ' '.join(str(row.get('en', '')) for unit in before_units + selected_units(selected) + after_units
                                for row in unit['rows'])
        glossary, topic = relevant_glossary(domain_bias, visible_text)
        texts = [str(row.get('en', '')) for _index, pending_rows in selected for row in pending_rows]
        payload = {'target': target_items, 'units': groups,
            'before': [_unit_text(unit) for unit in before_units],
            'after': [_unit_text(unit) for unit in after_units],
            'prior': prior, 'before_ids': [row['id'] for unit in before_units for row in unit['rows']],
            'preferred_names': domain_translation_glossary(domain_bias, visible_text, target_language),
            'glossary': glossary, 'topic': topic}
        batches.append({'batch_id': uuid.uuid4().hex, 'items': payload,
            'source_hash': batch_fingerprint(texts),
            'target_tokens': token_total,
            'source_tokens': token_total + sum(unit['tokens'] for unit in before_units + after_units)})
    return batches


def selected_units(selected):
    """Adapter for the visible-text window: selected units already carry rows."""
    return [{'rows': rows} for _index, rows in selected]


def job_from_record(record, rows, profile, key, source_language, target_language,
                    domain_bias=None, history=None):
    payload = record.get('payload') if isinstance(record, dict) and isinstance(record.get('payload'), dict) else None
    if payload is None:
        raw = record.get('items', '{}') if isinstance(record, dict) else record
        payload = json.loads(raw) if isinstance(raw, str) else raw
    by_id = rows if isinstance(rows,dict) else {row['id']: row for row in rows}
    target = []
    for item in payload.get('target', []):
        row = by_id.get(item['id'])
        if not row:
            return None
        target.append({'id': item['id'], 'seq': int(item['seq']), 'text': row.get('en', '')})
    unit_ids = payload.get('units') or [[item['id']] for item in target]
    units = []
    for ids in unit_ids:
        unit = [next(item for item in target if item['id'] == ident) for ident in ids]
        units.append(unit)
    if not units:
        units = [[item] for item in target]
    budget = provider_budgets(profile)
    remaining = max(0, budget['source'] - sum(estimate_tokens(item['text']) for item in target))
    before_budget = min(budget['before'], remaining)
    after_budget = min(budget['after'], max(0, remaining - before_budget))
    # Refresh optional context without replacing durable targets or completed batch flags.
    # Slice only enough surrounding rows to cover the side budget + one oversized unit.
    sorted_before = sorted((row for row in by_id.values() if row['seq'] < target[0]['seq']),
        key=lambda item: item['seq'], reverse=True)
    near_before_rows, used_before = [], 0
    before_limit = before_budget + 600
    for row in sorted_before:
        near_before_rows.append(row)
        used_before += estimate_tokens(row.get('en', ''))
        if used_before >= before_limit:
            break
    near_before_rows.reverse()
    sorted_after = sorted((row for row in by_id.values() if row['seq'] > target[-1]['seq']),
        key=lambda item: item['seq'])
    near_after_rows, used_after = [], 0
    after_limit = after_budget + 600
    for row in sorted_after:
        near_after_rows.append(row)
        used_after += estimate_tokens(row.get('en', ''))
        if used_after >= after_limit:
            break
    preceding = sentence_units(near_before_rows) if before_budget > 0 else []
    following = sentence_units(near_after_rows) if after_budget > 0 else []
    before_units, after_units = _select_context(preceding + following, len(preceding), len(preceding),
        before_budget, after_budget)
    before = [_unit_text(unit) for unit in before_units]
    after = [_unit_text(unit) for unit in after_units]
    visible_text = ' '.join([item['text'] for item in target] + before + after)
    glossary, topic = relevant_glossary(domain_bias, visible_text)
    latest = [row for unit in before_units for row in unit['rows']]
    if history is not None:
        latest = history.rows_by_ids(record['session_id'], [row['id'] for row in latest])
    prior = _prior_translations([{'rows':[row for row in latest if row.get('status')=='done' and
        (not row.get('target_language') or row['target_language']==target_language)]}])
    return {'session_id': record['session_id'], 'run_id': record['run_id'],
        'batch_id': record['batch_id'], 'claim': record.get('claim', ''),
        'target': target, 'units': units,
        'before': before, 'after': after,
        'prior': prior, 'glossary': glossary, 'topic': topic,
        'preferred_names': domain_translation_glossary(domain_bias, visible_text, target_language),
        'source_language': source_language, 'target_language': target_language,
        'profile': dict(profile), 'key': key, 'budgets': budget}


def build_system_prompt(target_language, glossary=None, topic='', strict=False, focused=False):
    lines = [
        '你是专业多语言字幕译者。把 translate 数组中每个条目的 text 翻译为' + str(target_language) + '。',
        '只输出一个 JSON 对象：{"translations":[{"id":"原 id","text":"译文"}]}。',
        '必须包含 translate 中全部且仅这些 id，每个 id 恰好一次；不得新增、遗漏、重复、合并或拆分条目；不得输出时间戳或额外字段。',
        'context_before、context_after 和 prior_translated 仅供理解，不翻译、不输出；'
        'prior_translated 只含已批准译文的 id 与译文。',
        '按原文最可能的语义直译；原文来自 ASR，可能有识别错误。不要解释、不要补充原文没有的信息、不要编造定义。',
        '严格保留数字、单位、正负号、否定词和专名。若语义不确定，宁可保持直译。',
        '不要输出思维过程、分析或推理内容，只输出最终 JSON。',
    ]
    if glossary:
        lines.append('术语（仅当原文出现时使用，不要添加原文没有的定义）：' + '、'.join(glossary) + '。')
    if topic:
        lines.append('领域背景（仅供理解，不要补充原文没有的内容）：' + topic)
    lines.append('sentence_groups 标明同一句中的字幕 ID。先结合整句理解，再按各条原文分配译文；允许以逗号结尾，勿提前译出下一条的结论。')
    if strict:
        lines.append('上一次响应未通过严格校验；请重新生成完整 JSON，并确保 id 完全对应。')
    if focused:
        lines.append('请重点复核数字、单位、正负号和否定含义，并保持相邻句子的指代一致。')
    return '\n'.join(lines)


def _payload_for(job, start, end, focused=False, only_ids=None):
    units = job['units'][start:end]
    budgets = job.get('budgets') or {}
    source_limit = int(budgets.get('source', VISIBLE_SOURCE_TOKENS))
    before_cap = int(budgets.get('before', PRECEDING_SOURCE_TOKENS))
    after_cap = int(budgets.get('after', FOLLOWING_SOURCE_TOKENS))
    translate = [{'id': item['id'], 'text': item['text']} for unit in units for item in unit
                 if only_ids is None or item['id'] in only_ids]
    target_tokens = sum(estimate_tokens(item['text']) for item in translate)
    # Give immediately adjacent sibling units priority over distant context on each side.
    room = max(0, source_limit - target_tokens)
    near_before, near_before_tokens = [], 0
    for unit in reversed(job['units'][:start]):
        text = _unit_text({'rows': unit}); cost = estimate_tokens(text)
        if near_before_tokens + cost > before_cap or cost > room:
            break
        near_before.append(text); near_before_tokens += cost; room -= cost
    near_before.reverse()
    near_after, near_after_tokens = [], 0
    for unit in job['units'][end:]:
        text = _unit_text({'rows': unit}); cost = estimate_tokens(text)
        if near_after_tokens + cost > after_cap or cost > room:
            break
        near_after.append(text); near_after_tokens += cost; room -= cost
    distant_before, distant_before_tokens = [], 0
    for text in reversed(job['before']):
        cost = estimate_tokens(text)
        if near_before_tokens + distant_before_tokens + cost > before_cap or cost > room:
            break
        distant_before.append(text); distant_before_tokens += cost; room -= cost
    distant_before.reverse()
    distant_after, distant_after_tokens = [], 0
    for text in job['after']:
        cost = estimate_tokens(text)
        if near_after_tokens + distant_after_tokens + cost > after_cap or cost > room:
            break
        distant_after.append(text); distant_after_tokens += cost; room -= cost
    before = distant_before + near_before
    after = near_after + distant_after
    if focused:
        before = before[-8:]
        after = after[:8]
    before_tokens = sum(estimate_tokens(text) for text in before)
    after_tokens = sum(estimate_tokens(text) for text in after)
    payload = {'source_language': job['source_language'], 'target_language': job['target_language'],
        'glossary': job['glossary'], 'topic': job['topic'],
        'context_before': before, 'context_after': after,
        'prior_translated': list(job['prior']), 'translate': translate}
    grouped = [[row['id'] for row in unit if only_ids is None or row['id'] in only_ids] for unit in units]
    payload['sentence_groups'] = [ids for ids in grouped if len(ids)>1]
    if only_ids is not None:
        # Associate read-only neighbours with their cue even for disjoint repairs.
        all_rows = [row for unit in units for row in unit]
        remaining = [before_cap, after_cap]
        room = max(0,source_limit-target_tokens)
        neighbours = []
        for index,row in enumerate(all_rows):
            if row['id'] not in only_ids:continue
            for side,offset in enumerate((-1,1)):
                pos=index+offset
                if not 0<=pos<len(all_rows) or all_rows[pos]['id'] in only_ids:continue
                value=all_rows[pos]['text']; cost=estimate_tokens(value)
                if cost<=remaining[side] and cost<=room:
                    neighbours.append({'for':row['id'],('before','after')[side]:value})
                    remaining[side]-=cost;room-=cost
        if neighbours:payload['cue_context']=neighbours
        # Give the adjacent cue precedence over distant context on each side.
        for side,(context,cost) in enumerate(((before,before_tokens),(after,after_tokens))):
            allowance=min(remaining[side],room)
            while context and cost>allowance:
                cost-=estimate_tokens(context.pop(0 if side==0 else -1))
                if side==0:payload['prior_translated']=[]
            room-=cost
    if job.get('preferred_names'):
        payload['preferred_names']=job['preferred_names']
    return payload


def _json_tokens(value):
    return estimate_tokens(json.dumps(value, ensure_ascii=False, separators=(',', ':')))


def _fit_request(job, payload, strict, focused):
    """Trim only read-only context; never truncate target cues or invent success."""
    cap = job['budgets']['capability']
    context_limit = max(256, int(cap['context_tokens']))
    max_output = max(256, int(cap['max_output']))
    allowed = max(256, context_limit - max_output - 256)
    budgets = job.get('budgets') or {}
    source_limit = int(budgets.get('source', VISIBLE_SOURCE_TOKENS))
    target_tokens = sum(estimate_tokens(item.get('text', ''))
                        for item in payload.get('translate', []))
    # Source-side caps are independent of prompt/JSON/output overhead. If a
    # persisted or split payload carries more read-only source context than
    # allowed, drop context; never trim or merge target cues.
    before_list = payload.get('context_before', [])
    after_list = payload.get('context_after', [])
    before_cost = sum(estimate_tokens(text) for text in before_list)
    after_cost = sum(estimate_tokens(text) for text in after_list)
    while target_tokens + before_cost + after_cost > source_limit and (before_list or after_list):
        if len(before_list) >= len(after_list):
            before_cost -= estimate_tokens(before_list.pop(0))
            payload['prior_translated']=[]
        else:
            after_cost -= estimate_tokens(after_list.pop())
    glossary = list(payload.get('glossary') or [])
    preferred_names = list(payload.get('preferred_names') or [])
    topic = payload.get('topic', '')
    while True:
        if preferred_names or 'preferred_names' in payload:
            excerpts = [row['text'] for row in payload['translate']]
            excerpts.extend(payload['context_before']+payload['context_after'])
            excerpts.extend(row.get('before',row.get('after','')) for row in payload.get('cue_context',[]))
            visible = ' '.join(excerpts)
            payload['preferred_names']=[entry for entry in preferred_names if _term_present(entry['source'],visible)]
        payload['glossary'] = glossary
        payload['topic'] = topic
        system = build_system_prompt(job['target_language'], glossary, topic,
            strict=strict, focused=focused)
        if payload.get('preferred_names'):
            system+='\npreferred_names 是用户在此领域和目标语言指定的首选译名；在语义匹配时优先于参考译文。'
        if payload.get('cue_context'):
            system+='\ncue_context 仅提供对应字幕前后的原文供参考。'
        total = estimate_tokens(system) + _json_tokens(payload) + 128
        if total <= allowed:
            return payload, system
        # Context is read-only. Drop the farthest sentence first; prior
        # translations, glossary and topic come after that.
        if payload.get('cue_context'):
            payload['cue_context'].pop()
        elif payload['context_before'] or payload['context_after']:
            if len(payload['context_before']) >= len(payload['context_after']):
                payload['context_before'].pop(0)
                payload['prior_translated']=[]
            else:
                payload['context_after'].pop()
        elif payload['prior_translated']:
            payload['prior_translated'].pop(0)
        elif glossary:
            glossary.pop()
        elif payload.get('preferred_names'):
            preferred_names=payload['preferred_names'][:-1]
        elif topic:
            topic = ''
        else:
            raise BatchTranslationError('请求内容超过服务上下文上限；未发送请求，原文和时间轴保留')


def suspicious_flags(sources, translations):
    """Useful review flags only; this is not a semantic correctness guarantee."""
    flags = []
    for ident, source in sources.items():
        target = translations.get(ident, '')
        source_numbers,source_units = quantities(source)
        target_numbers,target_units = quantities(target)
        if source_numbers != target_numbers:
            flags.append({'id': ident, 'kind': 'quantity',
                'source': source[:120], 'target': target[:120]})
        if source_units != target_units:
            flags.append({'id': ident, 'kind': 'unit',
                'source': source[:120], 'target': target[:120]})
        if bool(_NEGATION_RE.search(source)) != bool(_NEGATION_RE.search(target)):
            flags.append({'id': ident, 'kind': 'negation',
                'source': source[:120], 'target': target[:120]})
        # Flag an explicit reversal; absence of a known expression in a third
        # language provides no evidence about its upper/lower direction.
        bounds = lambda text: (bool(_UPPER_BOUND.search(text)),bool(_LOWER_BOUND.search(text)))
        original,translated = bounds(source),bounds(target)
        if sum(original)==sum(translated)==1 and original!=translated:
            flags.append({'id':ident,'kind':'bound','source':source[:120],'target':target[:120]})
    return flags


class FileBatchTranslator(QThread):
    """One bounded provider request at a time; runs are isolated by run_id."""
    batch_done = Signal(object)
    batch_failed = Signal(object)

    def __init__(self, parent=None, transport=None):
        super().__init__(parent)
        self.jobs = queue.Queue(maxsize=128)
        self.transport = transport
        self._cancel = {}
        self._cancel_lock = threading.Lock()
        self._shutdown = threading.Event()

    def enqueue(self, job):
        # Only clear a previously set cancel latch on explicit resume; keep an
        # active (unset) event so cancel_run still reaches in-flight batches.
        with self._cancel_lock:
            key = (job.get('session_id'), job.get('run_id'))
            existing = self._cancel.get(key)
            if existing is not None and existing.is_set():
                self._cancel.pop(key, None)
        try:
            self.jobs.put_nowait(job); return True
        except queue.Full:
            return False

    def cancel_run(self, session_id, run_id):
        with self._cancel_lock:
            event = self._cancel.setdefault((session_id, run_id), threading.Event())
            event.set()
        self._drop_queued(session_id, run_id)

    def _drop_queued(self, session_id, run_id):
        with self.jobs.mutex:
            retained, dropped = [], 0
            for item in self.jobs.queue:
                if item is not None and item.get('session_id') == session_id and item.get('run_id') == run_id:
                    dropped += 1
                else:
                    retained.append(item)
            self.jobs.queue.clear(); self.jobs.queue.extend(retained)
            self.jobs.unfinished_tasks = max(0, self.jobs.unfinished_tasks - dropped)
            self.jobs.not_full.notify_all()

    def cancel_all(self):
        with self._cancel_lock:
            for key in list(self._cancel):
                self._cancel[key].set()
            self._cancel.clear()
        with self.jobs.mutex:
            retained = [item for item in self.jobs.queue if item is None]
            dropped = len(self.jobs.queue) - len(retained)
            self.jobs.queue.clear(); self.jobs.queue.extend(retained)
            self.jobs.unfinished_tasks = max(0, self.jobs.unfinished_tasks - dropped)
            self.jobs.not_full.notify_all()

    def stop(self):
        self.cancel_all(); self._shutdown.set()
        try: self.jobs.put_nowait(None)
        except queue.Full: pass

    def _event(self, session_id, run_id):
        """Every in-flight job holds a stable event so cancellation can reach it."""
        with self._cancel_lock:
            return self._cancel.setdefault((session_id, run_id), threading.Event())

    def _client_post(self, url, headers, body, timeout):
        if self.transport is not None:
            return self.transport.post(url, headers=headers, json=body, timeout=timeout, allow_redirects=False)
        # requests.post creates an isolated session per call, so an abandoned
        # daemon request can never race a resumed request through a shared pool.
        return requests.post(url, headers=headers, json=body, timeout=timeout, allow_redirects=False)

    def _post_cancellable(self, url, headers, body, timeout, cancel):
        """Run one billable HTTP call under the shared single-request slot.

        The QThread may leave while the daemon helper is still waiting on the
        socket. That helper keeps the slot until the socket actually returns or
        fails; a subsequent run therefore waits instead of issuing another
        billable request. The helper performs no Qt callbacks or DB writes.
        """
        _HTTP_SLOT.acquire(cancel, self._shutdown)
        if self._shutdown.is_set() or (cancel is not None and cancel.is_set()):
            _HTTP_SLOT.release()
            raise BatchCancelled('批量翻译已取消')
        result = {}
        done = threading.Event()
        def call():
            try:
                result['response'] = self._client_post(url, headers, body, timeout)
            except BaseException as error:
                result['error'] = error
            finally:
                # Release only after the socket call has returned or failed.
                _HTTP_SLOT.release()
                done.set()
        thread = threading.Thread(target=call, daemon=True, name='file-batch-http')
        try:
            thread.start()
        except BaseException:
            _HTTP_SLOT.release()
            done.set()
            raise
        while not done.wait(0.1):
            if self._shutdown.is_set() or (cancel is not None and cancel.is_set()):
                raise BatchCancelled('批量翻译已取消')
        if 'error' in result:
            raise result['error']
        return result.get('response')

    def run(self):
        while not self._shutdown.is_set():
            job = self.jobs.get()
            if job is None or self._shutdown.is_set():
                break
            session_id, run_id = job['session_id'], job['run_id']
            cancel = self._event(session_id, run_id)
            try:
                if cancel is not None and cancel.is_set():
                    raise BatchCancelled('批量翻译已取消')
                result = self._translate(job, cancel)
                self.batch_done.emit({'session_id': session_id, 'run_id': run_id,
                    'batch_id': job['batch_id'], 'claim': job['claim'], **result})
            except BatchCancelled:
                self.batch_failed.emit({'session_id': session_id, 'run_id': run_id,
                    'batch_id': job['batch_id'], 'claim': job['claim'], 'cancelled': True,
                    'error': '批量翻译已取消'})
            except (BatchTranslationError, TranslationResponseError, ValueError, KeyError,
                    TypeError, IndexError) as error:
                self.batch_failed.emit({'session_id': session_id, 'run_id': run_id,
                    'batch_id': job['batch_id'], 'claim': job['claim'], 'cancelled': False,
                    'error': str(error) or '批量翻译失败'})
            except Exception:
                self.batch_failed.emit({'session_id': session_id, 'run_id': run_id,
                    'batch_id': job['batch_id'], 'claim': job['claim'], 'cancelled': False,
                    'error': '批量翻译发生未预期错误，可稍后重试'})
            finally:
                with self._cancel_lock:
                    key = (session_id, run_id)
                    if self._cancel.get(key) is cancel:
                        with self.jobs.mutex:
                            has_more = any(
                                item is not None and item.get('session_id') == session_id and item.get('run_id') == run_id
                                for item in self.jobs.queue)
                        if not has_more:
                            self._cancel.pop(key, None)
                self.jobs.task_done()

    def _translate(self, job, cancel):
        results, requests_made = {}, 0
        subsets = [(0, len(job['units']), 0)]
        while subsets:
            start, end, depth = subsets.pop(0)
            attempts = 0; output_scale = 1.0; only_ids = None; repair_strict = False
            while True:
                if self._shutdown.is_set() or (cancel is not None and cancel.is_set()):
                    raise BatchCancelled('批量翻译已取消')
                unit_count = end - start
                target_tokens = sum(estimate_tokens(item['text'])
                    for unit in job['units'][start:end] for item in unit)
                source_limit = int(job['budgets'].get('source', VISIBLE_SOURCE_TOKENS))
                if target_tokens > source_limit:
                    # Never hide a source-window overrun. Multiple natural
                    # units can be split; one oversized cue cannot be split
                    # without breaking its ID/timestamp contract.
                    if unit_count > 1 and depth < MAX_SPLIT_DEPTH:
                        middle = start + unit_count // 2
                        subsets.insert(0, (middle, end, depth + 1))
                        subsets.insert(0, (start, middle, depth + 1))
                        break
                    raise BatchTranslationError(
                        f'目标字幕约 {target_tokens} tokens，超过单批源文预算 '
                        f'{source_limit}；未发送请求，原文和时间轴保留')
                projected_output = max(512, int(target_tokens * 2.4 + 256))
                if projected_output > job['budgets']['output_limit']:
                    if unit_count > 1 and depth < MAX_SPLIT_DEPTH:
                        middle = start + unit_count // 2
                        subsets.insert(0, (middle, end, depth + 1))
                        subsets.insert(0, (start, middle, depth + 1))
                        break
                    raise BatchTranslationError(
                        f'目标字幕约 {target_tokens} tokens，超过服务可用输出预算 '
                        f'{job["budgets"]["output_limit"]}；未发送请求，原文和时间轴保留')
                if requests_made >= MAX_REQUESTS_PER_BATCH:
                    raise BatchTranslationError('该批次多次重试仍未通过校验，已停止重试')
                budget_state = {'used': requests_made}
                try:
                    remaining_http = max(1, MAX_REQUESTS_PER_BATCH - requests_made)
                    part = self._request(job, start, end, strict=repair_strict or attempts > 0 or depth > 0,
                        focused=False, output_scale=output_scale, cancel=cancel, only_ids=only_ids,
                        max_http_attempts=min(3, remaining_http), budget_state=budget_state)
                    requests_made = budget_state['used']
                    results.update(part)
                    break
                except MissingTranslations as error:
                    requests_made = budget_state['used']
                    if error.accepted and requests_made < MAX_REQUESTS_PER_BATCH:
                        results.update(error.accepted)
                        only_ids = error.missing
                        repair_strict = True
                        attempts = 0
                        continue
                    if attempts < MAX_STRICT_RETRIES and requests_made < MAX_REQUESTS_PER_BATCH:
                        attempts += 1
                        continue
                    raise BatchTranslationError(str(error)) from None
                except (TruncatedTranslation, TranslationResponseError) as error:
                    requests_made = budget_state['used']
                    unit_count = end - start
                    if only_ids is None and getattr(error, 'incomplete', False) and unit_count > 1 and depth < MAX_SPLIT_DEPTH:
                        middle = start + unit_count // 2
                        subsets.insert(0, (middle, end, depth + 1))
                        subsets.insert(0, (start, middle, depth + 1))
                        break
                    if attempts < MAX_STRICT_RETRIES and requests_made < MAX_REQUESTS_PER_BATCH:
                        attempts += 1; output_scale = max(output_scale, 1.5)
                        continue
                    raise BatchTranslationError(str(error)) from None
                except BatchRequestError as error:
                    requests_made = budget_state['used']
                    if error.retryable and attempts < MAX_STRICT_RETRIES and requests_made < MAX_REQUESTS_PER_BATCH:
                        attempts += 1
                        if cancel is not None:
                            cancel.wait(attempts)
                        else:
                            time.sleep(attempts)
                        continue
                    raise
                except BaseException:
                    requests_made = budget_state['used']
                    raise
        expected = {item['id'] for unit in job['units'] for item in unit}
        if set(results) != expected:
            raise BatchTranslationError('批量翻译结果未覆盖全部目标 ID')
        sources = {item['id']: item['text'] for unit in job['units'] for item in unit}
        flags = suspicious_flags(sources, results)
        if flags and requests_made < MAX_REQUESTS_PER_BATCH:
            if self._shutdown.is_set() or (cancel is not None and cancel.is_set()):
                raise BatchCancelled('批量翻译已取消')
            budget_state = {'used': requests_made}
            try:
                flagged_ids={flag['id'] for flag in flags}
                remaining_http = max(1, MAX_REQUESTS_PER_BATCH - requests_made)
                focused = self._request(job, 0, len(job['units']), strict=True,
                    focused=True, output_scale=1.2, cancel=cancel, only_ids=flagged_ids,
                    max_http_attempts=min(2, remaining_http), budget_state=budget_state)
                requests_made = budget_state['used']
                if set(focused) == flagged_ids:
                    results.update(focused)
                    flags = suspicious_flags(sources, results)
            except BatchCancelled:
                raise
            except (BatchTranslationError, TranslationResponseError):
                requests_made = budget_state['used']
        if self._shutdown.is_set() or (cancel is not None and cancel.is_set()):
            raise BatchCancelled('批量翻译已取消')
        return {'translations': results, 'flags': flags, 'requests': requests_made,
                'target_tokens': sum(estimate_tokens(text) for text in sources.values())}

    def _request(self, job, start, end, strict, focused, output_scale, cancel, only_ids=None, max_http_attempts=3, budget_state=None):
        payload = _payload_for(job, start, end, focused=focused, only_ids=only_ids)
        expected = [item['id'] for item in payload['translate']]
        source_tokens = sum(estimate_tokens(item['text']) for item in payload['translate'])
        max_tokens = max(512, min(job['budgets']['max_output'],
            int((source_tokens * 2.4 + 256) * output_scale)))
        payload, system = _fit_request(job, payload, strict, focused)
        url, headers, body = structured_request_payload(job['profile'], system,
            json.dumps(payload, ensure_ascii=False, separators=(',', ':')),
            max_tokens, key=job.get('key', ''), capability=job['budgets']['capability'])
        timeout = (10, 120) if job['budgets']['capability'].get('enabled') else (8, 50)
        last_error = None
        http_tries = max(1, int(max_http_attempts))
        for attempt in range(http_tries):
            if self._shutdown.is_set() or (cancel is not None and cancel.is_set()):
                raise BatchCancelled('批量翻译已取消')
            if budget_state is not None:
                budget_state['used'] += 1
            try:
                response = self._post_cancellable(url, headers, body, timeout, cancel)
                if self._shutdown.is_set() or (cancel is not None and cancel.is_set()):
                    raise BatchCancelled('批量翻译已取消')
            except requests.RequestException:
                last_error = BatchRequestError('连接失败或超时，请检查 API 地址和网络', retryable=True)
                if attempt < http_tries - 1:
                    if cancel is not None: cancel.wait(attempt + 1)
                    else: time.sleep(attempt + 1)
                    continue
                raise last_error
            status = int(getattr(response, 'status_code', 0))
            if status != 200:
                error = BatchRequestError(http_error_message(status), retryable=status in RETRYABLE_HTTP)
                if error.retryable and attempt < http_tries - 1:
                    delay = _retry_after_delay(response, attempt + 1, cap=15.0)
                    if cancel is not None: cancel.wait(delay)
                    else: time.sleep(delay)
                    continue
                raise error
            try:
                data = response.json()
            except (ValueError, TypeError):
                raise TranslationResponseError('响应不是有效 JSON', incomplete=True) from None
            return parse_structured_translations(job['profile']['protocol'], data, expected, recover_partial=True)
        raise last_error or BatchTranslationError('翻译请求失败')
