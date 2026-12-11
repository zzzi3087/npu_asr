"""Record mode completeness and capture-backlog hardening."""
import os, sys
from pathlib import Path
from tempfile import TemporaryDirectory

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / 'src'))
folder = TemporaryDirectory(prefix='captions-record-')
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
os.environ['PARAKEET_DATA_DIR'] = str(Path(folder.name) / 'data')

import numpy as np
import streaming
import qwen_streaming
from segmentation import SentenceAssembler

RATE = 16000
BLOCK = 512


class FakeVad:
    def __call__(self, block):
        return .99 if block[0] else 0.


streaming.Vad = FakeVad
qwen_streaming.Vad = FakeVad


def words(text, start=0., step=.35):
    return [(word, start + index * step) for index, word in enumerate(text.split())]


# Record mode never cuts a sentence, whatever its age or length.
sentence = ('The detector measures many different particles during each experiment and the scientists '
            'compare these observations against detailed predictions from several independent theoretical '
            'calculations')
assembler = SentenceAssembler('record', language='English', max_wait=3., soft_chunks=True)
hypothesis = words(sentence)
assert not assembler.update(hypothesis, hypothesis, 60)
assert not assembler.update([], hypothesis, 61, idle=6)
tail = words('before publishing the final result.', start=60)
events = assembler.update(tail, tail, 62, acoustic_end=True, idle=.8)
assert len(events) == 1 and events[0]['text'].endswith('final result.'), events
# The balanced mode already cuts the same run, which record mode must not do.
balanced = SentenceAssembler('balanced', language='English', max_wait=3., soft_chunks=True)
assert balanced.update(hypothesis, hypothesis, 60), 'balanced should cut a long unpunctuated run'


# A punctuated lecture stays sentence-sized; unpunctuated speech is capped
# instead of piling up into one enormous caption.
lecture = ('They go both from point A to point B, but they need the same time to do. '
           'So they have the same velocity. But the sloth takes a few large slow steps. '
           'And the arm takes many many many small fast steps. But they both have the same velocity.')
record = SentenceAssembler('record', language='English', max_wait=3., soft_chunks=True)
events = record.update(words(lecture), words(lecture), 40, agreed_through=40)
assert events, 'record mode must still commit real sentence ends'
assert all(len(event['text'].split()) <= 45 for event in events), [e['text'] for e in events]
assert all(event['text'].count('.') + event['text'].count('?') <= 2 for event in events)
unpunctuated = SentenceAssembler('record', language='English', max_wait=3., soft_chunks=True)
stream = words(' '.join('word%d' % index for index in range(150)))
capped = unpunctuated.update(stream, stream, 45, agreed_through=45)
assert capped and all(len(event['text'].split()) <= 60 for event in capped), [len(e['text'].split()) for e in capped]
assert all(event['boundary_reason'] == 'limit' for event in capped)


# A capture backlog must finalise and reset instead of overflowing the buffer.
class QwenEngine:
    model_id = 'qwen3-asr-1.7b'
    language = 'English'
    streaming_mode = 'utterance'
    max_samples = RATE * 17

    def infer(self, audio):
        return {'text': 'The detector is ready.', 'language': 'English', 'infer_ms': 1, 'cpu_ms': 0}


class ParakeetEngine:
    model_id = 'parakeet-v3'
    language = 'English'
    max_samples = RATE * 30

    def infer(self, audio):
        tokens = [(word, .05 + index * .2) for index, word in enumerate('The detector is ready.'.split())]
        return dict(text='The detector is ready.', words=tokens,
                    word_spans=[(word, stamp, stamp + .16) for word, stamp in tokens],
                    language='English', infer_ms=1, cpu_ms=0)


block = np.full(BLOCK, .01, np.float32)
committed = []
recognizer = qwen_streaming.QwenRecognizer(QwenEngine(), lambda kind, value: committed.append(kind),
    interval=1.5, segmentation='record', final_delivery_enabled=False)
for _ in range(int(12.5 * RATE / BLOCK)):
    recognizer.push(block)
assert recognizer.size >= recognizer.hard_limit
recognizer.poll()
# The hard window finalises and resets; the text itself waits for a real endpoint.
assert recognizer.size == 0 and 'metrics' in committed, (recognizer.size, committed[:4])

parakeet = streaming.Recognizer(ParakeetEngine(), lambda *_: None, quiet=True, interval=1.5,
    segmentation='record', final_delivery_enabled=False)
for _ in range(int(12.5 * RATE / BLOCK)):
    parakeet.push(block)
assert parakeet.size > 0
parakeet.poll()
assert parakeet.size > 0  # previews keep the window; no overflow, no exception

print({'record_mode_keeps_sentences': True, 'backlog_finalises_without_overflow': True,
    'all_recognizers_expose_window': True})
