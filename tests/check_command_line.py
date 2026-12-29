"""Command line control regression: headless data commands and live app commands."""
import json,os,subprocess,sys
from pathlib import Path
from tempfile import TemporaryDirectory
folder=TemporaryDirectory(prefix='captions-cli-test-')
os.environ.setdefault('QT_QPA_PLATFORM','offscreen');os.environ['PARAKEET_DATA_DIR']=str(Path(folder.name)/'data')
SRC=str(Path(__file__).resolve().parents[1]/'src')
sys.path.insert(0,SRC)
from PySide6.QtCore import QEventLoop,QTimer
from PySide6.QtWidgets import QApplication
from storage import default_settings,save_settings
from app import Window
import command_line
qt=QApplication([])
def settle(ms=40):
    loop=QEventLoop();QTimer.singleShot(ms,loop.quit);loop.exec()

CLIENT=f'''
import json,sys
sys.path.insert(0,{SRC!r})
import command_line
try:
    print(json.dumps({{"ok":True,"result":command_line.dispatch(json.loads(sys.argv[1]))}},ensure_ascii=False))
except Exception as error:
    print(json.dumps({{"ok":False,"error":str(error)}},ensure_ascii=False))
'''

def call(argv):
    """Run the client in another process, like a real command line, while this app serves it."""
    process=subprocess.Popen([sys.executable,'-c',CLIENT,json.dumps(argv)],stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,text=True,encoding='utf-8')
    while process.poll() is None:settle(25)
    lines=process.stdout.read().strip().splitlines()
    payload=json.loads(lines[-1]) if lines else {'ok':False,'error':process.stderr.read()[-400:]}
    if not payload['ok']:raise RuntimeError(payload['error'])
    return payload['result']

root=Path(folder.name);audio=root/'fixture.wav';audio.write_bytes(b'fake')
save_settings(default_settings()|{'translate':True})

# Headless commands work without the app.
help_doc=command_line.dispatch(['help'])
assert help_doc['commands'] and help_doc['models'] and help_doc['languages']
assert help_doc['exit_codes']['0']=='success' and 'envelope' in help_doc
assert 'settings-apply' not in command_line.LIVE_COMMANDS
pipe_a=command_line.socket_name()
old_data=os.environ.get('PARAKEET_DATA_DIR')
os.environ['PARAKEET_DATA_DIR']=str(Path(folder.name)/'other-data')
import importlib,app_paths
importlib.reload(app_paths)
pipe_b=command_line.socket_name()
os.environ['PARAKEET_DATA_DIR']=old_data
importlib.reload(app_paths)
assert pipe_a!=pipe_b, 'command pipe must isolate per PARAKEET_DATA_DIR'
headless=command_line.dispatch(['status'])
assert headless['running'] is False and headless['version']
assert command_line.dispatch(['files','list'])=={'jobs':[]}
exported=root/'settings.json'
command_line.dispatch(['settings','export',str(exported)])
assert exported.is_file() and 'profiles' in json.loads(exported.read_text('utf-8'))['settings']
assert 'api_key' not in exported.read_text('utf-8')
command_line.dispatch(['settings','import',str(exported)])
assert command_line.dispatch(['session','list'])=={'sessions':[]}

# Live commands reach the running app over the local pipe.
w=Window(start_workers=False);w.show();settle()
state=call(['state'])
assert state['capturing'] is False and state['queue']['jobs']==[]
assert call(['status'])['running'] is True
assert call(['sidebar','hide'])['sidebar_visible'] is False
assert call(['sidebar','show'])['sidebar_visible'] is True
assert call(['translate','off'])['translate'] is False
assert call(['translate','on'])['translate'] is True
assert call(['target','English'])['target_language']=='English'
assert call(['model','qwen3-asr-1.7b'])['asr_model']=='qwen3-asr-1.7b'
assert call(['language','Chinese'])['source_language']=='Chinese'
assert call(['file-model','mega-asr'])['asr_model']=='mega-asr'
assert call(['file-language','Japanese'])['source_language']=='Japanese'
assert call(['files','add',str(audio)])['added']==1
job=call(['state'])['queue']['jobs'][0]['id']
assert call(['files','pause'])['paused'] is True
assert call(['files','resume'])['paused'] is False
assert call(['files','remove',job])['removed']==job
assert call(['state'])['queue']['jobs']==[]
assert call(['desktop','off'])['desktop_captions'] is False
assert call(['desktop','on'])['desktop_captions'] is True

# History export and import round-trip through the command line.
sid=w.history.create_session('CLI fixture',w.profile())
w.history.add(sid,'Command line export fixture.',1250,2800,'done')
srt=root/'fixture.srt'
assert call(['session','export',sid,str(srt)])['exported']==str(srt.resolve())
assert '00:00:01,250 --> 00:00:02,800' in srt.read_text('utf-8-sig')
imported=call(['session','import',str(srt)])
assert imported['cues']==1 and w.history.session(imported['session'])
assert call(['session','list'])['sessions']

# Unknown commands and missing arguments fail with a message, never silently.
for bad in (['nope'],['files'],['settings','import'],['settings-apply'],
            ['model'],['language'],['file-model'],['file-language'],['target'],
            ['session','list','abc'],['session','list','0']):
    try:
        command_line.dispatch(bad);raise AssertionError('accepted '+' '.join(bad))
    except (ValueError,RuntimeError):pass
try:
    call(['capture','start']);raise AssertionError('capture started without a ready worker')
except RuntimeError as error:assert 'NPU' in str(error)
w.request_quit();settle(500)
print(json.dumps({'headless_status_and_settings':True,'structured_help':True,'pipe_isolated_by_data_dir':True,
    'settings_export_excludes_keys':True,'live_state_and_controls':True,'queue_commands':True,
    'history_export_import':True,'invalid_commands_rejected':True,'no_credential_access':True}))
