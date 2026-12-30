"""On-demand pinned model downloads with resume, verification and cancellation."""
from i18n import tr
import hashlib,json,os,shutil,time,threading
from pathlib import Path
import requests
from filelock import FileLock,Timeout
from app_paths import APP_DIR,RESOURCE_DIR,DATA,MODEL_ROOT,VERSION

_resolved={}
_catalog_cache=(None,None,None)


class DownloadCancelled(RuntimeError):pass


def catalog():
    global _catalog_cache
    path=RESOURCE_DIR/'model-catalog.json'
    try:mtime=path.stat().st_mtime_ns
    except OSError:mtime=None
    if _catalog_cache[0]==path and _catalog_cache[1]==mtime and _catalog_cache[2] is not None:
        return _catalog_cache[2]
    data=json.loads(path.read_text('utf-8'))['models']
    _catalog_cache=(path,mtime,data)
    return data


def check_cancel(cancel):
    if cancel and cancel.is_set():raise DownloadCancelled(tr('模型下载已取消；已下载的内容保留，下次可继续。'))


def digest(path,cancel=None):
    value=hashlib.sha256()
    with Path(path).open('rb') as stream:
        while block:=stream.read(4*1024*1024):check_cancel(cancel);value.update(block)
    return value.hexdigest()


def atomic_json(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    partial=path.with_name(f'{path.name}.{os.getpid()}.{threading.get_ident()}.tmp')
    try:
        with partial.open('w',encoding='utf-8') as stream:
            stream.write(json.dumps(value,ensure_ascii=False,indent=2))
            stream.flush()
            os.fsync(stream.fileno())
        partial.replace(path)
    except BaseException:
        try:partial.unlink(missing_ok=True)
        except OSError:pass
        raise


def _valid_size(path,item):
    try:return path.is_file() and path.stat().st_size==item['size']
    except OSError:return False


def model_dir(model_id):
    spec=catalog()[model_id]
    if model_id in _resolved:return _resolved[model_id]
    candidates=[APP_DIR/'models'/spec['directory'],RESOURCE_DIR/'models'/spec['directory'],MODEL_ROOT/spec['directory']]
    if model_id=='silero-vad' and not getattr(__import__('sys'),'frozen',False):candidates.insert(0,APP_DIR)
    for folder in candidates:
        if all(_valid_size(folder/item['name'],item) for item in spec['files']):return folder
    return MODEL_ROOT/spec['directory']


def model_file(model_id,name):return model_dir(model_id)/name


def needs_download(model_id):
    spec=catalog()[model_id];folder=model_dir(model_id)
    return any(not _valid_size(folder/item['name'],item) for item in spec['files'])


def _download(item,target,client,cancel,progress):
    partial=target.with_name(target.name+'.part')
    for attempt in range(3):
        check_cancel(cancel)
        offset=partial.stat().st_size if partial.exists() else 0
        if offset>item['size']:
            partial.replace(partial.with_name(partial.name+'.invalid-'+str(time.time_ns())));offset=0
        try:
            if offset==item['size']:
                if digest(partial,cancel)==item['sha256']:
                    partial.replace(target);progress(item['size']);return
                partial.replace(partial.with_name(partial.name+'.invalid-'+str(time.time_ns())));offset=0
            headers={'Accept-Encoding':'identity'}
            if offset:headers['Range']=f'bytes={offset}-'
            with client.get(item['url'],headers=headers,stream=True,timeout=(12,20)) as response:
                if offset and response.status_code==416:
                    partial.replace(partial.with_name(partial.name+'.invalid-'+str(time.time_ns())))
                    raise requests.ConnectionError(tr('续传位置失效，将重新下载'))
                response.raise_for_status()
                if offset and response.status_code==206:
                    if not response.headers.get('Content-Range','').startswith(f'bytes {offset}-'):
                        partial.replace(partial.with_name(partial.name+'.invalid-'+str(time.time_ns())))
                        raise requests.ConnectionError(tr('服务器返回了不匹配的续传位置'))
                    mode='ab'
                else:offset=0;mode='wb'
                total=offset;progress(total)
                with partial.open(mode) as stream:
                    for block in response.iter_content(256*1024):
                        check_cancel(cancel)
                        if not block:continue
                        stream.write(block);total+=len(block)
                        if total>item['size']:
                            raise requests.ConnectionError(tr('下载文件超过预期大小'))
                        progress(total)
            if partial.stat().st_size!=item['size']:raise requests.ConnectionError(tr('下载不完整'))
            if digest(partial,cancel)!=item['sha256']:
                # Keep the file for diagnosis; an invalid download is never published.
                partial.replace(partial.with_name(partial.name+'.invalid-'+str(time.time_ns())))
                raise RuntimeError(tr('模型校验失败，请重试下载'))
            partial.replace(target);return
        except (requests.RequestException,OSError) as error:
            if attempt==2:raise RuntimeError(tr('模型下载未完成，请检查网络后重试；已下载内容会保留。')) from error
            if cancel and cancel.wait(attempt+1):check_cancel(cancel)


def _acquire_file_lock(primary,fallback,cancel):
    """Acquire a cross-process lock, falling back to DATA when MODEL_ROOT is read-only."""
    for candidate in (primary,fallback):
        try:
            Path(candidate).parent.mkdir(parents=True,exist_ok=True)
            lock=FileLock(str(candidate))
            while True:
                try:
                    lock.acquire(timeout=.5)
                    return lock
                except Timeout:
                    check_cancel(cancel)
        except PermissionError:
            if candidate==fallback:raise
    raise PermissionError(str(primary))


def ensure_model(model_id,cancel=None,report=None,only=None,_folder=None):
    spec=catalog()[model_id]
    items=[item for item in spec['files'] if only is None or item['name'] in only]
    # A complete existing installation is reused; writes go to per-user storage.
    folder=Path(_folder) if _folder is not None else model_dir(model_id)
    if only is not None and not folder.exists():folder=MODEL_ROOT/spec['directory']
    if not folder.exists():folder.mkdir(parents=True,exist_ok=True)
    receipt_name=hashlib.sha256(str(folder.resolve()).encode()).hexdigest()[:16]+'-'+model_id+'.json'
    receipt_path=DATA/'model-validation'/receipt_name
    try:receipt=json.loads(receipt_path.read_text('utf-8'))
    except (OSError,ValueError):receipt={}
    all_bytes=sum(item['size'] for item in items);completed=0;last_report=0
    def emit(item,current,stage='download',force=False):
        nonlocal last_report
        now=time.monotonic()
        if report and (force or now-last_report>=.3):
            report({'model':spec['name'],'file':item['name'],'completed':completed+current,'total':all_bytes,'stage':stage})
            last_report=now
    receipt_lock_path=DATA/'model-validation'/'.locks'/('receipt-'+receipt_name+'.lock')
    receipt_lock_path.parent.mkdir(parents=True,exist_ok=True)
    receipt_lock=FileLock(str(receipt_lock_path))
    with requests.Session() as client:
        client.headers['User-Agent']=f'LiveCaptions/{VERSION} model-downloader'
        for item in items:
            check_cancel(cancel)
            name=item['name']
            if Path(name).name!=name or not name:raise RuntimeError(tr('无效的模型清单路径'))
            target=folder/name
            # Locks are per file, so settings can fetch small tokenizers independently.
            # Fall back to DATA/.locks when MODEL_ROOT is read-only so verified models still load.
            lock_key=hashlib.sha256(str(target).encode()).hexdigest()+'.lock'
            lock=_acquire_file_lock(MODEL_ROOT/'.locks'/lock_key,DATA/'model-locks'/lock_key,cancel)
            try:
                valid=False;worked=False
                if _valid_size(target,item):
                    stamp=target.stat().st_mtime_ns
                    valid=receipt.get(name)==[item['sha256'],item['size'],stamp]
                    if not valid:
                        worked=True;emit(item,0,'verify',True);valid=digest(target,cancel)==item['sha256']
                if not valid:
                    # Avoid modifying a read-only/legacy bundle if validation fails.
                    if folder.resolve()!=(MODEL_ROOT/spec['directory']).resolve():
                        if only is None:
                            _resolved[model_id]=MODEL_ROOT/spec['directory']
                        return ensure_model(model_id,cancel,report,only,_folder=MODEL_ROOT/spec['directory'])
                    worked=True
                    remaining=item['size']-(target.with_name(name+'.part').stat().st_size if target.with_name(name+'.part').exists() else 0)
                    if shutil.disk_usage(folder).free<max(0,remaining)+32*1024*1024:raise RuntimeError(tr('磁盘空间不足，无法下载模型'))
                    reused=False
                    for other_id,other in catalog().items():
                        if other_id==model_id:continue
                        for candidate in other['files']:
                            if candidate['sha256']!=item['sha256']:continue
                            source=model_dir(other_id)/candidate['name']
                            if _valid_size(source,item) and digest(source,cancel)==item['sha256']:
                                staged=target.with_name(name+'.part')
                                if staged.exists():
                                    try:staged.unlink()
                                    except OSError:pass
                                try:staged.hardlink_to(source)
                                except OSError:shutil.copyfile(source,staged)
                                staged.replace(target);reused=True;break
                        if reused:break
                    if not reused:
                        emit(item,0,'download',True)
                        _download(item,target,client,cancel,lambda current:emit(item,current))
                record=[item['sha256'],item['size'],target.stat().st_mtime_ns]
                if receipt.get(name)!=record:
                    with receipt_lock:
                        try:latest_receipt=json.loads(receipt_path.read_text('utf-8'))
                        except (OSError,ValueError):latest_receipt={}
                        if not isinstance(latest_receipt,dict):latest_receipt={}
                        latest_receipt[name]=record
                        atomic_json(receipt_path,latest_receipt)
                        receipt=latest_receipt
                if worked:emit(item,item['size'],'verified',True)
                completed+=item['size']
            finally:lock.release()
    if only is None:
        _resolved[model_id]=folder
        if model_id=='parakeet' and not (folder/'manifest.json').exists():
            try:
                atomic_json(folder/'manifest.json',{'revision':spec['revision'],'repository':spec['source'],
                    'sha256':{item['name']:item['sha256'] for item in items}})
            except PermissionError:
                pass
    return folder
