"""Nonmodal local file queue, with per-stage progress and audio measurements."""
from i18n import tr
from PySide6.QtCore import Qt,Signal
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QHBoxLayout,QLabel,QPushButton,QTreeWidget,
    QTreeWidgetItem,QProgressBar,QCheckBox,QFileDialog,QHeaderView,QComboBox,QWidget)
from file_queue import LABELS,FINISHED,FILE_MODELS,ACTIVE,option_snapshot
from languages import LANGUAGES,supported_language,source_languages,source_language_for_model

OPTION_COLUMNS=(('translate',True,tr('转录后翻译'),tr('转录后翻译：勾选后在转录完成时自动翻译；未勾选也可之后手动补译。取消勾选会停止本文件的在途翻译，保留已完成译文。')),
    ('normalize',True,tr('自动调整响度'),tr('自动调整响度：普通音频使用峰值保护的恒定增益；极轻人声夹杂高峰值时，改用轻度降噪、动态增益及响度标准化，目标约 −16 LUFS。只处理临时副本，下次转录时生效。')),
    ('highpass',False,tr('降噪'),tr('降噪：滤除 80 Hz 以下的低频噪声（空调、风声、直流偏置）；默认关闭，以免改变原音。下次转录时生效。')))


class FileTree(QTreeWidget):
    paths_dropped=Signal(object)
    def __init__(self,parent=None):
        super().__init__(parent);self.setAcceptDrops(True)
    def dragEnterEvent(self,event):
        if event.mimeData().hasUrls() and any(url.isLocalFile() for url in event.mimeData().urls()):event.acceptProposedAction()
        else:event.ignore()
    def dragMoveEvent(self,event):self.dragEnterEvent(event)
    def dropEvent(self,event):
        if event.mimeData().hasUrls():
            self.paths_dropped.emit([url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]);event.acceptProposedAction()


class FileQueueDialog(QDialog):
    def __init__(self,window):
        super().__init__(window)
        self.window=window;self.queue=window.file_queue;self.items={}
        self.setWindowTitle(tr('本地音频文件 · 实时字幕'));self.resize(1160,620);self.setMinimumSize(1000,480)
        layout=QVBoxLayout(self);layout.setContentsMargins(20,16,20,16);layout.setSpacing(12)
        heading=QLabel(tr('本地音频转录'));heading.setObjectName('heading');layout.addWidget(heading)
        hint=QLabel(tr('添加或拖入多个文件，依次检查响度、预处理和 NPU 转录。每个文件可单独选择模型、响度调整、降噪和翻译，并单独保存到历史。'))
        hint.setWordWrap(True);hint.setObjectName('muted');layout.addWidget(hint)
        asr=QHBoxLayout();asr.addWidget(QLabel(tr('新文件默认模型')))
        self.model_combo=QComboBox();self.model_combo.setAccessibleName(tr('本地文件转录模型'))
        for name,ident in FILE_MODELS:self.model_combo.addItem(tr(name),ident)
        asr.addWidget(self.model_combo,2);asr.addWidget(QLabel(tr('新文件默认语言')))
        self.language_combo=QComboBox();self.language_combo.setAccessibleName(tr('本地文件转录语言'))
        self.fill_languages(self.queue.asr_options['asr_model'],self.queue.asr_options['source_language'])
        asr.addWidget(self.language_combo,1);layout.addLayout(asr)
        self.sync_asr_options()
        self.model_combo.currentIndexChanged.connect(self.change_asr_options)
        self.language_combo.currentIndexChanged.connect(self.change_asr_options)
        self.model_combo.setToolTip(tr('新添加文件使用的默认模型；添加后可在下方列表中逐个修改，不改变实时字幕模型。'))
        self.language_combo.setToolTip(tr('新添加文件使用的默认语言。Parakeet v3 只能自动识别 25 种欧洲语言；需要强制指定语言请选择 Qwen3-ASR 或 Mega-ASR。'))
        self.options_label=QLabel();self.options_label.setWordWrap(True);layout.addWidget(self.options_label)
        self.summary=QLabel();self.summary.setWordWrap(True);self.summary.setObjectName('eyebrow');layout.addWidget(self.summary)
        self.tree=FileTree();self.tree.setColumnCount(7)
        self.tree.setHeaderLabels([tr('文件'),tr('翻译'),tr('响度'),tr('降噪'),tr('状态'),tr('处理进度'),tr('模型')])
        header=self.tree.headerItem()
        for column,text in ((1,tr('转录后翻译')),(2,tr('自动调整响度')),(3,tr('降噪'))):
            header.setToolTip(column,text);header.setTextAlignment(column,Qt.AlignmentFlag.AlignCenter)
        self.tree.setRootIsDecorated(False);self.tree.setSelectionMode(QTreeWidget.SelectionMode.SingleSelection)
        self.tree.setAlternatingRowColors(True);self.tree.setUniformRowHeights(True)
        self.tree.header().setSectionResizeMode(0,QHeaderView.ResizeMode.Stretch)
        self.tree.header().setStretchLastSection(False)
        self.tree.setColumnWidth(1,56);self.tree.setColumnWidth(2,56);self.tree.setColumnWidth(3,56)
        self.tree.setColumnWidth(4,140);self.tree.setColumnWidth(5,240);self.tree.setColumnWidth(6,200)
        self.tree.paths_dropped.connect(self.add_paths);self.tree.itemSelectionChanged.connect(self.selection_changed)
        self.tree.itemDoubleClicked.connect(lambda *_:self.open_result());layout.addWidget(self.tree,1)
        self.details=QLabel(tr('选择任务可查看响度、峰值、采样率和预处理结果。'))
        self.details.setWordWrap(True);self.details.setMinimumHeight(70);self.details.setTextFormat(Qt.TextFormat.PlainText)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse);layout.addWidget(self.details)
        buttons=QHBoxLayout();layout.addLayout(buttons)
        self.add_button=QPushButton(tr('＋ 添加文件'));self.add_button.setObjectName('primary');self.add_button.clicked.connect(self.choose_files);buttons.addWidget(self.add_button)
        self.pause_button=QPushButton();self.pause_button.clicked.connect(lambda:self.queue.pause(not self.queue.paused));buttons.addWidget(self.pause_button)
        self.cancel_button=QPushButton(tr('取消当前'));self.cancel_button.clicked.connect(window.cancel_file);buttons.addWidget(self.cancel_button)
        buttons.addStretch()
        self.open_button=QPushButton(tr('查看字幕'));self.open_button.clicked.connect(self.open_result);buttons.addWidget(self.open_button)
        self.review_button=QPushButton(tr('核对疑似译文'));self.review_button.clicked.connect(self.open_review);buttons.addWidget(self.review_button)
        edits=QHBoxLayout();layout.addLayout(edits)
        self.retry_button=QPushButton(tr('重试转录'));self.retry_button.clicked.connect(lambda:self.queue.retry(self.selected()));edits.addWidget(self.retry_button)
        self.translate_cancel_button=QPushButton(tr('取消翻译'))
        self.translate_cancel_button.clicked.connect(self.cancel_translation);edits.addWidget(self.translate_cancel_button)
        self.translate_retry_button=QPushButton(tr('翻译 / 补译'))
        self.translate_retry_button.clicked.connect(self.retry_translation);edits.addWidget(self.translate_retry_button)
        self.remove_button=QPushButton(tr('移除'));self.remove_button.clicked.connect(lambda:self.queue.remove(self.selected()));edits.addWidget(self.remove_button)
        self.up_button=QPushButton('↑');self.up_button.setToolTip(tr('提前处理选中的等待任务'));self.up_button.clicked.connect(lambda:self.queue.move(self.selected(),-1));edits.addWidget(self.up_button)
        self.down_button=QPushButton('↓');self.down_button.setToolTip(tr('延后处理选中的等待任务'));self.down_button.clicked.connect(lambda:self.queue.move(self.selected(),1));edits.addWidget(self.down_button)
        edits.addStretch()
        clear=QPushButton(tr('清除已结束项'));clear.clicked.connect(self.queue.clear_finished);edits.addWidget(clear)
        self.queue.changed.connect(self.on_changed);self.refresh()

    def on_changed(self):
        if self.isVisible():self.refresh()

    def showEvent(self,event):
        super().showEvent(event);self.refresh()

    def fill_languages(self,model,language):
        """Offer only the languages the selected model can transcribe."""
        self.language_combo.blockSignals(True)
        self.language_combo.clear()
        for ident,name,_ in source_languages(model):self.language_combo.addItem(tr(name),ident)
        index=self.language_combo.findData(language)
        self.language_combo.setCurrentIndex(index if index>=0 else 0)
        self.language_combo.blockSignals(False)

    def sync_asr_options(self):
        key=(self.queue.asr_options['asr_model'],self.queue.asr_options['source_language'])
        if getattr(self,'_asr_key',None)==key:return
        self._asr_key=key
        self.model_combo.blockSignals(True)
        self.model_combo.setCurrentIndex(self.model_combo.findData(key[0]))
        self.model_combo.blockSignals(False)
        self.fill_languages(*key)

    def change_asr_options(self):
        model=self.model_combo.currentData();language=self.language_combo.currentData()
        if not supported_language(model,language):language=source_language_for_model(model,language)
        self.queue.set_asr_options(model,language);self.sync_asr_options()

    def choose_files(self):
        paths,_=QFileDialog.getOpenFileNames(self,tr('选择本地音频文件'),'',
            tr('音频文件 (*.wav *.wave *.mp3 *.m4a *.aac *.flac *.ogg *.opus *.wma *.aiff *.aif *.amr *.mka *.webm);;含音轨的视频 (*.mp4 *.mkv *.mov *.avi);;所有文件 (*)'))
        if paths:self.add_paths(paths)

    def add_paths(self,paths):
        try:
            count=self.queue.add(paths,self.window.settings)
            self.window.notify(tr('已添加 {0} 个文件；重复等待任务和无效路径已跳过').format(count))
        except (ValueError,OSError) as error:self.window.notify(str(error))

    def change_file_model(self,ident,combo):
        job=self.queue.find(ident)
        if not job or job['options'].get('asr_model')==combo.currentData():return
        self.queue.set_model(ident,combo.currentData())

    def change_file_option(self,ident,column,enabled):
        if column>1:
            self.queue.set_option(ident,OPTION_COLUMNS[column-1][0],enabled);return
        self.queue.set_translation(ident,enabled)
        job=self.queue.find(ident);sid=job.get('session') if job else None
        if not sid:return
        if not enabled:
            if job.get('translation_status')=='translating':
                self.window.cancel_file_translation(sid)
        elif job['status']=='completed':
            if self.window.settings.get('translate'):
                self.window.start_file_translation(sid,retry_failed=True)
            else:self.window.notify(tr('本文件已勾选翻译；请开启主界面翻译开关后点击“翻译 / 补译”'))
        self.refresh()

    def selected(self):
        item=self.tree.currentItem();return item.data(0,Qt.ItemDataRole.UserRole) if item else None

    def refresh(self):
        self.sync_asr_options()
        colors=self.window.colors
        dim_combo=f'QComboBox:disabled{{color:{colors["disabled_text"]};background:{colors["disabled_bg"]};border-color:{colors["border"]};}}'
        # A locked box must still read as checked: the muted fill stays visible
        # on the neutral dark surfaces where disabled_text would disappear.
        dim_box=(f'QCheckBox::indicator:disabled{{background:{colors["input_bg"]};border-color:{colors["border"]};}}'
            f'QCheckBox::indicator:checked:disabled{{background:{colors["muted"]};border-color:{colors["muted"]};}}')
        selected=self.selected();ids=[job['id'] for job in self.queue.jobs]
        if list(self.items)!=ids:
            scroll_pos=self.tree.verticalScrollBar().value()
            self.tree.blockSignals(True);self.tree.clear();self.items={}
            for job in self.queue.jobs:
                item=QTreeWidgetItem(self.tree);item.setData(0,Qt.ItemDataRole.UserRole,job['id']);item.setText(0,job['name']);item.setToolTip(0,job['path'])
                boxes=[]
                for column,(key,default,label,tip) in enumerate(OPTION_COLUMNS,start=1):
                    box=QCheckBox();box.setToolTip(tip);box.setAccessibleName(label+' · '+job['name'])
                    # The holder must stay mouse-transparent for the checkbox to
                    # receive clicks; a press on its empty area selects the row.
                    holder=QWidget();holder.setStyleSheet('background:transparent;')
                    holder.mousePressEvent=lambda event,item=item:self.tree.setCurrentItem(item)
                    row=QHBoxLayout(holder);row.setContentsMargins(0,0,0,0);row.setSpacing(0);row.addWidget(box,0,Qt.AlignmentFlag.AlignCenter)
                    box.toggled.connect(lambda checked,ident=job['id'],column=column:self.change_file_option(ident,column,checked))
                    self.tree.setItemWidget(item,column,holder);boxes.append(box)
                progress=QProgressBar();progress.setRange(0,100);progress.setFixedHeight(21)
                self.tree.setItemWidget(item,5,progress)
                combo=QComboBox();combo.setAccessibleName(tr('文件转录模型 · ')+job['name'])
                for name,ident in FILE_MODELS:combo.addItem(tr(name),ident)
                combo.setCurrentIndex(combo.findData(job['options'].get('asr_model','parakeet')))
                combo.setToolTip(tr('本文件使用的转录模型；修改后在下一次转录（含重试）时生效。'))
                combo.currentIndexChanged.connect(lambda _=None,ident=job['id'],control=combo:self.change_file_model(ident,control))
                self.tree.setItemWidget(item,6,combo);self.items[job['id']]=(item,progress,combo,boxes)
                if job['id']==selected:self.tree.setCurrentItem(item)
            self.tree.blockSignals(False)
            self.tree.verticalScrollBar().setValue(scroll_pos)
        self.tree.blockSignals(True)
        for job in self.queue.jobs:
            item,progress,combo,boxes=self.items[job['id']]
            status=LABELS.get(job['status'],job['status'])
            translation=job.get('translation_status','')
            extra={'translating':tr('翻译 %d/%d 批')%(job.get('translation_done',0),job.get('translation_total',0)),
                'completed':tr('翻译完成'),'failed':tr('翻译失败'),'cancelled':tr('翻译已取消'),'disabled':tr('翻译关闭')}.get(translation,'')
            if extra:status+=' · '+extra
            drift=self.queue.option_drift_for(job)
            if drift:status+=tr(' · 待重试生效')
            if item.text(4)!=status:item.setText(4,status)
            tips=[tr(value) for value in (job.get('error',''),job.get('translation_error','')) if value]
            if drift:tips.append(tr('当前选择的模型、响度或降噪与上次转录实际使用的不同，重试转录后生效。'))
            tip_text='\n'.join(tips)
            if item.toolTip(4)!=tip_text:item.setToolTip(4,tip_text)
            editable=job['status'] not in ACTIVE
            locked=tr('本文件正在处理，结束后可修改；修改在下一次转录时生效。')
            combo.blockSignals(True);combo.setCurrentIndex(combo.findData(job['options'].get('asr_model','parakeet')));combo.blockSignals(False)
            combo.setEnabled(editable);combo.setToolTip(tr('本文件使用的转录模型；修改后在下一次转录（含重试）时生效。') if editable else locked)
            combo_style='' if editable else dim_combo
            if combo.property('_applied_style')!=combo_style:
                combo.setProperty('_applied_style',combo_style);combo.setStyleSheet(combo_style)
            for column,(key,default,label,tip) in enumerate(OPTION_COLUMNS,start=1):
                box=boxes[column-1];box.blockSignals(True);box.setChecked(bool(job['options'].get(key,default)));box.blockSignals(False)
                if column>1:
                    box.setEnabled(editable);box.setToolTip(tip if editable else locked)
                    box_style='' if editable else dim_box
                    if box.property('_applied_style')!=box_style:
                        box.setProperty('_applied_style',box_style);box.setStyleSheet(box_style)
            if job['status']=='completed' and translation in ('translating','completed','failed','cancelled'):
                percent=round(job.get('translation_percent',0))
                progress.setValue(percent);progress.setFormat(tr('翻译 {0}%').format(percent))
            else:
                progress.setValue(round(job.get('percent',0)));stage=job.get('stage_percent')
                progress.setFormat('%p% · '+(tr('阶段 {0:.0f}%').format(stage) if stage is not None else tr('时长未知')))
        self.tree.blockSignals(False)
        pending=sum(job['status']=='queued' for job in self.queue.jobs);done=sum(job['status']=='completed' for job in self.queue.jobs)
        translating=sum(job.get('translation_status')=='translating' for job in self.queue.jobs)
        suffix=tr('已暂停，将在当前任务结束后等待') if self.queue.paused else (tr('等待停止收音或 NPU 就绪') if pending and not self.queue.available else tr('按顺序处理'))
        self.summary.setText(tr('共 {0} 项 · 完成 {1} · 等待 {2} · 翻译中 {3} · {4}').format(len(self.queue.jobs), done, pending, translating, suffix))
        settings=self.window.settings
        self.options_label.setText(tr('上方模型和语言是新添加文件的默认值；每行可单独修改模型、自动调整响度、降噪和转录后翻译。目标：{0} · 翻译总开关：').format(settings["target_language"])+(tr('开启') if settings.get('translate') else tr('关闭')))
        self.pause_button.setText(tr('继续队列') if self.queue.paused else tr('暂停队列'))
        self.cancel_button.setEnabled(bool(self.queue.active) and not self.window.closing)
        self.selection_changed()

    def selection_changed(self):
        job=self.queue.find(self.selected())
        self.retry_button.setEnabled(bool(job and job['id']!=self.queue.active and job['status'] in FINISHED))
        self.remove_button.setEnabled(bool(job and job['id']!=self.queue.active))
        translation=job.get('translation_status','') if job else ''
        self.translate_cancel_button.setEnabled(bool(job and translation=='translating' and job.get('session')))
        self.translate_retry_button.setEnabled(bool(job and job.get('session') and job['status'] in FINISHED
            and translation!='translating' and self.window.settings.get('translate')))
        for button in (self.up_button,self.down_button):button.setEnabled(bool(job and job['status']=='queued'))
        has_session=bool(job and job.get('session') and self.window.history.session(job['session']))
        self.open_button.setEnabled(has_session)
        self.review_button.setEnabled(has_session)
        if not job:
            self.details.setText(tr('选择任务可查看响度、峰值、采样率和预处理结果。'));return
        def describe(options):
            model=options.get('asr_model','parakeet');language=options.get('source_language','auto')
            model_name=tr(next((name for name,ident in FILE_MODELS if ident==model),model))
            language_name=tr(next((name for ident,name,_ in LANGUAGES if ident==language),language))
            return (tr('模型：{0} · 语言：{1} · 自动调整响度：').format(model_name, language_name)
                +(tr('开') if options.get('normalize',True) else tr('关'))+tr(' · 降噪：')+(tr('开') if options.get('highpass',False) else tr('关')))
        lines=[job['name']+' · '+LABELS.get(job['status'],'')]
        if job['status'] in ACTIVE:lines.append(tr('本次转录使用：')+describe(option_snapshot(job['options'])))
        else:
            lines.append(tr('当前选择：')+describe(option_snapshot(job['options'])))
            applied=job.get('applied')
            if applied:
                if self.queue.option_drift_for(job):
                    lines.append(tr('上次转录实际使用：')+describe(applied)+tr('。当前选择将在重试转录后生效。'))
                else:lines.append(tr('上次转录实际使用：')+describe(applied))
        if job.get('translation_status'):
            translation_label={'translating':tr('进行中'),'completed':tr('完成'),'failed':tr('失败'),
                'cancelled':tr('已取消'),'disabled':tr('已关闭')}.get(job.get('translation_status'),str(job.get('translation_status')))
            lines.append(tr('批量翻译：')+translation_label+
                (tr(' · {0}/{1} 批').format(job.get("translation_done",0), job.get("translation_total",0)) if job.get('translation_total') else ''))
        if job.get('translation_flags'):lines.append(tr('数量/单位/否定待核标记：{0} 处').format(job["translation_flags"]))
        if job.get('translation_error'):lines.append(tr(job['translation_error']))
        stats=job.get('analysis')
        if stats:
            def db(value,suffix):return tr('无法测量') if value is None else f'{value:.1f} {suffix}'
            lines.append(tr('{0:.1f} 秒 · {1} Hz · {2} 声道 · {3}').format(stats["duration"], stats["sample_rate"], stats["channels"], stats["codec"]))
            adjustment=tr('动态语音增强 · 目标约 −16 LUFS') if stats.get('speech_enhancement') else tr('增益 {0:+.1f} dB').format(stats["gain_db"])
            lines.append(tr('响度 ')+db(stats['lufs'],'LUFS')+tr(' · 真峰值 ')+db(stats['true_peak'],'dBTP')+' · RMS '+db(stats['rms_db'],'dBFS')+' · '+adjustment+tr(' → 16 kHz 单声道'))
            lines+=stats.get('warnings',[])
        if job.get('error'):lines.append(tr(job['error']))
        self.details.setText('\n'.join(lines))

    def cancel_translation(self):
        job=self.queue.find(self.selected())
        if job and job.get('session'):self.window.cancel_file_translation(job['session'])

    def retry_translation(self):
        job=self.queue.find(self.selected())
        if job and job.get('session'):
            self.window.start_file_translation(job['session'],retry_failed=True);self.refresh()

    def open_review(self):
        job=self.queue.find(self.selected())
        if job and job.get('session'):self.window.open_file_review(job['session'])

    def open_result(self):
        job=self.queue.find(self.selected())
        if job and job.get('session'):
            self.window.restore_from_tray();self.window.select_session_id(job['session']);self.hide()
