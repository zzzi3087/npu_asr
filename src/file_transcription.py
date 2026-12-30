"""Disk-backed file ASR; reuse the worker's exclusive NPU engine."""
from i18n import tr
from pathlib import Path
import tempfile
import time
import numpy as np
import soundfile as sf
from media_processing import check_cancel,probe,analyze,prepare
from streaming import Recognizer
from qwen_streaming import QwenRecognizer
from npu_punctuator import NPUPunctuator, is_available as punct_available, resegment_session_with_npu
from text_rules import is_cjk_text


def _apply_file_model_resegment(raw_events, language, duration_ms, cancel, emit, punctuator=None):
    """Re-segment non-CJK file captions with the offline Intel NPU punctuation model."""
    if not raw_events:
        return []
    sample = ' '.join((ev.get('text') or '') for ev in raw_events[:10])
    if is_cjk_text(sample):
        return raw_events
    active_punct = punctuator
    if active_punct is None:
        if not punct_available():
            return raw_events
        active_punct = NPUPunctuator()
    rows = [
        {
            'id': f'f{i}',
            'en': ev.get('text') or '',
            'start_ms': int(ev.get('audio_start_ms', 0)),
            'end_ms': int(ev.get('audio_end_ms', 0)),
        }
        for i, ev in enumerate(raw_events)
    ]
    emit('progress', {'stage': 'resegmenting', 'percent': 92, 'stage_percent': 0})

    def _on_prog(done, total):
        check_cancel(cancel)
        frac = done / max(1, total)
        emit('progress', {'stage': 'resegmenting', 'percent': 92 + 7 * frac, 'stage_percent': 100 * frac})

    new_rows = resegment_session_with_npu(
        rows, active_punct, language=language, cancel=cancel, progress=_on_prog,
    )
    if not new_rows:
        return raw_events
    template = raw_events[0]
    asr_model = template.get('asr_model', 'parakeet')
    src_lang = template.get('source_language', language or 'auto')
    out = []
    for idx, r in enumerate(new_rows):
        s_ms = max(0, min(int(r['start_ms']), max(0, duration_ms - 1)))
        e_ms = max(s_ms + 1, min(int(r['end_ms']), max(s_ms + 1, duration_ms)))
        out.append({
            'text': r['text'],
            'audio_start_ms': s_ms,
            'audio_end_ms': e_ms,
            'uncertain': bool(r.get('uncertain', False)),
            'approximate_timestamps': True,
            'boundary_reason': 'npu_punctuate_all',
            'sentence_id': idx,
            'asr_model': asr_model,
            'source_language': src_lang,
        })
    return out


def transcribe_file(engine,job,cancel,emit,recognizer_factory=None,punctuator=None):
    path=Path(job['path'])
    if not path.is_file():raise FileNotFoundError(tr('音频文件不存在或已被移动，请重新添加'))
    options=job['options'];check_cancel(cancel)
    emit('progress',{'stage':'analyzing','percent':0,'stage_percent':0})
    info=probe(path,cancel)
    def progress(stage,base,weight):
        def update(fraction,seconds):
            emit('progress',{'stage':stage,'percent':base+weight*(fraction or 0),
                'stage_percent':None if fraction is None else fraction*100,'seconds':seconds})
        return update
    raw_committed=[]
    duration=[info['duration']]
    use_model_punct=(punctuator is not None) or (recognizer_factory is None and punct_available())
    with tempfile.TemporaryDirectory(prefix='livecaptions-file-') as temp:
        stats=analyze(path,info,options,cancel,progress('analyzing',0,10))
        emit('analysis',stats);check_cancel(cancel)
        emit('progress',{'stage':'preparing','percent':10,'stage_percent':0})
        pcm=prepare(path,Path(temp),stats,cancel,progress('preparing',10,10))
        factory=recognizer_factory or (QwenRecognizer if getattr(engine,'streaming_mode','')=='utterance' else Recognizer)
        def result(kind,value):
            check_cancel(cancel)
            if kind=='committed':
                value=dict(value)
                # Last zero padding must not extend beyond the original file.
                end=int(duration[0]*1000)
                value['audio_start_ms']=max(0,min(int(value.get('audio_start_ms',0)),max(0,end-1)))
                value['audio_end_ms']=max(value['audio_start_ms']+1,min(int(value.get('audio_end_ms',end)),end))
                if use_model_punct:
                    raw_committed.append(value)
                    return
            if kind in ('committed','metrics'):emit(kind,value)
        # Files need stable final text, rather than repeated live preview decoding.
        interval=999999 if getattr(engine,'streaming_mode','')=='utterance' else 6.
        # Offline decoding has no meaningful wall clock; preserve the old
        # conservative boundaries and do not force timed final segments.
        file_options={} if getattr(engine,'streaming_mode','')=='utterance' else {'file_mode':True}
        recognizer=factory(engine,result,quiet=options.get('quiet',True),interval=interval,
            segmentation='sentence',agc=options.get('agc'),
            **({'legacy_segmentation':options.get('legacy_segmentation',False)} if factory is Recognizer else {}),
            final_delivery_enabled=False,**file_options)
        asr_span=72. if use_model_punct else 79.
        with sf.SoundFile(str(pcm)) as audio:
            if audio.samplerate!=16000 or audio.channels!=1:raise RuntimeError(tr('预处理音频格式不正确'))
            total=len(audio)
            if not total:raise ValueError(tr('音频文件为空'))
            duration[0]=total/16000;done=0;last=0.
            emit('progress',{'stage':'transcribing','percent':20,'stage_percent':0,'duration':duration[0]})
            while True:
                check_cancel(cancel)
                samples=audio.read(8192,dtype='float32')
                if not len(samples):break
                if not np.isfinite(samples).all():raise ValueError(tr('音频包含无效采样值'))
                for offset in range(0,len(samples),512):
                    check_cancel(cancel)
                    block=samples[offset:offset+512]
                    if len(block)<512:block=np.pad(block,(0,512-len(block)))
                    recognizer.push(block);recognizer.poll()
                done+=len(samples);now=time.monotonic()
                if now-last>=.2:
                    emit('progress',{'stage':'transcribing','percent':20+asr_span*done/total,
                        'stage_percent':100*done/total,'seconds':done/16000,'duration':duration[0]});last=now
            check_cancel(cancel);recognizer.poll(stop=True);check_cancel(cancel)
    if use_model_punct and raw_committed:
        language=options.get('source_language') or getattr(engine,'language','auto')
        final_events=_apply_file_model_resegment(
            raw_committed,language,int(duration[0]*1000),cancel,emit,punctuator=punctuator
        )
        for ev in final_events:
            check_cancel(cancel)
            emit('committed',ev)
    emit('progress',{'stage':'completed','percent':100,'stage_percent':100})
