"""Parakeet native desktop subtitle workspace."""
from i18n import tr,apply_saved_language,current_language
apply_saved_language()
import os
os.environ.setdefault('OPENBLAS_NUM_THREADS','1')
os.environ.setdefault('OMP_NUM_THREADS','1')
os.environ.setdefault('OMP_WAIT_POLICY','PASSIVE')
import html
import json
import queue
import subprocess
import sys
import uuid
from pathlib import Path
from PySide6.QtCore import Qt,QTimer,QDateTime,QTimeZone,QLockFile,QEvent,QSize,Signal
from PySide6.QtGui import QFont,QKeySequence,QShortcut,QTextCursor,QTextBlockFormat,QTextCharFormat,QColor
from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import (QApplication,QMainWindow,QWidget,QFrame,QLabel,QPushButton,QToolButton,
    QVBoxLayout,QHBoxLayout,QComboBox,QLineEdit,QListWidget,QListWidgetItem,QTextBrowser,
    QProgressBar,QSplitter,QMenu,QFileDialog,QMessageBox,QInputDialog,QSizePolicy,QCheckBox)
from storage import DATA,History,load_settings,save_settings,export_session,cue_time
from resegmentation import merge_groups
from resegment_dialog import ResegmentDialog
from translation import Translator,get_key,validate_profile,reasoning_capability
from file_batch_translation import FileBatchTranslator,plan_batches,job_from_record
from file_review_dialog import FileReviewDialog
from audio_worker import AudioWorker
from settings_dialog import SettingsDialog
from desktop_captions import DesktopCaptions
from desktop_caption_config import normalize_desktop_captions
from switch_button import SwitchButton
from audio_sources import source_label
from history_row import HistoryRow
from workspace_header import WorkspaceHeader
from languages import ASR_MODELS,TARGETS,source_languages,source_language_for_model,label as language_label
from app_paths import RESOURCE_DIR
from caption_visibility import caption_visibility,visible_caption_pair
from tray_controller import TrayController
from file_queue import FileQueue,LABELS as FILE_LABELS
from progressive_captions import DraftCaptions
from caption_view import CaptionView,row_identity
from PySide6.QtGui import QIcon
from export_dialog import ExportDialog
from search_dialog import SearchDialog

from theme import STYLE,apply_theme,normalize_colors,effective_colors,normalize_theme
from system_theme import SystemTheme
from typography import normalize_typography,make_font


def local_date(value, pattern=tr('MM月dd日  HH:mm')):
    date=QDateTime.fromString(value,Qt.DateFormat.ISODateWithMs)
    return date.toTimeZone(QTimeZone.systemTimeZone()).toString(pattern)


class Window(QMainWindow):
    exited=Signal()

    def __init__(self,autostart=False,start_workers=True):
        super().__init__()
        self.setWindowTitle(tr('实时字幕'))
        self.setWindowIcon(QIcon(str(RESOURCE_DIR/'assets'/'app.ico')))
        self.resize(1220,830)
        self.setMinimumSize(860,620)
        self.settings=load_settings()
        self.system_theme=SystemTheme(self)
        self.system_theme.changed.connect(self.on_system_theme)
        self.colors=effective_colors(self.settings.get('colors'),self.settings.get('theme'),self.system_theme.dark)
        self.appearance={key:self.settings[key] for key in ('typography','english_size','chinese_size')}
        self.history=History(recover=True)
        self.current_session=self.view_session=None
        self.capturing=self.closing=self.ready=False
        self._exit_requested=self._closed=self._in_tray=self._tray_dialog_hidden=self._was_maximized=False
        self._tray_hidden_dialogs=[]
        self.tray=None
        self.file_queue=FileQueue(self)
        self.file_dialog=None;self._tray_file_hidden=False
        self.export_dialog=None;self.search_dialog=None
        self._jump=None;self._window_at_tail=True
        self.file_queue.dispatch.connect(self.begin_file)
        self.file_queue.changed.connect(self.on_file_queue_changed)
        self.file_queue.error.connect(self.notify)
        self.active_source=None
        self.downloading=False
        self.translation_available=None;self.translation_error=''
        self.autostart=autostart
        self.active_jobs=set()
        self.stale_translation_jobs=set()
        self.translation_sessions={}
        self.drafts=DraftCaptions()
        self.history_rows={}
        self.history_menu_sid=None
        self.source_choices={self.settings['audio_source']['kind']:dict(self.settings['audio_source'])}
        self.session_limit=self.row_limit=100
        self._sessions_refresh_timer=QTimer(self)
        self._sessions_refresh_timer.setSingleShot(True)
        self._sessions_refresh_timer.setInterval(300)
        self._sessions_refresh_timer.timeout.connect(self.refresh_sessions)
        self.render_pending=False
        self._render_timer=QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(100)
        self._render_timer.timeout.connect(self.render_now)
        self.workbench_dirty=False
        self.last_settings_page=1
        self._partial_key=self._empty_key=None
        self._notice_style=self._warning_style=self._partial_style=None
        self._caption_session=None
        self._listening_hint=False
        self.dialog=None
        self.desktop=DesktopCaptions(self.settings.get('desktop_captions'))
        self.desktop.position_changed.connect(self.desktop_position_changed)
        self.desktop.enabled_requested.connect(lambda enabled:self.change_desktop(enabled=enabled))
        self.desktop.locked_requested.connect(lambda locked:self.change_desktop(locked=locked))
        self.desktop.settings_requested.connect(lambda:self.open_settings(page='desktop'))
        self.last_partial=''
        self.worker=AudioWorker(self.settings) if start_workers else None
        self.translator=Translator()
        self.translator.result.connect(self.on_translation)
        self.translator.start()
        self.file_batches=FileBatchTranslator(self)
        self.file_batches.batch_done.connect(self.on_file_batch_done)
        self.file_batches.batch_failed.connect(self.on_file_batch_failed)
        self.file_batches.start()
        self.batch_active_runs={}
        self.batch_contexts={}
        self.review_requests={}
        self.review_dialogs={}
        self.build_ui()
        self.start_command_server()
        self.tray=TrayController(self)
        self.refresh_sessions()
        self.apply_display()
        if self.worker:
            self.worker.event.connect(self.on_event)
            self.worker.start()
        else:
            self.on_event('ready',{})
        # Resume only unfinished file batches; completed batches stay untouched.
        QTimer.singleShot(1500,self.resume_file_batch_translations)

    def profile(self):
        profiles=self.settings.get('profiles') or []
        return next((p for p in profiles if p.get('id')==self.settings.get('selected_profile')),profiles[0])

    def build_ui(self):
        root=QWidget()
        self.setCentralWidget(root)
        outer=QHBoxLayout(root)
        outer.setContentsMargins(0,0,0,0)
        split=QSplitter(Qt.Orientation.Horizontal)
        outer.addWidget(split)
        sidebar=QFrame()
        sidebar.setObjectName('sidebar')
        sidebar.setMinimumWidth(220)
        sidebar.setMaximumWidth(360)
        self.sidebar_frame=sidebar
        side=QVBoxLayout(sidebar)
        self.sidebar_layout=side
        side.setContentsMargins(18,12,18,8)
        side.setSpacing(15)
        self.new_button=QPushButton(tr('＋  新建字幕'))
        self.new_button.clicked.connect(self.new_session_view)
        side.addWidget(self.new_button)
        self.files_button=QPushButton(tr('音频文件 · 队列'))
        self.files_button.setToolTip(tr('添加本地音频、查看预处理和 NPU 转录进度'))
        self.files_button.clicked.connect(self.open_files)
        side.addWidget(self.files_button)
        label_row=QHBoxLayout();label_row.setContentsMargins(0,0,0,0);label_row.setSpacing(6)
        label=QLabel(tr('历史记录'))
        label.setObjectName('eyebrow')
        self.sidebar_collapse=QPushButton(tr('◀  收起'))
        self.sidebar_collapse.setObjectName('quietButton')
        self.sidebar_collapse.setToolTip(tr('隐藏左侧历史列表，把宽度留给字幕 · Ctrl+B'))
        self.sidebar_collapse.clicked.connect(lambda:self.set_sidebar_visible(False))
        label_row.addWidget(label);label_row.addStretch(1);label_row.addWidget(self.sidebar_collapse)
        side.addLayout(label_row)
        self.search=QLineEdit()
        self.search.setPlaceholderText(tr('搜索标题、中英文…'))
        self.search.setClearButtonEnabled(True)
        self.search_timer=QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.setInterval(220)
        self.search_timer.timeout.connect(self.refresh_sessions)
        self.search.textChanged.connect(lambda:self.search_timer.start())
        side.addWidget(self.search)
        self.search_all_button=QPushButton(tr('全文搜索字幕'))
        self.search_all_button.setObjectName('quietButton')
        self.search_all_button.setToolTip(tr('在全部已保存记录的原文和译文中搜索 · Ctrl+F'))
        self.search_all_button.clicked.connect(self.open_search)
        side.addWidget(self.search_all_button)
        self.sessions=QListWidget()
        self.sessions.setObjectName('historyList')
        self.sessions.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sessions.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.sessions.itemClicked.connect(self.select_session)
        self.sessions.itemSelectionChanged.connect(self.sync_history_selection)
        self.history_menu=QMenu(self)
        self.history_rename=self.history_menu.addAction(tr('重命名'))
        self.history_review=self.history_menu.addAction(tr('核对疑似译文'))
        self.history_review.triggered.connect(lambda:self.open_file_review(self.history_menu_sid))
        self.history_delete=self.history_menu.addAction(tr('删除'))
        self.history_rename.triggered.connect(lambda:self.rename_session(self.history_menu_sid))
        self.history_delete.triggered.connect(lambda:self.delete_session(self.history_menu_sid))
        side.addWidget(self.sessions,1)
        self.more_sessions=QPushButton(tr('加载更多历史'))
        self.more_sessions.setObjectName('quietButton')
        self.more_sessions.clicked.connect(self.load_more_sessions)
        side.addWidget(self.more_sessions)
        self.retry_button=QPushButton(tr('重试 / 补译当前会话'))
        self.retry_button.setObjectName('quietButton')
        self.retry_button.clicked.connect(self.retry_current)
        side.addWidget(self.retry_button)
        self.resegment_button=QPushButton(tr('重新分句'))
        self.resegment_button.setObjectName('quietButton')
        self.resegment_button.setToolTip(tr('把被错误切开的相邻字幕合并为一句，并只重新翻译这些句子'))
        self.resegment_button.clicked.connect(self.open_resegment)
        side.addWidget(self.resegment_button)
        self.undo_resegment_button=QPushButton(tr('撤销重新分句'))
        self.undo_resegment_button.setObjectName('quietButton')
        self.undo_resegment_button.setToolTip(tr('恢复最近一次重新分句之前的原始分段和译文'))
        self.undo_resegment_button.clicked.connect(self.undo_resegment)
        side.addWidget(self.undo_resegment_button)
        split.addWidget(sidebar)
        content=QWidget()
        main=QVBoxLayout(content)
        self.main_layout=main
        main.setContentsMargins(32,8,32,6)
        main.setSpacing(8)
        title_group=QWidget()
        title_column=QVBoxLayout(title_group)
        title_column.setContentsMargins(0,0,0,0);title_column.setSpacing(2)
        self.sidebar_restore=QPushButton(tr('▶  显示历史列表'))
        self.sidebar_restore.setObjectName('quietButton')
        self.sidebar_restore.setToolTip(tr('显示左侧历史列表 · Ctrl+B'))
        self.sidebar_restore.clicked.connect(lambda:self.set_sidebar_visible(True))
        self.sidebar_restore.hide()
        self.state=QLabel(tr('正在准备 NPU…'))
        self.state.setObjectName('eyebrow')
        self.state.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Preferred)
        title_column.addWidget(self.sidebar_restore,0,Qt.AlignmentFlag.AlignLeft)
        self.asr_selection=QWidget();self.asr_selection.setObjectName('liveAsrSelection')
        selection_layout=QHBoxLayout(self.asr_selection)
        selection_layout.setContentsMargins(0,0,0,0);selection_layout.setSpacing(8)
        self.live_model=QComboBox();self.live_language=QComboBox()
        for name,model in ASR_MODELS:self.live_model.addItem(name.split(' · ')[0],model)
        self.model_caption=self.language_caption=None
        for text,field,chars in ((tr('实时模型'),self.live_model,12),(tr('转录语言'),self.live_language,6)):
            column=QVBoxLayout();column.setSpacing(2)
            caption=QLabel(text);caption.setObjectName('muted');caption.setBuddy(field)
            field.setAccessibleName(text);field.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            field.setMinimumContentsLength(chars)
            field.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            column.addWidget(caption);column.addWidget(field);selection_layout.addLayout(column)
            if field is self.live_model:self.model_caption=caption
            else:self.language_caption=caption
        self.live_model.setToolTip(tr('实时收音使用的模型；选择后自动保存，下次开始收音生效。文件队列有独立模型。'))
        self.live_language.setToolTip(tr('实时收音的源语言；随模型更新可选项。Parakeet v3 仅自动识别，Qwen/Mega 可强制指定语言。翻译目标语言在下方选择。'))
        self.live_model.activated.connect(self.change_live_model)
        self.live_language.activated.connect(self.change_live_language)
        self.sync_live_asr_controls()
        controls_widget=QWidget();controls_widget.setObjectName('headerControls')
        controls=QHBoxLayout(controls_widget)
        controls.setContentsMargins(0,0,0,0);controls.setSpacing(6)
        self.badge=QLabel(tr('NPU 加载中'))
        self.badge.setObjectName('badge')
        self.badge.setFixedHeight(28)
        self.actions_layout=controls
        self.source_summary=QToolButton()
        self.source_summary.setObjectName('sourceButton')
        self.source_summary.setAccessibleName(tr('选择音频来源'))
        self.source_summary.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.source_menu=QMenu(self.source_summary)
        self.source_menu.aboutToShow.connect(self.populate_source_menu)
        self.source_summary.setMenu(self.source_menu)
        controls.addWidget(self.source_summary)
        controls.addStretch(1)
        self.desktop_button=SwitchButton(tr('桌面字幕'))
        self.desktop_button.setAccessibleName(tr('桌面字幕显示开关'))
        self.desktop_button.setToolTip(tr('仅显示或隐藏桌面字幕 · Ctrl+Shift+D；外观与位置在设置 → 桌面字幕'))
        self.desktop_button.toggled.connect(lambda enabled:self.change_desktop(enabled=enabled))
        controls.addWidget(self.desktop_button)
        self.export_button=QToolButton()
        self.export_button.setText(tr('导出  ↗'))
        self.export_button.setToolTip(tr('导出当前记录或批量导出多条历史记录；Ctrl+E 快速导出当前记录'))
        self.export_button.clicked.connect(self.open_export)
        controls.addWidget(self.export_button)
        self.settings_button=QToolButton()
        self.settings_button.setText(tr('设置'))
        self.settings_button.setToolTip(tr('打开设置 · Ctrl+,'))
        self.settings_button.clicked.connect(self.open_settings)
        controls.addWidget(self.settings_button)
        self.translation_controls=QWidget()
        translation_layout=QHBoxLayout(self.translation_controls)
        translation_layout.setContentsMargins(0,0,0,0);translation_layout.setSpacing(8)
        self.translate_button=SwitchButton(tr('翻译'))
        self.translate_button.setAccessibleName(tr('开启或关闭翻译'))
        self.translate_button.setToolTip(tr('控制云端翻译请求，不影响本地转录；关闭时保留已有译文。'))
        translation_layout.addWidget(self.translate_button)
        self.translation_target=QComboBox();self.translation_target.setEditable(True)
        self.translation_target.setAccessibleName(tr('翻译目标语言'))
        for value,label in TARGETS:self.translation_target.addItem(tr(label),value)
        self.translation_target.setMinimumWidth(100);self.translation_target.setMaximumWidth(150)
        self.translation_target.setToolTip(tr('选择或输入目标语言；保存后用于新请求，已完成译文不会自动重译。'))
        translation_layout.addWidget(self.translation_target)
        self.sync_translation_controls()
        self.translate_button.toggled.connect(self.change_translation_controls)
        self.translation_target.activated.connect(self.change_translation_controls)
        self.translation_target.lineEdit().editingFinished.connect(self.change_translation_controls)
        status_widget=QWidget()
        top=QHBoxLayout(status_widget);top.setContentsMargins(0,0,0,0);top.setSpacing(8)
        self.segment_count=QLabel('')
        self.segment_count.setObjectName('muted')
        self.start=QPushButton(tr('开始收音'))
        self.start.setObjectName('primary')
        self.start.setMinimumWidth(112)
        self.start.setEnabled(False)
        self.start.clicked.connect(self.toggle)
        top.addWidget(self.start)
        self._header_compact=False
        self.header=WorkspaceHeader(title_group,controls_widget,status_widget,selection=self.asr_selection,
            translation=self.translation_controls,configure=self.configure_header)
        if getattr(self,'_pending_header_style',''):self.header.setStyleSheet(self._pending_header_style)
        main.addWidget(self.header)
        self.meter=QProgressBar()
        self.meter.setRange(0,100)
        self.meter.setValue(0)
        self.meter.setTextVisible(False)
        self.meter.setFixedHeight(3)
        main.addWidget(self.meter)
        self.more_rows=QPushButton(tr('显示更早的字幕'))
        self.more_rows.setObjectName('quietButton')
        self.more_rows.clicked.connect(self.load_more_rows)
        self.more_rows.hide()
        main.addWidget(self.more_rows,0,Qt.AlignmentFlag.AlignLeft)
        self.browser=CaptionView()
        self.browser.setOpenExternalLinks(False)
        self.browser.followChanged.connect(self.on_caption_follow_changed)
        self.browser.verticalScrollBar().valueChanged.connect(self.on_caption_scrolled)
        self._loading_older=False
        # The two visibility toggles float over the caption area's top corner.
        self.visibility_overlay=QWidget(self.browser);self.visibility_overlay.setObjectName('captionVisibility')
        overlay_row=QHBoxLayout(self.visibility_overlay)
        overlay_row.setContentsMargins(8,4,8,0);overlay_row.setSpacing(14)
        self.collapse_button=QPushButton(tr('折叠'))
        self.collapse_button.setObjectName('quietButton')
        self.collapse_button.setToolTip(tr('折叠或展开顶部控制栏'))
        self.collapse_button.clicked.connect(self.toggle_header)
        overlay_row.addWidget(self.collapse_button)
        self.hide_source=QCheckBox(tr('不显示原文'));self.hide_translation=QCheckBox(tr('不显示译文'))
        for control in (self.hide_source,self.hide_translation):
            control.setToolTip(tr('同时控制主页历史字幕和桌面字幕；缺少译文时自动保留原文。'))
            control.toggled.connect(self.change_caption_visibility);overlay_row.addWidget(control)
        self.sync_caption_visibility()
        self.browser.installEventFilter(self)
        self.place_visibility_overlay()
        main.addWidget(self.browser,1)
        bottom=QWidget()
        bottom_layout=QVBoxLayout(bottom)
        bottom_layout.setContentsMargins(0,0,0,0);bottom_layout.setSpacing(4)
        preview=QFrame()
        preview.setObjectName('preview')
        self.preview_frame=preview
        preview_layout=QVBoxLayout(preview)
        self.preview_layout=preview_layout
        preview_layout.setContentsMargins(12,6,12,6)
        caption=QLabel(tr('实时预览'))
        caption.setObjectName('eyebrow')
        preview_layout.addWidget(caption)
        self.partial=QTextBrowser()
        self.partial.setPlainText(tr('点击开始收音。'))
        self.partial.setFrameShape(QFrame.Shape.NoFrame)
        self.partial.document().setDocumentMargin(0)
        self.partial.setMinimumHeight(32)
        self.partial.setMaximumHeight(240)
        preview_layout.addWidget(self.partial)
        bottom_layout.addWidget(preview)
        self.footer=QFrame();self.footer.setObjectName('workspaceFooter')
        footer=QHBoxLayout(self.footer);footer.setContentsMargins(0,0,0,0);footer.setSpacing(8)
        footer.addWidget(self.state)
        self.provider_label=QLabel()
        self.provider_label.setObjectName('muted')
        self.provider_label.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        footer.addWidget(self.provider_label,1)
        self.notice=QLabel('')
        self.notice.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        self.notice.hide();footer.addWidget(self.notice,1)
        self.notice_timer=QTimer(self);self.notice_timer.setSingleShot(True)
        self.notice_timer.timeout.connect(self.clear_notice)
        self.diagnostics=QLabel('')
        self.diagnostics.setObjectName('muted')
        footer.addWidget(self.diagnostics)
        footer.addWidget(self.segment_count)
        self.subtitle=QLabel(tr('本地 NPU 转录，云端多语言翻译'))
        self.subtitle.setObjectName('muted')
        self.subtitle.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        footer.addWidget(self.subtitle)
        self.translation_warning=QLabel(tr('翻译 API 不可用'))
        self.translation_warning.setObjectName('translationWarning')
        self.translation_warning.setAlignment(Qt.AlignmentFlag.AlignRight|Qt.AlignmentFlag.AlignVCenter)
        self.translation_warning.hide();footer.addWidget(self.translation_warning)
        bottom_layout.addWidget(self.footer)
        main.addWidget(bottom)
        split.addWidget(content)
        split.setStretchFactor(0,0)
        split.setStretchFactor(1,1)
        split.setSizes([255,965])
        QShortcut(QKeySequence('Ctrl+B'),self,self.toggle_sidebar)
        QShortcut(QKeySequence('Ctrl+E'),self,self.export_current)
        QShortcut(QKeySequence('Ctrl+F'),self,self.open_search)
        QShortcut(QKeySequence('Ctrl+,'),self,self.open_settings)
        QShortcut(QKeySequence('Ctrl+Shift+D'),self,lambda:self.change_desktop(enabled=not self.desktop.options['enabled']))
        QShortcut(QKeySequence('Ctrl+Shift+L'),self,lambda:self.change_desktop(locked=not self.desktop.options['locked']))
        self.sync_desktop_controls()
        self.refresh_source_summary()
        self.refresh_provider()
        self.render_now()

    def notify(self,text):
        self.notice.setText(text)
        self.notice.setToolTip(text)
        self.provider_label.hide();self.notice.show();self.notice_timer.start(6000)

    def clear_notice(self):
        self.notice.hide();self.provider_label.show()

    def apply_display(self):
        self.appearance={key:self.settings[key] for key in ('typography','english_size','chinese_size')}
        self.sync_caption_visibility()
        self.refresh_source_summary()
        self.desktop.configure(self.settings.get('desktop_captions'))
        self.sync_desktop_controls()
        self.apply_colors(effective_colors(self.settings.get('colors'),self.settings.get('theme'),self.system_theme.dark))
        topmost=bool(self.settings['topmost'])
        if bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)!=topmost:
            visible=self.isVisible()
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint,topmost)
            if visible:self.show()
        self.setWindowOpacity(self.settings['opacity']/100)

    def sync_caption_visibility(self):
        for control,visible in zip((self.hide_source,self.hide_translation),caption_visibility(self.settings)):
            control.blockSignals(True);control.setChecked(not visible);control.blockSignals(False)

    def change_caption_visibility(self,*_):
        old=caption_visibility(self.settings)
        self.settings.update(show_source=not self.hide_source.isChecked(),show_translation=not self.hide_translation.isChecked())
        try:save_settings(self.settings)
        except OSError:
            self.settings.update(zip(('show_source','show_translation'),old));self.sync_caption_visibility()
            self.notify(tr('字幕显示选项未能保存，请检查本机存储空间'));return
        # A settings dialog can remain open while the global controls change.
        if self.dialog:
            self.dialog.settings.update(show_source=self.settings['show_source'],show_translation=self.settings['show_translation'])
        self.render_now(force=True)

    def set_translation_status(self,available,detail=''):
        self.translation_available=available
        self.translation_error='' if available is not False else str(detail or tr('请检查翻译服务地址、模型、密钥或网络'))
        self.refresh_translation_warning()

    def refresh_translation_warning(self,rows=None):
        detail=self.translation_error
        if self.translation_available is None and rows and rows[-1]['status']=='failed':
            detail=tr(rows[-1].get('error') or '上次翻译未完成，可在左下角重试或补译')
        visible=bool(self.settings['translate'] and detail)
        self.translation_warning.setVisible(visible)
        self.translation_warning.setToolTip((detail+tr('；点击左下角重试或补译。')) if visible else '')

    def sync_desktop_controls(self):
        options=self.desktop.options
        for control,key in ((self.desktop_button,'enabled'),):
            control.blockSignals(True);control.setChecked(options[key]);control.blockSignals(False)
        self.sync_tray()

    def sync_tray(self):
        if self.tray:self.tray.refresh()

    def hide_to_tray(self):
        if self.closing or not self.tray or not self.tray.available:return False
        self._was_maximized=self.isMaximized()
        if self.dialog and self.dialog.isVisible():
            self._tray_dialog_hidden=True;self.dialog.hide()
        if self.file_dialog and self.file_dialog.isVisible():
            self._tray_file_hidden=True;self.file_dialog.hide()
        self._tray_hidden_dialogs=[]
        for auxiliary in [self.export_dialog,self.search_dialog,*self.review_dialogs.values()]:
            if auxiliary is not None and auxiliary.isVisible():
                self._tray_hidden_dialogs.append(auxiliary);auxiliary.hide()
        self._in_tray=True;self.hide();self.sync_tray()
        return True

    def restore_from_tray(self):
        if self.closing:return
        self._in_tray=False
        if self._was_maximized:self.showMaximized()
        else:self.showNormal()
        self.raise_();self.activateWindow()
        if self._tray_dialog_hidden and self.dialog:
            self._tray_dialog_hidden=False;self.dialog.show()
        if self._tray_file_hidden and self.file_dialog:
            self._tray_file_hidden=False;self.file_dialog.show()
        for auxiliary in self._tray_hidden_dialogs:
            try:auxiliary.show()
            except RuntimeError:pass
        self._tray_hidden_dialogs=[]
        if self.dialog and self.dialog.isVisible():
            self.dialog.raise_();self.dialog.activateWindow()
        elif self.workbench_dirty:self.render_now(force=True)

    def request_quit(self):
        self._exit_requested=True
        if self.dialog:
            job=self.dialog.save_job
            if job and job.isRunning():
                job.finished.connect(self.request_quit,Qt.ConnectionType.SingleShotConnection)
                return
            if job and self.dialog.result()==SettingsDialog.DialogCode.Accepted:return
            self.dialog.reject()
            # The settings exec() caller performs cleanup before closing us.
            return
        self.close()

    def _fit_header_button(self,button,extra=14):
        button.setFixedWidth(button.fontMetrics().horizontalAdvance(button.text())+extra)

    def configure_header(self,mode):
        compact=mode=='compact';self._header_compact=compact
        for caption in (self.model_caption,self.language_caption):
            if caption is not None:caption.setVisible(not compact)
        self.sidebar_restore.setText(tr('▶  显示历史列表') if not compact else tr('列表'))
        self.live_model.setMinimumContentsLength(4 if compact else 12)
        self.live_language.setMinimumContentsLength(4 if compact else 6)
        if compact:
            self.live_model.setFixedWidth(118);self.live_language.setFixedWidth(76)
            self.translation_target.setFixedWidth(86)
        else:
            for widget in (self.live_model,self.live_language):
                widget.setMinimumWidth(0);widget.setMaximumWidth(16777215)
            self.translation_target.setMinimumWidth(100);self.translation_target.setMaximumWidth(150)
        self.translate_button.set_compact(compact);self.desktop_button.set_compact(compact)
        self.start.setMinimumWidth(0 if compact else 112)
        self.export_button.setText(tr('导出') if compact else tr('导出  ↗'))
        if compact:
            self._fit_header_button(self.export_button)
            self._fit_header_button(self.settings_button)
            style=('QWidget#workspaceHeader QToolButton {padding:3px 6px;} '
                'QWidget#workspaceHeader QComboBox {padding:4px 6px;} '
                'QWidget#workspaceHeader QPushButton#primary {padding:4px 8px;}')
            margins=(16,6,16,6)
        else:
            for button in (self.export_button,self.settings_button):
                button.setMinimumWidth(0);button.setMaximumWidth(16777215)
            style='';margins=(32,8,32,6)
        header=getattr(self,'header',None)
        if header is not None:header.setStyleSheet(style)
        else:self._pending_header_style=style
        self.main_layout.setContentsMargins(*margins)
        self.refresh_source_summary()

    def refresh_source_summary(self):
        compact=getattr(self,'_header_compact',False)
        if self.file_queue.active:
            job=self.file_queue.find(self.file_queue.active)
            self.source_summary.setText(tr('本地文件') if compact else tr('音频来源：本地文件'))
            self.source_summary.setToolTip(job['name']+tr('；收音设备选择在文件任务结束后生效'))
            if compact:self._fit_header_button(self.source_summary,30)
            return
        self.source_choices[self.settings['audio_source']['kind']]=dict(self.settings['audio_source'])
        source=self.active_source if self.capturing and self.active_source else self.settings['audio_source']
        short=tr('桌面音频') if source['kind']=='desktop' else tr('麦克风')
        self.source_summary.setText(short if compact else tr('音频来源：')+short)
        if compact:self._fit_header_button(self.source_summary,30)
        detail=source_label(source)+tr('；点击切换麦克风或桌面音频，具体设备在设置 → 收音设置中选择')
        if self.capturing and source!=self.settings['audio_source']:detail+=tr('（新选择在下次收音生效）')
        self.source_summary.setToolTip(detail)

    def populate_source_menu(self):
        self.source_menu.clear()
        for kind,label in [('microphone',tr('麦克风')),('desktop',tr('桌面音频'))]:
            action=self.source_menu.addAction(label)
            action.setCheckable(True);action.setChecked(self.settings['audio_source']['kind']==kind)
            action.triggered.connect(lambda checked=False,k=kind:self.select_audio_source(k))
        self.source_menu.addSeparator()
        self.source_menu.addAction(tr('选择具体设备…')).triggered.connect(lambda:self.open_settings(page='audio'))

    def select_audio_source(self,kind):
        if kind not in ('microphone','desktop'):return
        old=dict(self.settings['audio_source'])
        source=dict(self.source_choices.get(kind,{'kind':kind,'device':''}))
        if source==old:return
        self.settings['audio_source']=source
        try:save_settings(self.settings)
        except OSError:
            self.settings['audio_source']=old;self.notify(tr('音频来源未能保存，请检查本机存储空间'));return
        self.refresh_source_summary()
        self.notify((tr('已选择')+source_label(source))+tr('；')+(tr('下次收音生效') if self.capturing else tr('点击开始收音即可使用')))

    def change_desktop(self,**changes):
        if self.closing:return
        if self.dialog:
            try:options=self.dialog.desktop_editor.values()
            except ValueError:options=dict(self.desktop.options)
            self.dialog.desktop_editor.set_values(dict(options,**changes),emit=True)
            return
        old=dict(self.settings['desktop_captions'])
        options=normalize_desktop_captions(dict(old,**changes))
        self.settings['desktop_captions']=options
        try:save_settings(self.settings)
        except OSError:
            self.settings['desktop_captions']=old;self.sync_desktop_controls()
            self.notify(tr('桌面字幕设置未能保存，请检查本机存储空间'));return
        self.desktop.configure(options)
        self.sync_desktop_controls()
        self.refresh_desktop()

    def desktop_position_changed(self,position):
        if self.dialog:
            self.dialog.desktop_editor.set_position(position)
        else:
            old=dict(self.settings['desktop_captions'])
            self.settings['desktop_captions'].update(position)
            try:save_settings(self.settings)
            except OSError:
                self.settings['desktop_captions']=old
                self.notify(tr('桌面字幕位置未能保存，请检查本机存储空间'))

    def preview_desktop(self,options):
        self.desktop.configure(options,preview=True)
        self.sync_desktop_controls()
        self.refresh_desktop()

    def refresh_desktop(self):
        if self.closing:return
        visibility=caption_visibility(self.settings)
        self.desktop.set_visibility(*visibility)
        if not self.desktop.options['enabled']:return
        sid=self.current_session if self.capturing else self.view_session
        rows=self.history.rows(sid,self.desktop.options['sentence_count']) if sid else []
        rows=self.drafts.rows(sid,rows)[-self.desktop.options['sentence_count']:]
        pairs=[]
        for row in rows:
            source,translation=visible_caption_pair(row['en'],row['zh'],*visibility,status=row.get('status'),
                show_pending_source=self.settings.get('show_pending_source') is True)
            if row.get('provisional'):
                if source:source+=' …'
                if translation:translation+=' …'
            pairs.append((source,translation))
        self.desktop.set_pairs(pairs)
        self.refresh_desktop_partial()

    def refresh_desktop_partial(self):
        if not self.closing:self.desktop.set_partial(self.last_partial,self.capturing)

    def on_system_theme(self,dark):
        if self.closing:return
        if self.dialog is not None:
            self.dialog.theme_editor.system_changed(dark)
        elif normalize_theme(self.settings.get('theme'))['follow_system']:
            self.apply_colors(effective_colors(self.settings.get('colors'),self.settings.get('theme'),dark),force=False)

    def apply_colors(self,colors,force=True):
        self.colors=normalize_colors(colors)
        t=normalize_typography(self.appearance.get('typography'))
        apply_theme(QApplication.instance(),self.colors,t)
        font=make_font(t,'ui',t['ui_size'])
        if self.browser.document().defaultFont()!=font:self.browser.document().setDefaultFont(font)
        if getattr(self,'_header_compact',False):
            self.main_layout.setContentsMargins(16,6,16,6)
        else:
            self.main_layout.setContentsMargins(t['content_margin'],min(12,t['content_margin']),t['content_margin'],6)
        self.main_layout.setSpacing(t['layout_gap'])
        self.sidebar_layout.setSpacing(max(4,t['layout_gap']-3))
        self.actions_layout.setSpacing(max(4,min(8,t['layout_gap']//2)))
        self.preview_layout.setSpacing(4)
        notice_style=f'color:{self.colors["success"]};padding:0;'
        if notice_style!=self._notice_style:
            self._notice_style=notice_style;self.notice.setStyleSheet(notice_style)
        warning_style=f'color:{self.colors["warning"]};padding:0;'
        if warning_style!=self._warning_style:
            self._warning_style=warning_style;self.translation_warning.setStyleSheet(warning_style)
        self.render_now(force=force)

    def preview_typography(self,appearance):
        self.appearance=dict(appearance)
        self.apply_colors(self.colors)

    def change_size(self,amount):
        old={field:self.settings[field] for field in ('english_size','chinese_size')}
        for field in ('english_size','chinese_size'):
            self.settings[field]=max(12,min(72,self.settings[field]+amount))
        try:save_settings(self.settings)
        except OSError:
            self.settings.update(old)
            self.notify(tr('字幕字号未能保存，请检查本机存储空间'));return
        self.apply_display()

    def refresh_provider(self):
        p=self.profile()
        model=self.settings.get('asr_model','parakeet')
        target=self.settings.get('target_language','简体中文')
        self.provider_label.setText(model+' → '+target+' · '+(tr('{0} · {1}').format(p["name"],p["model"] or tr('请填写模型')) if self.settings['translate'] else tr('翻译已关闭')))
        self.provider_label.setToolTip(self.provider_label.text())

    def sync_translation_controls(self):
        self.translate_button.blockSignals(True);self.translation_target.blockSignals(True)
        self.translate_button.setChecked(self.settings['translate'])
        target=self.settings.get('target_language','简体中文')
        index=self.translation_target.findData(target)
        if index>=0:self.translation_target.setCurrentIndex(index)
        else:self.translation_target.setEditText(target)
        self.translate_button.blockSignals(False);self.translation_target.blockSignals(False)

    def change_translation_controls(self,*_):
        index=self.translation_target.currentIndex()
        text=self.translation_target.currentText().strip()
        target=self.translation_target.currentData() if index>=0 and text==self.translation_target.itemText(index) else text
        if not target or len(target)>80:
            self.sync_translation_controls();self.notify(tr('请输入 1–80 个字符的目标语言'));return
        choice={'translate':self.translate_button.isChecked(),'target_language':target}
        if self.closing or all(self.settings.get(k)==v for k,v in choice.items()):return
        candidate=dict(self.settings,**choice)
        try:save_settings(candidate)
        except OSError:
            self.sync_translation_controls();self.notify(tr('翻译选项未能保存，请检查本机存储空间'));return
        self.apply_translation_settings(candidate)
        self.notify((tr('翻译已开启 · ')+target) if choice['translate'] else tr('翻译已关闭，已有译文保留'))

    def apply_translation_settings(self,candidate):
        self.interrupt_active_file_translations(disable=not candidate['translate'])
        self.settings=candidate
        self.drafts.entries.clear();self.set_translation_status(None)
        affected=set()
        for sid,ident,*_ in self.translator.cancel_queued():
            if sid.startswith('test:'):continue
            self.active_jobs.discard(ident)
            if str(ident).startswith('draft:'):continue
            self.history.update(ident,'queued' if self.settings['translate'] else 'disabled')
            affected.add(sid)
        self.stale_translation_jobs.update(self.active_jobs)
        for ident in self.active_jobs:
            row=self.history.segment(ident)
            if row:
                self.history.update(ident,'queued' if self.settings['translate'] else 'disabled')
                affected.add(row['session_id'])
        self.sync_translation_controls();self.refresh_provider()
        self.refresh_desktop();self.render()
        if self.current_session and self.history.queued(self.current_session):affected.add(self.current_session)
        for sid in affected:self.pump(sid)
        self.resume_file_batch_translations()
        if self.file_dialog:self.file_dialog.refresh()

    def sync_live_asr_controls(self):
        model=self.settings.get('asr_model','parakeet')
        language=source_language_for_model(model,self.settings.get('source_language','auto'))
        self.live_model.blockSignals(True);self.live_language.blockSignals(True)
        self.live_model.setCurrentIndex(self.live_model.findData(model))
        self.live_language.clear()
        for value,name,_ in source_languages(model):self.live_language.addItem(tr(name),value)
        self.live_language.setCurrentIndex(self.live_language.findData(language))
        self.live_model.blockSignals(False);self.live_language.blockSignals(False)

    def change_live_model(self,*_):
        self.set_live_asr(self.live_model.currentData(),self.settings.get('source_language','auto'))

    def change_live_language(self,*_):
        self.set_live_asr(self.settings.get('asr_model','parakeet'),self.live_language.currentData())

    def set_live_asr(self,model,language):
        if self.closing or model not in {value for _,value in ASR_MODELS}:return
        choice={'asr_model':model,'source_language':source_language_for_model(model,language)}
        if all(self.settings.get(key)==value for key,value in choice.items()):
            self.sync_live_asr_controls();return
        candidate=dict(self.settings,**choice)
        try:save_settings(candidate)
        except OSError:
            self.sync_live_asr_controls();self.notify(tr('模型与语言未能保存，请检查本机存储空间'));return
        self.settings.update(choice)
        self.sync_live_asr_controls();self.refresh_provider()
        name=next(name.split(' · ')[0] for name,value in ASR_MODELS if value==model)
        self.notify(name+' · '+tr(language_label(choice['source_language']))+tr('，下次开始收音时使用'))

    def new_session_view(self):
        if self.capturing or self.file_queue.active:
            self.view_session=self.current_session
            self.render()
            return
        self.current_session=self.view_session=None
        self.last_partial='';self._listening_hint=False
        self.sessions.clearSelection()
        self.update_partial()
        self.render()

    def refresh_sessions(self):
        records=self.history.sessions(self.search.text(),self.session_limit)
        ids=[record['id'] for record in records]
        old_ids=[self.sessions.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.sessions.count())]
        scroll=self.sessions.verticalScrollBar().value()
        self.sessions.blockSignals(True)
        if ids!=old_ids:
            self.history_menu.close()
            self.sessions.clear();self.history_rows={}
            for sid in ids:
                item=QListWidgetItem();item.setData(Qt.ItemDataRole.UserRole,sid)
                item.setSizeHint(QSize(0,68));self.sessions.addItem(item)
                row=HistoryRow(sid)
                row.activated.connect(self.select_session_id)
                row.menu_requested.connect(self.open_history_menu)
                self.sessions.setItemWidget(item,row);self.history_rows[sid]=(item,row)
        for record in records:
            item,row=self.history_rows[record['id']]
            if row.update_record(record['title'],tr('{0}  ·  {1} 段').format(local_date(record["created_at"]), record["count"])):
                item.setToolTip(record['title'])
                item.setData(Qt.ItemDataRole.AccessibleTextRole,record['title'])
                item.setSizeHint(QSize(0,max(68,row.sizeHint().height())))
            item.setSelected(record['id']==self.view_session)
        self.sessions.blockSignals(False)
        self.sync_history_selection()
        self.sessions.verticalScrollBar().setValue(scroll)
        self.more_sessions.setVisible(len(records)>=self.session_limit)
        self.retry_button.setEnabled(bool(self.view_session))

    def schedule_sessions_refresh(self):
        if not self._sessions_refresh_timer.isActive():
            self._sessions_refresh_timer.start()

    def on_caption_follow_changed(self,follow):
        if self.closing:return
        if follow and self._window_at_tail:
            if self.row_limit!=100:self.row_limit=100
            self.render()
        elif follow and not self._window_at_tail and self.view_session:
            visible=self.browser.visible_rows()
            seqs=[row.get('seq') for row in visible if row.get('seq') is not None]
            if seqs:
                later=[dict(r) for r in self.history.db.execute(
                    'SELECT * FROM segments WHERE session_id=? AND seq>? ORDER BY seq LIMIT 100',
                    (self.view_session,max(seqs)))]
                if later:
                    merged=visible+later
                    max_seq=self.history.db.execute(
                        'SELECT COALESCE(MAX(seq),0) FROM segments WHERE session_id=?',
                        (self.view_session,)).fetchone()[0]
                    self._window_at_tail=max(r['seq'] for r in later)>=max_seq
                    self.browser.set_captions(merged,self.colors,dict(self.settings,**self.appearance),reset=False,rebase=True)
                    return
            self._window_at_tail=True
            self.render()

    def sync_history_selection(self):
        for item,row in self.history_rows.values():row.set_selected(item.isSelected())

    def open_history_menu(self,sid,button):
        session=self.history.session(sid)
        if not session:return
        self.history_review.setVisible(session.get('kind')=='file')
        self.history_menu_sid=sid
        self.history_delete.setEnabled(not ((self.capturing or self.file_queue.active) and sid==self.current_session))
        self.history_menu.popup(button.mapToGlobal(button.rect().bottomRight()))

    def select_session_id(self,sid):
        entry=self.history_rows.get(sid)
        if entry:
            self.sessions.setCurrentItem(entry[0]);self.select_session(entry[0])
        elif sid and self.history.session(sid):
            self._jump=None;self.view_session=sid;self.row_limit=100;self._window_at_tail=True
            self.retry_button.setEnabled(True);self.render_now()

    def load_more_sessions(self):
        self.session_limit+=100
        self.refresh_sessions()

    def start_command_server(self):
        """Accept command line requests on a pipe only the current user can open."""
        from command_line import SOCKET_NAME
        self._command_buffers={}
        self.command_server=QLocalServer(self)
        self.command_server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        QLocalServer.removeServer(SOCKET_NAME)
        self.command_server.newConnection.connect(self.on_command_connection)
        self.command_server.listen(SOCKET_NAME)

    def on_command_connection(self):
        while self.command_server.hasPendingConnections():
            socket=self.command_server.nextPendingConnection()
            if socket is None:break
            socket.readyRead.connect(lambda s=socket:self.on_command_ready(s))
            socket.disconnected.connect(lambda s=socket:self._close_command_socket(s))
            # The request may already be buffered before readyRead is connected.
            self.on_command_ready(socket)

    def _close_command_socket(self,socket):
        self._command_buffers.pop(id(socket),None)
        socket.deleteLater()

    def on_command_ready(self,socket):
        raw=bytes(socket.readAll())
        if not raw:return
        buffer=self._command_buffers.get(id(socket),b'')+raw
        if len(buffer)>1048576:
            self._command_buffers.pop(id(socket),None);socket.abort();return
        if b'\n' not in buffer:
            self._command_buffers[id(socket)]=buffer;return
        self._command_buffers.pop(id(socket),None)
        try:
            line=buffer.split(b'\n',1)[0].decode('utf-8')
            request=json.loads(line)
            payload={'ok':True,'result':self.execute_command(request.get('command',''),request.get('args',[]))}
        except Exception as error:
            payload={'ok':False,'error':str(error)}
        socket.write((json.dumps(payload,ensure_ascii=False)+'\n').encode('utf-8'));socket.flush()

    def execute_command(self,command,args):
        """Handle one command line request; returns a JSON-serializable result."""
        if self.closing:raise RuntimeError(tr('程序正在退出'))
        from command_line import _job_summary
        from app_paths import VERSION
        if command=='state':
            active=self.file_queue.find(self.file_queue.active) if self.file_queue.active else None
            return {'version':VERSION,'capturing':self.capturing,'ready':self.ready,'downloading':self.downloading,
                'asr_model':self.settings.get('asr_model'),'source_language':self.settings.get('source_language'),
                'translate':self.settings.get('translate'),'target_language':self.settings.get('target_language'),
                'current_session':self.current_session,'view_session':self.view_session,
                'sidebar_visible':self.sidebar_frame.isVisible(),'reading_mode':self.reading_mode(),
                'desktop_captions':self.desktop.options.get('enabled'),
                'queue':{'paused':self.file_queue.paused,'active':self.file_queue.active,
                    'available':self.file_queue.available,
                    'jobs':[_job_summary(job) for job in self.file_queue.jobs]},
                'active_job':_job_summary(active) if active else None}
        if command=='capture':
            action=args[0] if args else ''
            if action not in ('start','stop'):raise ValueError(tr('用法：capture start|stop'))
            if self.file_queue.active:raise RuntimeError(tr('文件任务进行中，无法切换实时转录'))
            if not self.worker or not self.ready:raise RuntimeError(tr('NPU 尚未就绪'))
            if (action=='start')!=bool(self.capturing):self.toggle()
            return {'capturing':self.capturing}
        if command=='files':
            action=args[0] if args else ''
            if action=='add':
                paths=[str(Path(value).expanduser()) for value in args[1:]]
                if not paths:raise ValueError(tr('用法：files add <路径...>'))
                return {'added':self.file_queue.add(paths,self.settings)}
            if action=='cancel':self.cancel_file();return {'cancelled':True}
            if action=='pause':self.file_queue.pause(True);return {'paused':True}
            if action=='resume':self.file_queue.pause(False);return {'paused':False}
            if action=='retry':
                if len(args)<2:raise ValueError(tr('用法：files retry <任务ID>'))
                self.file_queue.retry(args[1]);return {'retried':args[1]}
            if action=='remove':
                if len(args)<2:raise ValueError(tr('用法：files remove <任务ID>'))
                self.file_queue.remove(args[1]);return {'removed':args[1]}
            if action=='clear':self.file_queue.clear_finished();return {'cleared':True}
            raise ValueError(tr('用法：files add|cancel|pause|resume|retry|remove|clear'))
        if command=='model':
            if not args:raise ValueError(tr('用法：model <模型ID>'))
            self.set_live_asr(args[0],self.settings.get('source_language','auto'))
            return {'asr_model':self.settings.get('asr_model'),'source_language':self.settings.get('source_language')}
        if command=='language':
            if not args:raise ValueError(tr('用法：language <语言ID>'))
            self.set_live_asr(self.settings.get('asr_model','parakeet'),args[0])
            return {'asr_model':self.settings.get('asr_model'),'source_language':self.settings.get('source_language')}
        if command=='file-model':
            if not args:raise ValueError(tr('用法：file-model <模型ID>'))
            self.file_queue.set_asr_options(args[0],self.file_queue.asr_options['source_language'])
            return dict(self.file_queue.asr_options)
        if command=='file-language':
            if not args:raise ValueError(tr('用法：file-language <语言ID>'))
            self.file_queue.set_asr_options(self.file_queue.asr_options['asr_model'],args[0])
            return dict(self.file_queue.asr_options)
        if command=='translate':
            if not args or args[0] not in ('on','off'):raise ValueError(tr('用法：translate on|off'))
            self.translate_button.setChecked(args[0]=='on')
            return {'translate':self.settings['translate']}
        if command=='target':
            if not args:raise ValueError(tr('用法：target <语言>'))
            index=self.translation_target.findData(args[0])
            if index<0:self.translation_target.setEditText(args[0])
            else:self.translation_target.setCurrentIndex(index)
            self.translation_target.activated.emit(self.translation_target.currentIndex())
            return {'target_language':self.settings.get('target_language')}
        if command=='session-open':
            if not args:raise ValueError(tr('用法：session open <会话ID>'))
            if not self.history.session(args[0]):raise ValueError(tr('历史记录不存在'))
            self.select_session_id(args[0])
            return {'view_session':self.view_session}
        if command=='sidebar':
            if not args or args[0] not in ('hide','show'):raise ValueError(tr('用法：sidebar hide|show'))
            self.set_sidebar_visible(args[0]=='show')
            return {'sidebar_visible':self.sidebar_frame.isVisible()}
        if command=='desktop':
            if not args or args[0] not in ('on','off'):raise ValueError(tr('用法：desktop on|off'))
            self.change_desktop(enabled=args[0]=='on')
            return {'desktop_captions':self.desktop.options.get('enabled')}
        if command=='session-export':
            if len(args)<2:raise ValueError(tr('用法：session export <会话ID> <文件>'))
            export_session(self.history,args[0],args[1])
            return {'exported':str(Path(args[1]).resolve())}
        if command=='quit':
            self.request_quit();return {'closing':True}
        raise ValueError(tr('未知命令：')+command)

    def set_state(self,text):
        """Ready needs no label; every other message sits in the footer."""
        self.state.setText(text)
        self.state.setVisible(text!=tr('准备就绪'))

    def restart_application(self):
        """Relaunch once the single-instance lock has been released."""
        if os.name=='nt':
            program=(f'"{sys.executable}"' if getattr(sys,'frozen',False)
                else f'"{sys.executable}" "{os.path.abspath(sys.argv[0])}"')
            subprocess.Popen(f'ping -n 4 127.0.0.1 >nul && start "" {program}',
                shell=True,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        else:
            cmd=[sys.executable] if getattr(sys,'frozen',False) else [sys.executable,os.path.abspath(sys.argv[0])]
            subprocess.Popen(cmd,start_new_session=True,stdin=subprocess.DEVNULL)
        self.request_quit()

    def set_sidebar_visible(self,visible):
        self.sidebar_frame.setVisible(bool(visible));self.sidebar_restore.setVisible(not visible)

    def toggle_sidebar(self):
        self.set_sidebar_visible(not self.sidebar_frame.isVisible())

    def reading_mode(self):
        """Live-capture chrome is hidden while a finished session is being read."""
        return bool(self.view_session) and self.session_settled(self.view_session) \
            and not self.capturing and not self.file_queue.active

    def apply_reading_mode(self):
        reading=self.reading_mode()
        if getattr(self,'_reading_mode',None)==reading:return
        self._reading_mode=reading
        # Model and language selection stays available in every mode.
        for widget in (self.source_summary,self.desktop_button,self.preview_frame,self.meter):
            widget.setVisible(not reading)
        if hasattr(self.header,'invalidate_thresholds'):self.header.invalidate_thresholds()
        else:self.header.layout_mode=None
        self.header.adapt()

    def session_settled(self,sid):
        """True when neither new captions nor pending translations can still arrive."""
        if not sid:return False
        session=self.history.session(sid)
        if not session or not session.get('ended_at'):return False
        if self.capturing and sid==self.current_session:return False
        if self.file_queue:
            job=self.file_queue.job_for_session(sid)
            if job and job['id']==self.file_queue.active:return False
        return not self.history.queued(sid,1)

    def toggle_header(self):
        visible=not self.header.isVisible()
        self.header.setVisible(visible)
        self.collapse_button.setText(tr('折叠') if visible else tr('展开'))

    def place_visibility_overlay(self):
        overlay=self.visibility_overlay
        overlay.adjustSize()
        overlay.move(max(0,self.browser.width()-overlay.width()-12),6)
        overlay.raise_()

    def eventFilter(self,watched,event):
        if watched is self.browser and event.type()==QEvent.Type.Resize:
            self.place_visibility_overlay()
        return super().eventFilter(watched,event)

    def on_caption_scrolled(self,value):
        """Prepend older rows while a paused reader approaches the top."""
        if self.closing or self._loading_older or self.browser.following or self.browser._dragging or not self.more_rows.isVisible():return
        bar=self.browser.verticalScrollBar()
        if value-bar.minimum()>max(400,int(self.browser.viewport().height()*1.5)):return
        self._loading_older=True
        try:self.load_more_rows()
        finally:self._loading_older=False

    def load_more_rows(self):
        sid=self.view_session
        if sid and not self.browser.following:
            visible=self.browser.visible_rows()
            seqs=[row.get('seq') for row in visible if row.get('seq') is not None]
            if seqs:
                older=self.history.rows_before(sid,min(seqs),300)
                if older:
                    combined=older+visible
                    all_seqs=[row['seq'] for row in combined if row.get('seq') is not None]
                    self.browser.request_rebase()
                    self.browser.set_captions(combined,self.colors,dict(self.settings,**self.appearance),
                        reset=False,rebase=True)
                    self._caption_session=sid
                    self.more_rows.setVisible(bool(all_seqs) and min(all_seqs)>1)
                    self.update_partial()
                    return
            self.more_rows.hide()
            return
        self.row_limit+=300
        self.browser.request_rebase()
        self.render()

    def select_session(self,item):
        self._jump=None
        self._window_at_tail=True
        self.view_session=item.data(Qt.ItemDataRole.UserRole)
        self.row_limit=100
        self.retry_button.setEnabled(True)
        self.render_now()

    def open_files(self):
        if self.closing:return
        if self._in_tray:self.restore_from_tray()
        if self.file_dialog is None:
            from file_queue_dialog import FileQueueDialog
            self.file_dialog=FileQueueDialog(self)
        self.file_dialog.show();self.file_dialog.raise_();self.file_dialog.activateWindow()

    def on_file_queue_changed(self):
        if self._closed:return
        waiting=sum(job['status']=='queued' for job in self.file_queue.jobs)
        total=waiting+int(bool(self.file_queue.active))
        translating=sum(job.get('translation_status')=='translating' for job in self.file_queue.jobs)
        label=tr('音频文件 · ')+(tr('{0} 项任务').format(total) if total else tr('队列'))+(tr(' · 翻译中 {0}').format(translating) if translating else '')
        if self.files_button.text()!=label:self.files_button.setText(label)
        self.sync_tray()

    def begin_file(self,job):
        if not self.worker or self.capturing or self.closing:
            self.file_queue.update(job['id'],'done',{'status':'interrupted','error':tr('NPU 工作线程当前不可用，可稍后重试')});return
        self.file_queue.set_available(False)
        try:
            sid=self.history.create_session(tr('文件 · ')+job['name'],self.profile(),kind='file')
        except Exception as error:
            self.file_queue.update(job['id'],'done',{'status':'failed','error':str(error) or tr('无法创建历史记录')})
            self.file_queue.set_available(self.ready and not self.capturing and not self.closing)
            return
        previous_session=self.current_session
        job['session']=sid;self.file_queue.save()
        self.current_session=sid
        if self.view_session is None or self.view_session==previous_session:
            self.view_session=sid;self._window_at_tail=True
        self.row_limit=100;self.last_partial=''
        self.start.setText(tr('取消文件转录'));self.start.setEnabled(True)
        self.new_button.setText(tr('返回文件字幕'));self.refresh_source_summary()
        self.set_state(tr('准备 NPU · ')+job['name']);self.badge.setText(tr('文件处理中'))
        self.worker.file_cancel.clear();self.worker.download_cancel.clear()
        self.worker.commands.put(('file',{'id':job['id'],'path':job['path'],'options':dict(job['options'])}))
        self.refresh_sessions();self.render();self.sync_tray()

    def cancel_file(self):
        if not self.worker or not self.file_queue.active:return
        self.worker.file_cancel.set();self.worker.download_cancel.set()
        self.start.setEnabled(False);self.set_state(tr('正在取消文件任务，等待当前 NPU 推理结束…'))
        self.sync_tray()

    def on_file_event(self,event):
        if self._closed:return
        ident,kind,value=event['id'],event['kind'],event['value']
        job=self.file_queue.find(ident)
        if not job or ident!=self.file_queue.active:return
        sid=job.get('session')
        if kind=='committed' and sid:
            metadata=dict(value,asr_model=job['options'].get('asr_model','parakeet'),
                target_language=self.settings.get('target_language','简体中文'))
            metadata.setdefault('source_language','English' if metadata['asr_model']=='parakeet' else job['options'].get('source_language','auto'))
            self.history.add(sid,value['text'],value.get('audio_start_ms',0),value.get('audio_end_ms',1000),
                'queued' if self.settings['translate'] and job['options'].get('translate',True) else 'disabled',value.get('uncertain',False),metadata)
            # File rows are translated only after the whole transcript exists.
            self.schedule_sessions_refresh();self.render()
        elif kind=='metrics':
            self.diagnostics.setText(tr('NPU {0:.0f} ms · 本地文件').format(value["infer_ms"]))
        elif kind=='progress':
            self.file_queue.update(ident,kind,value)
            if not self.closing and not self.worker.file_cancel.is_set():
                self.set_state(tr(FILE_LABELS.get(value['stage'],'处理中'))+tr(' · {0:.0f}% · ').format(value['percent'])+job['name'])
                self.meter.setValue(round(value['percent']))
                self.badge.setText(tr('NPU 识别中') if value['stage']=='transcribing' else tr('文件处理中'))
            self.update_partial()
        elif kind=='analysis':self.file_queue.update(ident,kind,value)
        elif kind=='done':
            self.history.finish(sid);self.file_queue.update(ident,kind,value)
            self.last_partial='';self.start.setText(tr('开始收音'));self.start.setEnabled(self.ready and not self.closing)
            self.new_button.setText(tr('＋  新建字幕'));self.meter.setValue(0);self.refresh_source_summary()
            if not self.closing:
                self.set_state(tr(FILE_LABELS.get(value['status'],'文件任务已结束'))+' · '+job['name'])
                self.state.setToolTip(tr(value.get('error','')))
                self.badge.setText(tr('NPU 就绪') if self.worker.engine_key else tr('需重新加载模型'))
                self.file_queue.set_available(self.ready and not self.capturing)
            if value['status']=='completed' and sid:
                if self.settings['translate'] and job['options'].get('translate',True):
                    self.start_file_translation(sid)
                else:
                    self.update_file_translation_job(sid,{'translation_status':'disabled',
                        'translation_error':tr('翻译已关闭，原文仍保留在历史中'),'translation_percent':0})
            self.refresh_sessions();self.render();self.sync_tray()

    def toggle(self):
        if not self.worker:return
        if self.file_queue.active:
            self.cancel_file();return
        if self.downloading:
            self.worker.download_cancel.set();self.autostart=False;self.start.setEnabled(False)
            self.set_state(tr('正在取消下载…'));return
        if self.capturing:
            self.worker.stop_capture.set()
            self.start.setEnabled(False)
            self.set_state(tr('正在处理末尾音频…'))
            return
        if not self.ready:return
        sid=uuid.uuid4().hex
        stamp=QDateTime.currentDateTimeUtc().toTimeZone(QTimeZone.systemTimeZone()).toString(tr('MM月dd日 HH:mm'))
        self.history.create_session(tr('字幕 · ')+stamp,self.profile(),sid)
        self.current_session=self.view_session=sid
        self.row_limit=100
        self.capturing=True
        self.file_queue.set_available(False)
        self.active_source=dict(self.settings['audio_source']);self.refresh_source_summary()
        self.last_partial=''
        self.new_button.setText(tr('返回实时字幕'))
        self.start.setText(tr('停止收音'))
        self.refresh_sessions()
        self.render()
        self.worker.commands.put(('start',{'audio_source':dict(self.settings['audio_source']),'quiet':self.settings['quiet'],
            'interval':self.settings['interval'],'segmentation':self.settings.get('segmentation','balanced'),
            'legacy_segmentation':self.settings.get('legacy_segmentation',False),
            'confirmation_wait':self.settings.get('confirmation_wait',3.),
            'final_delivery_enabled':self.settings.get('final_delivery_enabled',True),
            'final_delivery_wait':self.settings.get('final_delivery_wait',6.),
            'final_delivery_words':self.settings.get('final_delivery_words',35),
            'progressive_translation':self.settings.get('progressive_translation',True),
            'progressive_translation_limit':self.settings.get('progressive_translation_limit',2),
            'progressive_translation_interval':self.settings.get('progressive_translation_interval',1.),
            'asr_model':self.settings['asr_model'],'source_language':self.settings['source_language'],
            'feature_backend':self.settings.get('feature_backend','numpy'),
            'domain_bias':json.loads(json.dumps(self.settings.get('domain_bias',{})))}))

    def on_event(self,kind,value):
        if self._closed:return
        if kind=='file_event':
            self.on_file_event(value);return
        if kind=='download':
            self.downloading=True;self.start.setText(tr('取消下载'));self.start.setEnabled(True)
            total=max(1,value['total']);percent=min(100,int(value['completed']*100/total))
            verb=tr('校验') if value['stage'] in ('verify','verified') else tr('下载')
            self.set_state(f'{verb} {value["model"]} · {percent}%')
            self.state.setToolTip(value['file'])
            self.meter.setValue(percent)
            self.diagnostics.setText(tr('模型 {0:.1f} / {1:.1f} MB').format(value["completed"]/1048576, total/1048576))
        elif kind=='download_done':
            self.downloading=False;self.meter.setValue(0)
            self.start.setText(tr('取消文件转录') if self.file_queue.active else (tr('停止收音') if self.capturing else tr('开始收音')))
            self.start.setEnabled((self.ready or bool(self.file_queue.active)) and not self.closing)
            self.diagnostics.clear()
        elif kind=='download_cancelled':
            self.downloading=False;self.set_state(tr('下载已取消 · 下次可继续'));self.notify(str(value))
        elif kind=='status':
            self.set_state(value)
        elif kind=='ready':
            self.ready=True
            self.badge.setText(tr('NPU 就绪'))
            self.set_state(tr('准备就绪'))
            self.state.setToolTip('')
            self.update_partial()
            self.start.setEnabled(not self.closing)
            if isinstance(value,dict) and value.get('load_error'):
                self.set_state(tr('模型加载失败 · 可点击开始收音重试，或在设置中切换模型'))
                self.state.setToolTip(value['load_error'])
                self.notify(tr('完整原因见状态文字提示及本机 model-load-error.log（设置 → 存储与配置可打开目录）'))
                self.badge.setText(tr('需重新加载模型'))
                self.autostart=False
                if value.get('download_cancelled'):
                    self.set_state(tr('下载已取消 · 点击开始收音继续'));self.notify(value['load_error'])
            if self.autostart and not self.closing:
                self.autostart=False
                self.toggle()
            self.file_queue.set_available(bool(self.worker) and not self.capturing and not self.closing)
        elif kind=='listening':
            self.set_state(tr('●  正在收音'))
            self.state.setToolTip('')
            self.badge.setText(tr('NPU 识别中'))
            self._listening_hint=True
            self.update_partial()
        elif kind=='level':
            if not self._in_tray:self.meter.setValue(value)
        elif kind=='partial':
            self.last_partial=value['text']
            if value['text']:self._listening_hint=False
            self.update_partial()
            self.refresh_desktop_partial()
        elif kind=='provisional':
            self.offer_draft(value)
        elif kind=='committed':
            if not self.current_session:return
            ident=self.history.add(self.current_session,value['text'],value.get('audio_start_ms',0),value.get('audio_end_ms',1000),
                'queued' if self.settings['translate'] else 'disabled',value.get('uncertain',False),
                metadata=dict(value,target_language=self.settings.get('target_language','简体中文')))
            draft=self.drafts.link(self.current_session,value.get('sentence_id'),ident,value['text'])
            if draft:
                cancelled=self.translator.cancel_queued(segment=draft['id'])
                if cancelled:self.drafts.translated(draft['id'],'',False)
                if not self.settings['translate']:self.drafts.finish(ident)
            self.pump(self.current_session)
            self.schedule_sessions_refresh()
            self.render()
        elif kind=='metrics':
            level=(f' · {value["input_dbfs"]:.0f} → {value["output_dbfs"]:.0f} dBFS' if 'input_dbfs' in value else '')
            self.diagnostics.setText(tr('NPU {0:.0f} ms · 增益 {1:+.1f} dB').format(value["infer_ms"], value.get("gain_db",0))+level)
            self.diagnostics.setToolTip(self.diagnostics.text())
        elif kind=='stopped':
            self.capturing=False
            self.drafts.entries={k:r for k,r in self.drafts.entries.items() if k[0]!=self.current_session or r['final_id']}
            self.refresh_source_summary()
            self.history.finish(self.current_session)
            self.start.setEnabled(self.ready and not self.closing)
            self.start.setText(tr('开始收音'))
            self.new_button.setText(tr('＋  新建字幕'))
            self.meter.setValue(0)
            self.last_partial='';self._listening_hint=False
            if not self.state.text().startswith((tr('错误'),tr('下载已取消'))):self.set_state(tr('已停止'))
            self.badge.setText(tr('NPU 就绪') if not self.worker or self.worker.engine_key else tr('需重新加载模型'))
            self.refresh_sessions()
            self.render()
            self.file_queue.set_available(bool(self.worker) and self.ready and not self.closing)
        elif kind=='error':
            detail=str(value)
            summary=detail.splitlines()[0] if detail else tr('请检查收音与模型设置')
            self.set_state(tr('错误 · ')+summary[:85]+('…' if len(summary)>85 else ''))
            self.state.setToolTip(detail)
            self.notify(summary[:100]);self.notice.setToolTip(detail)
        if kind in ('ready','listening','stopped','error','download','download_done','download_cancelled'):self.sync_tray()

    def update_partial(self):
        if self._in_tray:
            self.workbench_dirty=True;return
        t=normalize_typography(self.appearance.get('typography'))
        if (self.capturing or self.file_queue.active) and self.view_session==self.current_session:
            text=self.last_partial or tr('正在聆听…')
            if self.file_queue.active:
                job=self.file_queue.find(self.file_queue.active)
                text=tr(FILE_LABELS.get(job['status'],'文件处理中'))+' · '+job['name']
            source,translation=caption_visibility(self.settings)
            if not source and not (translation and self.translation_available is False):text=tr('原文已隐藏。')
        elif self.capturing or self.file_queue.active:
            text=tr('正在查看历史。实时收音和自动保存仍在继续。')
        else:
            text=tr('已停止收音。') if self.view_session else (tr('准备就绪。点击开始收音。') if self.ready else tr('点击开始收音。'))
        key=(text,self.colors['preview_text'],tuple((k,v) for k,v in t.items() if k.startswith('preview_')))
        if key==self._partial_key:return
        self._partial_key=key
        if self.partial.height()!=t['preview_height']:
            self.partial.setFixedHeight(t['preview_height'])
        style=f'color:{self.colors["preview_text"]};font-size:{t["preview_size"]}px;'
        if style!=self._partial_style:
            self._partial_style=style;self.partial.setStyleSheet(style)
        self.partial.setUpdatesEnabled(False)
        cursor=QTextCursor(self.partial.document())
        cursor.beginEditBlock()
        try:
            self.partial.document().setDocumentMargin(0)
            cursor.select(QTextCursor.SelectionType.Document)
            block=QTextBlockFormat();block.setLineHeight(t['preview_line']*100,QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
            char=QTextCharFormat();char.setFont(make_font(t,'preview',t['preview_size']));char.setForeground(QColor(self.colors['preview_text']))
            cursor.setBlockFormat(block)
            cursor.setCharFormat(char)
            cursor.insertText(text,char)
        finally:
            cursor.endEditBlock()
            self.partial.setUpdatesEnabled(True)

    def offer_draft(self,value):
        if not self.capturing or not self.current_session or not self.settings.get('progressive_translation',True):return
        old=self.drafts.entries.get((self.current_session,value['sentence_id']))
        old_id=old['id'] if old else None
        if value.get('withdraw'):
            self.drafts.add(self.current_session,value)
            if old_id:self.translator.cancel_queued(segment=old_id)
            self.render();return
        # Display is independent of network availability. Optional translation
        # still never queues behind full sentences and never retries.
        allowed=(value.get('translate',True) and self.settings['translate'] and self.translation_available is not False
            and not self.active_jobs and self.translator.jobs.empty())
        if allowed:
            try:
                profile=dict(self.profile(),source_language=value.get('source_language','auto'),
                    target_language=self.settings.get('target_language','简体中文'),_provisional=True)
                validate_profile(profile);key=get_key(profile)
            except Exception:allowed=False
        if not allowed and not value.get('revisable'):return
        row=self.drafts.add(self.current_session,dict(value,translate=bool(allowed)))
        if not row:return
        if old_id and old_id!=row['id']:self.translator.cancel_queued(segment=old_id)
        if allowed:
            context=[r['en'] for r in self.history.rows(self.current_session,2)]
            try:self.translator.enqueue(self.current_session,row['id'],row.get('pending_text',row['en']),context,profile,key)
            except queue.Full:self.drafts.translated(row['id'],'',False)
        self.render()

    def pump(self,sid):
        if self.closing or not self.settings['translate']:return
        session=self.history.session(sid)
        if session and (session.get('kind')=='file' or self.history.batch_run(sid)):
            self.start_file_translation(sid)
            return
        queued=self.history.queued(sid,limit=32)
        if not queued:
            self.translation_sessions.pop(sid,None);return
        self.translation_sessions[sid]=None
        try:
            profile=dict(self.profile(),source_language=self.settings.get('source_language','auto'),target_language=self.settings.get('target_language','简体中文'))
            validate_profile(profile)
            key=get_key(profile)
        except Exception:
            # Fail all outstanding rows once, rather than leaving a long file stuck.
            self.history.fail_queued(sid,tr('翻译设置不完整，请在设置菜单填写服务地址、模型和密钥'))
            self.translation_sessions.pop(sid,None)
            self.set_translation_status(False,tr('翻译设置不完整，请检查服务地址、模型和密钥'))
            return
        for row in queued:
            if row['id'] in self.active_jobs:continue
            row_profile=dict(profile,source_language=row.get('source_language') or 'auto')
            try:self.translator.enqueue(sid,row['id'],row['en'],self.history.context(row['id']),row_profile,key)
            except queue.Full:break
            self.active_jobs.add(row['id'])
            self.history.update(row['id'],'pending')
            self.history.translation_source(row['id'],row_profile)

    def pump_waiting(self):
        # File ASR can finish many sessions faster than the network translator.
        # Keep all of them reachable after current_session advances to another file.
        for sid in list(self.translation_sessions):
            self.pump(sid)
            if self.translator.jobs.full():break

    def open_file_review(self,sid):
        if not sid:return
        dialog=self.review_dialogs.get(sid)
        if dialog is None:
            file_job=self.file_queue.job_for_session(sid) or {}
            dialog=FileReviewDialog(self,sid,file_job.get('path',''))
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            self.review_dialogs[sid]=dialog
            dialog.finished.connect(lambda _result:self.review_dialogs.pop(sid,None))
        dialog.show();dialog.raise_();dialog.activateWindow()

    def refresh_review_cues(self,sid):
        dialog=self.review_dialogs.get(sid)
        if dialog:dialog.refresh()

    def review_cue_saved(self,sid):
        count=self.history.batch_flag_count(sid)
        self.file_queue.translation_update(sid,{'translation_flags':count})
        self.refresh_review_cues(sid)
        self.render()

    def cancel_review_cue(self,sid,ident):
        for token,ctx in list(self.review_requests.items()):
            if (ctx['sid'],ctx['id'])==(sid,ident):
                self.review_requests.pop(token)
                self.file_batches.cancel_run(sid,token)

    def request_file_cue_translation(self,sid,ident):
        dialog=self.review_dialogs.get(sid)
        try:
            run=self.history.batch_run(sid);row=self.history.segment(ident)
            if not self.settings.get('translate'):raise ValueError(tr('请先在设置中启用翻译。'))
            if not row or row['session_id']!=sid or not run or run['status'] not in ('completed','failed'):
                raise ValueError(tr('整份文件翻译结束后才能重译选中的字幕。'))
            if any(ctx['sid']==sid and ctx['id']==ident for ctx in self.review_requests.values()):
                raise ValueError(tr('这一句已在重译队列里。'))
            source=row.get('source_language') or 'auto';target=run['target_language']
            profile=dict(self.profile(),source_language=source,target_language=target)
            validate_profile(profile)
            cap=reasoning_capability(profile)
            if cap.get('error'):raise ValueError(tr(cap['error']))
            domain=self.settings.get('domain_bias')
            rows=self.history.rows_around(sid,row['seq'])
            batch,=plan_batches(rows,profile,domain,source,target,cue_id=ident)
            token='review:'+uuid.uuid4().hex
            record=dict(batch,session_id=sid,run_id=token,claim=token,payload=batch['items'])
            job=job_from_record(record,rows,profile,get_key(profile),source,target,domain,history=self.history)
            if not self.file_batches.enqueue(job):raise ValueError(tr('翻译队列已满，请稍后再试。'))
            self.review_requests[token]={'id':ident,'sid':sid,'run':run['run_id'],'en':row['en'],'zh':row['zh']}
        except Exception as error:
            message=str(error) if isinstance(error,ValueError) else tr('无法创建单句翻译请求，请检查翻译服务设置。')
            self.notify(message)
            if dialog:dialog.status.setText(message)
            return False
        return True

    def finish_review_cue(self,result):
        token=result['run_id'];ctx=self.review_requests.pop(token,None)
        if not ctx:return
        sid=ctx['sid'];ident=ctx['id']
        if 'translations' in result:
            ok=self.history.apply_review_translation(sid,ident,result['translations'].get(ident,''),
                result.get('flags',[]),expected_source=ctx['en'],expected_translation=ctx['zh'],expected_run_id=ctx['run'])
            message=tr('已重译所选字幕。') if ok else tr('这句字幕已更新，已忽略旧的重译结果。')
            if ok:
                self.review_cue_saved(sid)
        else:message=tr(result.get('error') or '单句重译失败。')
        self.refresh_review_cues(sid)
        dialog=self.review_dialogs.get(sid)
        if dialog:dialog.status.setText(message)
        self.notify(message)

    def update_file_translation_job(self,sid,state):
        if not sid:return
        self.file_queue.translation_update(sid,state)
        self.refresh_review_cues(sid)
        if sid==self.current_session and not self.file_queue.active:
            job=self.file_queue.job_for_session(sid)
            name=job['name'] if job else ''
            status=state.get('translation_status')
            if status=='translating':
                done=state.get('translation_done',0);total=state.get('translation_total',0)
                self.set_state(tr('批量翻译中 · {0}/{1} 批 · ').format(done, total)+name)
            elif status=='completed':
                flags=state.get('translation_flags',0)
                self.set_state(tr('翻译完成')+ (tr(' · {0} 处译文待核').format(flags) if flags else '') +' · '+name)
            elif status=='failed':
                self.set_state(tr('转录完成 · 翻译失败 · ')+name)
            elif status=='cancelled':
                self.set_state(tr('转录完成 · 翻译已取消 · ')+name)
            elif status=='disabled':
                self.set_state(tr('转录完成 · 翻译已关闭 · ')+name)

    def _enqueue_file_batches(self,run_id):
        """Read the preceding translations after the previous batch is committed."""
        context=self.batch_contexts.get(run_id)
        if not context or context.get('claim'):return 0
        sid=context['sid'];queued=0
        while self.file_batches.jobs.qsize()<64:
            pending=self.history.pending_batches(sid,run_id,1)
            if not pending:break
            batch=pending[0]
            record=self.history.claim_batch(sid,run_id,batch['batch_id'])
            if not record:continue
            job=job_from_record(record,context['rows'],context['profile'],context['key'],
                context['source'],context['target'],context['domain'],history=self.history)
            if not job:
                failed=self.history.fail_batch(sid,run_id,batch['batch_id'],record['claim'],
                    tr('源字幕已变化，本批次未写入译文'))
                if failed.get('run_finished'):
                    self.batch_active_runs.pop(run_id,None);self.batch_contexts.pop(run_id,None)
                    break
                continue
            if not self.file_batches.enqueue(job):
                self.history.release_batch_claim(sid,run_id,batch['batch_id'],record['claim'])
                break
            queued+=1
            context['claim']=record['claim']
            break
        return queued

    def _fill_batch_queues(self):
        for run_id in list(self.batch_contexts):
            self._enqueue_file_batches(run_id)

    def start_file_translation(self,sid,retry_failed=False):
        """Plan or resume contextual batches for a finished transcript."""
        if self.closing or not sid or not self.settings.get('translate'):return False
        session=self.history.session(sid)
        if not session or not session.get('ended_at'):return False
        job=self.file_queue.job_for_session(sid)
        if not retry_failed and not self.history.batch_run(sid) and job and not job['options'].get('translate',True):return False
        rows=self.history.rows(sid)
        if not rows:return False
        target=self.settings.get('target_language','简体中文')
        source=rows[0].get('source_language') or 'auto'
        current=self.history.batch_run(sid)
        if current and current['run_id'] in self.batch_active_runs:
            self._fill_batch_queues();return True
        revision=self.history.translation_revision(sid)
        retranslate_all=any(row.get('zh') and row.get('target_language',target)!=target for row in rows)
        if current and current.get('target_language')==target and not retranslate_all and current.get('source_revision')==revision:
            if current['status']=='completed' and all(str(row.get('zh','') or '').strip() for row in rows):
                self.update_file_translation_job(sid,{'translation_status':'completed',
                    'translation_percent':100,'translation_error':'',
                    'translation_flags':self.history.batch_flag_count(sid,current['run_id'])})
                return False
            if current['status']=='cancelled' and not retry_failed:
                self.update_file_translation_job(sid,{'translation_status':'cancelled',
                    'translation_error':tr(current.get('error') or '翻译已取消')})
                return False
            if current['status']=='failed' and not retry_failed:
                self.update_file_translation_job(sid,{'translation_status':'failed',
                    'translation_error':tr(current.get('error') or '部分批次翻译失败，可在历史记录中重试')})
                return False
        if not current and all(str(row.get('zh','') or '').strip() and row.get('target_language',target)==target for row in rows):
            self.update_file_translation_job(sid,{'translation_status':'completed',
                'translation_percent':100,'translation_error':''})
            return False
        try:
            profile=dict(self.profile(),source_language=source,target_language=target)
            validate_profile(profile)
            capability=reasoning_capability(profile)
            if capability.get('error'):raise ValueError(tr(capability['error']))
            key=get_key(profile)
        except Exception as error:
            message=str(error) if isinstance(error,(ValueError,KeyError)) else tr('翻译设置不完整，请检查服务地址、模型和密钥')
            self.history.fail_file_translation(sid,message)
            run=self.history.batch_run(sid)
            if run:
                self.batch_active_runs.pop(run['run_id'],None);self.batch_contexts.pop(run['run_id'],None)
            self.update_file_translation_job(sid,{'translation_status':'failed','translation_error':message,
                'translation_percent':0,'translation_done':0,'translation_total':0})
            self.set_translation_status(False,message)
            return False
        run=current
        if run:
            if run.get('target_language')!=target or retranslate_all:
                retranslate_all=True;run=None
            elif run['run_id'] in self.batch_active_runs:
                self._fill_batch_queues()
                return True
            elif run['source_revision']!=revision:
                run=None
            elif run['status']=='cancelled' and not retry_failed:
                self.update_file_translation_job(sid,{'translation_status':'cancelled',
                    'translation_error':tr(run.get('error') or '翻译已取消')})
                return False
            elif run['status']=='completed' and not retry_failed:
                if all(str(row.get('zh','') or '').strip() for row in rows):
                    self.update_file_translation_job(sid,{'translation_status':'completed',
                        'translation_percent':100,'translation_error':'',
                        'translation_flags':self.history.batch_flag_count(sid,run['run_id'])})
                    return False
                run=None
            elif run['status']=='failed' and not retry_failed:
                self.update_file_translation_job(sid,{'translation_status':'failed',
                    'translation_error':tr(run.get('error') or '部分批次翻译失败，可在历史记录中重试')})
                return False
        if run:
            run_id=run['run_id']
            if retry_failed:run_id=self.history.retry_batch_run(sid) or run_id
            self.history.set_batch_run_provider(sid,run_id,profile,profile.get('reasoning','auto'))
            pending=self.history.resume_batch_run(sid,run_id)
        else:
            force_all=retranslate_all
            batches=plan_batches(rows,profile,self.settings.get('domain_bias'),source,target,
                only_pending=not force_all)
            if not batches:
                self.update_file_translation_job(sid,{'translation_status':'completed',
                    'translation_percent':100,'translation_error':''})
                return False
            run_id=self.history.create_batch_run(sid,revision,profile,target,
                profile.get('reasoning','auto'),batches)
            pending=self.history.resume_batch_run(sid,run_id)
        if not pending:
            counts=self.history.batch_progress(sid,run_id)
            if counts['total'] and counts['done']==counts['total'] and not counts['pending']:
                self.history.finish_batch_run_if_terminal(sid,run_id)
                self.batch_active_runs.pop(run_id,None);self.batch_contexts.pop(run_id,None)
                self.update_file_translation_job(sid,{'translation_status':'completed',
                    'translation_percent':100,'translation_error':'',
                    'translation_done':counts['done'],'translation_total':counts['total'],
                    'translation_flags':self.history.batch_flag_count(sid,run_id)})
            return False
        for _session,ident,*_ in self.translator.cancel_queued(session=sid):
            self.active_jobs.discard(ident)
        self.translation_sessions.pop(sid,None)
        self.batch_active_runs[run_id]=sid
        self.batch_contexts[run_id]={'sid':sid,'profile':profile,'key':key,'source':source,
            'target':target,'rows':{r['id']:r for r in rows},'domain':self.settings.get('domain_bias')}
        queued=self._enqueue_file_batches(run_id)
        counts=self.history.batch_progress(sid,run_id)
        if not queued and counts['pending']:
            # Another run owns the bounded worker queue. Stay active; a later
            # completion for any run refills every run's small window.
            self.update_file_translation_job(sid,{'translation_status':'translating',
                'translation_percent':round(100*counts['done']/max(1,counts['total'])),
                'translation_done':counts['done'],'translation_total':counts['total'],
                'translation_error':''})
            return True
        if not queued:
            self.batch_active_runs.pop(run_id,None);self.batch_contexts.pop(run_id,None)
            if counts['total'] and counts['done']==counts['total']:
                self.history.finish_batch_run_if_terminal(sid,run_id)
                status='completed'
            else:
                status='failed'
            self.update_file_translation_job(sid,{'translation_status':status,
                'translation_percent':round(100*counts['done']/max(1,counts['total'])),
                'translation_done':counts['done'],'translation_total':counts['total'],
                'translation_error':'' if status=='completed' else tr('部分批次未能提交，可在历史记录中重试'),
                'translation_flags':self.history.batch_flag_count(sid,run_id)})
            return False
        self.update_file_translation_job(sid,{'translation_status':'translating',
            'translation_percent':round(100*counts['done']/max(1,counts['total'])),
            'translation_done':counts['done'],'translation_total':counts['total'],
            'translation_error':''})
        return True

    def on_file_batch_done(self,result):
        if self._closed:return
        sid=result.get('session_id');run_id=result.get('run_id')
        if not sid or not run_id:return
        if run_id.startswith('review:'):
            self.finish_review_cue(result);return
        run=self.history.batch_run(sid) if sid else None
        if not run or run['run_id']!=run_id:
            self.batch_active_runs.pop(run_id,None);self.batch_contexts.pop(run_id,None)
            return
        outcome=self.history.apply_batch_translations(sid,run_id,result['batch_id'],
            result.get('claim',''),run['source_revision'],result.get('translations',{}),result.get('flags'))
        if not outcome.get('ok'):
            if outcome.get('reason') in ('revision-changed','source-changed'):
                self.history.interrupt_batch_run(sid,run_id)
                self.batch_active_runs.pop(run_id,None);self.batch_contexts.pop(run_id,None)
                self.update_file_translation_job(sid,{'translation_status':'failed',
                    'translation_error':tr('源字幕已变化，当前批次未写入；可在历史记录中重试')})
            return
        for ident in result['translations']:self.drafts.finish(ident)
        self.set_translation_status(True)
        counts=outcome['counts']
        if run_id in self.batch_contexts:self.batch_contexts[run_id].pop('claim',None)
        if outcome.get('run_finished'):
            self.batch_active_runs.pop(run_id,None);self.batch_contexts.pop(run_id,None)
            run=self.history.batch_run(sid)
            status=run['status'] if run else 'failed'
            if status=='completed':
                flags=self.history.batch_flag_count(sid,run_id)
                self.update_file_translation_job(sid,{'translation_status':'completed',
                    'translation_percent':100,'translation_done':counts['done'],
                    'translation_total':counts['total'],'translation_error':'','translation_flags':flags})
                session=self.history.session(sid)
                self.notify(tr('会话批量翻译完成')+(tr(' · {0} 处译文待核').format(flags) if flags else '')+
                    (' · '+session['title'] if session else ''))
            else:
                error=tr((run or {}).get('error') or '部分批次翻译失败，可在历史记录中重试')
                self.update_file_translation_job(sid,{'translation_status':'failed',
                    'translation_percent':round(100*counts['done']/max(1,counts['total'])),
                    'translation_done':counts['done'],'translation_total':counts['total'],
                    'translation_error':error})
                self.set_translation_status(False,error)
                self.notify(error)
            self.schedule_sessions_refresh()
        else:
            self.update_file_translation_job(sid,{'translation_status':'translating',
                'translation_percent':round(100*counts['done']/max(1,counts['total'])),
                'translation_done':counts['done'],'translation_total':counts['total'],
                'translation_error':'','translation_flags':self.history.batch_flag_count(sid,run_id)})
        self._fill_batch_queues()
        self.render()

    def on_file_batch_failed(self,result):
        if self._closed:return
        sid=result.get('session_id');run_id=result.get('run_id')
        if not sid or not run_id:return
        if run_id.startswith('review:'):
            self.finish_review_cue(result);return
        current=self.history.batch_run(sid)
        if not current or current['run_id']!=run_id:
            self.batch_active_runs.pop(run_id,None);self.batch_contexts.pop(run_id,None)
            return
        if result.get('cancelled'):
            run=self.history.batch_run(sid)
            if run and run['run_id']==run_id and run['status']=='translating':
                self.history.interrupt_batch_run(sid,run_id)
            self.batch_active_runs.pop(run_id,None);self.batch_contexts.pop(run_id,None)
            return
        outcome=self.history.fail_batch(sid,run_id,result.get('batch_id'),
            result.get('claim',''),tr(result.get('error') or '批量翻译失败'))
        if not outcome.get('ok'):return
        counts=outcome['counts']
        if run_id in self.batch_contexts:self.batch_contexts[run_id].pop('claim',None)
        if outcome.get('run_finished'):
            self.batch_active_runs.pop(run_id,None);self.batch_contexts.pop(run_id,None)
            run=self.history.batch_run(sid)
            error=tr(result.get('error') or '批量翻译失败')
            status=run['status'] if run else 'failed'
            if status=='completed':
                self.update_file_translation_job(sid,{'translation_status':'completed',
                    'translation_percent':100,'translation_done':counts['done'],
                    'translation_total':counts['total'],'translation_error':''})
            else:
                self.update_file_translation_job(sid,{'translation_status':'failed',
                    'translation_percent':round(100*counts['done']/max(1,counts['total'])),
                    'translation_done':counts['done'],'translation_total':counts['total'],
                    'translation_error':error})
                self.set_translation_status(False,error)
            self.notify(error)
            self.schedule_sessions_refresh()
        else:
            self.update_file_translation_job(sid,{'translation_status':'translating',
                'translation_percent':round(100*counts['done']/max(1,counts['total'])),
                'translation_done':counts['done'],'translation_total':counts['total'],
                'translation_error':tr(result.get('error') or '部分批次翻译失败，可重试')})
        self._fill_batch_queues()
        self.render()

    def cancel_file_translation(self,sid=None):
        sid=sid or self.current_session
        run=self.history.batch_run(sid) if sid else None
        if not run:return False
        cancelled=self.history.cancel_batch_run(sid)
        if cancelled is None:return False
        self.file_batches.cancel_run(sid,run['run_id'])
        self.batch_active_runs.pop(run['run_id'],None);self.batch_contexts.pop(run['run_id'],None)
        counts=self.history.batch_progress(sid,run['run_id'])
        self.update_file_translation_job(sid,{'translation_status':'cancelled',
            'translation_percent':round(100*counts['done']/max(1,counts['total'])),
            'translation_done':counts['done'],'translation_total':counts['total'],
            'translation_error':tr('翻译已取消，已完成批次保留；可在历史记录中重试')})
        self.notify(tr('已取消文件批量翻译；已完成批次保留'))
        self.render()
        return True

    def interrupt_active_file_translations(self,disable=False):
        for ctx in list(self.review_requests.values()):
            self.cancel_review_cue(ctx['sid'],ctx['id'])
        seen=set()
        for run in self.history.resumable_batch_runs():
            sid=run['session_id'];seen.add(sid)
            self.history.interrupt_batch_run(sid,run['run_id'])
            self.file_batches.cancel_run(sid,run['run_id'])
            if disable:self.history.disable_file_translation(sid)
        for run_id,sid in list(self.batch_active_runs.items()):
            if sid in seen:continue
            self.history.interrupt_batch_run(sid,run_id)
            self.file_batches.cancel_run(sid,run_id)
            if disable:self.history.disable_file_translation(sid)
        self.batch_active_runs.clear();self.batch_contexts.clear()

    def resume_file_batch_translations(self):
        if self.closing or not self.settings.get('translate'):return
        for run in self.history.resumable_batch_runs():
            if run['run_id'] in self.batch_active_runs:continue
            try:self.start_file_translation(run['session_id'])
            except Exception as error:
                self.set_translation_status(False,str(error) or tr('批量翻译恢复失败'))

    def on_translation(self,sid,ident,text,success):
        if self._closed:return
        if sid.startswith('test:'):
            if self.dialog and self.dialog.isVisible():self.dialog.test_result(text,success)
            else:self.notify((tr('连接正常 · ') if success else tr('连接失败 · '))+text)
            return
        if ident.startswith('draft:'):
            if self.drafts.translated(ident,text,success):
                self.set_translation_status(success,'' if success else text)
                if sid==self.view_session:self.render()
                else:self.refresh_desktop()
            return
        self.active_jobs.discard(ident)
        if ident in self.stale_translation_jobs or self.history.batch_run(sid):
            self.stale_translation_jobs.discard(ident)
            self.pump_waiting()
            if sid not in self.translation_sessions:self.pump(sid)
            return
        if not self.history.segment(ident):
            # A deleted session must not strand other work behind a formerly full queue.
            pumped=set()
            for active_sid in {self.current_session,self.view_session}:
                if active_sid:self.pump(active_sid);pumped.add(active_sid)
            for waiting_sid in list(self.translation_sessions):
                if waiting_sid not in pumped:self.pump(waiting_sid)
                if self.translator.jobs.full():break
            return
        self.history.update(ident,'done' if success else 'failed',text if success else '', '' if success else text)
        if success:self.drafts.finish(ident)
        self.set_translation_status(success,'' if success else text)
        pumped={sid}
        self.pump(sid)
        if self.current_session and self.current_session not in pumped:
            self.pump(self.current_session);pumped.add(self.current_session)
        for waiting_sid in list(self.translation_sessions):
            if waiting_sid not in pumped:self.pump(waiting_sid)
            if self.translator.jobs.full():break
        if sid==self.view_session:self.render()
        else:self.refresh_desktop()

    def retry_current(self):
        if not self.view_session:
            self.notify(tr('请先选择一条历史记录'))
            return
        if not self.settings['translate']:
            self.notify(tr('请先开启主界面的翻译开关'))
            return
        session=self.history.session(self.view_session)
        if not session or not session.get('ended_at'):
            self.notify(tr('请先结束当前转录，再按完整上下文分批补译'))
            return
        started=self.start_file_translation(self.view_session,retry_failed=True)
        self.render()
        if started:self.notify(tr('已提交上下文分批补译；当前目标语言的已完成译文会保留'))

    def resegment_busy(self,sid):
        run=self.history.batch_run(sid)
        return bool(run) and run['run_id'] in self.batch_active_runs

    def open_resegment(self):
        sid=self.view_session
        if not sid:
            self.notify(tr('请先选择一条历史记录'));return
        session=self.history.session(sid)
        if not session or not session.get('ended_at'):
            self.notify(tr('请先结束当前转录，再重新分句'));return
        if self.resegment_busy(sid):
            self.notify(tr('该会话正在翻译，请等待完成后再重新分句'));return
        rows=self.history.rows(sid)
        groups=merge_groups(rows,rows[0].get('source_language') or 'auto') if rows else []
        if not groups:
            self.notify(tr('当前会话没有可合并的字幕'));return
        if ResegmentDialog(groups,self).exec()!=ResegmentDialog.DialogCode.Accepted:return
        self.history.apply_merges(sid,groups)
        self.browser.request_rebase();self.render_now()
        if self.settings['translate']:
            if self.start_file_translation(sid):
                self.notify(tr('已合并 {0} 处字幕并提交重新翻译，可撤销').format(len(groups)))
            else:
                self.notify(tr('已合并 {0} 处字幕，可撤销；请检查翻译设置后重试翻译').format(len(groups)))
        else:
            self.notify(tr('已合并 {0} 处字幕，可撤销').format(len(groups)))

    def undo_resegment(self):
        sid=self.view_session
        backup=self.history.latest_backup(sid) if sid else None
        if not backup:
            self.notify(tr('当前会话没有可撤销的重新分句'));return
        if self.resegment_busy(sid):
            self.notify(tr('该会话正在翻译，请等待完成后再撤销'));return
        if not self.history.restore_backup(sid,backup['id']):return
        self.browser.request_rebase();self.render_now()
        self.notify(tr('已恢复重新分句前的分段'))

    def open_settings(self,*_,page=None):
        if self._in_tray:self.restore_from_tray()
        if self.dialog and self.dialog.isVisible():
            if page=='desktop':self.dialog.tabs.setCurrentIndex(self.dialog.desktop_tab)
            elif page=='audio':self.dialog.tabs.setCurrentIndex(1)
            self.dialog.raise_()
            return
        language=current_language()
        self.dialog=SettingsDialog(self.settings,self)
        self.dialog.theme_editor.dark=self.system_theme.dark
        self.dialog.theme_editor.refresh_mode(emit=False)
        self.dialog.tabs.setCurrentIndex(self.last_settings_page)
        if page=='audio':self.dialog.tabs.setCurrentIndex(1)
        self.dialog.test_requested.connect(self.test_connection)
        self.dialog.theme_preview.connect(self.apply_colors)
        self.dialog.typography_preview.connect(self.preview_typography)
        self.dialog.desktop_preview.connect(self.preview_desktop)
        if page=='desktop':
            self.dialog.tabs.setCurrentIndex(self.dialog.desktop_tab)
            self.preview_desktop(self.dialog.desktop_editor.values())
        if self.worker:self.dialog.gain_preview.connect(self.worker.update_gain)
        should_restart=False
        if self.dialog.exec()==SettingsDialog.DialogCode.Accepted:
            new_settings=self.dialog.settings
            old_profile=self.profile()
            new_profiles=new_settings.get('profiles') or []
            new_profile=next((p for p in new_profiles if p.get('id')==new_settings.get('selected_profile')),new_profiles[0] if new_profiles else {})
            secret_changed=bool(self.dialog.save_job and new_profile.get('id') in getattr(self.dialog.save_job,'saved_secret_ids',set()))
            translation_changed=(
                self.settings.get('translate')!=new_settings.get('translate')
                or self.settings.get('target_language')!=new_settings.get('target_language')
                or self.settings.get('selected_profile')!=new_settings.get('selected_profile')
                or old_profile!=new_profile
                or self.settings.get('domain_bias')!=new_settings.get('domain_bias')
                or self.settings.get('profiles')!=new_settings.get('profiles')
                or secret_changed)
            if translation_changed:
                self.apply_translation_settings(new_settings)
            else:
                self.settings=new_settings
                self.sync_translation_controls();self.refresh_provider()
            if self.worker:self.worker.update_gain(self.settings.get('agc'))
            self.apply_display()
            self.sync_live_asr_controls()
            if self.dialog.settings.get('ui_language','zh')!=language:
                answer=QMessageBox.question(self,tr('界面语言已更改'),
                    tr('界面语言已更改，需要重新启动程序才能生效。现在重启吗？'),
                    QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)
                if answer==QMessageBox.StandardButton.Yes:
                    should_restart=True
                else:
                    self.notify(tr('界面语言已更改，完全退出程序后重新启动生效'))
            else:self.notify(tr('设置已保存'))
        else:
            self.apply_display()
            if self.worker:self.worker.update_gain(self.settings.get('agc'))
        self.last_settings_page=self.dialog.tabs.currentIndex()
        dialog=self.dialog;self.dialog=None
        # exec() hides a QDialog but does not destroy parent-owned widgets.
        # Otherwise every later global theme change repolishes all past dialogs.
        dialog.secrets.clear();dialog.key.clear();dialog.deleteLater()
        self._tray_dialog_hidden=False
        if should_restart:self.restart_application()
        elif self._exit_requested:QTimer.singleShot(0,self.close)

    def test_connection(self,profile,key):
        try:self.translator.enqueue('test:'+uuid.uuid4().hex,'test','This is a test of real-time bilingual subtitles.',[],profile,key)
        except queue.Full:self.dialog.test_result(tr('翻译队列较忙，请稍后重试'),False)

    def rename_current(self):
        self.rename_session(self.view_session)

    def rename_session(self,sid):
        row=self.history.session(sid) if sid else None
        if not row:return
        text,ok=QInputDialog.getText(self,tr('重命名记录'),tr('记录标题'),text=row['title'])
        if ok and text.strip():
            self.history.rename(sid,text.strip()[:160])
            self.refresh_sessions()
            self.render()

    def delete_session(self,sid):
        row=self.history.session(sid) if sid else None
        if not row:return
        if (self.capturing or self.file_queue.active) and sid==self.current_session:
            self.notify(tr('请先停止收音或取消文件任务，再删除当前会话'));return
        answer=QMessageBox.question(self,tr('删除历史记录'),tr('删除“')+row['title']+tr('”及其全部字幕？此操作无法撤销。'),
            QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.Cancel,QMessageBox.StandardButton.Cancel)
        if answer!=QMessageBox.StandardButton.Yes:return
        run=self.history.batch_run(sid)
        if run:
            self.file_batches.cancel_run(sid,run['run_id'])
            self.batch_active_runs.pop(run['run_id'],None);self.batch_contexts.pop(run['run_id'],None)
        for _,ident,*_ in self.translator.cancel_queued(session=sid):self.active_jobs.discard(ident)
        for ctx in list(self.review_requests.values()):
            if ctx['sid']==sid:self.cancel_review_cue(sid,ctx['id'])
        if sid in self.review_dialogs:self.review_dialogs[sid].close()
        self.history.delete_session(sid)
        self.drafts.discard_session(sid)
        self.translation_sessions.pop(sid,None)
        queue_job=self.file_queue.job_for_session(sid)
        if queue_job:
            queue_job['session']=None;self.file_queue.save();self.file_queue.changed.emit()
        if self._jump and self._jump.get('sid')==sid:self._jump=None
        if self.search_dialog:
            self.search_dialog.invalidate(rerun=self.search_dialog.isVisible())
        if self.current_session==sid:self.current_session=None
        if self.view_session==sid:
            self.view_session=self.current_session if self.capturing else None
            if not self.capturing:self.last_partial=''
        for active_sid in {self.current_session,self.view_session}:
            if active_sid:self.pump(active_sid)
        self.refresh_sessions();self.render();self.notify(tr('已删除历史记录'))

    def open_export(self):
        if self.closing:return
        if self._in_tray:self.restore_from_tray()
        if self.export_dialog is None:
            self.export_dialog=ExportDialog(self.history,self)
            self.export_dialog.exported.connect(lambda text:self.notify(text.splitlines()[0] if text else tr('导出完成')))
        preferred=self.view_session or self.current_session
        if self.export_dialog.isVisible():
            self.export_dialog.refresh(preferred)
        else:
            self.export_dialog.set_preferred_session(preferred)
        self.export_dialog.show();self.export_dialog.raise_();self.export_dialog.activateWindow()

    def export_current(self):
        row=self.history.session(self.view_session) if self.view_session else None
        if not row:
            self.notify(tr('请先选择一条历史记录；也可以点击“导出”批量选择'))
            return
        stamp=local_date(row['created_at'],'yyyyMMdd-HHmmss')
        path,chosen=QFileDialog.getSaveFileName(self,tr('导出当前会话'),tr('实时字幕-')+stamp+'.srt',
            tr('双语字幕 SRT (*.srt);;纯文本 TXT (*.txt);;网页字幕 VTT (*.vtt);;表格 CSV (*.csv);;完整记录 JSON (*.json)'))
        if not path:return
        if not os.path.splitext(path)[1]:
            path+='.'+next((s for s in ('srt','txt','vtt','csv','json') if '*.'+s in chosen),'txt')
        try:
            count=export_session(self.history,self.view_session,path)
            self.notify(tr('已导出 {0} 段字幕 · ').format(count)+path)
        except (OSError,ValueError):
            QMessageBox.warning(self,tr('导出未完成'),tr('无法写入文件，请检查保存路径或文件是否正在被其他程序占用。'))

    def open_search(self):
        if self.closing:return
        if self._in_tray:self.restore_from_tray()
        if self.search_dialog is None:
            self.search_dialog=SearchDialog(self.history,self)
            self.search_dialog.hitActivated.connect(self.open_search_hit)
        self.search_dialog.show();self.search_dialog.raise_();self.search_dialog.activateWindow()

    def open_search_hit(self,sid,segment_id):
        if self.closing:return
        if self._in_tray:self.restore_from_tray()
        elif self.isMinimized():self.showNormal();self.raise_();self.activateWindow()
        segment=self.history.segment(segment_id)
        if not segment or segment['session_id']!=sid or not self.history.session(sid):
            self.notify(tr('这条搜索结果已不存在，请重新搜索'))
            if self.search_dialog:self.search_dialog.invalidate(rerun=True)
            return
        self._jump={'sid':sid,'id':segment_id,'seq':segment['seq']}
        self.view_session=sid
        self.row_limit=100
        self.retry_button.setEnabled(True)
        entry=self.history_rows.get(sid)
        if entry:
            self.sessions.setCurrentItem(entry[0])
        self.render()

    def render(self):
        if not self.render_pending:
            self.render_pending=True
            self._render_timer.start()

    def render_now(self,force=False):
        self._render_timer.stop()
        self.render_pending=False
        if self.closing or self._closed:return
        self.apply_reading_mode()
        self.refresh_desktop()
        if self._in_tray or self.isMinimized() or (self.dialog and self.dialog.isVisible() and not force):
            self.workbench_dirty=True
            return
        self.workbench_dirty=False
        c=self.colors
        sid=self.view_session
        session=self.history.session(sid) if sid else None
        self.retry_button.setEnabled(bool(session))
        if not session:
            self._jump=None
            self._window_at_tail=True
            self.refresh_translation_warning()
            self._caption_session=None
            self.browser.clear_state()
            self.subtitle.setText(tr('本地 NPU 转录，云端多语言翻译'))
            self.subtitle.setToolTip('')
            key=tuple(sorted(c.items()))
            if self._empty_key!=key:
                self._empty_key=key
                self.browser.setHtml(tr('<div style="margin-top:85px;text-align:center"><p style="font-size:54px;color:{0}">◌</p><p style="font-size:23px;color:{1}">准备好开始了</p><p style="color:{2};font-size:14px">在顶部选择音频来源，点击开始收音。<br><br>原文在上，译文在下，历史自动保存。</p></div>').format(c["accent"], c["heading"], c["muted"]))
            self.segment_count.setText('')
            self.more_rows.hide()
            # Batch export remains reachable even with no active/current
            # session; the dialog handles an empty history explicitly.
            self.export_button.setEnabled(True)
            self.update_partial()
            return
        self.export_button.setEnabled(True)
        self._empty_key=None
        self.subtitle.setText(session['title']+'  ·  '+local_date(session['created_at'],tr('yyyy年MM月dd日 HH:mm')))
        self.subtitle.setToolTip(self.subtitle.text())
        count=self.history.db.execute('SELECT COUNT(*) FROM segments WHERE session_id=?',(sid,)).fetchone()[0]
        self.segment_count.setText(tr('{0} 段 · 自动保存').format(count))
        if self._jump and self._jump.get('sid')!=sid:self._jump=None
        jump=self._jump
        if jump:
            self._jump=None
            target=self.history.segment(jump['id'])
            if not target or target['session_id']!=sid:
                self.notify(tr('目标字幕已被删除，无法定位'))
            else:
                settled=self.session_settled(sid)
                rows=self.history.rows(sid) if settled else self.history.rows_around(sid,target['seq'],60,60)
                if settled:
                    self._window_at_tail=True
                else:
                    max_seq=self.history.db.execute('SELECT COALESCE(MAX(seq),0) FROM segments WHERE session_id=?',(sid,)).fetchone()[0]
                    self._window_at_tail=bool(rows) and max(row['seq'] for row in rows)>=max_seq
                rows=self.drafts.rows(sid,rows)
                self.refresh_translation_warning(rows)
                seqs=[row.get('seq') for row in rows if row.get('seq') is not None]
                self.more_rows.setVisible(bool(seqs) and min(seqs)>1)
                self._caption_session=sid
                self.browser.consume_rebase()
                self.browser.set_captions(rows,c,dict(self.settings,**self.appearance),reset=True)
                if not self.browser.reveal_row(jump['id']):
                    self.notify(tr('已打开记录，但目标字幕当前不可见'))
                self.update_partial()
                return
        reset=sid!=self._caption_session
        rebase=self.browser.consume_rebase()
        if reset or self.browser.following or rebase:
            tail_rows=self.history.rows(sid,None if self.session_settled(sid) else self.row_limit)
            self._window_at_tail=True
            self.refresh_translation_warning(tail_rows)
            self.more_rows.setVisible(count>len(tail_rows))
            rows=self.drafts.rows(sid,tail_rows)
        else:
            # A paused reader keeps a snapshot. Refresh only rows already shown;
            # new tail records stay in the database until follow resumes.  Do
            # not query the growing tail on every live update.
            visible=self.browser.visible_rows()
            visible_keys={row_identity(row) for row in visible}
            visible_ids={row.get('id'):row_identity(row) for row in visible if row.get('id')}
            logical_to_final={logical:ident for (session,ident),logical in self.drafts.logical_ids.items() if session==sid}
            idents=[]
            for row in visible:
                ident=row.get('id')
                if ident and not str(ident).startswith('draft:'):idents.append(ident)
                final=logical_to_final.get(row.get('logical_id'))
                if final:idents.append(final)
            pinned=self.drafts.rows(sid,self.history.rows_by_ids(sid,idents))
            by_key={}
            for row in pinned:
                key=row_identity(row)
                if key not in visible_keys:key=visible_ids.get(row.get('id'),key)
                if key in visible_keys:by_key[key]=row
            active_draft_ids={r['id'] for r in self.drafts.entries.values() if r['session_id']==sid}
            rows=[]
            for row in visible:
                key=row_identity(row)
                if key in by_key:
                    rows.append(by_key[key])
                elif str(row.get('id','')).startswith('draft:') and row.get('id') not in active_draft_ids:
                    # Drop withdrawn or failed provisional drafts even while paused.
                    continue
                else:
                    rows.append(row)
            self.refresh_translation_warning(rows)
            seqs=[row.get('seq') for row in rows if row.get('seq') is not None]
            if seqs:self.more_rows.setVisible(min(seqs)>1)
        self._caption_session=sid
        self.browser.set_captions(rows,c,dict(self.settings,**self.appearance),reset=reset,rebase=rebase)
        self.update_partial()

    def changeEvent(self,event):
        super().changeEvent(event)
        if event.type()==QEvent.Type.WindowStateChange:
            if self.isMinimized() and not getattr(self,'closing',False) and getattr(self,'settings',{}).get('minimize_to_tray',True):
                QTimer.singleShot(0,self,lambda:self.hide_to_tray() if self.isMinimized() else None)
            elif getattr(self,'workbench_dirty',False) and not self.isMinimized():self.render()

    def closeEvent(self,event):
        if self._closed:event.accept();return
        if not self._exit_requested and not self.closing and self.settings.get('close_to_tray',True):
            if self.hide_to_tray():event.ignore();return
        self._sessions_refresh_timer.stop()
        self.search_timer.stop()
        self.notice_timer.stop()
        self._render_timer.stop()
        inventory=getattr(QApplication.instance(),'_audio_inventory',None)
        running=(self.worker and self.worker.isRunning()) or self.translator.isRunning() or self.file_batches.isRunning() or bool(self.batch_active_runs) or (inventory and inventory.isRunning())
        if running:
            if not self.closing:
                self.closing=True
                self.file_queue.pause(True);self.file_queue.set_available(False)
                if self.file_dialog:self.file_dialog.hide()
                if self.export_dialog:self.export_dialog.hide()
                if self.worker:
                    self.worker.quit_requested.set()
                    self.worker.download_cancel.set()
                    self.worker.stop_capture.set()
                    self.worker.file_cancel.set()
                    self.worker.commands.put(None)
                self.interrupt_active_file_translations()
                self.file_batches.stop()
                if hasattr(self.translator,'stop'):self.translator.stop()
                self.sync_tray()
            self.set_state(tr('正在保存并退出…'))
            event.ignore()
            QTimer.singleShot(200,self,self.close)
        else:
            self.closing=True
            self.file_batches.stop();self.file_batches.wait(200)
            if hasattr(self,'command_server') and self.command_server:self.command_server.close()
            if self.file_dialog:self.file_dialog.close()
            if self.export_dialog:self.export_dialog.close()
            if self.search_dialog:self.search_dialog.close()
            for dialog in list(self.review_dialogs.values()):dialog.close()
            self.desktop.shutdown()
            if self.tray:self.tray.shutdown()
            self.history.finish(self.current_session)
            self.history.close()
            self._closed=True;self.exited.emit()
            event.accept()


def main():
    # DirectWrite can render thin CJK strokes unevenly at common Windows scales.
    # Respect explicit Qt platform selection, including headless test platforms.
    if sys.platform=='win32' and 'QT_QPA_PLATFORM' not in os.environ and not any(
        arg=='-platform' or arg.startswith('-platform=') for arg in sys.argv[1:]):
        os.environ['QT_QPA_PLATFORM']='windows:fontengine=freetype'
    application=QApplication(sys.argv)
    application.setApplicationName(tr('实时字幕'));application.setApplicationDisplayName(tr('实时字幕'))
    application.setFont(QFont('Microsoft YaHei UI',10))
    application.setQuitOnLastWindowClosed(False)
    DATA.mkdir(parents=True,exist_ok=True)
    lock=QLockFile(str(DATA/'application.lock'))
    if not lock.tryLock(0):
        from instance_activation import activate_existing
        if activate_existing():return 0
        QMessageBox.information(None,tr('实时字幕'),tr('程序正在运行或启动中，请点击系统托盘图标恢复窗口；退出后可重新打开。'))
        return 0
    window=Window('--autostart' in sys.argv,start_workers='--ui-test' not in sys.argv)
    from instance_activation import InstanceActivation
    activation=InstanceActivation(window)
    window.exited.connect(activation.close);window.exited.connect(application.quit)
    window.show()
    return application.exec()


if __name__=='__main__':sys.exit(main())
