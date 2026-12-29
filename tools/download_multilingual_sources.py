import os,json,hashlib,time,requests
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
j=json.loads((Path(__file__).resolve().parents[1]/'resources'/'Mega-ASR-metadata.json').read_text('utf-8'))
root=Path(os.environ.get('LOCALAPPDATA') or Path.home()/'.local/share')/'ParakeetNPUSubtitles/models/mega-asr-source'
root.mkdir(parents=True,exist_ok=True)
files=[x for x in j['siblings'] if x['rfilename'].startswith(('Qwen3-ASR-1.7B/','mega-asr-merged/','audio_quality_router/')) and not x['rfilename'].endswith(('.gitattributes','README.md'))]
def fetch(f):
    name=f['rfilename'];dest=root/name;dest.parent.mkdir(parents=True,exist_ok=True)
    expected=f.get('lfs',{}).get('sha256')
    if dest.exists() and dest.stat().st_size==f['size']:return
    partial=dest.with_name(dest.name+'.part')
    for attempt in range(4):
        try:
            start=partial.stat().st_size if partial.exists() else 0
            if start>=f['size']:
                partial.unlink(missing_ok=True);start=0
            url=f'https://huggingface.co/zhifeixie/Mega-ASR/resolve/{j["sha"]}/{name}'
            headers={'Accept-Encoding':'identity'}
            if start:headers['Range']=f'bytes={start}-'
            with requests.get(url,params={'download':'true','ts':int(time.time())},headers=headers,stream=True,timeout=(20,60)) as r:
                r.raise_for_status()
                if start and r.status_code==206 and r.headers.get('Content-Range','').startswith(f'bytes {start}-'):
                    mode='ab'
                else:
                    mode='wb'
                with partial.open(mode) as file:
                    for chunk in r.iter_content(4*1024*1024):
                        if chunk:file.write(chunk)
            if partial.stat().st_size!=f['size']:
                partial.unlink(missing_ok=True)
                raise ValueError('size mismatch')
            if expected:
                h=hashlib.sha256()
                with partial.open('rb') as file:
                    for chunk in iter(lambda:file.read(8*1024*1024),b''):h.update(chunk)
                if h.hexdigest()!=expected:
                    partial.unlink(missing_ok=True)
                    raise ValueError('hash mismatch')
            partial.replace(dest);print('DONE',name,f['size'],flush=True);return
        except Exception as e:
            print('RETRY',name,type(e).__name__,attempt,flush=True)
            if attempt==3:raise
            time.sleep(2)
with ThreadPoolExecutor(max_workers=3) as pool:list(pool.map(fetch,files))
(root/'source-manifest.json').write_text(json.dumps({'repo':'zhifeixie/Mega-ASR','revision':j['sha'],'files':files},indent=2),'utf-8')
print('COMPLETE',root,flush=True)
