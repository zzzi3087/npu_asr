"""Event-driven, persistent serial file queue. No credentials or audio copies."""
from i18n import tr
import json
import os
from pathlib import Path
import uuid
from PySide6.QtCore import QObject,Signal,QTimer
from app_paths import DATA
from languages import LANGUAGES,ASR_MODELS,supported_language

FILE_MODELS=ASR_MODELS


def file_asr_options(value=None,strict=False):
    value=value if isinstance(value,dict) else {}
    model=value.get('asr_model','parakeet');language=value.get('source_language','auto')
    if model not in {ident for _,ident in FILE_MODELS}:
        if strict:raise ValueError(tr('请选择支持的本地文件转录模型'))
        model='parakeet'
    if language not in {ident for ident,_,_ in LANGUAGES}:
        if strict:raise ValueError(tr('请选择支持的本地文件转录语言'))
        language='auto'
    if not supported_language(model,language):
        if strict:raise ValueError(tr('所选文件转录模型不支持此语言，请选择其他模型或自动识别'))
        language='auto'
    return {'asr_model':model,'source_language':language}

ACTIVE={'loading','analyzing','preparing','transcribing','resegmenting'}
FINISHED={'completed','failed','cancelled','interrupted'}
OPTION_KEYS=('asr_model','source_language','normalize','highpass')
OPTION_DEFAULTS={'asr_model':'parakeet','source_language':'auto','normalize':True,'highpass':False}
LABELS={'queued':tr('等待中'),'loading':tr('准备 NPU'),'analyzing':tr('检查响度'),'preparing':tr('预处理'),
    'transcribing':tr('NPU 转录'),'resegmenting':tr('NPU 精校分句'),'completed':tr('转录完成'),'failed':tr('失败'),'cancelled':tr('已取消'),'interrupted':tr('上次中断')}


def option_snapshot(options):
    return {key:options.get(key,OPTION_DEFAULTS[key]) for key in OPTION_KEYS}


class FileQueue(QObject):
    changed=Signal()
    dispatch=Signal(object)
    error=Signal(str)

    def __init__(self,parent=None,path=None):
        super().__init__(parent)
        self.path=Path(path) if path else DATA/'file-queue.json'
        self.jobs=[];self.active=None;self.available=False;self.paused=False
        self.preprocessing={'normalize':True,'highpass':False}
        self.asr_options=file_asr_options()
        if self.path.exists():
            try:
                data=json.loads(self.path.read_text('utf-8'))
                if not isinstance(data,dict):raise ValueError('invalid queue root')
                self.asr_options=file_asr_options(data.get('asr_options'))
                jobs=data.get('jobs',[])
                if not isinstance(jobs,list):jobs=[]
                for raw in jobs[:1000]:
                    if not isinstance(raw,dict) or not raw.get('id') or not raw.get('path'):continue
                    if raw.get('status') in ACTIVE:raw['status']='interrupted';raw['error']=tr('上次退出时未完成，可重试；已生成的字幕保留在历史中')
                    if raw.get('status') not in LABELS:continue
                    if not isinstance(raw.get('options'),dict):raw['options']={}
                    raw['options'].update(file_asr_options(raw['options']))
                    self.jobs.append(raw)
                preprocessing=data.get('preprocessing')
                if isinstance(preprocessing,dict):
                    self.preprocessing.update({k:bool(preprocessing.get(k,v)) for k,v in self.preprocessing.items()})
                # Reopening the app must never start reading personal files unattended.
                self.paused=bool(self.jobs)
            except (ValueError,OSError,TypeError):self.paused=True

    def save(self):
        temp=self.path.with_suffix('.tmp')
        try:
            self.path.parent.mkdir(parents=True,exist_ok=True)
            with temp.open('w',encoding='utf-8') as handle:
                handle.write(json.dumps({'version':2,'asr_options':self.asr_options,'preprocessing':self.preprocessing,'jobs':self.jobs},ensure_ascii=False,allow_nan=False))
                handle.flush()
                os.fsync(handle.fileno())
            temp.replace(self.path)
        except (OSError,ValueError,TypeError):
            try:temp.unlink(missing_ok=True)
            except OSError:pass
            self.error.emit(tr('文件队列未能保存，请检查本机磁盘空间；本次运行仍可继续处理'))

    def set_asr_options(self,model,language):
        options=file_asr_options({'asr_model':model,'source_language':language},strict=True)
        if options!=self.asr_options:
            self.asr_options=options;self.save();self.changed.emit()

    def add(self,paths,options):
        known={job['path'] for job in self.jobs if job['status'] in ACTIVE|{'queued'}}
        count=0
        for raw in paths:
            try:path=Path(raw).expanduser().resolve()
            except (OSError,RuntimeError):continue
            if not path.is_file() or str(path) in known:continue
            if len(self.jobs)>=1000:
                self.error.emit(tr('队列最多保留 1000 项，其余文件未添加；请先清除已结束项'));break
            # Explicit allowlist: profiles/API keys never enter this manifest.
            names=('feature_backend','domain_bias','quiet','agc','segmentation')
            snapshot=json.loads(json.dumps({k:options[k] for k in names if k in options}))
            snapshot.update(file_asr_options(self.asr_options,strict=True))
            snapshot.update(self.preprocessing)
            snapshot['translate']=bool(options.get('file_translate_default',True))
            self.jobs.append({'id':uuid.uuid4().hex,'path':str(path),'name':path.name,'options':snapshot,
                'status':'queued','percent':0,'stage_percent':0,'session':None,'error':'','analysis':None})
            known.add(str(path));count+=1
        if count:
            self.save();self.changed.emit();self.schedule()
        return count

    def set_translation(self,ident,enabled):
        job=self.find(ident)
        if not job:return
        job['options']['translate']=bool(enabled)
        self.save();self.changed.emit()

    def set_option(self,ident,key,enabled):
        if key not in ('normalize','highpass'):return False
        job=self.find(ident)
        # A running job already received its preprocessing snapshot.
        if not job or ident==self.active or job['status'] in ACTIVE:return False
        job['options'][key]=bool(enabled)
        self.save();self.changed.emit();return True

    def set_model(self,ident,model):
        job=self.find(ident)
        # A running job already loaded the model it was dispatched with.
        if not job or ident==self.active or job['status'] in ACTIVE:return False
        job['options'].update(file_asr_options({'asr_model':model,
            'source_language':job['options'].get('source_language','auto')}))
        self.save();self.changed.emit();return True

    def option_drift_for(self,job):
        """Options that no longer match what the last run actually used."""
        if not job or not job.get('applied'):return []
        current=option_snapshot(job['options'])
        return [key for key in OPTION_KEYS if current[key]!=job['applied'].get(key)]

    def option_drift(self,ident):
        """Options that no longer match what the last run actually used."""
        return self.option_drift_for(self.find(ident))

    def find(self,ident):return next((job for job in self.jobs if job['id']==ident),None)

    def job_for_session(self,session_id):
        return next((job for job in self.jobs if job.get('session')==session_id),None)

    def translation_update(self,session_id,value):
        """Persist batch-translation state even after ASR has finished."""
        job=self.job_for_session(session_id)
        if not job:return None
        job.update(value);self.save();self.changed.emit()
        return job

    def schedule(self):QTimer.singleShot(0,self.start_next)

    def set_available(self,available):
        self.available=bool(available)
        if available:self.schedule()
        self.changed.emit()

    def start_next(self):
        if self.paused or self.active or not self.available:return
        job=next((job for job in self.jobs if job['status']=='queued'),None)
        if not job:return
        self.active=job['id'];job.update(status='loading',percent=0,error='')
        job['applied']=option_snapshot(job['options'])
        self.save();self.changed.emit();self.dispatch.emit(job)

    def update(self,ident,kind,value):
        job=self.find(ident)
        if not job or ident!=self.active:return
        if kind=='analysis':job['analysis']=value;self.save()
        elif kind=='progress':
            stage=value.get('stage')
            if stage=='completed':
                # Defer terminal status/100% until kind=='done' so cleanup errors
                # cannot leave a failed job marked 100% or bypass ACTIVE guards.
                return
            job.update({k:v for k,v in value.items() if k!='stage'})
            previous=job['status']
            if stage in LABELS:job['status']=stage
            if previous!=job['status']:self.save()
        elif kind=='done':
            job.update(status=value['status'],error=tr(value.get('error','')))
            if job['status']=='completed':job['percent']=100
            self.active=None;self.save();self.schedule()
        self.changed.emit()

    def pause(self,paused):
        self.paused=bool(paused);self.changed.emit()
        if not paused:self.schedule()

    def retry(self,ident):
        job=self.find(ident)
        if job and ident!=self.active and job['status'] in FINISHED:
            job.update(status='queued',percent=0,stage_percent=0,error='',session=None,analysis=None,
                translation_status='',translation_percent=0,translation_done=0,translation_total=0,
                translation_error='',translation_flags=0)
            self.save();self.changed.emit();self.schedule()

    def remove(self,ident):
        if ident==self.active:return
        self.jobs=[job for job in self.jobs if job['id']!=ident]
        self.save();self.changed.emit()

    def clear_finished(self):
        self.jobs=[job for job in self.jobs if job['status'] not in FINISHED or job['id']==self.active]
        self.save();self.changed.emit()

    def move(self,ident,direction):
        job=self.find(ident)
        if not job or job['status']!='queued':return
        queued=[entry for entry in self.jobs if entry['status']=='queued'];index=queued.index(job)+direction
        if not 0<=index<len(queued):return
        other=queued[index];a=self.jobs.index(job);b=self.jobs.index(other)
        self.jobs[a],self.jobs[b]=self.jobs[b],self.jobs[a]
        self.save();self.changed.emit()
