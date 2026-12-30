"""Cached lexical guards shared by streaming ASR; no neural text processing."""
import re
import unicodedata
from functools import lru_cache

SMALL_NUMBERS=dict(zip('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen'.split(),range(20)))
TENS=dict(zip('twenty thirty forty fifty sixty seventy eighty ninety'.split(),range(20,100,10)))
ABBREVIATIONS=frozenset('mr mrs ms dr prof sr jr st mt vs etc e.g i.e fig figs eq eqs sec secs ref refs vol pp p cf al et no nos inc ltd co corp dept approx est ca a.m p.m u.s u.k ph.d ed eds rev gen gov sen rep col maj capt ave blvd rd resp incl excl vgl evtl ggf inkl bzgl chap av ap'.split())
# Abbreviations that legitimately close a sentence when followed by a clear new
# sentence start. Without right context (e.g. terminal('U.S.')), they stay
# non-terminal to preserve existing abbreviation guards.
SENTENCE_END_ABBREVIATIONS=frozenset('etc u.s u.k ph.d a.m p.m inc ltd co corp sr jr al'.split())
EXTRA_ABBREVIATIONS=frozenset({'bzw','usw','abb','nr','z.b','u.a','d.h','sra','srta','mme','mlle','p.ej','т.е','т.д','рис'})
# Genuine dangling endings only — never block legitimate sentence closers
# like 'more', 'less', 'so', 'just', 'very', 'also', 'not' (e.g. 'I think so.').
DANGLING=frozenset(("a an the of to for with from at by in on into onto about over under between through and or but because if when where while although whether which that whose than as this these those my your his her our their would could should will can may might must is are was were am be been being has have had do does did per plus minus times aged approximately roughly equals it's that's there's here's he's she's we're they're you're i'm i've we've they've you've i'll we'll they'll you'll he'll she'll it'll i'd we'd they'd you'd he'd she'd it'd let's").split())
STARTERS=frozenset('i you he she it we they this that these those there here however meanwhile therefore furthermore finally now then well yes no okay ok but and so'.split())
STARTERS|=frozenset('il le la les un une nous vous ils elles ce cette cela es wir sie das der die ich dies el los las esto eso una yo él ella ellos ellas eu ele ela os as isso questo questa noi voi loro это он она они мы вы я αυτό αυτή εμείς det vi'.split())
LANGUAGE_TAILS={
    'French':frozenset('de du des le la les un une et ou avec pour dans sur aux est sont que qui au'.split()),
    'German':frozenset('ist sind der die das ein eine und oder mit von zu für dass im zum zur'.split()),
    'Spanish':frozenset('el la los las del y o que con por para de es son un una'.split()),
    'Italian':frozenset('il lo gli della delle del e o che con per di è sono un una'.split()),
    'Portuguese':frozenset('o a os as um uma de da do das dos e ou que com para por é são'.split()),
    'Russian':frozenset('и или что для из это как при на в с к по от до'.split()),
    'Ukrainian':frozenset('і або що для із це як при на в з до'.split()),
    'Greek':frozenset('και ή το η τα της του των με σε από για είναι'.split()),
    'Dutch':frozenset('een en het van voor dat met zijn de is'.split()),
    'Swedish':frozenset('och eller att är av med för det en ett'.split()),
    'Korean':frozenset('그리고 하지만 그러나 또는 그런데 그래서 때문에'.split()),
}
# Never union language-specific exclusions in automatic mode: German verbs can
# end subordinate clauses, and words such as "die", "as" and "in" overlap.
LANGUAGE_HINTS={
    'English':'the this that these those we you they which what is are was were and with of to it how would should because',
    'German':'der die das dass ich wir nicht eine ein einer einem einen den dem des ist sind und bei jetzt hier werden wird gibt muss sondern wie',
    'French':'le la les une un des du nous vous ils elles est sont avec que qui dans sur pour ce cette pas ne',
    'Spanish':'el la los las un una del que con por para es son esto eso nosotros ellos está pero ahora',
    'Italian':'il lo gli della delle del noi voi loro sono è che per questo questa non ma quindi',
    'Portuguese':'os as um uma da do das dos eu ele ela são é com isso não mas então',
    'Dutch':'het een dat zijn dit ik wij we is de die niet wordt worden deze maar ook naar',
    'Swedish':'och eller att är av med för det en ett jag inte vi den här',
}
HINT_INDEX={}
for _language,_words in LANGUAGE_HINTS.items():
    for _word in _words.split():HINT_INDEX.setdefault(_word,[]).append(_language)
NAME_PREFIXES=frozenset('national international united european royal new san saint mount lake large'.split())
VERB_FINAL={
    'German':frozenset('dass weil obwohl wenn ob wie was damit bevor nachdem während falls sodass'.split()),
    'Dutch':frozenset('dat omdat hoewel als of hoe wat'.split()),
}
ENGLISH_SUBJECTS=frozenset('i you he she it we they this that these those there'.split())
ENGLISH_WH=frozenset('what who whom where which how'.split())
ENGLISH_FINITE=frozenset('is are was were has have had can could will would shall should may might must does do did'.split())
END_MARKS='.?!。！？؟۔।॥'
CLAUSE_STARTERS=frozenset('but however meanwhile therefore yet and or so then'.split())
# Lowercase continuation starters used when deciding whether a period cut in
# historical captions is likely a false split.
MERGE_CONJUNCTIONS=frozenset('and but or so yet nor because which who whom whose that while although though unless until if when where as und aber oder denn weil dass obwohl wenn et mais ou donc car parce que y pero o porque que e ma o perché che'.split())
DEPENDENT=frozenset('if when while although because unless whether before after until since'.split())
CONTINUATIONS=frozenset('of to for with from at by in on into onto about which whose than as that and or because if when while although whether known including excluding using based called'.split())
UNITS=frozenset('percent percentage dollars euros pounds ev kev mev gev tev pev mev/c gev/c gev/c² gev/c^2 hz khz mhz ghz kg g mg km m cm mm nm s ms ns sec secs min mins hr hrs k kelvin joules joule watts watt tesla parsecs mpc kpc m/s km/h cm/s mm/s db volts volt amps amp ohms ohm pa kpa mpa bar mol bits bytes kb mb gb tb px fps °c °f'.split())
NUMBER_WORDS=frozenset(SMALL_NUMBERS)|frozenset(TENS)|frozenset('hundred thousand million billion trillion point'.split())|UNITS
SHORT_REPLIES=frozenset(('yes','no','okay','ok','thanks','thank you','good morning','good afternoon','good evening','good night',
    'of course','all right','that is right',"that's right",'i agree','i understand','i see',"let's go",'sorry','sure','hello','hi'))
CHINESE_COMPLETE_REPLIES=frozenset(('好的','是的','不是','可以的','对的','没错的','我在','他在','她在','都在','没问题','没事的','行吧','可以','是的啊','好啊'))
_CHINESE_INCOMPLETE_TAIL=re.compile(r'(?:因为|由于|如果|虽然|以及|或者|但是|关于|对于|通过|大约|约为|等于|例如|包括|之所以|并且|而且|然而|的|和|与|在|是|把|被)[，、。！？.!?]*$')
_JAPANESE_INCOMPLETE_TAIL=re.compile(r'(?:または|および|そして|けれど|ながら|ので|のに|から|けど|[はがをにのでともへて])[、。！？.!?]*$')
_LIST_MARKER=re.compile(r'^(?:\d{1,3}|[a-zA-Z])[.)]$')
UNIT_RE=re.compile(r'[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]|[^\s\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]+')
CLOSERS='"\'”’)]}」』》»›'
STRIP='.,!?;:…。！？；：，、“”"()[]{}「」『』《》«»‹›؟۔।॥;'


def is_cjk_char(char):
    return bool(char) and ('\u3400'<=char<='\u9fff' or '\u3040'<=char<='\u30ff' or '\uac00'<=char<='\ud7af')


def is_cjk_text(text):
    units=UNIT_RE.findall(text or '')
    return bool(units) and sum(is_cjk_char(u[0]) for u in units)>len(units)/2


@lru_cache(maxsize=2048)
def unit_count(text):
    """Count display/boundary units: CJK characters individually, spaced words once."""
    return len(UNIT_RE.findall(text)) if text else 0


@lru_cache(maxsize=4096)
def plain(text):return text.casefold().strip(STRIP)


@lru_cache(maxsize=4096)
def normalized(word):
    parts=re.findall(r'[^\W_]+',unicodedata.normalize('NFKC',word).casefold())
    if len(parts)==1:
        if parts[0] in SMALL_NUMBERS:return str(SMALL_NUMBERS[parts[0]])
        if parts[0] in TENS:return str(TENS[parts[0]])
    if len(parts)==2 and parts[0] in TENS and parts[1] in SMALL_NUMBERS and 0<SMALL_NUMBERS[parts[1]]<10:
        return str(TENS[parts[0]]+SMALL_NUMBERS[parts[1]])
    return ''.join(parts) or plain(word)


def is_strong_abbreviation(text):
    """True for abbreviations that almost never close a sentence (e.g. Dr., Eq.)."""
    clean=text.rstrip(CLOSERS)
    if not clean or clean[-1]!='.':return False
    bare=clean[:-1].casefold()
    if bare in SENTENCE_END_ABBREVIATIONS:return False
    return bare in ABBREVIATIONS or bare in EXTRA_ABBREVIATIONS or (len(bare)==1 and bare.isalpha())


def _is_sentence_end_after_abbreviation(next_text,language='auto'):
    right=next_text.lstrip()
    if not right:return False
    if is_cjk_char(right[0]):return True
    words=right.split()
    first=words[0];key=plain(first)
    if not key or key in CONTINUATIONS or key in UNITS:return False
    if language=='English' and independent_english_start(right):return True
    return first[:1].isupper() and len(words)>=2 and key in STARTERS


@lru_cache(maxsize=2048)
def terminal(text,next_text='',language='auto'):
    clean=text.rstrip(CLOSERS)
    if not clean:return ''
    if clean[-1] in ';;' and (language=='Greek' or re.search(r'[\u0370-\u03ff]',clean)):return '?'
    if clean[-1] not in END_MARKS:return ''
    if clean.endswith(('...','…')):return ''
    if clean[-1]!='.':return clean[-1]
    bare=clean[:-1].casefold()
    if bare in SENTENCE_END_ABBREVIATIONS:
        return '.' if next_text and _is_sentence_end_after_abbreviation(next_text,language) else ''
    if bare in ABBREVIATIONS or bare in EXTRA_ABBREVIATIONS or re.fullmatch(r'(?:[^\W\d_]\.)+[^\W\d_]?',bare):return ''
    if len(bare)==1 and bare.isalpha():return ''
    if re.search(r'https?://|www\.|@',clean,re.I):return ''
    if re.fullmatch(r'[\d,.]+',bare) and next_text and (plain(next_text)[:1].isdigit() or plain(next_text) in UNITS):return ''
    return '.'


@lru_cache(maxsize=2048)
def number_part(text):
    pieces=re.split(r'[\s-]+',plain(text))
    return bool(pieces) and all(p in NUMBER_WORDS or re.fullmatch(r'[\d.,%]+',p) for p in pieces)


def open_delimiters(text):
    # Quotes inside contractions are not delimiters. Closing a quote before
    # punctuation is optional, but an open parenthesis must never end a sentence.
    return any(text.count(a)>text.count(b) for a,b in (('(',')'),('[',']'),('{','}'),('（','）'),('「','」'),('“','”')))


@lru_cache(maxsize=2048)
def rule_language(text,language='auto'):
    """Select conservative lexical guards, not an ASR language prediction.

    No model, I/O or background work. Ambiguous phrases use generic punctuation
    rather than applying every language's forbidden-word list simultaneously.
    """
    if language not in ('auto',None):return language
    if re.search(r'[\u3040-\u30ff]',text):return 'Japanese'
    if re.search(r'[\u3400-\u9fff]',text):return 'Chinese'
    if re.search(r'[\u0370-\u03ff]',text):return 'Greek'
    if re.search(r'[\u0400-\u04ff]',text):return 'Ukrainian' if re.search('[іїєґІЇЄҐ]',text) else 'Russian'
    if re.search(r'[\uac00-\ud7af]',text):return 'Korean'
    if re.search(r'[\u0600-\u06ff\u0900-\u097f]',text):return 'generic'
    tokens=text.split();tokens=tokens if len(tokens)<=48 else tokens[:24]+tokens[-24:]
    scores={}
    for token in tokens:
        choices=HINT_INDEX.get(plain(token),())
        for candidate in choices:scores[candidate]=scores.get(candidate,0)+(2 if len(choices)==1 else 1)
    ranked=sorted(scores.items(),key=lambda item:item[1],reverse=True)
    if ranked and ranked[0][1]>=3 and (len(ranked)==1 or ranked[0][1]-ranked[1][1]>=2):return ranked[0][0]
    return 'generic'


def dangling_tail(tokens,language,*,is_question=False,has_period=False):
    last=tokens[-1]
    tails=DANGLING if language=='English' else LANGUAGE_TAILS.get(language,())
    if last not in tails:return False
    if language=='English':
        if tuple(tokens[-2:]) in {('so','on'),('and','on')} or tuple(tokens[-3:])==('and','so','forth'):return False
        if last in {'this','that','these','those'} and len(tokens)>=4:
            if tokens[-2] in {'show','do','check','see','explain','understand','know','use','measure'}:
                return False
            if (has_period or is_question) and (
                tokens[-2] in {
                    'doing','using','making','saying','trying','seeing','taking','getting','having',
                    'putting','finding','writing','reading','checking','showing','building','calling',
                    'studying','solving','measuring','testing','computing','calculating','defining',
                    'discussing','mentioning','considering','avoiding','preventing','fixing','changing',
                    'about','with','for','from','into','like','after','before','without','beyond',
                    'avoid','prevent','fix','solve','find','prove','verify','test','make','take',
                    'give','get','have','keep','write','read','call','define','discuss','mention',
                    'change','remove','replace','add','ignore','skip','stop','start','finish','build',
                    'run','handle','mean','believe','expect','remember','forget','want','need','like',
                    'love','hate','prefer','say','tell','ask','hear','watch','hold','drop','move',
                }
            ):
                return False
    # Verb-final subordinate clauses are complete, unlike "Die Probe ist ...".
    if language in VERB_FINAL and last in {'ist','sind','is','zijn'}:
        if len(tokens)>=5 and any(word in VERB_FINAL[language] for word in tokens[:-2]):return False
    # Stranded prepositions/auxiliaries are valid ONLY in explicit '?' questions;
    # declarative '.' statements allow only embedded wh-clause copulas ("...what the result is.").
    # Unpunctuated clauses like "what they found was they looked at the number of" stay incomplete.
    if language=='English' and len(tokens)>=4 and any(word in ENGLISH_WH for word in tokens[:-2]):
        if is_question and last in {'is','are','was','were','be','for','to','from','with','about','at','in','on','of'}:
            return False
        if has_period and last in {'is','are','was','were','be'}:
            return False
    return True


@lru_cache(maxsize=2048)
def complete_text(text,language='English'):
    tokens=text.split()
    if not tokens:return False
    lowered=[value for t in tokens if (value:=plain(t))]
    while lowered and lowered[-1] in {'uh','um','er','erm','hmm'}:lowered.pop()
    if not lowered:return False
    language=rule_language(text,language)
    # Complete questions/exclamations may legitimately end on a demonstrative
    # object ("Should we publish this?", "Look at that!").
    stripped=text.strip()
    end_ch=stripped.rstrip(CLOSERS)[-1:] if stripped.rstrip(CLOSERS) else ''
    allow_demo_end=(language=='English' and end_ch in ('?','!') and len(lowered)>=3
                    and lowered[-1] in {'this','that','these','those'})
    if (not allow_demo_end and dangling_tail(lowered,language,is_question=(end_ch=='?'),has_period=(end_ch=='.'))) or open_delimiters(text):return False
    if _CHINESE_INCOMPLETE_TAIL.search(stripped):
        if not (stripped.endswith(('。','！','？')) and stripped.rstrip('。！？') in CHINESE_COMPLETE_REPLIES):
            return False
    if language=='Japanese' and _JAPANESE_INCOMPLETE_TAIL.search(stripped):
        return False
    if language=='English' and lowered[0] in DEPENDENT and not any(',' in t or ';' in t for t in tokens[:-1]):return False
    return True


def independent_english_start(right):
    """Small bounded clause check; no parser and no capitalized-noun heuristic."""
    words=right.split()[:10]
    if len(words)<3 or not words[0][:1].isupper():return False
    keys=[plain(w) for w in words]
    # Demonstrative subject, not "that we ..." introducing a relative clause.
    if keys[0] in {'that','this','these','those'}:return keys[1] in ENGLISH_FINITE
    start=1 if keys[0] in {'and','but','so','yet','however'} else 0
    for i in range(start,min(len(keys)-1,8)):
        subject=keys[i] in ENGLISH_SUBJECTS or keys[i] in {'the','a','an'}
        if subject and any(w in ENGLISH_FINITE for w in keys[i+1:i+5]):return True
    return False


def independent_sentence_start(right,language='English'):
    """Conservative cross-language check for a clear new-sentence start."""
    text=(right or '').lstrip()
    if not text:return False
    language=rule_language(text,language)
    if language=='English':return independent_english_start(text)
    if is_cjk_char(text[0]):return text[0] not in '，、。！？；：.,!?;:'
    words=text.split()[:6]
    if not words:return False
    first=plain(words[0])
    return bool(words[0][:1].isupper() and first in STARTERS and first not in CONTINUATIONS)


def joins_continuation(left,right,language='English'):
    """Protect units, dependent phrases and title-cased multiword names."""
    left_words=left.split();right_words=right.split()
    if not left_words or not right_words:return False
    a,b=left_words[-1],right_words[0]
    language=rule_language(left+' '+right,language)
    tokens=[plain(t) for t in left_words if plain(t)]
    end_ch=left.rstrip().rstrip(CLOSERS)[-1:] if left.rstrip().rstrip(CLOSERS) else ''
    if tokens and dangling_tail(tokens,language,is_question=(end_ch=='?'),has_period=(end_ch=='.')):return True
    if language=='English' and plain(b) in CONTINUATIONS:
        # "With care" may continue a phrase; "In this trial, we ..." starts a
        # new clause. Inspect bounded right context instead of one word alone.
        following=right_words[:8]
        independent=(independent_english_start(right) or
            (plain(b) not in {'that','which','whose','because','if','when','while','although','whether'}
                and b[:1].isupper() and len(following)>=4 and any(plain(t) in ENGLISH_SUBJECTS for t in following[1:])))
        if not independent:return True
    if number_part(a) and (number_part(b) or plain(b) in UNITS):return True
    if language=='English' and plain(a) in NAME_PREFIXES and a[:1].isupper() and b[:1].isupper() and plain(b) not in STARTERS:return True
    return False


def sentence_boundary(left,right='',language='English'):
    """One boundary policy for timed and text-only models."""
    stripped=left.strip()
    if not stripped:return ''
    if _LIST_MARKER.fullmatch(stripped):return ''
    language=rule_language(stripped+' '+right,language)
    token=stripped.split()[-1]
    following=right.split(maxsplit=1)[0] if right else ''
    mark=terminal(token,following,language)
    if not mark and right:
        # Pass full right context so sentence-closing abbreviations like "U.S."
        # or "etc." can release a sentence before an independent next sentence.
        mark=terminal(token,right.lstrip(),language)
    if not mark:return ''
    if not complete_text(stripped,language):
        # Spoken explanations can start with "because". A clearly independent
        # next sentence must not keep that completed explanation in preview.
        parts=stripped.split(maxsplit=1)
        explanation=(language=='English' and len(parts)==2 and plain(parts[0])=='because'
            and independent_english_start(right) and complete_text(parts[1],language))
        if not explanation:return ''
    if mark=='.' and right and joins_continuation(stripped,right,language):return ''
    return mark


def sentence_spans(text,language='English'):
    """Unicode punctuation spans without splitting decimals, abbreviations or names.

    Returns (start,end) offsets into the original text, preserving exact spacing.
    The last span may be unfinished; its caller decides when to publish it.
    """
    start=0;language=rule_language(text,language)
    for match in re.finditer(r'[.!?。！？؟۔।॥;;]+[\"\'”’）)\]}」』》»›]*',text):
        end=match.end()
        if end<len(text) and not text[end].isspace() and match.group()[0] in '.!?':continue
        part=text[start:end].strip();right=text[end:].lstrip()
        if not part:continue
        if not sentence_boundary(part,right,language):continue
        yield start,end;start=end
    if text[start:].strip():yield start,len(text)


def join_text(left,right):
    if not left:return right
    if not right:return left
    cjk=lambda c:'\u3400'<=c<='\u9fff' or '\u3040'<=c<='\u30ff'
    return left+('' if cjk(left[-1]) and (cjk(right[0]) or right[0] in '，。！？；：') else ' ')+right


# --- v0.3.20 English syntactic completeness & cross-boundary helpers ---
# Reuse ENGLISH_FINITE instead of duplicating auxiliary/modal lists.
_ENGLISH_LEXICAL_VERBS=frozenset(
    'am be been being means meant shows showed suggests becomes became '
    'remains remained seems seemed appears appeared makes made keeps kept '
    'needs needed causes caused happens happened depends depended '
    'comes came goes went works worked matters mattered'.split()
)
ENGLISH_PREDICATE_STARTERS=ENGLISH_FINITE|_ENGLISH_LEXICAL_VERBS
_ENGLISH_PREDICATE_UPPER_FOLLOWERS=frozenset(
    'that because to not actually simply just really whether why how what '
    'when where still already also always never basically essentially'.split()
)
_ENGLISH_SUBJECT_HEADS=frozenset(
    'reason fact problem question thing idea point issue way truth goal plan '
    'result answer difference catch challenge trouble advantage disadvantage '
    'purpose benefit risk mistake key secret part'.split()
)
_ENGLISH_COPULAS_AND_MODALS=ENGLISH_FINITE|_ENGLISH_LEXICAL_VERBS
_ENGLISH_LEADING_FILLERS=frozenset('so and but well actually basically okay ok now then look listen'.split())
_ENGLISH_NEW_SENTENCE_BIGRAMS=frozenset((
    ('next','week'),('next','month'),('next','year'),('next','time'),('next','step'),('next','morning'),('next','day'),
    ('last','week'),('last','month'),('last','year'),('last','time'),('last','night'),
    ('this','week'),('this','month'),('this','year'),('this','morning'),('this','afternoon'),('this','evening'),
    ('after','that'),('before','that'),('at','that'),('by','then'),('from','there'),
    ('in','addition'),('for','example'),('for','instance'),('as','a'),('on','the'),('in','contrast'),('in','fact'),
    ('in','short'),('in','summary'),('in','general'),('at','least'),('right','now'),('of','course'),
))
_ENGLISH_NEW_SENTENCE_UNIGRAMS=frozenset(
    'tomorrow yesterday today tonight meanwhile however therefore furthermore moreover '
    'consequently nevertheless instead otherwise finally eventually suddenly anyway overall '
    'actually basically separately additionally'.split()
)


def is_english_predicate_continuation(right,language='English'):
    """True when ``right`` likely continues the previous clause's predicate.

    Catches the common English thinking-pause split where a bare subject ends
    before a copula/modal/auxiliary (e.g. "...postpone the launch | is that...").
    """
    text=(right or '').lstrip()
    if not text:return False
    if language!='English' and rule_language(text,language)!='English':return False
    words=text.split()[:6]
    if not words:return False
    first_raw=words[0]
    first=plain(first_raw)
    if not first:return False
    # Relative pronouns/subordinators introducing an attached clause.
    if first in {'which','whom','whose'} and not first_raw[:1].isupper():return True
    if first=='not' and len(words)>=2 and plain(words[1]) in {'only','just','because','necessarily','really'}:return True
    if first=='in' and len(words)>=3 and plain(words[1])=='order' and plain(words[2])=='to':return True
    if first=='so' and len(words)>=2 and plain(words[1])=='that' and not first_raw[:1].isupper():return True
    if first in ENGLISH_PREDICATE_STARTERS:
        if first_raw[:1].islower():
            return True
        # Avoid swallowing standalone questions ("Is it ready?") or clear
        # imperatives ("Be careful.", "Do not touch.").
        if text.rstrip().endswith('?'):
            return False
        if first in {'be','do','have'} and len(words)>=2 and plain(words[1]) in {'not','careful','sure','ready','patient','honest','good','clear','aware'}:
            return False
        if first in {'is','are','was','were','has','have','had','will','would','shall','should','can','could','may','might','must'} and len(words)>=2:
            # Colloquial spoken "Might be ..." / "May be ..." means "Maybe ...".
            if first in {'may','might'} and plain(words[1])=='be':
                return False
            # A non-question declarative English sentence almost never opens
            # with a bare copula/auxiliary ("Is neutral and...", "Was caused by...").
            return True
        if len(words)>=2 and plain(words[1]) in _ENGLISH_PREDICATE_UPPER_FOLLOWERS:
            return True
    return False


def incomplete_english_clause(text,language='English'):
    """Conservative detector for unfinished English clauses missing a main verb.

    Targets bare subject noun phrases and cleft/wh-subjects like:
    - "So the reason we actually decided to postpone the launch"
    - "The problem that we ran into during testing"
    - "What we really need for this release"
    Never flags short replies, questions/exclamations, or non-English text.
    """
    stripped=(text or '').strip()
    if not stripped:return False
    if language!='English' and rule_language(stripped,language)!='English':return False
    end_clean=stripped.rstrip(CLOSERS)
    if end_clean.endswith(('?','!')):return False
    tokens=stripped.split()
    if len(tokens)<=3:return False
    if not complete_text(stripped,'English'):return True
    low=[plain(t) for t in tokens if plain(t)]
    if len(low)<=4:return False
    # Skip leading discourse fillers ("so", "well", "actually", ...).
    pos=0
    while pos<len(low)-3 and low[pos] in _ENGLISH_LEADING_FILLERS:
        pos+=1
    tail=low[pos:]
    if len(tail)<4:return False
    # Pattern 1: "the <reason|fact|problem|...> ... [no top-level copula/modal]"
    if tail[0] in {'the','one','another','main','biggest','real','only'} and len(tail)>=5:
        head_idx=None
        for i in range(1,min(4,len(tail))):
            if tail[i] in _ENGLISH_SUBJECT_HEADS:
                head_idx=i;break
            if tail[i] in _ENGLISH_COPULAS_AND_MODALS:
                break
        if head_idx is not None:
            after=tail[head_idx+1:]
            # Already has a predicate right after the head noun ("the reason is...").
            if after and after[0] in _ENGLISH_COPULAS_AND_MODALS:
                return False
            # Scan past an embedded relative clause ("we decided to postpone...").
            # If no copula/modal appears at all after the head noun (ignoring
            # "is/was/..." inside an explicit "that/which" clause only at start),
            # it is very likely a bare subject waiting for "is/was/...".
            if after:
                # If "that/who/which" opens a relative clause, ignore verbs inside
                # the first short window right after it.
                if after[0] in {'that','which','who','whom'} or after[0] in ENGLISH_SUBJECTS:
                    scan=after[1:]
                    # Must see a second clause-level copula/modal to count as closed;
                    # e.g. "the reason we decided to postpone the launch" -> 0 hits -> True.
                    # "the reason we decided to postpone it is clear" -> hit 'is' -> False.
                    copula_hits=[i for i,w in enumerate(scan) if w in _ENGLISH_COPULAS_AND_MODALS]
                    if not copula_hits:
                        return True
                    # Single auxiliary right at the start of the embedded clause
                    # ("the problem that was reported yesterday") is still inside
                    # the relative clause, not the main predicate.
                    if len(copula_hits)==1 and copula_hits[0]<=1 and after[0] in {'that','which','who','whom'}:
                        return True
    # Pattern 2: wh-nominal subject ("what we really need ...", "how this works ...")
    if tail[0] in {'what','why','how'} and len(tail)>=4 and (tail[1] in ENGLISH_SUBJECTS or tail[1] in {'the','a','an','this','that'}):
        after=tail[2:]
        copula_hits=[i for i,w in enumerate(after) if w in _ENGLISH_COPULAS_AND_MODALS]
        if not copula_hits:
            return True
    return False


def suspicious_terminal(left,right='',language='English'):
    """True when a trailing period is likely a decoder pause artifact."""
    stripped=(left or '').strip()
    if not stripped:return False
    clean=stripped.rstrip(CLOSERS)
    if not clean.endswith('.') or clean.endswith('..'):return False
    if language!='English' and rule_language((stripped+' '+right).strip(),language)!='English':
        return False
    no_dot=clean[:-1].strip()
    if no_dot and incomplete_english_clause(clean,'English'):
        # Preserve genuine embedded wh-clause copulas like "This is what the result is."
        # (Wait: still reject incomplete bare subjects like "The reason we delayed.")
        tokens_no_dot=[plain(w) for w in no_dot.split() if plain(w)]
        embedded_wh=(len(tokens_no_dot)>=4 and tokens_no_dot[-1] in {'is','are','was','were','be'}
            and any(w in ENGLISH_WH for w in tokens_no_dot[:-2]) and complete_text(stripped,'English'))
        if not embedded_wh:
            return True
    if right:
        if is_english_predicate_continuation(right,'English'):
            return True
        if joins_continuation(stripped,right,'English'):
            return True
    return False


def _has_english_verb_hint(words):
    """Cheap check that a clause contains at least one finite verb/auxiliary/contraction."""
    for w in words:
        p=plain(w)
        if p in _ENGLISH_COPULAS_AND_MODALS:
            return True
        if "'" in w or '’' in w:
            lower=w.casefold().replace('’',"'")
            if any(lower.endswith(sfx) for sfx in ("'m","'re","'s","'ve","'d","'ll","n't")):
                return True
        if len(p)>=4 and p.endswith('ed') and p not in {'need','bed','red','seed','feed','speed'}:
            return True
    return False


def find_unpunctuated_english_split(text,min_side_words=4):
    """Find a high-confidence sentence split inside unpunctuated English text.

    Solves the classic run-on case:
    "is that the testing wasn't finished yet Next week we will revisit the schedule"
    -> returns (char_offset, confidence) pointing right before "Next week",
    even when punctuation or capitalization dropped.
    """
    raw=(text or '').strip()
    if not raw or rule_language(raw,'auto')!='English':
        return None
    matches=list(re.finditer(r'\S+',raw))
    total=len(matches)
    if total<min_side_words*2:
        return None
    best=None
    for idx in range(min_side_words,total-min_side_words+1):
        cut=matches[idx-1].end()
        left=raw[:cut].strip()
        right=raw[matches[idx].start():].strip()
        if not left or not right:
            continue
        prev_tok=matches[idx-1].group()
        first_tok=matches[idx].group()
        first_plain=plain(first_tok)
        second_plain=plain(matches[idx+1].group()) if idx+1<total else ''
        # Never split at a comma/semicolon-less continuation or dangling tail.
        if prev_tok.rstrip(CLOSERS)[-1:] in (',',';',':'):
            continue
        if is_strong_abbreviation(prev_tok):
            continue
        if not complete_text(left,'English'):
            continue
        if incomplete_english_clause(left,'English'):
            continue
        if is_english_predicate_continuation(right,'English'):
            continue
        if first_plain in CONTINUATIONS and not first_tok[:1].isupper():
            continue
        if joins_continuation(left,right,'English'):
            continue
        # Left side should look like a closed clause with a predicate.
        left_tokens=[m.group() for m in matches[:idx]]
        right_tokens=[m.group() for m in matches[idx:idx+8]]
        if not _has_english_verb_hint(left_tokens):
            continue
        if not _has_english_verb_hint(right_tokens):
            continue
        score=0.0
        is_bigram=(first_plain,second_plain) in _ENGLISH_NEW_SENTENCE_BIGRAMS
        is_unigram=first_plain in _ENGLISH_NEW_SENTENCE_UNIGRAMS
        # Case-independent temporal/discourse sentence opener + subject + verb.
        if is_bigram:
            # Verify a subject appears shortly after the opener phrase.
            look= [plain(t) for t in right_tokens[2:5]]
            if any(w in ENGLISH_SUBJECTS or w in {'the','a','an','this','that'} for w in look):
                score=0.88 if first_tok[:1].isupper() else 0.78
        elif is_unigram:
            look=[plain(t) for t in right_tokens[1:4]]
            if any(w in ENGLISH_SUBJECTS or w in {'the','a','an','this','that'} for w in look):
                score=0.86 if first_tok[:1].isupper() else 0.74
        elif first_tok[:1].isupper() and independent_english_start(right):
            # Clear capitalized new sentence right after a complete unpunctuated clause.
            # Avoid splitting proper noun sequences ("New York is...").
            if not prev_tok[:1].isupper() or prev_tok.rstrip(CLOSERS)[-1:] in END_MARKS:
                score=0.82
        if score>=0.74:
            if best is None or score>best[1]:
                best=(cut,score)
    return best

