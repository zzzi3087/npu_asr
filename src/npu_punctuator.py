"""Optional Intel NPU semantic punctuation & sentence-boundary engine.

Uses pinned ``punctuate-all-fp16`` (XLM-RoBERTa-base, 555 MB, on-demand
download via model_manager — never bundled in installer).

Used strictly by the ``sentence`` ("精校 · 整句优先") mode on the rolling
tail window (<=3 rows, <=20 s, <=85 words). Gracefully falls back to the
deterministic rule engine when the model is not downloaded, Intel NPU is
unavailable, or the text is outside the model's safe budget.
"""
import json
import re
import threading
import time
from pathlib import Path

from app_paths import DATA
from model_manager import model_dir, needs_download
from text_rules import (
    ABBREVIATIONS,
    EXTRA_ABBREVIATIONS,
    SENTENCE_END_ABBREVIATIONS,
    complete_text,
    incomplete_english_clause,
    is_cjk_text,
    is_english_predicate_continuation,
    rule_language,
    suspicious_terminal,
)

MODEL_ID = 'punctuate-all-fp16'
_SEQ_LEN = 128
_END_PROB_THRESHOLD = 0.56
_COMMA_PROB_THRESHOLD = 0.50
_CLAUSE_START_HINTS = frozenset((
    'and', 'so', 'but', 'if', 'then', 'when', 'while', 'because', 'however',
    'otherwise', 'anyway', 'again', 'also', 'instead', 'meanwhile', 'therefore',
    'now', 'here', 'there', 'this', 'that', 'these', 'those', 'it', 'they',
    'we', 'you', 'i', 'he', 'she', 'right', 'okay', 'ok', 'well', 'might',
    'maybe', 'another', 'one', 'many', 'most', 'some', 'all', 'every', 'each',
    'first', 'second', 'third', 'finally', 'next', 'even', 'for', 'in', 'on',
))
_ABBREV_RE = re.compile(r'(?:[A-Za-z]\.){2,}')
_STRIP_LEAD_RE = re.compile(r'^["“”(\[{]+')
_STRIP_TRAIL_RE = re.compile(r'[.,!?;:"“”()\[\]{}]+$')


def _cap_first(text):
    for i, ch in enumerate(text):
        if ch.isalpha():
            return text[:i] + ch.upper() + text[i + 1:] if 'a' <= ch <= 'z' else text
    return text


def _is_known_abbrev(word):
    clean = _STRIP_LEAD_RE.sub('', word).rstrip('"\'”’)]}')
    if not clean or not clean.endswith('.'):
        return False
    if _ABBREV_RE.fullmatch(clean):
        return True
    bare = clean[:-1].casefold()
    return (
        bare in ABBREVIATIONS
        or bare in EXTRA_ABBREVIATIONS
        or bare in SENTENCE_END_ABBREVIATIONS
        or (len(bare) == 1 and bare.isalpha())
    )


def _strip_word(word):
    cleaned = _STRIP_TRAIL_RE.sub('', _STRIP_LEAD_RE.sub('', word)).lower()
    return cleaned or word.lower()


def _asr_break_flags(raw_words):
    """Mark tokens where ASR prosody/capitalization suggests a sentence break.

    Never splits on its own: it only relaxes the NPU probability threshold from
    ``0.58`` to ``0.36`` when both ASR and the semantic NPU model agree.
    Avoids proper nouns by requiring either a non-abbreviation terminal or a
    capitalized common clause-opening word on the next token.
    """
    n = len(raw_words)
    flags = [False] * n
    for i in range(n - 1):
        cur = raw_words[i]
        nxt = raw_words[i + 1]
        cur_end = cur.endswith(('.', '?', '!')) and not _is_known_abbrev(cur)
        nxt_clean = _STRIP_TRAIL_RE.sub('', _STRIP_LEAD_RE.sub('', nxt)).lower()
        nxt_cap_clause = bool(nxt[:1].isupper() and nxt_clean in _CLAUSE_START_HINTS)
        if cur_end or nxt_cap_clause:
            flags[i] = True
    return flags


def _guard_allows_split(left_words, right_words, language='auto'):
    if len(left_words) < 2 or not right_words:
        return False
    left_txt = ' '.join(left_words)
    right_txt = ' '.join(right_words[:8])
    guards = rule_language(left_txt + ' ' + right_txt, language)
    if suspicious_terminal(left_txt, right_txt, guards):
        return False
    # Preserve explicit '.' / '?' when checking complete_text & incomplete_english_clause
    # so sentence-final demonstratives ("...to doing this.") and embedded WH copulas pass.
    if not complete_text(left_txt, guards):
        return False
    if guards == 'English':
        if incomplete_english_clause(left_txt, 'English'):
            return False
        if is_english_predicate_continuation(right_txt, 'English'):
            return False
    return True


def is_available():
    """Cheap check (no model load) whether the optional NPU model is present."""
    try:
        return not needs_download(MODEL_ID)
    except Exception:
        return False


def _pause_adjusted_threshold(gap_ms, base=0.58):
    """Lower the averaged end-of-sentence threshold only at real acoustic pauses.

    4x overlapping probability averaging suppresses edge-token false positives
    inside continuous speech, so keeping ``base=0.58`` at ``gap==0`` prevents
    mid-sentence breaks while real silences (>=0.8s) allow cleaner splits.
    """
    if gap_ms >= 2500:
        return min(base, 0.28)
    if gap_ms >= 1500:
        return min(base, 0.35)
    if gap_ms >= 800:
        return min(base, 0.44)
    return base


class NPUPunctuator:
    """Lazy, thread-safe OpenVINO Intel NPU wrapper for punctuate-all FP16."""

    def __init__(self, directory=None, device='NPU', seq_len=_SEQ_LEN, threshold=_END_PROB_THRESHOLD):
        self._explicit_dir = Path(directory) if directory else None
        self.device = device
        self.seq_len = seq_len
        self.threshold = threshold
        self._lock = threading.Lock()
        self._ready = False
        self._failed = False
        self._tok = None
        self._id2label = {}
        self._pad_id = 1
        self._req = None
        self.exec_device = ''
        self.last_error = ''

    def _ensure_loaded(self):
        if self._ready:
            return True
        if self._failed:
            return False
        with self._lock:
            if self._ready:
                return True
            if self._failed:
                return False
            try:
                if self._explicit_dir is not None:
                    folder = self._explicit_dir
                else:
                    if needs_download(MODEL_ID):
                        return False
                    folder = model_dir(MODEL_ID)
                import openvino as ov
                from tokenizers import Tokenizer
                core = ov.Core()
                if self.device == 'NPU' and 'NPU' not in core.available_devices:
                    self._failed = True
                    self.last_error = 'Intel NPU unavailable'
                    return False
                cache_dir = DATA / 'ov-cache'
                cache_dir.mkdir(parents=True, exist_ok=True)
                core.set_property({'CACHE_DIR': str(cache_dir)})
                cfg = json.loads((folder / 'config.json').read_text(encoding='utf-8'))
                self._id2label = {int(k): v for k, v in cfg['id2label'].items()}
                self._pad_id = int(cfg.get('pad_token_id', 1))
                self._tok = Tokenizer.from_file(str(folder / 'tokenizer.json'))
                onnx_path = folder / 'model_fp16.onnx'
                if not onnx_path.is_file():
                    onnx_path = folder / 'onnx' / 'model_fp16.onnx'
                model = core.read_model(str(onnx_path))
                model.reshape({inp.any_name: [1, self.seq_len] for inp in model.inputs})
                compiled = core.compile_model(model, self.device)
                self._req = compiled.create_infer_request()
                self.exec_device = str(compiled.get_property('EXECUTION_DEVICES'))
                self._ready = True
                return True
            except Exception as exc:
                self._failed = True
                self.last_error = str(exc)
                return False

    def predict_probs(self, raw_words):
        """Return ``(N, num_labels)`` softmax float32 probability array or ``None``."""
        if not raw_words or not self._ensure_loaded():
            return None
        import numpy as np
        clean = [_strip_word(w) for w in raw_words]
        with self._lock:
            enc = self._tok.encode(clean, is_pretokenized=True)
            n_tok = len(enc.ids)
            if n_tok <= 0 or n_tok > self.seq_len:
                return None
            ids = np.full((1, self.seq_len), self._pad_id, dtype=np.int64)
            mask = np.zeros((1, self.seq_len), dtype=np.int64)
            ids[0, :n_tok] = enc.ids[:n_tok]
            mask[0, :n_tok] = 1
            res = self._req.infer({'input_ids': ids, 'attention_mask': mask})
            logits = res['logits'][0, :n_tok]
        mx = logits.max(axis=-1, keepdims=True)
        ex = np.exp(logits - mx)
        probs = ex / ex.sum(axis=-1, keepdims=True)
        word_last = {}
        for ti, wi in enumerate(enc.word_ids[:n_tok]):
            if wi is not None:
                word_last[wi] = ti
        n_lbl = probs.shape[-1]
        out = np.zeros((len(raw_words), n_lbl), dtype=np.float32)
        out[:, 0] = 1.0
        for wi in range(len(raw_words)):
            ti = word_last.get(wi)
            if ti is not None:
                out[wi] = probs[ti]
        return out

    def _decode_probs(self, raw_words, probs, threshold=None, pauses_after=None, asr_breaks=None):
        import numpy as np
        base_th = self.threshold if threshold is None else threshold
        out = []
        for wi, orig in enumerate(raw_words):
            p = probs[wi]
            p_end = float(p[1] + p[3])
            lbl = self._id2label.get(int(np.argmax(p)), '0')
            gap = int(pauses_after[wi]) if pauses_after and wi < len(pauses_after) else 0
            asr_hint = bool(asr_breaks and wi < len(asr_breaks) and asr_breaks[wi])
            th = _pause_adjusted_threshold(gap, base_th)
            if asr_hint:
                th = min(th, 0.36)
            bare = re.sub(r'[.,?]+$', '', orig)
            if (
                (lbl in ('.', '?') and p_end >= th)
                or p_end >= max(th + 0.04, 0.62)
                or ((gap >= 1200 or asr_hint) and p_end >= th)
            ):
                mark = '?' if p[3] > p[1] else '.'
                out.append((bare + mark, True))
            elif lbl == ',' and float(p[2]) >= _COMMA_PROB_THRESHOLD:
                out.append((bare + ',', False))
            else:
                if orig.endswith('!'):
                    out.append((orig, True))
                elif orig.endswith('.') and not _is_known_abbrev(orig):
                    out.append((bare, False))
                else:
                    out.append((orig, False))
        return out

    def predict(self, raw_words, pauses_after=None, asr_breaks=None):
        """Return ``[(word_text, is_sentence_end), ...]`` or ``None`` if unavailable."""
        probs = self.predict_probs(raw_words)
        if probs is None:
            return None
        return self._decode_probs(raw_words, probs, pauses_after=pauses_after, asr_breaks=asr_breaks)


def plan_npu_tail_revision(rows, punctuator, language='auto',
                           max_back=2, max_age_ms=20000, max_revisions=2, max_words=85):
    """Build an atomic tail re-boundary action using ``NPUPunctuator``.

    Returns ``None`` when no change is needed or the model is unavailable.
    """
    if not punctuator or not rows or len(rows) < 2:
        return None
    tail = list(rows[-(max_back + 1):])
    newest_end = int(tail[-1].get('end_ms', 0))
    # Keep only contiguous unpinned rows inside age & revision bounds.
    selected = []
    for row in reversed(tail):
        if row.get('pinned'):
            break
        if int(row.get('revision', 0)) >= max_revisions:
            break
        if newest_end - int(row.get('start_ms', newest_end)) > max_age_ms and selected:
            break
        selected.append(row)
    selected.reverse()
    if len(selected) < 2:
        return None
    all_words = []
    meta = []
    pauses_after = []
    for ir, rw in enumerate(selected):
        txt = (rw.get('en') or '').strip()
        if not txt or is_cjk_text(txt):
            return None
        ws = txt.split()
        s_ms = int(rw.get('start_ms', 0))
        e_ms = max(s_ms + 1, int(rw.get('end_ms', s_ms + 500)))
        next_gap = 0 if ir == len(selected) - 1 else max(0, int(selected[ir + 1].get('start_ms', e_ms)) - e_ms)
        for j, w in enumerate(ws):
            all_words.append(w)
            t_s = s_ms + int((e_ms - s_ms) * j / max(1, len(ws)))
            t_e = s_ms + int((e_ms - s_ms) * (j + 1) / max(1, len(ws)))
            meta.append((t_s, max(t_s + 1, t_e)))
            pauses_after.append(next_gap if j == len(ws) - 1 else 0)
    if len(all_words) < 4 or len(all_words) > max_words:
        return None
    if hasattr(punctuator, 'predict_probs'):
        preds = punctuator.predict(all_words, pauses_after=pauses_after, asr_breaks=_asr_break_flags(all_words))
    else:
        preds = punctuator.predict(all_words)
    if preds is None:
        return None
    groups = []
    cur_w, cur_m = [], []
    for idx, ((pw, is_end), mt) in enumerate(zip(preds, meta)):
        cur_w.append(pw)
        cur_m.append(mt)
        if is_end and len(cur_w) >= 2:
            rest = [x[0] for x in preds[idx + 1:]]
            if rest and not _guard_allows_split(cur_w, rest, language):
                cur_w[-1] = re.sub(r'\.+$', '', cur_w[-1])
                continue
            groups.append((cur_w, cur_m, True))
            cur_w, cur_m = [], []
    if cur_w:
        groups.append((cur_w, cur_m, False))
    new_texts = [_cap_first(' '.join(gw)) for gw, _, _ in groups]
    old_texts = [(r.get('en') or '').strip() for r in selected]
    if new_texts == old_texts:
        return None
    return {
        'kind': 'replace',
        'row_ids': [r['id'] for r in selected],
        'new_texts': new_texts,
        'timings': [(gm[0][0], max(gm[0][0] + 1, gm[-1][1])) for _, gm, _ in groups],
        'uncertain': [not cl and not complete_text(nt, rule_language(nt, language))
                      for nt, (_, _, cl) in zip(new_texts, groups)],
        'reason': 'npu_punctuate_all',
    }


def _strip_existing_punct_token(word):
    """Remove existing sentence/clause punctuation while keeping abbreviations and decimals."""
    if _is_known_abbrev(word):
        return word
    # Preserve decimals / formulas like 3.14 or e.g.
    if re.search(r'\d\.\d', word):
        return re.sub(r'[,!?;:"“”()\[\]{}。，！？；：]+$', '', word) or word
    cleaned = re.sub(r'[.,!?;:。，！？；：]+$', '', word)
    cleaned = re.sub(r'^["“”(\[{]+', '', cleaned)
    return cleaned or word


def _predict_chunked(words, punctuator, window=72, margin=10):
    """Predict punctuation across an arbitrarily long word list with overlapping windows."""
    n = len(words)
    if n == 0:
        return []
    if n <= window:
        preds = punctuator.predict(words)
        if preds is not None:
            return preds
        if n <= 16:
            return [(w, False) for w in words]
        mid = n // 2
        return _predict_chunked(words[:mid], punctuator, window=mid, margin=0) + \
               _predict_chunked(words[mid:], punctuator, window=n - mid, margin=0)
    out = [None] * n
    stride = max(16, window - 2 * margin)
    pos = 0
    while pos < n:
        end = min(n, pos + window)
        chunk = words[pos:end]
        preds = punctuator.predict(chunk)
        if preds is None:
            # Subword overflow (>128): recurse with smaller window
            smaller = max(16, len(chunk) // 2)
            preds = _predict_chunked(chunk, punctuator, window=smaller, margin=min(4, smaller // 6))
        keep_lo = 0 if pos == 0 else margin
        keep_hi = len(chunk) if end == n else len(chunk) - margin
        for k in range(keep_lo, keep_hi):
            out[pos + k] = preds[k]
        if end == n:
            break
        pos += stride
    return [p if p is not None else (words[i], False) for i, p in enumerate(out)]


def _predict_probs_averaged(words, punctuator, window=64, stride=16, cancel=None, progress=None,
                            pauses_after=None, asr_breaks=None):
    """Score every word with 4x overlapping sliding windows and average probabilities.

    When latency is not a constraint (manual full re-segmentation), averaging
    softmax distributions across left/center/right context windows gives much
    cleaner, more consistent sentence boundaries than a single pass.
    Falls back gracefully to ``predict()`` for lightweight mock punctuators.
    """
    n = len(words)
    if n == 0:
        return []
    if not hasattr(punctuator, 'predict_probs'):
        return punctuator.predict(words)
    import numpy as np

    def score_slice(slice_words):
        probs = punctuator.predict_probs(slice_words)
        if probs is not None:
            return probs
        if len(slice_words) <= 12:
            arr = np.zeros((len(slice_words), 4), dtype=np.float32)
            arr[:, 0] = 1.0
            return arr
        mid = len(slice_words) // 2
        left = score_slice(slice_words[:mid])
        right = score_slice(slice_words[mid:])
        return np.vstack([left, right])

    if n <= window:
        probs = score_slice(words)
        if progress:
            progress(n, n)
        return punctuator._decode_probs(words, probs, threshold=0.58, pauses_after=pauses_after, asr_breaks=asr_breaks)

    n_lbl = max(4, len(getattr(punctuator, '_id2label', {})) or 4)
    acc = np.zeros((n, n_lbl), dtype=np.float32)
    weights = np.zeros((n, 1), dtype=np.float32)
    starts = list(range(0, max(1, n - window + 1), stride))
    if starts[-1] + window < n:
        starts.append(n - window)
    total = len(starts)
    for step, pos in enumerate(starts, 1):
        if cancel and cancel.is_set():
            return None
        end = min(n, pos + window)
        probs = score_slice(words[pos:end])
        length = end - pos
        for k in range(length):
            # Mild triangular weight favors center tokens with balanced context.
            edge_dist = min(k + 1, length - k)
            w = 1.0 if (pos == 0 and k < 8) or (end == n and k >= length - 8) else min(1.0, edge_dist / 8.0)
            acc[pos + k] += probs[k] * w
            weights[pos + k] += w
        if progress:
            progress(step, total)
    weights[weights == 0] = 1.0
    avg = acc / weights
    return punctuator._decode_probs(words, avg, threshold=0.58, pauses_after=pauses_after, asr_breaks=asr_breaks)


def resegment_session_with_npu(rows, punctuator, language='auto', silence_gap_ms=3000,
                               cancel=None, progress=None):
    """Fully re-punctuate and re-segment a completed session using ``NPUPunctuator``.

    Strips existing ASR punctuation (keeping abbreviations/decimals) and uses
    4x overlapping probability-averaged NPU windows with acoustic pause-aware
    thresholds for high offline accuracy without gluing across long silences.
    """
    if not rows or not punctuator or not punctuator._ensure_loaded():
        return None
    # Group into continuous utterances separated only by long silence gaps.
    runs = []
    cur = []
    for row in rows:
        txt = (row.get('en') or '').strip()
        if not txt:
            continue
        if is_cjk_text(txt):
            return None
        if cur:
            prev = cur[-1]
            gap = int(row.get('start_ms', 0)) - int(prev.get('end_ms', 0))
            if gap > silence_gap_ms:
                runs.append(cur)
                cur = []
        cur.append(row)
    if cur:
        runs.append(cur)
    if not runs:
        return None
    total_words = sum(len((r.get('en') or '').split()) for run in runs for r in run)
    done_words = 0
    new_rows = []
    for run in runs:
        if cancel and cancel.is_set():
            return None
        raw_words = []
        flat_words = []
        meta = []
        pauses_after = []
        for ir, rw in enumerate(run):
            ws = (rw.get('en') or '').strip().split()
            s_ms = int(rw.get('start_ms', 0))
            e_ms = max(s_ms + 1, int(rw.get('end_ms', s_ms + 500)))
            next_gap = 0 if ir == len(run) - 1 else max(0, int(run[ir + 1].get('start_ms', e_ms)) - e_ms)
            for j, w in enumerate(ws):
                raw_words.append(w)
                flat_words.append(_strip_existing_punct_token(w))
                t_s = s_ms + int((e_ms - s_ms) * j / max(1, len(ws)))
                t_e = s_ms + int((e_ms - s_ms) * (j + 1) / max(1, len(ws)))
                meta.append((t_s, max(t_s + 1, t_e)))
                pauses_after.append(next_gap if j == len(ws) - 1 else 0)
        if not flat_words:
            continue
        base_done = done_words

        def _run_progress(step, total):
            if progress:
                frac = step / max(1, total)
                progress(base_done + int(len(flat_words) * frac), max(1, total_words))

        preds = _predict_probs_averaged(
            flat_words, punctuator, cancel=cancel, progress=_run_progress,
            pauses_after=pauses_after, asr_breaks=_asr_break_flags(raw_words),
        )
        if preds is None:
            return None
        done_words += len(flat_words)
        groups = []
        gw, gm = [], []
        for idx, ((pw, is_end), mt) in enumerate(zip(preds, meta)):
            gw.append(pw)
            gm.append(mt)
            if is_end and len(gw) >= 2:
                rest = [x[0] for x in preds[idx + 1:idx + 9]]
                if rest and not _guard_allows_split(gw, rest, language):
                    gw[-1] = re.sub(r'\.+$', '', gw[-1])
                    continue
                groups.append((gw, gm, True))
                gw, gm = [], []
        if gw:
            groups.append((gw, gm, False))
        for g_words, g_meta, closed in groups:
            text = _cap_first(' '.join(g_words)).strip()
            if not text:
                continue
            guards = rule_language(text, language)
            new_rows.append({
                'text': text,
                'start_ms': g_meta[0][0],
                'end_ms': max(g_meta[0][0] + 1, g_meta[-1][1]),
                'uncertain': not closed and not complete_text(text, guards),
                'timing': 'approximate',
            })
    return new_rows or None
