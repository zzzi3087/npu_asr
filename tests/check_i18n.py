"""Language packs: coverage, fallback, configuration and an English build of the window."""
import json,os,re,subprocess,sys
from pathlib import Path
from tempfile import TemporaryDirectory

root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'src'));sys.path.insert(0,str(root/'tools'))
folder=TemporaryDirectory(prefix='captions-i18n-')
os.environ['QT_QPA_PLATFORM']='offscreen';os.environ['PARAKEET_DATA_DIR']=str(Path(folder.name)/'data')

import i18n
from i18n_extract import DATA_MODULES,data_keys,keys_of
from storage import default_settings
from config_io import validate_configuration

PLACEHOLDER=re.compile(r'\{[^{}]*\}')
keys=set()
for path in sorted((root/'src').glob('*.py')):
    keys.update(keys_of(path))
    if path.name in DATA_MODULES:keys.update(data_keys(path))
assert len(keys)>500,len(keys)

# Every advertised language ships a complete pack with intact placeholders.
summary={'keys':len(keys),'languages':[]}
for code,label in i18n.LANGUAGES:
    if code==i18n.DEFAULT_LANGUAGE:continue
    pack=i18n.load_pack(code)
    missing=sorted(key for key in keys if not isinstance(pack.get(key),str) or not pack[key].strip())
    broken=sorted(key for key in keys if key in pack and
        sorted(PLACEHOLDER.findall(key))!=sorted(PLACEHOLDER.findall(pack[key])))
    stale=sorted(set(pack)-keys)
    assert not missing,f'{code} missing {len(missing)}: {missing[:3]}'
    assert not broken,f'{code} placeholders changed: {broken[:3]}'
    assert not stale,f'{code} has {len(stale)} unused keys: {stale[:3]}'
    if code!='ja':
        assert not any('一'<=char<='鿿' for value in pack.values() for char in value),code
    summary['languages'].append({'code':code,'entries':len(pack)})

# Lookup, fallback and switching.
assert i18n.set_language('zh')=='zh' and i18n.tr('开始收音')=='开始收音'
assert i18n.set_language('en')=='en' and i18n.tr('开始收音')==i18n.load_pack('en')['开始收音']
assert i18n.tr('未收录的字符串')=='未收录的字符串' and '未收录的字符串' in i18n.missing_keys()
assert i18n.set_language('klingon')==i18n.DEFAULT_LANGUAGE and i18n.tr('开始收音')=='开始收音'
assert i18n.set_language('zh')=='zh'

# The setting is part of the portable configuration.
assert default_settings()['ui_language']=='zh'
assert validate_configuration(default_settings()|{'ui_language':'ja'})['ui_language']=='ja'
for invalid in ('klingon',5,None):
    try:
        validate_configuration(default_settings()|{'ui_language':invalid})
        raise AssertionError(f'accepted {invalid!r}')
    except ValueError:pass

# A window built with an English pack shows English text, not the source strings.
script=(
    "import json,os,sys;"
    "sys.path.insert(0,%r);sys.path.insert(0,%r);"
    "from PySide6.QtWidgets import QApplication;"
    "import i18n;"
    "from app import Window;"
    "qt=QApplication([]);w=Window(start_workers=False);"
    "print(json.dumps({'language':i18n.current_language(),'start':w.start.text(),"
    "'settings':w.settings_button.text(),'hide_source':w.hide_source.text()},ensure_ascii=False));"
    "w.close()")%(str(root/'src'),str(root/'tools'))
environment=dict(os.environ,QT_QPA_PLATFORM='offscreen',PYTHONIOENCODING='utf-8')
data=Path(folder.name)/'english';data.mkdir(parents=True)
settings=default_settings();settings['ui_language']='en'
(data/'settings.json').write_text(json.dumps(settings),'utf-8')
environment['PARAKEET_DATA_DIR']=str(data)
output=subprocess.run([sys.executable,'-c',script],capture_output=True,text=True,encoding='utf-8',
    env=environment,timeout=300)
assert output.returncode==0,output.stderr[-2000:]
rendered=json.loads(output.stdout.strip().splitlines()[-1])
pack=i18n.load_pack('en')
assert rendered['language']=='en',rendered
for field in ('start','settings','hide_source'):
    assert rendered[field]==pack[{'start':'开始收音','settings':'设置','hide_source':'不显示原文'}[field]],rendered
summary['english_window']=rendered

print(json.dumps(summary,ensure_ascii=False,indent=2))
folder.cleanup()
