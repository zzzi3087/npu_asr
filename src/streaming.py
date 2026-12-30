"""Silero VAD, continuous resampling, and time-constrained window alignment."""
from i18n import tr
import re
import time
from collections import deque
from pathlib import Path
import numpy as np
import onnxruntime as ort
from segmentation import MODES,SentenceAssembler,endpoint_samples,normalize_segmentation,confirmation_wait as normalize_confirmation_wait
from text_rules import (normalized,terminal,complete_text,sentence_boundary,
    sentence_spans,suspicious_terminal,rule_language,SMALL_NUMBERS,TENS)
from final_delivery import FinalDeliveryGate,forced_delivery
from audio_gain import DynamicGain,quiet_gain
from model_manager import model_file


class Vad:
    def __init__(self):
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        options.add_session_config_entry('session.intra_op.allow_spinning', '0')
        options.add_session_config_entry('session.inter_op.allow_spinning', '0')
        self.model = ort.InferenceSession(str(model_file('silero-vad','silero_vad.onnx')),
                                          options, providers=['CPUExecutionProvider'])
        self.state = np.zeros((2, 1, 128), np.float32)
        self.context = np.zeros((1, 64), np.float32)
        self.input = np.empty((1,576),np.float32)
        self.feeds={'input':self.input,'state':self.state,'sr':np.array(16000,np.int64)}

    def __call__(self, block):
        self.input[:,:64]=self.context;self.input[:,64:]=block.reshape(1,512)
        self.feeds['state']=self.state
        output, self.state = self.model.run(None,self.feeds)
        self.context[:]=self.input[:,-64:]
        return float(output.reshape(-1)[0])


def number_groups(words):
    """Align twenty three / twenty-three / 23 as one timed unit.

    Keep the actual model spelling for display. Do not commit half a compound
    number: a later numeral token could otherwise block prefix confirmation.
    """
    grouped = []
    i = 0
    while i < len(words):
        word, stamp = words[i]
        bare = word.lower().strip('.,!?;:')
        if bare in TENS and not re.search(r'[.!?,;:]$', word) and i+1 < len(words):
            following = words[i+1][0].lower().strip('.,!?;:')
            if following in SMALL_NUMBERS and 0 < SMALL_NUMBERS[following] < 10:
                word += ' ' + words[i+1][0]
                i += 1
        grouped.append((word, stamp))
        i += 1
    return grouped


def timed_hypothesis(result,base):
    words=result['words']
    # Group by position, not timestamp: TDT can emit several words at one frame.
    grouped=number_groups([(word,index) for index,(word,_) in enumerate(words)])
    hypothesis=[(word,base+words[index][1]) for word,index in grouped]
    spans=result.get('word_spans')
    if not spans or len(spans)!=len(words):return hypothesis,None
    ends=[]
    for index,(_,position) in enumerate(grouped):
        boundary=grouped[index+1][1] if index+1<len(grouped) else len(words)
        ends.append(base+max(span[2] for span in spans[position:boundary]))
    return hypothesis,ends


class Timeline:
    def __init__(self,max_wait=6.):
        self.confirmed = []
        self.max_wait=normalize_confirmation_wait(max_wait)
        self.previous = []
        self.last_forced = False
        self.agreed_through = None

    def cut(self, current):
        if not self.confirmed or not current:
            return 0
        last = self.confirmed[-1][1]
        if current[0][1] > last + .7:
            return 0
        reference = [(w,t) for w,t in self.confirmed[-12:] if t >= current[0][1]-.7]
        if not reference:
            return 0
        first = next((i for i,(_,t) in enumerate(current) if t >= reference[0][1]-.7), len(current))
        stop = next((i for i,(_,t) in enumerate(current) if t > last+.7), len(current))
        candidates = current[first:stop]
        if not candidates:
            return first
        # Semi-global timed sequence alignment. Substitution at the same audio
        # time consumes an already committed word even if ASR revised its text.
        # The old suffix-only match left that revision at the head forever.
        cost = [0.] * (len(candidates)+1)
        reference=[(normalized(word),stamp) for word,stamp in reference]
        candidates=[(normalized(word),stamp) for word,stamp in candidates]
        for word, stamp in reference:
            row = [cost[0]+1.5]
            for j,(other, other_stamp) in enumerate(candidates,1):
                dt = abs(stamp-other_stamp)
                substitution = (0. if word==other else .75) + dt*1.5
                if dt > .7:
                    substitution = 10.
                row.append(min(cost[j-1]+substitution, cost[j]+1.5, row[-1]+1.5))
            cost = row
        return first + min(range(len(cost)), key=lambda j: (cost[j],-j))

    @staticmethod
    def close_prefix(current,previous,budget):
        """Banded timed edit check; at most two revisions, never a fuzzy suffix."""
        if abs(len(current)-len(previous))>budget:return False
        limit=budget+1;row=[min(j,limit) for j in range(len(previous)+1)]
        for i,(word,stamp) in enumerate(current,1):
            next_row=[limit]*(len(previous)+1);next_row[0]=min(i,limit)
            for j in range(max(1,i-budget),min(len(previous),i+budget)+1):
                old,old_stamp=previous[j-1]
                cost=0 if word==old and abs(stamp-old_stamp)<=.45 else 1
                next_row[j]=min(row[j]+1,next_row[j-1]+1,row[j-1]+cost,limit)
            row=next_row
            if min(row)>budget:return False
        return row[-1]<=budget

    def sentence_prefix(self,current,previous,end,stable,language):
        """Do not let one revised word hold a whole otherwise stable sentence.

        Require a real sentence boundary, three unchanged tail words, repeated
        punctuation or two unchanged following words, and >= 5/6 agreement.
        Only existing hypotheses are inspected; no additional ASR invocation.
        """
        if len(current)<8 or len(previous)<7:return stable
        keys=[(normalized(w),t) for w,t in current[:82]]
        old_keys=[(normalized(w),t) for w,t in previous[:84]]
        guards=rule_language(' '.join(w for w,_ in current),language)
        for index in range(max(5,stable),min(80,len(current)-2)):
            word,stamp=current[index]
            if stamp>end-.45 or not terminal(word,current[index+1][0],guards):continue
            old=next((j for j in range(max(2,index-2),min(len(previous)-2,index+3))
                if old_keys[j][0]==keys[index][0] and abs(old_keys[j][1]-stamp)<=.45),None)
            if old is None:continue
            same=lambda a,b: a[0]==b[0] and abs(a[1]-b[1])<=.45
            if not all(same(a,b) for a,b in zip(keys[index-2:index+1],old_keys[old-2:old+1])):continue
            tail_stable=all(same(a,b) for a,b in zip(keys[index+1:index+3],old_keys[old+1:old+3]))
            if terminal(previous[old][0],language=guards)!=terminal(word,language=guards) and not tail_stable:continue
            prefix=' '.join(w for w,_ in current[:index+1]);right=' '.join(w for w,_ in current[index+1:index+9])
            if not sentence_boundary(prefix,right,guards):continue
            budget=min(2,(index+1)//6)
            if self.close_prefix(keys[:index+1],old_keys[:old+1],budget):return index+1
        return stable

    def update(self, words, start, end, final=False,language='English'):
        current = [(word, start + stamp) for word, stamp in number_groups(words)]
        remaining = current[self.cut(current):]
        stable = 0
        self.last_forced = False
        if final:
            stable = len(remaining)
        else:
            previous = self.previous[self.cut(self.previous):]
            for (word, stamp), (old, old_stamp) in zip(remaining, previous):
                if normalized(word) != normalized(old) or abs(stamp-old_stamp) > .45 or stamp > end-.45:
                    break
                stable += 1
            stable = min(stable, max(0, len(remaining)-1))
            sentence=self.sentence_prefix(remaining,previous,end,stable,language)
            if sentence>stable:
                stable=sentence;self.last_forced=True
            # Pass the existing agreement decision downstream. An age timeout
            # alone is deliberately not evidence of textual agreement.
            self.agreed_through=remaining[stable-1][1] if stable else None
            if remaining and remaining[0][1] < end-self.max_wait:
                deadline = sum(stamp <= end-self.max_wait*2/3 for _,stamp in remaining)
                if deadline > stable:
                    stable = deadline
                    self.last_forced = True
        if final:self.agreed_through=remaining[-1][1] if remaining else None
        new = remaining[:stable]
        self.confirmed.extend(new)
        self.confirmed = self.confirmed[-100:]
        self.previous = current
        return new, remaining[stable:]


class Recognizer:
    def __init__(self, engine, emit, quiet=True, interval=1.5, segmentation='balanced',agc=None,gain_provider=None,progressive=False,progressive_limit=2,progressive_interval=1.,confirmation_wait=6.,final_delivery_wait=4.,final_delivery_words=35,final_delivery_enabled=True,final_delivery_clock=None,file_mode=False,legacy_segmentation=False):
        self.engine = engine
        self.file_mode = file_mode
        from progressive_captions import StablePrefix
        self._last_committed_end_ms=-1
        self._last_committed_tail=()
        self.prefix=StablePrefix(progressive_limit,progressive_interval) if progressive else None
        self.agc=DynamicGain(agc)
        self.gain_provider=gain_provider
        self._last_config=agc
        self.emit = emit
        self.vad = Vad()
        self.quiet = quiet
        self.interval_samples = int(interval * 16000)
        self.low_latency=0<interval<1.
        self.inference_cost=0.
        self.confirmation_due=None
        self.accelerated_sentence=None
        self.confirmation_checks=0
        self.confirmation_result=None
        self.inference_generation=0
        segmentation=normalize_segmentation(segmentation)
        endpoint='fast' if self.low_latency and segmentation=='balanced' else segmentation
        self.silence_limit=endpoint_samples(endpoint,quiet)
        self.stable_silence_limit=endpoint_samples('fast',quiet) if segmentation=='balanced' else self.silence_limit
        self.context_hold_limit=int((MODES.get(endpoint,MODES['balanced'])['unterminated']+(.128 if quiet else 0))*16000)
        self._held_voice_clock=-1
        self._pause_checked_voice=-1
        self.stable_voice=-1
        self.latest=None
        self.gain = 1.
        self.speech_run = 0
        self.voice_samples = 0
        self.clock = 0
        self.pre = deque(maxlen=16 if quiet else 8)
        self.storage = np.empty(engine.max_samples + 160000, np.float32)
        self.size = 0
        self.base = 0
        self.active = False
        self.silence = 0
        self.last_infer = 0
        self.confirmation_wait=normalize_confirmation_wait(confirmation_wait)
        self.timeline = Timeline(self.confirmation_wait)
        self.segmenter = SentenceAssembler(segmentation,language=getattr(engine,'language','English'),max_wait=self.confirmation_wait,
            soft_chunks=not progressive,legacy=legacy_segmentation)
        self.delivery=FinalDeliveryGate(final_delivery_wait,final_delivery_words,final_delivery_enabled,final_delivery_clock)
        # Latest unstable tail from Timeline.update; it is pending recognized
        # speech but has not reached SentenceAssembler yet.
        self.pending_preview=[]
        self.pauses = deque(maxlen=256)
        self.pause_start = None
        self.last_voice_clock = 0
        self.last_preview = ''

    @property
    def audio(self):
        return self.storage[:self.size]

    def refresh_samples(self):
        # Low-latency is opt-in. Back off on a busy/slower NPU instead of
        # repeatedly decoding accumulated audio at full duty cycle.
        return max(self.interval_samples,int(self.inference_cost/0.35*16000)) if self.low_latency else self.interval_samples

    def schedule_confirmation(self,text):
        is_balanced_live=(not self.file_mode and self.segmenter.mode_name=='balanced'
            and 0<self.inference_cost<0.35)
        if not self.low_latency and not is_balanced_live:return
        if self.accelerated_sentence!=self.segmenter.sequence:
            self.accelerated_sentence=self.segmenter.sequence
            self.confirmation_checks=0
            self.confirmation_result=None
        max_checks=2 if self.low_latency else 1
        if (self.confirmation_due is not None or self.confirmation_checks>=max_checks
                or self.confirmation_result==self.inference_generation):return
        language=getattr(self.engine,'language','English')
        for _,end in sentence_spans(text,language):
            if not sentence_boundary(text[:end],text[end:].strip(),language):continue
            # At most 1-2 accelerated rechecks per pending sentence, never a polling
            # loop. Quiet audio still goes through the existing endpoint path.
            delay=max(.256,self.inference_cost/.6) if self.low_latency else max(.32,self.inference_cost/.5)
            if delay*16000<self.refresh_samples():
                self.confirmation_due=self.clock+int(delay*16000)
                self.confirmation_checks+=1
                self.confirmation_result=self.inference_generation
            break

    def _is_overlap_duplicate(self,event):
        text=(event.get('text') or '').strip()
        start_ms=int(event.get('audio_start_ms',0))
        if not text or self._last_committed_end_ms<0 or start_ms>=self._last_committed_end_ms-50:
            return False
        cur=[normalized(w) for w in text.split() if normalized(w)]
        if not cur or len(cur)>10 or not self._last_committed_tail:
            return False
        # Drop exact short suffix echoes even when overlap is only 50-300 ms
        # (e.g. "Okay?" at 111.1-111.3s repeated at 111.1-111.4s).
        if cur==list(self._last_committed_tail[-len(cur):]):
            return True
        if start_ms>=self._last_committed_end_ms-300:
            return False
        prev_set=set(self._last_committed_tail)
        # Drop short backward-overlapping window echoes ("...from the sky." -> "the from the from the sky.")
        unique_overlap=sum(1 for w in cur if w in prev_set)/len(cur)
        return unique_overlap>=0.75 and (len(cur)<=4 or cur[-1]==self._last_committed_tail[-1])

    def commit(self,event):
        if self._is_overlap_duplicate(event):
            return
        text=(event.get('text') or '').strip()
        end_ms=int(event.get('audio_end_ms',0))
        if text:
            tail=[normalized(w) for w in text.split() if normalized(w)]
            if tail:
                self._last_committed_tail=tuple(tail[-12:])
                self._last_committed_end_ms=max(self._last_committed_end_ms,end_ms)
        self.emit('committed',dict(event,asr_model=getattr(self.engine,'model_id','parakeet'),
            source_language=getattr(self.engine,'language','English')))
        # Only an actual final segment resets the delivery clock. The pending
        # tail is re-observed after the caller has updated assembler state.
        self.delivery.note_committed()

    def pending_text(self):
        tail=' '.join(word for word,_ in self.pending_preview)
        return ' '.join(part for part in (self.segmenter.text,tail) if part)

    def force_pending(self,trigger,now_audio):
        """Commit one bounded prefix of already-recognized pending speech.

        No engine call is made. Chosen words are removed from the assembler and
        timeline-preview tail, and the preview words are advanced in
        Timeline.confirmed so a later revision of the same hypothesis cannot
        publish them twice.
        """
        held=list(self.segmenter.words)
        extra=list(self.pending_preview)
        # Only restrict to confirmed words when confirmed words alone already
        # exceed the threshold; otherwise passing a short `held` causes
        # `_word_part` to dump it blindly mid-phrase (e.g. ending on "the").
        if trigger=='words' and extra:
            held_text=' '.join(word.text for word in held)
            if held and len(held)>self.delivery.words:
                entries=[(word.text,word.stamp,word.end) for word in held]
            else:
                entries=[(word.text,word.stamp,word.end) for word in held]
                entries.extend((word,stamp,None) for word,stamp in extra)
        else:
            entries=[(word.text,word.stamp,word.end) for word in held]
            entries.extend((word,stamp,None) for word,stamp in extra)
        if not entries:return False
        text=' '.join(entry[0] for entry in entries)
        language=getattr(self.engine,'language','English')
        part=forced_delivery(text,language,self.delivery.words)
        if not part:return False
        # forced_delivery returns a prefix of the exact joined text. Translate
        # its character cut to whole assembler entries without splitting a word
        # that this adapter handed to us as one unit.
        cut=len(part.text);end=0;selected=0
        for index,(word,_,_) in enumerate(entries):
            end+=len(word)+(1 if index else 0)
            if end<=cut:selected=index+1
        if not selected:selected=1
        chosen=entries[:selected]
        held_count=min(selected,len(held))
        extra_count=selected-held_count
        chosen_extra=extra[:extra_count]
        self.segmenter.words=held[held_count:]
        self.pending_preview=extra[extra_count:]
        if chosen_extra:
            self.timeline.confirmed.extend(chosen_extra)
            self.timeline.confirmed=self.timeline.confirmed[-100:]
        self.segmenter._text=' '.join(word.text for word in self.segmenter.words)
        first=chosen[0];last=chosen[-1]
        start=min(max(0.,first[1]),max(0.,now_audio-.001))
        finish=last[2] if last[2] is not None else last[1]+.6
        finish=min(max(start+.001,finish),max(start+.001,now_audio))
        event={'text':' '.join(entry[0] for entry in chosen),
            'audio_start_ms':int(start*1000),
            'audio_end_ms':max(int(start*1000)+1,int(finish*1000)),
            'uncertain':True,'boundary_reason':'final_delivery_'+trigger,
            'sentence_id':self.segmenter.sequence}
        self.segmenter.sequence+=1
        self.commit(event)
        self.preview(self.pending_preview)
        return True

    def append(self, block):
        if self.size + len(block) > len(self.storage):
            raise RuntimeError(tr('录音积压超过缓冲容量，停止以避免静默丢音。'))
        self.storage[self.size:self.size+len(block)] = block
        self.size += len(block)

    def push(self, block):
        if self.quiet:
            desired = quiet_gain(block)
            # Smooth increases in gain; reduce immediately to prevent clipping.
            self.gain = min(desired, self.gain * .75 + desired * .25)
            probability = self.vad(block * self.gain)
            speech = probability >= (.20 if self.active else .32)
        else:
            probability = self.vad(block)
            speech = probability >= .4
        self.speech_run = self.speech_run+1 if speech else 0
        # Reuse the existing VAD decision: detected onset arms the wall-clock
        # gate before the first ASR result exists. No extra ASR/VAD/timer.
        if speech and not self.delivery.speech_active:self.delivery.voice_started()
        if self.gain_provider:
            config=self.gain_provider()
            if config is not self._last_config:self.agc.configure(config);self._last_config=config
        block=self.agc.process(block,speech)
        if speech:
            if self.pause_start is not None and self.clock-self.pause_start>=2560:
                self.pauses.append((self.pause_start/16000,self.clock/16000))
            self.pause_start = None
            self.last_voice_clock = self.clock+len(block)
        elif self.pause_start is None:
            self.pause_start = self.clock
        if not self.active:
            if self.speech_run >= (2 if self.quiet else 1):
                self.active = True
                self.size = 0
                for previous in self.pre:
                    self.append(previous)
                self.base = self.clock - self.size
                self.pre.clear()
                self.append(block)
                self.last_infer = self.base
                self.pending_preview=[]
            else:
                self.pre.append(block.copy())
        else:
            self.append(block)
        self.clock += len(block)
        if self.active:
            self.silence = 0 if speech else self.silence + len(block)
            if speech:
                self.voice_samples += len(block)
        return probability

    def _latest_is_complete(self):
        """True when buffered hypothesis cleanly closes a real sentence."""
        if not self.latest:
            return False
        text=(self.latest.get('text') or '').strip()
        if not text:
            return False
        language=getattr(self.engine,'language','English')
        words=text.split()
        if not words or not terminal(words[-1],language=language):
            return False
        if not complete_text(text,language):
            return False
        if suspicious_terminal(text,'',language):
            return False
        return True

    def poll(self, stop=False):
        if not self.active:
            events = self.segmenter.update([],None,self.clock/16000,final=stop,
                idle=(self.clock-self.last_voice_clock)/16000,pauses=self.pauses)
            for event in events:self.commit(event)
            # Reset only true idle/stop, never the speech-onset timer between
            # the first detected voice block and VAD activation.
            if stop or self.speech_run==0:self.delivery.reset()
            self.pending_preview=[]
            self.preview([])
            return
        # A repeatedly unchanged, punctuated tail with word timing covering
        # the latest voice can use the fast endpoint. No extra preview/timer.
        stable_end=self.stable_voice>=self.last_voice_clock and self.silence>=self.stable_silence_limit
        base_end=self.silence>=self.silence_limit
        # Two-tier acoustic endpointing: keep the audio buffer alive through
        # brief mid-sentence pauses when no complete sentence has closed yet,
        # so Parakeet retains real acoustic context when the speaker resumes.
        can_hold=(not stop and not self.file_mode and not stable_end
            and self.latest is not None and not self._latest_is_complete()
            and self.silence<self.context_hold_limit
            and self.size+16000<=self.engine.max_samples)
        hold_check=base_end and can_hold and self._held_voice_clock<self.last_voice_clock
        final = stop or stable_end or (base_end and not can_hold)
        # Once a pause starts, perform at most one quick confirmation pass so
        # trailing punctuation can land early instead of waiting for endpoint.
        pause_confirm=(2560<=self.silence<self.silence_limit
            and self.last_infer<self.last_voice_clock
            and self._pause_checked_voice<self.last_voice_clock
            and self.size>=8000)
        due_at=self.last_infer+self.refresh_samples()
        if self.confirmation_due is not None:due_at=min(due_at,self.confirmation_due)
        due = (hold_check or pause_confirm
            or (self.size >= (8000 if self.low_latency else 16000) and self.clock>=due_at and self.silence<2560))
        # Existing polls can flush a genuinely unpublished tail without a new
        # ASR generation and without starting another expensive inference.
        trigger=self.delivery.trigger(self.pending_text())
        if trigger and not stop:
            self.force_pending(trigger,self.clock/16000)
            return
        capacity = self.file_mode and self.size + 512 > self.engine.max_samples
        if not final and not due and not capacity:
            return
        if len(self.audio) > self.engine.max_samples:
            excess = len(self.audio) - self.engine.max_samples
            # Refuse to silently lose speech if inference cannot keep pace.
            safe = self.timeline.confirmed[-1][1] if self.timeline.confirmed else -1
            if (self.base+excess)/16000 > safe - .25:
                raise RuntimeError(tr('识别积压超过窗口，已停止以避免静默丢音；请降低预览频率或检查设备。'))
            self.storage[:self.size-excess] = self.storage[excess:self.size]
            self.size -= excess
            self.base += excess
            self.latest=None
        if len(self.audio) < 4000 or self.voice_samples < (1536 if self.quiet else 512):
            if final:
                self.reset()
                if stop:
                    for event in self.segmenter.update([],None,self.clock/16000,final=True):
                        self.commit(event)
                    self.preview([])
            return
        reusable=final and self.latest is not None and self.last_infer>=self.last_voice_clock+2560
        begun=time.perf_counter()
        result=self.latest if reusable else self.engine.infer(self.audio)
        if not reusable:self.inference_generation+=1
        if not reusable and (self.low_latency or self.segmenter.mode_name=='balanced'):
            elapsed=max(0.,time.perf_counter()-begun,float(result.get('infer_ms',0))/1000)
            self.inference_cost=max(elapsed,self.inference_cost*.8)
        self.confirmation_due=None
        previous=self.latest
        self.stable_voice=-1
        spans=result.get('word_spans',())
        prev_spans=previous.get('word_spans',()) if previous else ()
        lang=getattr(self.engine,'language','English')
        if (previous and spans and prev_spans
                and normalized(result['text'])==normalized(previous['text'])
                and terminal(spans[-1][0],language=lang)
                and terminal(spans[-1][0],language=lang)==terminal(prev_spans[-1][0],language=lang)
                and complete_text(result['text'],lang)):
            end=self.base/16000+spans[-1][2]
            if self.last_voice_clock/16000-.32<=end<=self.clock/16000+.08:
                self.stable_voice=self.last_voice_clock
        self.latest=result
        self.last_infer = self.clock
        if hold_check:self._held_voice_clock=self.last_voice_clock
        if pause_confirm:self._pause_checked_voice=self.last_voice_clock
        words = result['words']
        if capacity and not final:
            # Keep the last second unconfirmed and two seconds of overlapping audio.
            cutoff = (self.size - 16000) / 16000
            words = [(word,stamp) for word,stamp in words if stamp < cutoff]
        new, preview = self.timeline.update(words, self.base/16000, self.clock/16000, final or capacity,
            language=getattr(self.engine,'language','English'))
        if capacity and not final:
            preview = [(word,self.base/16000+stamp) for word,stamp in result['words'] if stamp >= cutoff]
        self.pending_preview=preview
        hypothesis,ends=timed_hypothesis(result,self.base/16000)
        events = self.segmenter.update(new,hypothesis,self.clock/16000,uncertain=self.timeline.last_forced,
            final=stop,acoustic_end=final,idle=(self.clock-self.last_voice_clock)/16000,pauses=self.pauses,ends=ends,
            agreed_through=self.timeline.agreed_through)
        for event in events:self.commit(event)
        # The deadline stays expired through blocking inference and fires now
        # that the worker can process the available result.
        trigger=self.delivery.trigger(self.pending_text())
        if trigger:
            self.force_pending(trigger,self.clock/16000)
        preview=self.pending_preview
        text=' '.join(part for part in (self.segmenter.text,' '.join(w for w,_ in preview)) if part)
        if self.prefix and not stop:
            start=self.segmenter.words[0].stamp if self.segmenter.words else preview[0][1] if preview else self.clock/16000
            value=self.prefix.offer(text,self.segmenter.sequence,self.clock/16000,
                start,getattr(self.engine,'language','English'))
            if value:self.emit('provisional',value)
        if not final:self.schedule_confirmation(text)
        self.preview(preview)
        if not reusable:
            self.emit('metrics', {'infer_ms': result['infer_ms'], 'audio_seconds': len(self.audio)/16000,
                                'cpu_ms': result.get('cpu_ms', 0),'refresh_interval_ms':self.refresh_samples()/16,
                                **self.agc.metrics()})
        if final:
            # An endpoint must not reset away a word-gated tail. Later polls
            # drain normally; a final poll may not get another poll.
            for _ in range(64):
                trigger=self.delivery.trigger(self.pending_text())
                if not trigger or not self.force_pending(trigger,self.clock/16000):break
            self.reset()
        elif capacity:
            trim = (self.size - 32000) // 512 * 512
            self.storage[:self.size-trim] = self.storage[trim:self.size]
            self.size -= trim;self.base += trim;self.latest = None
        elif self.size>=192000 and self.timeline.confirmed:
            # Retain at least six seconds and 0.8 s before the latest confirmed
            # word. Only confirmed audio can leave the inference window.
            keep=min(self.timeline.confirmed[-1][1]-.8,self.clock/16000-6.)
            trim=max(0,int(keep*16000)-self.base)
            if trim>=64000:
                self.storage[:self.size-trim]=self.storage[trim:self.size]
                self.size-=trim;self.base+=trim;self.latest=None

    def preview(self,tail):
        text=' '.join(part for part in (self.segmenter.text,' '.join(word for word,_ in tail)) if part)
        if text!=self.last_preview:
            self.last_preview=text
            self.emit('partial',{'text':text})

    def reset(self):
        self.active = False
        self.pre.clear()
        # The finalized trailing silence has already been consumed. Do not feed
        # it to another utterance or count it twice on the sample timeline.
        self.size = 0
        self.voice_samples = 0
        self.speech_run = 0
        self.silence = 0
        self.latest=None
        self.stable_voice=-1
        self._held_voice_clock=-1
        self._pause_checked_voice=-1
        self.confirmation_due=None
        self.timeline = Timeline(self.confirmation_wait)
        self.delivery.reset()
        self.pending_preview=[]
