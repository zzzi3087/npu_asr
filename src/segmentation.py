"""Incremental sentence decisions, separate from acoustic window boundaries."""
from dataclasses import dataclass
import re
import math
from text_rules import (plain,normalized,terminal,number_part,complete_text,
    joins_continuation,sentence_spans,sentence_boundary,rule_language,join_text,
    is_cjk_text,is_strong_abbreviation,unit_count,SENTENCE_END_ABBREVIATIONS,CLAUSE_STARTERS,CLOSERS)
from boundary_scoring import align_words,best_pause_for_word,choose_clause_cut,choose_word_boundary

MODES={
    'balanced':dict(endpoint=.64,idle=1.2,incomplete=2.4,unterminated=2.4,soft=8.,hard=26.,maximum=100),
    'sentence':dict(endpoint=.8,idle=1.6,incomplete=3.2,unterminated=2.4,soft=12.,hard=34.,maximum=140),
    'fast':dict(endpoint=.48,idle=.85,incomplete=1.8,unterminated=1.8,soft=5.,hard=20.,maximum=80),
    # Record mode ignores latency: only real sentence ends and endpoints commit.
    'record':dict(endpoint=1.6,idle=4.,incomplete=8.,unterminated=8.,soft=1e9,hard=1e9,maximum=60),
}
_TEXT_SOFT_UNITS={'balanced':55,'sentence':72,'fast':36,'record':10**9}
_TEXT_SOFT_CJK={'balanced':90,'sentence':120,'fast':60,'record':10**9}
_TEXT_SOFT_CHARS={'balanced':340,'sentence':460,'fast':220,'record':10**9}


def endpoint_samples(mode,quiet):
    return int((MODES.get(mode,MODES['balanced'])['endpoint']+(.128 if quiet else 0))*16000)


def confirmation_wait(value=3.):
    return float(value) if type(value) in (int,float) and math.isfinite(value) and .5<=value<=6 else 3.


class Hypothesis:
    def __init__(self,words=()):
        self.words=list(words);self.index={}
        for i,(text,stamp) in enumerate(self.words):
            self.index.setdefault(normalized(text),[]).append((stamp,i))

    def find(self,word):
        matches=self.index.get(normalized(word.text),())
        nearest=min(matches,key=lambda item:abs(item[0]-word.stamp),default=None)
        return nearest[1] if nearest is not None and abs(nearest[0]-word.stamp)<=.5 else None

    def align(self,words,max_shift=0.5):
        return align_words(words,self.words,max_shift=max_shift)


@dataclass
class Word:
    text:str
    stamp:float
    uncertain:bool=False
    stable_terminal:bool=False
    end:float|None=None
    stable_context:bool=False
    agreed:bool=False


class SentenceAssembler:
    def __init__(self,mode='balanced',language='English',max_wait=6.,soft_chunks=True,legacy=False):
        self.mode_name=mode if mode in MODES else 'balanced'
        self.mode=MODES[self.mode_name]
        self.max_wait=confirmation_wait(max_wait)
        self.language=language
        self.soft_chunks=soft_chunks
        # Legacy keeps the pre-optimisation cuts available as a settings backup.
        self.legacy=bool(legacy)
        self.record=self.mode_name=='record'
        self.words=[];self.hypothesis=Hypothesis();self.previous=Hypothesis()
        self._hyp_positions=[];self._prosody=(0.,0.)
        self.next_check=float('inf');self._text='';self.scans=0
        self.sequence=0

    def update(self,new,hypothesis,now,uncertain=False,final=False,acoustic_end=False,idle=0.,pauses=(),ends=None,agreed_through=None,prosody=None):
        if not new and hypothesis is None and not final and now<self.next_check:return []
        self._prosody=prosody if prosody is not None else (0.,0.)
        self.words.extend(Word(text,stamp,uncertain) for text,stamp in new)
        if hypothesis is not None:
            self.hypothesis=Hypothesis(hypothesis)
            current_positions=self.hypothesis.align(self.words)
            old_positions=self.previous.align(self.words)
            for idx,word in enumerate(self.words):
                current=current_positions[idx];old=old_positions[idx]
                if current is not None:
                    if normalized(word.text)!=normalized(self.hypothesis.words[current][0]):word.agreed=False
                    word.text=self.hypothesis.words[current][0]
                    if agreed_through is not None and word.stamp<=agreed_through:word.agreed=True
                    mark=terminal(word.text,language=self.language)
                    word.stable_terminal=bool(mark) and old is not None and mark==terminal(self.previous.words[old][0],language=self.language)
                    current_tail=self.hypothesis.words[current+1:current+3]
                    old_tail=self.previous.words[old+1:old+3] if old is not None else []
                    word.stable_context=(len(current_tail)==len(old_tail)==2 and
                        all(normalized(a)==normalized(b) and abs(t-u)<=.5 for (a,t),(b,u) in zip(current_tail,old_tail)))
                    if ends and current<len(ends):word.end=ends[current]
            self.previous=self.hypothesis
            self._hyp_positions=current_positions
        elif len(self._hyp_positions)!=len(self.words):
            self._hyp_positions=self.hypothesis.align(self.words)
        results=[]
        while self.words:
            self.scans+=1
            count,reason=self.boundary(now,final,acoustic_end,idle,pauses)
            if not count:break
            chosen=self.words[:count];self.words=self.words[count:]
            self._hyp_positions=self._hyp_positions[count:]
            start=int(chosen[0].stamp*1000);end=min(now,chosen[-1].end if chosen[-1].end is not None else chosen[-1].stamp+.6)
            if self.words:end=min(end,self.words[0].stamp)
            results.append({'text':' '.join(w.text for w in chosen),'audio_start_ms':start,
                'audio_end_ms':max(start+1,int(end*1000)),
                'uncertain':any(w.uncertain for w in chosen) or reason in {'limit','confirmation_timeout'},'boundary_reason':reason,'sentence_id':self.sequence})
            self.sequence+=1
        self._text=' '.join(w.text for w in self.words)
        if self.words:
            wait=self.pause_wait(self._text,self.language)
            self.next_check=now+max(.032,wait-idle)
        else:self.next_check=float('inf')
        return results

    def pause_wait(self,text,language):
        """Silence a pause must reach before pending speech is committed."""
        if self.legacy:
            return self.mode['idle'] if complete_text(text,language) else self.mode['incomplete']
        words=text.split()
        marked=bool(words) and bool(terminal(words[-1],language=language))
        return self.mode['idle'] if marked and complete_text(text,language) else self.mode['unterminated']

    def _hyp_index(self,index):
        if 0<=index<len(self._hyp_positions):return self._hyp_positions[index]
        return self.hypothesis.find(self.words[index])

    def lookahead(self,index):
        if index+1<len(self.words):return self.words[index+1].text,self.words[index+1].stamp
        pos=self._hyp_index(index)
        if pos is not None and pos+1<len(self.hypothesis.words):return self.hypothesis.words[pos+1]
        return '',self.words[index].stamp

    def pause_after(self,index,next_stamp,pauses):
        return best_pause_for_word(self.words[index].stamp,next_stamp,pauses)

    def right_context(self,index):
        pos=self._hyp_index(index)
        if pos is not None:return ' '.join(w for w,_ in self.hypothesis.words[pos+1:pos+9])
        return ' '.join(w.text for w in self.words[index+1:index+9])

    def safe_cut(self,count,language):
        if count<=0 or count>len(self.words):return False
        left=' '.join(w.text for w in self.words[:count])
        return complete_text(left,language) and (count==len(self.words) or not joins_continuation(left,self.right_context(count-1),language))

    def boundary(self,now,final,acoustic_end,idle,pauses):
        text=' '.join(w.text for w in self.words);language=rule_language(text,self.language)
        units=unit_count(text)
        cjk=is_cjk_text(text)
        agreed=True
        for index,word in enumerate(self.words):
            agreed=agreed and word.agreed
            next_text,next_stamp=self.lookahead(index)
            right=self.right_context(index)
            mark=terminal(word.text,next_text,language) or terminal(word.text,right,language)
            if not mark:continue
            prefix=' '.join(w.text for w in self.words[:index+1])
            if not sentence_boundary(prefix,right,language):continue
            # In speech require agreement and right context. A genuine acoustic
            # endpoint can confirm a complete sentence in a single pass.
            # Stable following words also establish a boundary when the model
            # adds punctuation one pass later. No third recognition is needed.
            # Agreement already established by Timeline must not wait for a
            # second independent punctuation agreement cycle. Require right
            # context; a decoder's terminal period alone remains provisional.
            supported=final or acoustic_end or agreed or word.stable_terminal or (word.stable_context and not word.uncertain)
            if supported and (next_text or acoustic_end or final):return index+1,'sentence'
            ended=word.end if word.end is not None else word.stamp+.2
            # A punctuation mark that never stabilised must not cut a sentence
            # on its own; legacy mode keeps the original unconditional timeout.
            stable=self.legacy or word.stable_terminal or word.agreed
            if not self.record and stable and now-ended>=self.max_wait and unit_count(right)>=2:
                return index+1,'confirmation_timeout'
        if final:return len(self.words),'stop'
        wait=self.pause_wait(text,language)
        if idle>=wait:return len(self.words),'pause'
        if self.record and len(self.words)>=self.mode['maximum']:
            # Unpunctuated speech must not pile up into one enormous caption.
            choice=choose_word_boundary(self.words,language,mode=self.mode_name,pauses=pauses,
                energy_drop=self._prosody[0],pitch_fall=self._prosody[1],hard=True,
                max_units=self.mode['maximum'])
            if choice:return choice[0],'limit'
            for count in range(self.mode['maximum'],3,-1):
                if self.safe_cut(count,language):return count,'limit'
            return self.mode['maximum'],'limit'
        age=now-self.words[0].stamp
        hard=age>=self.mode['hard'] or len(self.words)>=self.mode['maximum']
        # With reversible body captions, readability no longer requires saving
        # a partial sentence. Keep the bounded emergency limit for pathological
        # unpunctuated input and preserve legacy file/off-mode chunking.
        if not self.soft_chunks and not hard:return 0,''
        min_soft_units=20 if cjk else 14
        if not hard and (age<self.mode['soft'] or units<min_soft_units):return 0,''
        choice=choose_word_boundary(self.words,language,mode=self.mode_name,pauses=pauses,
            energy_drop=self._prosody[0],pitch_fall=self._prosody[1],hard=False,
            max_units=len(self.words)-1)
        if choice:
            return choice[0],'limit' if not self.soft_chunks else 'clause'
        if hard:
            # Bounded fallback for pathological unpunctuated streams only.
            # Keep recent context and visibly mark an uncertain boundary.
            choice=choose_word_boundary(self.words,language,mode=self.mode_name,pauses=pauses,
                energy_drop=self._prosody[0],pitch_fall=self._prosody[1],hard=True,
                max_units=max(4,len(self.words)-4))
            if choice:return choice[0],'limit'
            for count in range(len(self.words)-4,3,-1):
                if self.safe_cut(count,language):
                    return count,'limit'
            if len(self.words)>self.mode['maximum']*2:return len(self.words),'limit'
        return 0,''

    @property
    def text(self):return self._text


class TextAssembler:
    """Carry unfinished Qwen/Mega phrases across independently decoded audio.

    Text-only models have no word timing. Approximate offsets are never used for
    matching or deduplication; all display text and its original spacing survive.
    """
    def __init__(self,mode='balanced'):
        self.mode_name=mode if mode in MODES else 'balanced'
        self.mode=MODES[self.mode_name];self.text='';self.start=0.;self.end=0.
        self.record=self.mode_name=='record'
        self.language=None;self.next_check=float('inf')
        self.window_tail=False
        self.sequence=0

    def _can_strip_window_period(self,left,right,language):
        stripped=left.rstrip()
        if not stripped:return False
        token=stripped.split()[-1]
        clean=token.rstrip(CLOSERS)
        if clean.endswith('.'):
            bare=clean[:-1].casefold()
            if bare in SENTENCE_END_ABBREVIATIONS or is_strong_abbreviation(token):
                return False
        next_head=right.split(maxsplit=1)[0] if right else ''
        if not terminal(token,next_head,language=language) and not terminal(token,right,language=language):
            return False
        return (not complete_text(stripped,language) or joins_continuation(stripped,right,language))

    def _emit_chunk(self,output,cut,reason):
        original=self.text
        part=original[:cut].strip()
        rest=original[cut:].strip()
        if not part:return False
        split_at=self.start+(self.end-self.start)*cut/max(1,len(original))
        output.append(self.event(part,self.start,split_at,reason))
        self.start=split_at
        self.text=rest
        return True

    def _drain_long_text(self,output,language,hard_limit):
        cjk=is_cjk_text(self.text)
        soft_cap=_TEXT_SOFT_CJK[self.mode_name] if cjk else _TEXT_SOFT_UNITS[self.mode_name]
        char_cap=_TEXT_SOFT_CHARS[self.mode_name]
        # Avoid dumping 2,400 chars into one unreadable caption: prefer natural
        # clause boundaries once the buffer grows well beyond a normal sentence.
        while self.text and not self.record:
            units=unit_count(self.text)
            if units<soft_cap and len(self.text)<char_cap:break
            choice=choose_clause_cut(self.text,language,mode=self.mode_name,hard=False,
                max_units=max(10,units-6))
            if not choice or not self._emit_chunk(output,choice[0],'clause'):break
        while len(self.text)>hard_limit:
            choice=choose_clause_cut(self.text,language,mode=self.mode_name,hard=True,
                max_units=max(10,unit_count(self.text[:hard_limit])))
            if choice and self._emit_chunk(output,choice[0],'limit'):
                continue
            output.append(self.event(self.text,self.start,self.end,'limit'))
            self.text='';self.window_tail=False
            break

    def update(self,text='',start=0.,end=0.,now=0.,idle=0.,final=False,language='auto',window_limit=False):
        output=[]
        if not text and not final and now<self.next_check:return output
        if text:
            if self.text and language!=self.language:
                output.append(self.event(self.text,self.start,self.end,'language'));self.text='';self.window_tail=False
            if not self.text:self.start=start
            if self.text and self.window_tail:
                # A decoder may invent a full stop at a capacity cut. This last
                # phrase was deliberately held. Use the next window's context
                # to join continuations, preserving genuine complete sentences.
                right=text.lstrip()
                if self._can_strip_window_period(self.text,right,language):
                    self.text=re.sub(r'[.!?。！？؟۔।॥;;]+(?=[\"\'”’）)\]}」』》]*$)','',self.text)
            self.language=language;self.text=join_text(self.text,text.strip());self.end=end
            self.window_tail=False
            original=self.text;span_language=rule_language(original,language);spans=list(sentence_spans(original,span_language));consumed=0
            for lo,hi in spans:
                part=original[lo:hi].strip();following=original[hi:].strip()
                # At capacity, retain the last phrase until new context or a
                # real endpoint arrives. Window size is not sentence length.
                if not sentence_boundary(part,following,span_language) or (window_limit and not following):break
                finish=self.start+(self.end-self.start)*hi/max(1,len(original))
                begin=self.start+(self.end-self.start)*lo/max(1,len(original))
                output.append(self.event(part,begin,finish,'sentence'));consumed=hi
            if consumed:
                self.start=self.start+(self.end-self.start)*consumed/max(1,len(original))
                self.text=original[consumed:].strip()
            self.window_tail=bool(self.text) and window_limit
        if self.text:
            wait=self.mode['idle'] if complete_text(self.text,self.language) else self.mode['incomplete']
            hard_limit=600 if self.record else 2400
            if final or idle>=wait:
                output.append(self.event(self.text,self.start,self.end,'stop' if final else 'pause'))
                self.text=''
                self.window_tail=False
            elif not window_limit:
                self._drain_long_text(output,self.language or 'auto',hard_limit)
            elif len(self.text)>hard_limit:
                self._drain_long_text(output,self.language or 'auto',hard_limit)
            self.next_check=now+max(.032,wait-idle) if self.text else float('inf')
        else:
            self.next_check=float('inf')
        return output

    def event(self,text,start,end,reason):
        sequence=self.sequence;self.sequence+=1
        return {'text':text,'audio_start_ms':int(start*1000),'audio_end_ms':max(int(start*1000)+1,int(end*1000)),
            'approximate_timestamps':True,'source_language':self.language or 'auto',
            'boundary_reason':reason,'uncertain':reason=='limit','sentence_id':sequence}
