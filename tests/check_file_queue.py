"""Queue ordering, recovery, window/tray lifecycle and history integration."""
import json,os,queue,sys,threading
from pathlib import Path
from tempfile import TemporaryDirectory
folder=TemporaryDirectory(prefix='captions-filequeue-test-')
os.environ.setdefault('QT_QPA_PLATFORM','offscreen');os.environ['PARAKEET_DATA_DIR']=str(Path(folder.name)/'data')
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from PySide6.QtCore import QEventLoop,QTimer,Qt,QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from file_queue import FileQueue
from storage import default_settings,save_settings,load_settings,export_session
from config_io import validate_configuration
from settings_dialog import SettingsDialog
from app import Window
qt=QApplication([])
def settle(ms=35):
    loop=QEventLoop();QTimer.singleShot(ms,loop.quit);loop.exec()
root=Path(folder.name);paths=[]
for index in range(3):
    p=root/f'fixture-{index}.wav';p.write_bytes(b'fake');paths.append(p)
settings=default_settings();settings.update(translate=False,api_key='DO_NOT_COPY_PROFILE_OR_KEYS')
q=FileQueue(path=root/'queue.json');dispatched=[];q.dispatch.connect(lambda job:dispatched.append(job['id']))
q.set_asr_options('qwen3-asr-1.7b','Chinese')
assert q.add(paths,settings)==3
assert all(job['options']['translate'] for job in q.jobs)
q.set_translation(q.jobs[0]['id'],False)
assert FileQueue(path=q.path).jobs[0]['options']['translate'] is False
assert default_settings()['file_translate_default'] is True
assert validate_configuration(default_settings()|{'file_translate_default':False})['file_translate_default'] is False
try:
    validate_configuration(default_settings()|{'file_translate_default':'false'})
    raise AssertionError('non-boolean file translation preference accepted')
except ValueError:pass
assert all(job['options']['asr_model']=='qwen3-asr-1.7b' and job['options']['source_language']=='Chinese' for job in q.jobs)
q.set_asr_options('mega-asr','Japanese')
assert FileQueue(path=q.path).asr_options=={'asr_model':'mega-asr','source_language':'Japanese'}
assert all(job['options']['asr_model']=='qwen3-asr-1.7b' for job in q.jobs)
legacy_path=root/'legacy-queue.json';legacy_path.write_text(json.dumps({'version':1,'jobs':q.jobs}),encoding='utf-8')
legacy=FileQueue(path=legacy_path)
assert legacy.asr_options=={'asr_model':'parakeet','source_language':'auto'}
assert legacy.jobs[0]['options']['asr_model']=='qwen3-asr-1.7b'
assert q.add(paths,settings)==0
settings['domain_bias']['test_snapshot_mutation']=True
assert q.jobs[0]['options']['domain_bias']!=settings['domain_bias']
assert 'DO_NOT_COPY' not in q.path.read_text('utf-8')
q.move(q.jobs[2]['id'],-1);order=[job['id'] for job in q.jobs]
q.set_available(False);settle();assert not dispatched
q.set_available(True);settle();assert dispatched==[order[0]]
q.update(order[0],'progress',{'stage':'transcribing','percent':45,'stage_percent':30});q.pause(True)
q.update(order[0],'done',{'status':'completed'});settle();assert len(dispatched)==1
q.pause(False);settle();assert dispatched[-1]==order[1] and len(dispatched)==2
restored=FileQueue(path=q.path);assert restored.paused and restored.find(order[1])['status']=='interrupted'
q.update(order[1],'done',{'status':'failed','error':'fixture failure'});settle();assert dispatched[-1]==order[2]
q.update(order[2],'done',{'status':'cancelled'});settle();q.retry(order[1]);settle();assert q.active==order[1]
q.update(order[1],'done',{'status':'completed'});q.clear_finished();assert not q.jobs

class Worker:
    def __init__(self):
        self.commands=queue.Queue();self.file_cancel=threading.Event();self.download_cancel=threading.Event()
        self.stop_capture=threading.Event();self.quit_requested=threading.Event();self.engine_key='fixture'
    def isRunning(self):return False
save_settings(default_settings()|{'translate':False})
w=Window(start_workers=False);w.worker=Worker();w.show();settle();w.open_files();settle()
try:
    d=w.file_dialog;d.hide();settle()
    QTest.mouseClick(w.translate_button,Qt.MouseButton.LeftButton)
    assert w.settings['translate'] and load_settings()['translate']
    w.translation_target.setCurrentIndex(w.translation_target.findData('English'))
    w.translation_target.activated.emit(w.translation_target.currentIndex())
    assert w.settings['target_language']=='English' and load_settings()['target_language']=='English'
    w.translation_target.setEditText('')
    w.translation_target.lineEdit().editingFinished.emit()
    assert w.settings['target_language']=='English'
    w.translation_target.setEditText('简体中文')
    w.translation_target.lineEdit().editingFinished.emit()
    QTest.mouseClick(w.translate_button,Qt.MouseButton.LeftButton)
    assert not w.settings['translate'] and not load_settings()['translate']
    settings_dialog=SettingsDialog(w.settings,w)
    assert settings_dialog.file_translate_default.isChecked()
    settings_dialog.file_translate_default.setChecked(False)
    assert not settings_dialog.draft()['file_translate_default']
    settings_dialog.load_draft(w.settings)
    assert settings_dialog.file_translate_default.isChecked()
    settings_dialog.close();settings_dialog.deleteLater()
    layout_session=w.history.create_session('Long history layout fixture',w.profile())
    for index in range(150):
        w.history.add(layout_session,'Caption layout fixture.',index*1000,index*1000+800,'disabled')
    w.current_session=w.view_session=layout_session;w.render_now();settle()
    assert w.more_rows.isVisible() and len(w.browser.visible_rows())==100
    w.history.finish(layout_session);w.render_now();settle()
    assert not w.more_rows.isVisible() and len(w.browser.visible_rows())==150
    assert w.reading_mode() and w.asr_selection.isVisible() and not w.source_summary.isVisible()
    assert not w.desktop_button.isVisible() and not w.preview_frame.isVisible()
    w.set_sidebar_visible(False);settle()
    assert not w.sidebar_frame.isVisible() and w.sidebar_restore.isVisible()
    w.toggle_sidebar();settle()
    assert w.sidebar_frame.isVisible() and not w.sidebar_restore.isVisible()
    w.capturing=True;w.render_now();settle()
    assert not w.reading_mode() and w.asr_selection.isVisible() and w.preview_frame.isVisible()
    w.capturing=False;w.render_now();settle()
    assert w.reading_mode()
    w.current_session=w.view_session=layout_session;w.render_now();settle()
    for width,height in ((1220,830),(860,620)):
        w.resize(width,height);settle()
        assert w.width()==width,(width,w.width())
        for control in (w.more_rows,w.translate_button,w.translation_target,w.hide_source,w.hide_translation):
            pos=control.mapTo(w,QPoint())
            assert 0<=pos.x() and pos.x()+control.width()<=w.width()
        artifact=os.environ.get('CAPTION_UI_ARTIFACTS')
        if artifact:w.grab().save(str(Path(artifact)/f'translation-controls-{width}.png'))
    w.resize(1220,830);d.show();settle()
    w.capturing=True;w.file_queue.set_available(False)
    w.settings['file_translate_default']=False
    d.model_combo.setCurrentIndex(d.model_combo.findData('qwen3-asr-1.7b'))
    d.language_combo.setCurrentIndex(d.language_combo.findData('Chinese'))
    d.add_paths(paths[:1]);settle()
    first_job=w.file_queue.jobs[0];first_boxes=d.items[first_job['id']][3]
    assert not first_job['options']['translate'] and not first_boxes[0].isChecked()
    first_boxes[0].setChecked(True)
    assert first_job['options']['translate']
    first_boxes[0].setChecked(False)
    assert not first_job['options']['translate']
    w.settings['file_translate_default']=True
    d.model_combo.setCurrentIndex(d.model_combo.findData('mega-asr'))
    d.language_combo.setCurrentIndex(d.language_combo.findData('Japanese'))
    d.add_paths(paths[1:2]);settle();assert not w.file_queue.active
    assert w.file_queue.jobs[1]['options']['translate'] and not first_job['options']['translate']
    assert [d.tree.headerItem().text(i) for i in range(7)]==['文件','翻译','响度','降噪','状态','处理进度','模型']
    assert not hasattr(d,'normalize') and not hasattr(d,'highpass')
    d.add_paths(paths[2:3]);settle();third_job=w.file_queue.jobs[2]
    third_combo=d.items[third_job['id']][2];third_boxes=d.items[third_job['id']][3]
    assert third_combo.currentData()=='mega-asr'
    assert third_boxes[1].isChecked() and not third_boxes[2].isChecked()
    third_boxes[1].setChecked(False);third_boxes[2].setChecked(True)
    assert not third_job['options']['normalize'] and third_job['options']['highpass']
    # A real click must reach the checkbox; the holder may not swallow it.
    for box in third_boxes:
        QTest.mouseClick(box,Qt.MouseButton.LeftButton,pos=box.rect().center());settle()
    assert third_job['options']['normalize'] and not third_job['options']['highpass']
    assert [box.isChecked() for box in third_boxes]==[third_job['options']['translate'],
        third_job['options']['normalize'],third_job['options']['highpass']]
    third_boxes[1].setChecked(False);third_boxes[2].setChecked(True)
    third_combo.setCurrentIndex(third_combo.findData('parakeet'))
    assert third_job['options']['asr_model']=='parakeet' and third_job['options']['source_language']=='auto'
    assert d.items[third_job['id']][2].currentData()=='parakeet'
    persisted=FileQueue(path=w.file_queue.path).find(third_job['id'])['options']
    assert persisted['asr_model']=='parakeet' and persisted['highpass'] and not persisted['normalize']
    w.file_queue.remove(third_job['id']);settle()
    assert len(w.file_queue.jobs)==2 and third_job['id'] not in d.items
    if artifact:d.grab().save(str(Path(artifact)/'file-translation-options.png'))
    assert w.settings['asr_model']=='parakeet' and w.settings['source_language']=='auto'
    w.settings.update(asr_model='qwen3-asr-1.7b',source_language='German');d.refresh()
    assert d.model_combo.currentData()=='mega-asr' and d.language_combo.currentData()=='Japanese'
    w.on_event('stopped',None);settle();ident=w.file_queue.active;assert ident
    first=w.file_queue.find(ident);sid=first['session'];assert sid and w.source_summary.text().endswith('本地文件')
    command,args=w.worker.commands.get_nowait();assert command=='file' and args['id']==ident
    assert args['options']['asr_model']=='qwen3-asr-1.7b' and args['options']['source_language']=='Chinese'
    assert args['options']['normalize'] is True and args['options']['highpass'] is False
    assert not w.file_queue.option_drift(ident)
    assert not d.items[ident][2].isEnabled() and not d.items[ident][3][1].isEnabled() and not d.items[ident][3][2].isEnabled()
    assert d.items[ident][3][0].isEnabled()
    assert w.file_queue.set_model(ident,'mega-asr') is False and w.file_queue.set_option(ident,'highpass',True) is False
    assert first['options']['asr_model']=='qwen3-asr-1.7b' and not first['options']['highpass']
    assert not w.file_queue.option_drift(ident)
    assert not w.capturing and w.start.text()=='取消文件转录'
    event=lambda kind,value:w.on_event('file_event',{'id':ident,'kind':kind,'value':value})
    event('progress',{'stage':'transcribing','percent':50,'stage_percent':40})
    assert d.items[ident][1].value()==50
    event('committed',{'text':'Physics fixture.','audio_start_ms':1250,'audio_end_ms':2800})
    assert w.history.rows(sid)[0]['en']=='Physics fixture.'
    assert w.history.rows(sid)[0]['start_ms']==1250
    w.current_session=w.view_session=sid;w.new_session_view();assert w.current_session==sid
    w.file_queue.pause(True);w.toggle();assert w.worker.file_cancel.is_set() and w.worker.download_cancel.is_set()
    event('done',{'status':'cancelled'});settle();assert w.file_queue.active is None
    assert d.items[ident][2].isEnabled() and d.items[ident][3][1].isEnabled()
    d.items[ident][2].setCurrentIndex(d.items[ident][2].findData('mega-asr'))
    assert 'asr_model' in w.file_queue.option_drift(ident)
    assert '待重试生效' in d.items[ident][0].text(4)
    d.tree.setCurrentItem(d.items[ident][0]);settle()
    assert '上次转录实际使用' in d.details.text()
    assert w.history.session(sid)['ended_at'] is not None
    exported=root/'result.srt';export_session(w.history,sid,exported)
    assert '00:00:01,250 --> 00:00:02,800' in exported.read_text('utf-8-sig')
    assert len(w.history.rows(sid))==1 and not w.capturing
    # A file that has not started yet must stay editable, and the change must reach the worker.
    waiting=w.file_queue.jobs[1]
    assert d.items[waiting['id']][2].isEnabled() and d.items[waiting['id']][3][1].isEnabled() and d.items[waiting['id']][3][2].isEnabled()
    d.items[waiting['id']][3][2].setChecked(True)
    assert waiting['options']['highpass'] is True
    w.file_queue.pause(False);settle();assert w.file_queue.active
    assert not w.worker.file_cancel.is_set()
    command,args=w.worker.commands.get_nowait()
    assert command=='file' and args['options']['asr_model']=='mega-asr' and args['options']['source_language']=='Japanese'
    assert args['options']['highpass'] is True
    w.file_queue.pause(True)
    w.on_event('file_event',{'id':w.file_queue.active,'kind':'done','value':{'status':'completed'}})
    w.toggle();command,args=w.worker.commands.get_nowait()
    assert command=='start' and args['asr_model']=='qwen3-asr-1.7b' and args['source_language']=='German'
    assert w.file_queue.asr_options=={'asr_model':'mega-asr','source_language':'Japanese'}
    w.request_quit();settle(500)
    assert w._closed and w.worker.file_cancel.is_set() and w.file_queue.paused
    # Translation backpressure must not strand earlier file sessions once ASR
    # moves current_session past them. This transport never touches a network.
    import app as app_module
    app_module.get_key=lambda profile:''
    translated=Window(start_workers=False);translated.translator.stop();translated.translator.wait(2000)
    class FakeTranslator:
        def __init__(self):self.jobs=queue.Queue(maxsize=32)
        def enqueue(self,*job):self.jobs.put_nowait(job)
        def isRunning(self):return False
        def cancel_queued(self):
            cancelled=[]
            while not self.jobs.empty():cancelled.append(self.jobs.get_nowait())
            return cancelled
    translated.translator=FakeTranslator();translated.settings.update(translate=True,source_language='German')
    translated.sync_translation_controls()
    sessions=[translated.history.create_session('backpressure '+str(i),translated.profile()) for i in range(3)]
    for session in sessions:
        for i in range(45):translated.history.add(session,'Fixture '+str(i),i*1000,i*1000+800,'queued',metadata={'source_language':'Chinese' if session==sessions[0] else 'English'})
        translated.pump(session)
    translated.current_session=sessions[-1]
    count=0
    while not translated.translator.jobs.empty():
        session,segment,*payload=translated.translator.jobs.get_nowait()
        assert payload[-2]['source_language']==translated.history.segment(segment)['source_language']
        translated.on_translation(session,segment,'Translated fixture.',True);count+=1
        assert count<=135
    assert count==135 and all(not translated.history.queued(session) for session in sessions)
    session=translated.history.create_session('Translation control lifecycle',translated.profile())
    translated.current_session=translated.view_session=session
    retained=translated.history.add(session,'Approved sentence.',0,800,'done')
    translated.history.update(retained,'done','Approved translation.')
    late=translated.history.add(session,'In-flight sentence.',1000,1800,'queued')
    translated.pump(session)
    translated.translator.jobs.get_nowait()
    waiting=translated.history.add(session,'Queued sentence.',2000,2800,'queued')
    translated.pump(session)
    translated.translation_target.setCurrentIndex(translated.translation_target.findData('English'))
    translated.translation_target.activated.emit(translated.translation_target.currentIndex())
    assert late in translated.stale_translation_jobs and late in translated.active_jobs
    assert translated.translator.jobs.qsize()==1
    translated.on_translation(session,late,'Stale result in previous language.',True)
    assert not translated.history.segment(late)['zh'] and late not in translated.stale_translation_jobs
    assert translated.translator.jobs.qsize()==2
    while not translated.translator.jobs.empty():
        sent_session,ident,*payload=translated.translator.jobs.get_nowait()
        assert payload[-2]['target_language']=='English'
        translated.on_translation(sent_session,ident,'New target translation.',True)
    assert translated.history.segment(retained)['zh']=='Approved translation.'
    assert all(translated.history.segment(ident)['target_language']=='English' for ident in (late,waiting))
    translated.history.finish(session)
    translated.translation_target.setCurrentIndex(translated.translation_target.findData('Japanese'))
    translated.translation_target.activated.emit(translated.translation_target.currentIndex())
    assert translated.translator.jobs.empty(), 'Changing the target must not retranslate a completed session'
    session=translated.history.create_session('Disable in-flight translation',translated.profile())
    translated.current_session=translated.view_session=session
    disabled=translated.history.add(session,'Disable before the reply.',0,800,'queued')
    translated.pump(session);translated.translator.jobs.get_nowait()
    translated.translate_button.setChecked(False)
    translated.on_translation(session,disabled,'Discard after disabling.',True)
    assert translated.history.segment(disabled)['status']=='disabled'
    assert not translated.history.segment(disabled)['zh'] and translated.translator.jobs.empty()
    translated.request_quit();settle(500);assert translated._closed
    print(json.dumps({'queue_ordering':True,'dedup_and_snapshot':True,'no_credentials_in_queue':True,
        'pause_retry_cancel':True,'restart_preserves_interrupted_jobs':True,'waits_for_live_capture':True,
        'per_file_history':True,'srt_timing_preserved':True,'gui_progress_updates':True,'clean_exit_cancels_file':True,
        'all_file_translations_drain_after_backpressure':True,'file_model_and_language_independent':True,
        'file_model_preferences_persist':True,'queued_models_unchanged':True,'legacy_jobs_preserved':True,
        'live_capture_uses_live_model_after_file_transcription':True,'translation_uses_file_source_language':True,
        'per_file_translation_preference':True,'main_translation_controls_persist':True,
        'per_file_model_and_preprocessing':True,'running_job_options_locked':True,
        'queued_job_options_editable':True,'drift_reported_until_retry':True,
        'settled_sessions_render_everything':True,'reading_mode_hides_live_chrome':True,'sidebar_collapsible':True,
        'target_switch_discards_stale_replies':True,'disable_discards_inflight_reply':True,
        'completed_session_not_automatically_retranslated':True}))
finally:
    if not w._closed:w.request_quit();settle(500)
