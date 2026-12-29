"""Command line control: headless data commands plus live commands for a running app.

Usage: LiveCaptions.exe --cli <command> [arguments]

Commands that read or write the data directory work without the app running.
Commands that change a live session are sent to the running app over a local
named pipe that only the current user can reach.
"""
import hashlib,json,os,re,sqlite3,sys
from pathlib import Path

LIVE_COMMANDS={'state','capture','files','model','language','file-model','file-language','translate',
    'target','session-open','sidebar','desktop','quit','session-export'}
HELP=[
    ('status','查看程序状态（版本、设置摘要、队列、历史数量、是否在运行）'),
    ('state','查看正在运行的程序的实时状态（需要程序在运行）'),
    ('capture start|stop','开始 / 停止实时转录'),
    ('files add <路径...>','把本地音频加入转录队列'),
    ('files cancel','取消当前文件任务'),
    ('files pause|resume','暂停 / 继续队列'),
    ('files retry <任务ID>','重试已结束的任务'),
    ('files remove <任务ID>','移除任务'),
    ('files clear','清除已结束项'),
    ('files list','查看队列'),
    ('model <模型ID>','设置实时转录模型'),
    ('language <语言ID>','设置实时转录语言'),
    ('file-model <模型ID>','设置新文件默认模型'),
    ('file-language <语言ID>','设置新文件默认语言'),
    ('translate on|off','打开 / 关闭翻译'),
    ('target <语言>','设置翻译目标语言'),
    ('session list','列出历史会话'),
    ('session open <会话ID>','在程序中打开该会话'),
    ('session export <会话ID> <文件>','导出该会话字幕'),
    ('session import <SRT文件>','把 SRT 字幕导入为新会话'),
    ('sidebar hide|show','隐藏 / 显示左侧历史列表'),
    ('desktop on|off','打开 / 关闭桌面字幕'),
    ('settings export <文件>','导出全部设置（不含密钥）'),
    ('settings import <文件>','导入设置（需先退出程序）'),
    ('quit','退出程序'),
]


def _data_dir():
    from app_paths import DATA
    return Path(DATA)


def socket_name():
    """Scope the local command pipe to the active data directory."""
    return 'LiveCaptions-command-'+hashlib.sha256(str(_data_dir().resolve()).casefold().encode('utf-8')).hexdigest()[:24]


SOCKET_NAME=socket_name()


def _read_only_db():
    path=_data_dir()/'history.sqlite3'
    if not path.is_file():return None
    return sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)


def _settings():
    from storage import load_settings
    return load_settings()


def _queue_document():
    path=_data_dir()/'file-queue.json'
    if not path.is_file():return {'jobs':[]}
    try:return json.loads(path.read_text('utf-8'))
    except (ValueError,OSError):return {'jobs':[]}


def _job_summary(job):
    return {'id':job.get('id'),'name':job.get('name'),'path':job.get('path'),'status':job.get('status'),
        'percent':job.get('percent'),'session':job.get('session'),
        'asr_model':job.get('options',{}).get('asr_model'),'source_language':job.get('options',{}).get('source_language'),
        'translate':job.get('options',{}).get('translate'),'normalize':job.get('options',{}).get('normalize'),
        'highpass':job.get('options',{}).get('highpass'),'error':job.get('error','')}


def _sessions(limit=50):
    connection=_read_only_db()
    if connection is None:return []
    try:
        rows=connection.execute('SELECT s.id,s.title,s.created_at,s.ended_at,'
            '(SELECT COUNT(*) FROM segments WHERE session_id=s.id) FROM sessions s '
            'ORDER BY s.created_at DESC LIMIT ?',(int(limit),)).fetchall()
        return [{'id':row[0],'title':row[1],'created_at':row[2],'ended_at':row[3],'segments':row[4]} for row in rows]
    finally:connection.close()


def is_running(timeout=800):
    try:
        from PySide6.QtNetwork import QLocalSocket
    except ImportError:return False
    socket=QLocalSocket();socket.connectToServer(socket_name())
    connected=socket.waitForConnected(timeout)
    socket.abort()
    return connected


def send(command,args,timeout=30000):
    from PySide6.QtNetwork import QLocalSocket
    socket=QLocalSocket();socket.connectToServer(socket_name())
    if not socket.waitForConnected(5000):raise RuntimeError('程序未在运行，无法执行该命令')
    socket.write((json.dumps({'command':command,'args':list(args)},ensure_ascii=False)+'\n').encode('utf-8'))
    socket.flush()
    buffer=b''
    while b'\n' not in buffer:
        if not socket.waitForReadyRead(timeout):break
        buffer+=bytes(socket.readAll())
    socket.disconnectFromServer()
    if b'\n' not in buffer:raise RuntimeError('程序没有返回结果')
    payload=json.loads(buffer.split(b'\n',1)[0].decode('utf-8'))
    if not payload.get('ok'):raise RuntimeError(payload.get('error','命令执行失败'))
    return payload.get('result')


def _help_document():
    from app_paths import VERSION
    from i18n import LANGUAGES as UI_LANGUAGES
    from languages import ASR_MODELS,LANGUAGES,TARGETS,supported_language
    models=[{'id':ident,'name':name,
        'languages':[code for code,_,_ in LANGUAGES if supported_language(ident,code)]}
        for name,ident in ASR_MODELS]
    return {
        'version':VERSION,
        'usage':'LiveCaptions.exe --cli <command> [args...]',
        'envelope':{'success':{'ok':True,'result':'<object>'},'error':{'ok':False,'error':'<message>'}},
        'exit_codes':{'0':'success','1':'error'},
        'headless_commands':['help','status','files list','session list','session import','session export (when stopped)','settings export','settings import (when stopped)'],
        'live_commands':['state','capture','files add|cancel|pause|resume|retry|remove|clear','model','language','file-model','file-language','translate','target','session open','session export (when running)','sidebar','desktop','quit'],
        'commands':[{'command':name,'description':text} for name,text in HELP],
        'models':models,
        'languages':[{'id':code,'label':label} for code,label,_ in LANGUAGES],
        'target_languages':[{'id':code,'label':label} for code,label in TARGETS],
        'ui_languages':[{'id':code,'label':label} for code,label in UI_LANGUAGES],
        'examples':[
            'LiveCaptions.exe --cli status',
            'LiveCaptions.exe --cli state',
            'LiveCaptions.exe --cli model qwen3-asr-1.7b',
            'LiveCaptions.exe --cli language Chinese',
            'LiveCaptions.exe --cli files add "C:\\path\\to\\audio.wav"',
            'LiveCaptions.exe --cli settings export settings-backup.json',
        ],
    }


def headless(command,args):
    from app_paths import VERSION
    if command=='help':
        return _help_document()
    if command=='status':
        settings=_settings()
        queue=_queue_document()
        return {'version':VERSION,'running':is_running(),
            'data_dir':str(_data_dir()),
            'settings':{'asr_model':settings.get('asr_model'),'source_language':settings.get('source_language'),
                'translate':settings.get('translate'),'target_language':settings.get('target_language'),
                'profiles':[p.get('id') for p in settings.get('profiles',[])],
                'selected_profile':settings.get('selected_profile')},
            'queue':{'paused':bool(queue.get('jobs')) and bool(queue.get('paused',False)),
                'jobs':[_job_summary(job) for job in queue.get('jobs',[])]},
            'sessions':_sessions(10)}
    if command=='files' and args[:1]==['list']:
        return {'jobs':[_job_summary(job) for job in _queue_document().get('jobs',[])]}
    if command=='session' and args[:1]==['list']:
        limit=50
        if len(args)>1:
            try:limit=int(args[1])
            except ValueError:raise ValueError('用法：session list [1-1000]') from None
            if not 1<=limit<=1000:raise ValueError('用法：session list [1-1000]')
        return {'sessions':_sessions(limit)}
    if command=='settings' and args[:1]==['export']:
        if len(args)<2:raise ValueError('用法：settings export <文件>')
        from config_io import export_configuration
        export_configuration(_settings(),args[1])
        return {'exported':str(Path(args[1]).resolve())}
    if command=='settings' and args[:1]==['import']:
        if len(args)<2:raise ValueError('用法：settings import <文件>')
        from PySide6.QtCore import QLockFile
        from config_io import import_configuration
        from storage import save_settings
        data_dir=_data_dir();data_dir.mkdir(parents=True,exist_ok=True)
        lock=QLockFile(str(data_dir/'application.lock'))
        if not lock.tryLock(0):raise RuntimeError('程序正在运行，请先退出再导入设置')
        try:
            if is_running():raise RuntimeError('程序正在运行，请先退出再导入设置')
            save_settings(import_configuration(args[1]))
        finally:
            lock.unlock()
        return {'imported':str(Path(args[1]).resolve())}
    if command=='session' and args[:1]==['export']:
        if len(args)<3:raise ValueError('用法：session export <会话ID> <文件>')
        from storage import History,export_session
        history=History();export_session(history,args[1],args[2]);history.close()
        return {'exported':str(Path(args[2]).resolve())}
    if command=='session' and args[:1]==['import']:
        if len(args)<2:raise ValueError('用法：session import <SRT文件>')
        return _import_srt(args[1])
    raise ValueError('未知命令：'+command)


def _import_srt(path):
    from storage import History,utc_now
    import uuid
    text=Path(path).read_text('utf-8-sig')
    cues=[]
    for block in re.split(r'\r?\n\r?\n+',text.strip()):
        lines=[line for line in block.splitlines() if line.strip()]
        timing=next((index for index,line in enumerate(lines) if '-->' in line),None)
        if timing is None:continue
        match=re.match(r'(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)',lines[timing])
        if not match:continue
        g=match.groups()
        start=int(g[0])*3600000+int(g[1])*60000+int(g[2])*1000+int((g[3]+'000')[:3])
        end=int(g[4])*3600000+int(g[5])*60000+int(g[6])*1000+int((g[7]+'000')[:3])
        body=lines[timing+1:]
        if not body:continue
        cues.append((body[0],' '.join(body[1:]).strip(),start,end))
    if not cues:raise ValueError('文件中没有可识别的字幕')
    history=History()
    try:
        sid=history.create_session(Path(path).stem,{'name':'命令行导入','model':'import'})
        now=utc_now()
        with history.db:
            for seq,(source,translation,start,end) in enumerate(cues,1):
                s_ms=max(0,int(start));e_ms=max(s_ms+200,int(end))
                history.db.execute(
                    'INSERT INTO segments (id,session_id,seq,created_at,start_ms,end_ms,en,zh,status,error,uncertain) '
                    'VALUES (?,?,?,?,?,?,?,?,?,?,0)',
                    (uuid.uuid4().hex,sid,seq,now,s_ms,e_ms,source,translation,'done' if translation else 'disabled',''))
        history.finish(sid)
        return {'session':sid,'cues':len(cues)}
    finally:history.close()


def dispatch(argv):
    if not argv or argv[0] in ('help','--help','-h'):
        return headless('help',[])
    command,args=argv[0],argv[1:]
    if command=='session':
        if not args:raise ValueError('用法：session list|open|export|import')
        action=args[0]
        if action in ('list','import'):return headless(command,args)
        if action=='export':
            return send('session-export',args[1:]) if is_running() else headless(command,args)
        if action=='open':
            if not is_running():raise RuntimeError('程序未在运行，无法执行该命令')
            return send('session-open',args[1:])
        raise ValueError('未知子命令：'+action)
    if command=='files':
        if not args:raise ValueError('用法：files add|cancel|pause|resume|retry|remove|clear|list')
        if args[0]=='list':return headless(command,args)
        if not is_running():raise RuntimeError('程序未在运行，无法执行该命令')
        return send(command,args)
    if command in ('model','language','file-model','file-language','target') and not args:
        raise ValueError(f'用法：{command} <值>')
    if command in LIVE_COMMANDS:
        if not is_running():raise RuntimeError('程序未在运行，无法执行该命令')
        return send(command,args)
    return headless(command,args)


def _wrap_std_handle(std_id):
    """Wrap an inherited Windows pipe/file stdout or stderr handle as UTF-8 text."""
    import ctypes,msvcrt
    kernel32=ctypes.windll.kernel32
    kernel32.GetStdHandle.argtypes=[ctypes.c_int]
    kernel32.GetStdHandle.restype=ctypes.c_void_p
    kernel32.GetFileType.argtypes=[ctypes.c_void_p]
    kernel32.GetFileType.restype=ctypes.c_uint
    handle=kernel32.GetStdHandle(std_id)
    invalid=ctypes.c_void_p(-1).value
    if not handle or handle==invalid:return None
    file_type=kernel32.GetFileType(handle)
    if file_type not in (1,2,3):return None # DISK, CHAR, PIPE
    try:
        fd=msvcrt.open_osfhandle(handle,os.O_WRONLY)
        return os.fdopen(fd,'w',encoding='utf-8',errors='replace',closefd=False)
    except OSError:return None


def attach_console():
    """Preserve redirected pipes; attach a console only when no stdout handle exists."""
    if sys.stdout is not None and not getattr(sys,'frozen',False):return
    if os.name=='nt':
        # PyInstaller's runtime hook redirects None stdout/stderr to os.devnull.
        need_out=(sys.stdout is None or getattr(sys.stdout,'name',None)==os.devnull)
        need_err=(sys.stderr is None or getattr(sys.stderr,'name',None)==os.devnull)
        if not need_out and not need_err:return
        out_stream=_wrap_std_handle(-11) if need_out else sys.stdout
        err_stream=_wrap_std_handle(-12) if need_err else sys.stderr
        if out_stream is not None:
            sys.stdout=out_stream
            if err_stream is not None:sys.stderr=err_stream
            return
    import ctypes
    kernel32=ctypes.windll.kernel32
    if not kernel32.AttachConsole(-1):kernel32.AllocConsole()
    for name in ('stdout','stderr'):
        try:setattr(sys,name,open('CONOUT$','w',encoding='utf-8',errors='replace'))
        except (OSError,ValueError):pass


def main(argv):
    attach_console()
    for name in ('stdout','stderr'):
        stream=getattr(sys,name,None)
        if stream is not None and hasattr(stream,'reconfigure'):
            try:stream.reconfigure(encoding='utf-8',errors='replace')
            except (OSError,ValueError):pass
    try:
        result=dispatch(list(argv))
        payload={'ok':True,'result':result}
        code=0
    except Exception as error:
        payload={'ok':False,'error':str(error)}
        code=1
    print(json.dumps(payload,ensure_ascii=False,indent=2),flush=True)
    return code
