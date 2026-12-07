"""Real FFmpeg and bounded file-ASR regressions, using synthetic audio only."""
import hashlib,json,os,subprocess,sys,threading,time,unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
os.environ.setdefault('OPENBLAS_NUM_THREADS','1')
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import numpy as np
import soundfile as sf
from media_processing import probe,analyze,prepare,media_tools,FileCancelled,run_ffmpeg,process_options
from file_transcription import transcribe_file

cancel=threading.Event();ffmpeg,_=media_tools();noop=lambda *_:None
with TemporaryDirectory(prefix='captions-media-test-') as temp:
    root=Path(temp);rate=48000;clock=np.arange(rate*4)/rate
    quiet=root/'quiet.wav';sf.write(quiet,.008*np.sin(2*np.pi*440*clock),rate,subtype='FLOAT')
    before=hashlib.sha256(quiet.read_bytes()).hexdigest();info=probe(quiet,cancel)
    stats=analyze(quiet,info,{'normalize':True},cancel,noop)
    assert stats['lufs']<-40 and stats['gain_db']>15 and stats['gain_db']<=24,stats
    pcm=prepare(quiet,root,stats,cancel,noop);samples,prepared_rate=sf.read(pcm)
    assert prepared_rate==16000 and samples.ndim==1 and len(samples)==64000 and np.max(np.abs(samples))<.8
    assert hashlib.sha256(quiet.read_bytes()).hexdigest()==before
    output_stats=analyze(pcm,probe(pcm,cancel),{'normalize':False},cancel,noop)
    assert -22<output_stats['lufs']<-18,output_stats
    # Loud audio must be attenuated, and silence must never be boosted.
    loud=root/'loud.wav';sf.write(loud,.999*np.sin(2*np.pi*440*clock),rate,subtype='FLOAT')
    hot=analyze(loud,probe(loud,cancel),{'normalize':True},cancel,noop);assert hot['gain_db']<0
    assert hot['true_peak']+hot['gain_db']<=-1.9
    silence=root/'silence.wav';sf.write(silence,np.zeros(32000,np.float32),16000)
    silent=analyze(silence,probe(silence,cancel),{'normalize':True},cancel,noop)
    assert silent['gain_db']==0 and silent['warnings']
    assert prepare(silence,root,silent,cancel,noop)==silence
    # A compressed stereo input goes through FFmpeg, not SoundFile directly.
    compressed=root/'stereo.m4a';stereo=root/'stereo.wav'
    sf.write(stereo,np.stack([.08*np.sin(2*np.pi*440*clock),.06*np.sin(2*np.pi*550*clock)],axis=1),rate)
    subprocess.run([ffmpeg,'-v','error','-nostdin','-i',str(stereo),'-c:a','aac',str(compressed)],check=True,**process_options())
    compressed_stats=analyze(compressed,probe(compressed,cancel),{'normalize':True,'highpass':True},cancel,noop)
    decoded=prepare(compressed,root,compressed_stats,cancel,noop);detail=sf.info(decoded)
    assert detail.samplerate==16000 and detail.channels==1 and abs(detail.duration-4)<.05
    antiphase=root/'antiphase.wav';wave=.1*np.sin(2*np.pi*440*clock)
    sf.write(antiphase,np.stack([wave,-wave],axis=1),rate,subtype='FLOAT')
    guarded=analyze(antiphase,probe(antiphase,cancel),{'normalize':True},cancel,noop)
    assert guarded['selected_channel'] in (0,1) and guarded['lufs'] is not None and guarded['warnings']
    restored=prepare(antiphase,root,guarded,cancel,noop)
    assert np.max(np.abs(sf.read(restored)[0]))>.03
    # Cancel a running child process promptly, even between progress lines.
    timer=threading.Timer(.35,cancel.set);timer.start();start=time.monotonic()
    try:
        run_ffmpeg([ffmpeg,'-v','error','-nostdin','-re','-f','lavfi','-i','anullsrc=r=16000',
            '-t','120','-progress','pipe:1','-f','null','-'],cancel,120,noop)
        raise AssertionError('cancel ignored')
    except FileCancelled:pass
    finally:timer.cancel()
    assert time.monotonic()-start<3;cancel.clear()
    # The file driver remains block-bounded, flushes EOF, and clips timestamps.
    seen=[];instances=[]
    class Engine:
        streaming_mode='utterance'
    class Recognizer:
        def __init__(self,engine,emit,**options):self.emit=emit;self.blocks=0;self.options=options;instances.append(self)
        def push(self,block):assert len(block)==512;self.blocks+=1
        def poll(self,stop=False):
            if stop:self.emit('committed',{'text':'Synthetic fixture.','audio_start_ms':0,'audio_end_ms':999999})
    job={'path':str(compressed),'options':{'normalize':True,'highpass':False}}
    transcribe_file(Engine(),job,cancel,lambda k,v:seen.append((k,v)),Recognizer)
    segment=next(v for k,v in seen if k=='committed')
    assert 3950<=segment['audio_end_ms']<=4100
    assert instances[0].options['interval']==999999 and instances[0].blocks<140
    assert 'file_mode' not in instances[0].options
    values=[v['percent'] for k,v in seen if k=='progress'];assert values==sorted(values) and values[-1]==100
    broken=root/'broken.mp3';broken.write_bytes(b'not an audio file')
    try:probe(broken,cancel);raise AssertionError('bad file accepted')
    except RuntimeError:pass
    print(json.dumps({'real_ffmpeg_loudness_analysis':True,'quiet_audio_normalized_lufs':round(output_stats['lufs'],1),
        'peak_protection':True,'silence_not_amplified':True,'source_unchanged':True,'aac_stereo_to_16khz_mono':True,
        'opposite_polarity_channels_preserve_speech':True,
        'running_process_cancellation':True,'bounded_block_reads':True,'original_timestamps':True,'invalid_file_rejected':True}))


import streaming
import media_processing

RATE=16000
BLOCK=512
CODE_SCALE=np.float32(2**24)


def coded_audio(start,count):
    # Float32 sample IDs verify overlap without allocating a full recording.
    return np.arange(start+1,start+count+1,dtype=np.float32)/CODE_SCALE


class SpeechVad:
    def __call__(self,block):return .99


class CodedEngine:
    model_id='parakeet-v3'
    language='English'
    max_samples=15*RATE

    def __init__(self,total,speech_start=0,positions=None):
        self.total=total
        if positions is None:
            positions=list(range(speech_start+2000,total,4000))
            if speech_start<total:positions.append(total-1)
        self.tokens=[('Token%04d%s'%(index,'.' if index%8==7 else ''),position)
            for index,position in enumerate(sorted(set(positions)))]
        self.calls=[]

    def infer(self,audio):
        assert 0<len(audio)<=self.max_samples,('oversized inference',len(audio))
        start=int(round(float(audio[0])*CODE_SCALE))-1
        assert 0<=start<self.total,('lost sample origin',start)
        valid=min(len(audio),self.total-start)
        np.testing.assert_array_equal(audio[:valid],coded_audio(start,valid))
        np.testing.assert_array_equal(audio[valid:],np.zeros(len(audio)-valid,np.float32))
        words=[(word,(position-start)/RATE) for word,position in self.tokens
            if start<=position<start+valid]
        self.calls.append((start,len(audio),bool(words)))
        return {'text':' '.join(word for word,_ in words),'words':words,
            'word_spans':[(word,stamp,stamp+1/RATE) for word,stamp in words],
            'infer_ms':0.,'cpu_ms':0.}


class FileWindowRegressions(unittest.TestCase):
    def setUp(self):
        vad=patch.object(streaming,'Vad',SpeechVad)
        vad.start();self.addCleanup(vad.stop)

    def recognizer(self,engine,interval=6.,origin=0,**options):
        events=[]
        recognizer=streaming.Recognizer(engine,lambda k,v:events.append((k,v)),
            quiet=False,interval=interval,agc={'enabled':False},
            final_delivery_enabled=False,**options)
        recognizer.clock=origin
        return recognizer,events

    def feed(self,recognizer,start,end):
        for offset in range(start,end,BLOCK):
            block=coded_audio(offset,min(BLOCK,end-offset))
            if len(block)<BLOCK:block=np.pad(block,(0,BLOCK-len(block)))
            recognizer.push(block)
            if recognizer.file_mode:self.assertLessEqual(recognizer.size,recognizer.engine.max_samples)
            recognizer.poll()
            if recognizer.file_mode:self.assertLessEqual(recognizer.size,recognizer.engine.max_samples)

    def check_transcript(self,engine,events,origin=0):
        committed=[value for kind,value in events if kind=='committed']
        actual=[word for value in committed for word in value['text'].split()]
        self.assertEqual(actual,[word for word,_ in engine.tokens],
            'Overlapping windows must publish every boundary/tail word exactly once, in order')
        positions=dict(engine.tokens)
        previous_end=origin*1000//RATE
        for value in committed:
            words=value['text'].split()
            start=(origin+positions[words[0]])*1000/RATE
            end=(origin+positions[words[-1]]+1)*1000/RATE
            self.assertLessEqual(abs(value['audio_start_ms']-start),1.)
            self.assertLessEqual(abs(value['audio_end_ms']-end),1.)
            self.assertGreaterEqual(value['audio_start_ms'],previous_end)
            self.assertGreater(value['audio_end_ms'],value['audio_start_ms'])
            previous_end=value['audio_end_ms']
        return committed

    def finish(self,recognizer,engine,events,origin=0):
        recognizer.poll(stop=True)
        committed=self.check_transcript(engine,events,origin)
        self.assertFalse(recognizer.active)
        self.assertEqual(recognizer.size,0)
        self.assertFalse(recognizer.pending_preview)
        self.assertFalse(recognizer.segmenter.words)
        calls=len(engine.calls)
        recognizer.poll(stop=True)
        self.assertEqual(len(engine.calls),calls,'EOF must not decode again')
        self.assertEqual([v for k,v in events if k=='committed'],committed,'EOF must not emit twice')
        return committed

    def test_continuous_speech_has_bounded_windows_and_no_boundary_loss(self):
        for interval in (6.,999999.):
            with self.subTest(interval=interval):
                total=72*RATE+137
                engine=CodedEngine(total)
                recognizer,events=self.recognizer(engine,interval,file_mode=True)
                self.feed(recognizer,0,total)
                self.finish(recognizer,engine,events)
                self.assertGreater(len(engine.calls),4)
                self.assertLess(len(engine.calls),30,'Capacity handling must not decode every block')
                self.assertTrue(any(start>0 for start,_,_ in engine.calls))
                self.assertLessEqual(max(size for _,size,_ in engine.calls),15*RATE)

    def test_capacity_keeps_two_seconds_and_strictly_unconfirmed_last_second(self):
        first_window=CodedEngine.max_samples//BLOCK*BLOCK
        cutoff=first_window-RATE
        total=first_window+14*RATE+73
        positions=list(range(2000,total,4000))+[cutoff-1,cutoff,cutoff+1,total-1]
        engine=CodedEngine(total,positions=positions)
        recognizer,events=self.recognizer(engine,999999.,file_mode=True)
        self.feed(recognizer,0,first_window)
        self.assertEqual(len(engine.calls),1,'Decode before the next block exceeds 15 seconds')
        self.assertGreaterEqual(recognizer.size,2*RATE)
        self.assertLess(recognizer.size,2*RATE+BLOCK)
        self.assertEqual(recognizer.base+recognizer.size,first_window)
        np.testing.assert_array_equal(recognizer.audio,coded_audio(recognizer.base,recognizer.size))
        self.assertEqual(recognizer.timeline.confirmed,
            [(word,position/RATE) for word,position in engine.tokens if position<cutoff])
        self.assertEqual(recognizer.pending_preview,
            [(word,position/RATE) for word,position in engine.tokens if cutoff<=position<first_window])
        self.feed(recognizer,first_window,total)
        self.finish(recognizer,engine,events)

    def test_empty_decoder_for_many_windows_then_speech_returns(self):
        # Positive VAD with empty ASR used to overflow the 15-second model window.
        for interval in (6.,999999.):
            with self.subTest(interval=interval):
                total=96*RATE+91
                engine=CodedEngine(total,speech_start=64*RATE)
                recognizer,events=self.recognizer(engine,interval,file_mode=True)
                self.feed(recognizer,0,64*RATE)
                self.assertFalse(any(kind=='committed' for kind,_ in events))
                self.assertGreaterEqual(len(engine.calls),4)
                self.assertTrue(all(not has_words for _,_,has_words in engine.calls))
                self.feed(recognizer,64*RATE,total)
                self.finish(recognizer,engine,events)
                self.assertTrue(any(has_words for _,_,has_words in engine.calls))
                self.assertLess(len(engine.calls),40)

    def test_timestamps_cross_one_hour_without_hour_of_audio(self):
        origin=3598*RATE
        engine=CodedEngine(45*RATE+17)
        recognizer,events=self.recognizer(engine,999999.,origin,file_mode=True)
        self.feed(recognizer,0,engine.total)
        committed=self.finish(recognizer,engine,events,origin)
        self.assertLess(committed[0]['audio_start_ms'],3600000)
        self.assertTrue(any(value['audio_start_ms']>3600000 for value in committed))
        self.assertGreater(committed[-1]['audio_end_ms'],3640000)
        self.assertLessEqual(max(size for _,size,_ in engine.calls),15*RATE)

    def test_eof_tails_before_at_and_after_capacity(self):
        capacity=CodedEngine.max_samples//BLOCK*BLOCK
        for total in (4001,8193,capacity-1,capacity,capacity+1,capacity+BLOCK+37):
            with self.subTest(samples=total):
                engine=CodedEngine(total)
                recognizer,events=self.recognizer(engine,999999.,file_mode=True)
                self.feed(recognizer,0,total)
                self.finish(recognizer,engine,events)
                self.assertTrue(any(start+size>=total for start,size,_ in engine.calls))

    def test_live_backlog_guard_still_raises(self):
        engine=CodedEngine(19*RATE,speech_start=20*RATE)
        recognizer,events=self.recognizer(engine)  # Default remains live mode.
        self.assertFalse(recognizer.file_mode)
        with self.assertRaisesRegex(RuntimeError,'识别积压超过窗口'):
            self.feed(recognizer,0,engine.total)
        self.assertEqual(len(engine.calls),2)
        self.assertFalse(any(kind=='committed' for kind,_ in events))
        # The independent storage-overflow guard must not silently drop audio.
        recognizer.size=len(recognizer.storage)
        with self.assertRaisesRegex(RuntimeError,'录音积压超过缓冲容量'):
            recognizer.append(coded_audio(0,BLOCK))

    def test_file_driver_selects_parakeet_mode_and_pads_only_eof(self):
        with TemporaryDirectory(prefix='captions-coded-file-test-') as temp:
            source=Path(temp)/'coded.wav'
            total=17001
            original=coded_audio(0,total)
            sf.write(source,original,RATE,subtype='FLOAT')
            before=hashlib.sha256(source.read_bytes()).hexdigest()
            for mode in ('parakeet','utterance'):
                with self.subTest(mode=mode):
                    engine=CodedEngine(total)
                    engine.streaming_mode=mode
                    created=[];events=[]
                    class DriverRecognizer:
                        def __init__(self,engine,emit,**options):
                            self.options=options;self.blocks=[];self.stops=0;self.emit=emit
                            created.append(self)
                        def push(self,block):
                            assert len(block)==BLOCK
                            self.blocks.append(block.copy())
                        def poll(self,stop=False):
                            if stop:
                                self.stops+=1
                                self.emit('committed',{'text':'EOF tail','audio_start_ms':-10,
                                    'audio_end_ms':999999})
                    transcribe_file(engine,{'path':str(source),'options':{'normalize':False}},
                        threading.Event(),lambda k,v:events.append((k,v)),DriverRecognizer)
                    recognizer=created[0]
                    if mode=='parakeet':
                        self.assertIs(recognizer.options['file_mode'],True)
                        self.assertEqual(recognizer.options['interval'],6.)
                    else:
                        self.assertNotIn('file_mode',recognizer.options)
                        self.assertEqual(recognizer.options['interval'],999999)
                    self.assertFalse(recognizer.options['final_delivery_enabled'])
                    self.assertEqual(recognizer.stops,1)
                    joined=np.concatenate(recognizer.blocks)
                    self.assertEqual(len(joined),(total+BLOCK-1)//BLOCK*BLOCK)
                    np.testing.assert_array_equal(joined[:total],original)
                    np.testing.assert_array_equal(joined[total:],np.zeros(len(joined)-total))
                    segment=next(v for k,v in events if k=='committed')
                    self.assertEqual((segment['audio_start_ms'],segment['audio_end_ms']),(0,total*1000//RATE))
                    self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(),before)


class SpeechEnhancementRegressions(unittest.TestCase):
    def setUp(self):
        temporary=TemporaryDirectory(prefix='captions-transient-test-')
        self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name)
        self.cancel=threading.Event()
        self.rate=48000
        clock=np.arange(12*self.rate)/self.rate
        self.original=(.003*np.sin(2*np.pi*220*clock)).astype(np.float32)
        self.original[6*self.rate]=.95  # One loud sample, not a loud speech region.
        self.source=self.root/'quiet-voice-with-transient.wav'
        sf.write(self.source,self.original,self.rate,subtype='FLOAT')
        self.before=hashlib.sha256(self.source.read_bytes()).hexdigest()

    def prepare_observed(self,stats):
        # Observe, do not fake, the actual FFmpeg subprocess and filter chain.
        with patch.object(media_processing,'run_ffmpeg',wraps=run_ffmpeg) as executed:
            result=prepare(self.source,self.root,stats,self.cancel,noop)
        self.assertEqual(executed.call_count,1)
        command=executed.call_args.args[0]
        chain=command[command.index('-af')+1].split(',')
        samples,rate=sf.read(result,dtype='float32')
        self.assertNotEqual(result,self.source)
        self.assertEqual(rate,RATE)
        self.assertEqual(samples.ndim,1)
        self.assertEqual(len(samples),12*RATE,'Filters must compensate latency and retain the EOF tail')
        self.assertTrue(np.isfinite(samples).all())
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(),self.before)
        return samples,chain

    def quiet_gain_db(self,samples,start,end):
        old=self.original[start*self.rate:end*self.rate].astype(np.float64)
        new=samples[start*RATE:end*RATE].astype(np.float64)
        return 20*np.log10(np.sqrt(np.mean(new*new))/np.sqrt(np.mean(old*old)))

    def test_real_ffmpeg_enhancement_lifts_quiet_regions_with_peak_protection(self):
        for highpass in (False,True):
            with self.subTest(highpass=highpass):
                stats=analyze(self.source,probe(self.source,self.cancel),
                    {'normalize':True,'highpass':highpass},self.cancel,noop)
                self.assertLess(stats['lufs'],-35.)
                self.assertGreater((-20.-stats['lufs'])-(-2.-stats['true_peak']),8.)
                self.assertIs(stats['speech_enhancement'],True)
                samples,chain=self.prepare_observed(stats)
                self.assertEqual(chain.count('highpass=f=80'),1)
                expected=['highpass=f=80','afftdn=nr=6:nf=-65',
                    'dynaudnorm=f=250:g=31:p=0.9:m=100:r=0.12:s=5',
                    'loudnorm=I=-16:TP=-2:LRA=11','aresample=16000',
                    'alimiter=limit=0.794328:level=false:latency=true']
                self.assertEqual(chain[-len(expected):],expected)
                self.assertLessEqual(float(np.max(np.abs(samples))),.794328+2e-6)
                self.assertEqual(np.count_nonzero(np.abs(samples)>=1.),0)
                # Both sides of the transient must improve, not just its peak.
                for start,end in ((1,3),(9,11)):
                    self.assertGreater(self.quiet_gain_db(samples,start,end),12.,(highpass,start,end))

    def test_normalize_false_skips_enhancement_and_leaves_quiet_level(self):
        stats=analyze(self.source,probe(self.source,self.cancel),
            {'normalize':False,'highpass':False},self.cancel,noop)
        self.assertIs(stats['speech_enhancement'],False)
        self.assertEqual(stats['gain_db'],0.)
        samples,chain=self.prepare_observed(stats)
        self.assertEqual(chain,['aformat=sample_fmts=flt:channel_layouts=mono'])
        for start,end in ((1,3),(9,11)):
            self.assertLess(abs(self.quiet_gain_db(samples,start,end)),.5)

    def test_pure_silence_is_unchanged_and_never_enhanced(self):
        source=self.root/'pure-silence.wav'
        sf.write(source,np.zeros(2*RATE,np.float32),RATE,subtype='FLOAT')
        before=hashlib.sha256(source.read_bytes()).hexdigest()
        stats=analyze(source,probe(source,self.cancel),{'normalize':True},self.cancel,noop)
        self.assertIs(stats['speech_enhancement'],False)
        self.assertEqual(stats['gain_db'],0.)
        with patch.object(media_processing,'run_ffmpeg',wraps=run_ffmpeg) as executed:
            self.assertEqual(prepare(source,self.root,stats,self.cancel,noop),source)
        executed.assert_not_called()
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(),before)
        np.testing.assert_array_equal(sf.read(source)[0],np.zeros(2*RATE))


if __name__=='__main__':
    unittest.main(verbosity=2)
