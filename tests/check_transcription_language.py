"""Forced-language parsing, model language limits and legacy setting migration."""
import json,os,sys
from pathlib import Path
from tempfile import TemporaryDirectory
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'src'))
folder=TemporaryDirectory(prefix='captions-language-')
os.environ['QT_QPA_PLATFORM']='offscreen';os.environ['PARAKEET_DATA_DIR']=str(Path(folder.name)/'data')
from languages import (PARAKEET_V3_LANGUAGES,supported_language,source_languages,
    source_language_for_model,effective_language)
from qwen_engine import parse_asr_output,build_prompt
from storage import default_settings,load_settings

# Qwen forced-language output is plain text and always keeps the selected language,
# even if the model echoes a different metadata header.
assert parse_asr_output('language Spanish<asr_text>hola','auto')==('Spanish','hola')
assert parse_asr_output('language cHINese\n<asr_text> 你好 ','auto')==('Chinese','你好')
assert parse_asr_output('language Chinese<asr_text>你好','English')==('English','你好')
assert parse_asr_output('<|im_start|>assistant\nlanguage French<asr_text>Bonjour','German')==('German','Bonjour')
assert parse_asr_output('Bonjour','English')==('English','Bonjour')
assert parse_asr_output('plain text<|endoftext|>','auto')==('auto','plain text')
assert parse_asr_output('language None<asr_text>','auto')==('auto','')
assert parse_asr_output('language None<asr_text>hi','auto')==('auto','hi')
assert parse_asr_output('','Chinese')==('Chinese','')

prompt=build_prompt('Topic: test',2,'English')
assert prompt.endswith('<|im_start|>assistant\nlanguage English<asr_text>')
assert prompt.count('<|audio_pad|>')==2
assert '<asr_text>' not in build_prompt('',2,'auto')
assert build_prompt('',1,'Chinese').endswith('language Chinese<asr_text>')

# Parakeet v3 has no language-conditioning input; only auto is offered.
assert supported_language('parakeet-v3','auto')
assert not any(supported_language('parakeet-v3',v) for v in PARAKEET_V3_LANGUAGES)
assert [ident for ident,_,_ in source_languages('parakeet-v3')]==['auto']
assert source_language_for_model('parakeet-v3','German')=='auto'
assert effective_language('parakeet','Chinese')=='English'
assert effective_language('qwen3-asr-1.7b','Chinese')=='Chinese'
assert effective_language('qwen3-asr-1.7b','Maltese')=='auto'
assert effective_language('mega-asr','Japanese')=='Japanese'

# Stored settings and persisted queues from older builds migrate safely.
settings_dir=Path(folder.name)/'legacy-settings';settings_dir.mkdir()
(settings_dir/'settings.json').write_text(json.dumps({'asr_model':'parakeet-v3','source_language':'German'}),'utf-8')
migrated=load_settings(settings_dir)
assert migrated['asr_model']=='parakeet-v3' and migrated['source_language']=='auto'

from PySide6.QtCore import QCoreApplication
app=QCoreApplication.instance() or QCoreApplication([])
from file_queue import FileQueue
queue_path=Path(folder.name)/'queue.json'
queue_path.write_text(json.dumps({'version':2,'asr_options':{'asr_model':'parakeet-v3','source_language':'German'},
    'jobs':[{'id':'legacy','path':'fixture.wav','name':'fixture.wav','status':'queued',
        'options':{'asr_model':'parakeet-v3','source_language':'German','normalize':True,'highpass':False,'translate':True}}]}),'utf-8')
queue=FileQueue(path=queue_path)
assert queue.asr_options=={'asr_model':'parakeet-v3','source_language':'auto'}
assert queue.jobs[0]['options']['source_language']=='auto'
try:
    queue.set_asr_options('parakeet-v3','German');raise AssertionError('v3 accepted a forced language')
except ValueError:pass

print(json.dumps({'parse_forced_language':True,'parse_auto_language':True,'qwen_prompt_suffix':True,
    'parakeet_v3_auto_only':True,'legacy_settings_and_queue_migrated':True}))
folder.cleanup()
