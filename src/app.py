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
    QProgressBar,QSplitter,QStackedWidget,QMenu,QFileDialog,QMessageBox,QInputDialog,QSizePolicy,QCheckBox)
from storage import DATA,History,load_settings,save_settings,export_session,cue_time
from resegmentation import merge_groups
from tail_reboundary import plan_tail_revision
from npu_punctuator import MODEL_ID as PUNCT_MODEL_ID, NPUPunctuator, plan_npu_tail_revision
from resegment_worker import NPUResegmentWorker
from model_manager import needs_download
from text_rules import is_cjk_text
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
from studio_widgets import BrandMark, FittedLabel, Selector, SourceButton, StatusBadge, VisibilityCheck
from audio_chooser import AudioChooser, Welcome
from caption_track import CaptionTrack
from audio_monitor import LiveMonitor
from studio_icons import icon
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

from theme import STYLE,apply_theme,normalize_colors,effective_colors,normalize_theme,sidebar_colors
from system_theme import SystemTheme
from typography import normalize_typography,make_font


def local_date(value, pattern=tr('MM月dd日  HH:mm')):
    date=QDateTime.fromString(value,Qt.DateFormat.ISODateWithMs)
    return date.toTimeZone(QTimeZone.systemTimeZone()).toString(pattern)


class Window(QMainWindow):
    exited=Signal()

    def __init__(self,autostart=False,start_workers=True,*,defer_model=False):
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
        self.tray=None
        self.file_queue=FileQueue(self)
        self.file_dialog=None;self._tray_file_hidden=False
        self.export_dialog=None;self.search_dialog=None
        self._jump=None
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
        self.workbench_dirty=False
        self.last_settings_page=1
        self._caption_key=self._partial_key=self._empty_key=None
        self._caption_session=None
        self.dialog=None
        self.desktop=DesktopCaptions(self.settings.get('desktop_captions'))
        self.desktop.position_changed.connect(self.desktop_position_changed)
        self.desktop.enabled_requested.connect(lambda enabled:self.change_desktop(enabled=enabled))
        self.desktop.locked_requested.connect(lambda locked:self.change_desktop(locked=locked))
        self.desktop.settings_requested.connect(lambda:self.open_settings(page='desktop'))
        self.last_partial=''
        self.worker=AudioWorker(self.settings,defer_model=defer_model) if start_workers else None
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
        outer=QVBoxLayout(root)
        outer.setContentsMargins(5,5,5,5)
        outer.setSpacing(5)
        self.build_titlebar(outer)
        split=QSplitter(Qt.Orientation.Horizontal)
        outer.addWidget(split,1)
        sidebar=QFrame()
        sidebar.setObjectName('sidebar')
        sidebar.setMinimumWidth(220)
        sidebar.setMaximumWidth(360)
        self.sidebar_frame=sidebar
        side=QVBoxLayout(sidebar)
        self.sidebar_layout=side
        side.setContentsMargins(12,8,12,10)
        side.setSpacing(7)
        brand=QHBoxLayout()
        source_label=QLabel(tr('音频来源'))
        source_label.setObjectName('sourceHeading')
        brand.addWidget(source_label,1)
        self.sidebar_collapse=QPushButton()
        self.sidebar_collapse.setObjectName('panelControl')
        self.sidebar_collapse.setAccessibleName(tr('◀  收起'))
        self.sidebar_collapse.setToolTip(tr('隐藏左侧历史列表，把宽度留给字幕 · Ctrl+B'))
        self.sidebar_collapse.clicked.connect(lambda:self.set_sidebar_visible(False))
        brand.addWidget(self.sidebar_collapse)
        side.addLayout(brand)
        self.chooser=AudioChooser()
        self.chooser.sourceRequested.connect(self.select_audio_source)
        self.chooser.open_audio.clicked.connect(self.choose_audio)
        self.chooser.open_audio.filesDropped.connect(self.queue_audio)
        side.addWidget(self.chooser)
        self.files_button=QPushButton(tr('音频文件 · 队列'))
        self.files_button.setObjectName('queueAction')
        self.files_button.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        self.files_button.setToolTip(tr('添加本地音频、查看预处理和 NPU 转录进度'))
        self.files_button.clicked.connect(self.open_files)
        side.addWidget(self.files_button)
        side.addWidget(self.separator())
        label_row=QHBoxLayout();label_row.setSpacing(6)
        label=QLabel(tr('历史记录'));label.setObjectName('historyHeading')
        label_row.addWidget(label);label_row.addStretch()
        self.search_all_button=QPushButton()
        self.search_all_button.setObjectName('panelControl')
        self.search_all_button.setAccessibleName(tr('全文搜索字幕'))
        self.search_all_button.setToolTip(tr('在全部已保存记录的原文和译文中搜索 · Ctrl+F'))
        self.search_all_button.clicked.connect(self.open_search)
        label_row.addWidget(self.search_all_button)
        side.addLayout(label_row)
        self.search=QLineEdit()
        self.search.setObjectName('historySearch')
        self.search_icon=self.search.addAction(QIcon(),QLineEdit.ActionPosition.LeadingPosition)
        self.search_icon.setText(tr('历史记录'))
        self.search_icon.triggered.connect(lambda:self.search.setFocus())
        self.search.setPlaceholderText(tr('搜索标题、中英文…'))
        self.search.setClearButtonEnabled(True)
        self.search_timer=QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.setInterval(220)
        self.search_timer.timeout.connect(self.refresh_sessions)
        self.search.textChanged.connect(lambda:self.search_timer.start())
        side.addWidget(self.search)
        self.history_pages=QStackedWidget()
        self.no_history=QWidget()
        empty=QVBoxLayout(self.no_history)
        empty.setContentsMargins(0,12,0,0);empty.setSpacing(10)
        empty.addStretch(1)
        self.history_symbol=QLabel()
        empty.addWidget(self.history_symbol,0,Qt.AlignmentFlag.AlignHCenter)
        self.history_hint=QLabel()
        self.history_hint.setObjectName('historyHint')
        self.history_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.history_hint.setWordWrap(True)
        empty.addWidget(self.history_hint)
        empty.addStretch(3)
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
        self.history_pages.addWidget(self.sessions)
        self.history_pages.addWidget(self.no_history)
        side.addWidget(self.history_pages,1)
        self.more_sessions=QPushButton(tr('加载更多历史'))
        self.more_sessions.setObjectName('quietButton')
        self.more_sessions.clicked.connect(self.load_more_sessions)
        side.addWidget(self.more_sessions)
        self.track_panel=QFrame()
        self.track_panel.setObjectName('trackPanel')
        timeline=QVBoxLayout(self.track_panel)
        timeline.setContentsMargins(0,5,0,2)
        timeline.setSpacing(2)
        side_actions=QHBoxLayout()
        self.track_icon=QLabel()
        self.track_icon.setObjectName('trackIcon')
        side_actions.addWidget(self.track_icon)
        track_title=QLabel(tr('字幕轨道'))
        track_title.setObjectName('trackHeading')
        side_actions.addWidget(track_title)
        side_actions.addSpacing(12)
        side_actions.setContentsMargins(14,0,14,0)
        side_actions.setSpacing(5)
        self.retry_button=QPushButton(tr('重试 / 补译当前会话'))
        self.retry_button.setObjectName('quietButton')
        self.retry_button.clicked.connect(self.retry_current)
        side_actions.addWidget(self.retry_button)
        self.resegment_button=QPushButton(tr('重新分句'))
        self.resegment_button.setObjectName('quietButton')
        self.resegment_button.setToolTip(tr('忽略现有标点与断句，全面重新分句（已下载 NPU 标点模型时优先使用模型）；可撤销'))
        self.resegment_button.clicked.connect(self.open_resegment)
        side_actions.addWidget(self.resegment_button)
        self.undo_resegment_button=QPushButton(tr('撤销重新分句'))
        self.undo_resegment_button.setObjectName('quietButton')
        self.undo_resegment_button.setToolTip(tr('恢复最近一次重新分句之前的原始分段和译文'))
        self.undo_resegment_button.clicked.connect(self.undo_resegment)
        side_actions.addWidget(self.undo_resegment_button)
        for button in (self.retry_button,self.resegment_button,self.undo_resegment_button):
            button.setObjectName('sessionAction')
            button.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Preferred)
            if not button.toolTip():button.setToolTip(button.text())
        side_actions.addStretch()
        self.segment_count=QLabel('')
        self.segment_count.setObjectName('muted')
        side_actions.addWidget(self.segment_count)
        timeline.addLayout(side_actions)
        self.track=CaptionTrack()
        self.track.setAccessibleName(tr('字幕轨道'))
        self.track.seekRequested.connect(self.seek_caption)
        timeline.addWidget(self.track)
        split.addWidget(sidebar)
        self.sheet=QFrame()
        self.sheet.setObjectName('transcriptSheet')
        sheet=QVBoxLayout(self.sheet)
        self.main_layout=sheet
        sheet.setContentsMargins(10,8,10,4)
        sheet.setSpacing(5)
        self.asr_selection=QWidget();self.asr_selection.setObjectName('liveAsrSelection')
        selection_layout=QHBoxLayout(self.asr_selection)
        selection_layout.setContentsMargins(0,0,0,0);selection_layout.setSpacing(8)
        self.live_model=Selector();self.live_language=Selector()
        for name,model in ASR_MODELS:self.live_model.addItem(name.split(' · ')[0],model)
        for text,field in ((tr('实时模型'),self.live_model),(tr('转录语言'),self.live_language)):
            field.setAccessibleName(text);field.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            field.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            field.view().setTextElideMode(Qt.TextElideMode.ElideNone)
            selection_layout.addWidget(field)
        self.live_model.setToolTip(tr('实时收音使用的模型；选择后自动保存，下次开始收音生效。文件队列有独立模型。'))
        self.live_language.setToolTip(tr('实时收音的源语言；随模型更新可选项。Parakeet v3 仅自动识别，Qwen/Mega 可强制指定语言。翻译目标语言在下方选择。'))
        self.live_model.activated.connect(self.change_live_model)
        self.live_language.activated.connect(self.change_live_language)
        self.sync_live_asr_controls()
        self.translation_controls=QWidget();self.translation_controls.setObjectName('translationControls')
        translation_layout=QHBoxLayout(self.translation_controls)
        translation_layout.setContentsMargins(0,0,0,0);translation_layout.setSpacing(8)
        self.translate_button=SwitchButton(tr('翻译'))
        self.translate_button.setAccessibleName(tr('开启或关闭翻译'))
        self.translate_button.setToolTip(tr('控制云端翻译请求，不影响本地转录；关闭时保留已有译文。'))
        translation_layout.addWidget(self.translate_button)
        self.translation_target=Selector();self.translation_target.setEditable(True)
        self.translation_target.setAccessibleName(tr('翻译目标语言'))
        for value,label in TARGETS:self.translation_target.addItem(tr(label),value)
        self.translation_target.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.translate_button.set_compact(True)
        self.translation_target.setToolTip(tr('选择或输入目标语言；保存后用于新请求，已完成译文不会自动重译。'))
        translation_layout.addWidget(self.translation_target)
        self.sync_translation_controls()
        self.translate_button.toggled.connect(self.change_translation_controls)
        self.translation_target.activated.connect(self.change_translation_controls)
        self.translation_target.lineEdit().editingFinished.connect(self.change_translation_controls)
        self.visibility_controls=QWidget();self.visibility_controls.setObjectName('captionVisibility')
        overlay_row=QHBoxLayout(self.visibility_controls)
        overlay_row.setContentsMargins(0,0,0,0);overlay_row.setSpacing(14)
        self.hide_source=VisibilityCheck(tr('原文'));self.hide_translation=VisibilityCheck(tr('译文'))
        self.show_timestamp_box=VisibilityCheck(tr('时间戳'))
        for control in (self.hide_source,self.hide_translation):
            control.setToolTip(tr('同时控制主页历史字幕和桌面字幕；缺少译文时自动保留原文。'))
            control.toggled.connect(self.change_caption_visibility);overlay_row.addWidget(control)
        self.show_timestamp_box.setToolTip(tr('显示或隐藏主页历史字幕中的时间戳。'))
        self.show_timestamp_box.toggled.connect(self.change_caption_visibility);overlay_row.addWidget(self.show_timestamp_box)
        self.sync_caption_visibility()
        self.header=WorkspaceHeader(self.asr_selection,self.translation_controls,self.visibility_controls)
        header_row=self.header_row=QHBoxLayout()
        header_row.setSpacing(6)
        header_row.addWidget(self.header,1)
        header_row.addWidget(self.collapse_button,0,Qt.AlignmentFlag.AlignTop)
        sheet.addLayout(header_row)
        self.header_line=self.separator()
        sheet.addWidget(self.header_line)
        self.more_rows=QPushButton(tr('显示更早的字幕'))
        self.more_rows.setObjectName('quietButton')
        self.more_rows.clicked.connect(self.load_more_rows)
        self.more_rows.hide()
        sheet.addWidget(self.more_rows,0,Qt.AlignmentFlag.AlignLeft)
        self.browser=CaptionView()
        self.browser.setObjectName('transcriptView')
        self.browser.setOpenExternalLinks(False)
        self.browser.followChanged.connect(self.on_caption_follow_changed)
        self.browser.verticalScrollBar().valueChanged.connect(self.on_caption_scrolled)
        self._loading_older=False
        self.pages=QStackedWidget()
        self.welcome=Welcome()
        self.pages.addWidget(self.welcome)
        self.pages.addWidget(self.browser)
        sheet.addWidget(self.pages,1)
        self.build_capture_bar(sheet)
        outer.addWidget(self.track_panel)
        self.state=QLabel(tr('正在准备 NPU…'))
        self.state.setObjectName('eyebrow')
        self.state.setMaximumWidth(280)
        self.state.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Preferred)
        self.footer=QFrame();self.footer.setObjectName('workspaceFooter')
        footer=QHBoxLayout(self.footer);footer.setContentsMargins(8,0,8,0);footer.setSpacing(8)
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
        self.diagnostics.setMaximumWidth(236)
        footer.addWidget(self.diagnostics)
        self.translation_warning=QLabel(tr('翻译 API 不可用'))
        self.translation_warning.setObjectName('translationWarning')
        self.translation_warning.setAlignment(Qt.AlignmentFlag.AlignRight|Qt.AlignmentFlag.AlignVCenter)
        self.translation_warning.hide();footer.addWidget(self.translation_warning)
        self.diagnostics.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Preferred)
        outer.addWidget(self.footer)
        for control in self.centralWidget().findChildren(QWidget):
            if isinstance(control,(QPushButton,QToolButton,QComboBox,QCheckBox)):
                control.setCursor(Qt.CursorShape.PointingHandCursor)
        split.addWidget(self.sheet)
        split.setStretchFactor(0,0)
        split.setStretchFactor(1,1)
        split.setSizes([272,938])
        split.setChildrenCollapsible(False)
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

    @staticmethod
    def separator():
        line=QFrame();line.setObjectName('rule');line.setFixedHeight(1)
        return line

    def build_titlebar(self,main):
        bar=QFrame();bar.setObjectName('workspaceTitlebar')
        row=QHBoxLayout(bar);row.setContentsMargins(14,7,14,7);row.setSpacing(10)
        row.addWidget(BrandMark())
        wordmark=FittedLabel(tr('实时字幕'))
        wordmark.setObjectName('brand')
        row.addWidget(wordmark)
        row.addSpacing(6)
        self.new_button=QPushButton(tr('新建字幕'))
        self.new_button.setObjectName('newSession')
        self.new_button.clicked.connect(self.new_session_view)
        row.addWidget(self.new_button)
        self.sidebar_restore=QPushButton()
        self.sidebar_restore.setObjectName('panelControl')
        self.sidebar_restore.setAccessibleName(tr('▶  显示历史列表'))
        self.sidebar_restore.setToolTip(tr('显示左侧历史列表 · Ctrl+B'))
        self.sidebar_restore.clicked.connect(lambda:self.set_sidebar_visible(True))
        self.sidebar_restore.hide()
        row.addWidget(self.sidebar_restore)
        row.addStretch()
        self.workspace_title=FittedLabel(tr('实时转录'))
        self.workspace_title.setObjectName('workspaceTitle')
        self.workspace_title.setTextFormat(Qt.TextFormat.PlainText)
        row.addWidget(self.workspace_title)
        self.badge=StatusBadge();self.badge.setObjectName('badge')
        self.badge.setText(tr('NPU 加载中'))
        row.addWidget(self.badge,0,Qt.AlignmentFlag.AlignVCenter)
        self.monitor=LiveMonitor()
        row.addWidget(self.monitor)
        row.addStretch()
        self.desktop_button=SwitchButton(tr('桌面字幕'))
        self.desktop_button.set_compact(True)
        self.desktop_button.setAccessibleName(tr('桌面字幕显示开关'))
        self.desktop_button.setToolTip(tr('仅显示或隐藏桌面字幕 · Ctrl+Shift+D；外观与位置在设置 → 桌面字幕'))
        self.desktop_button.toggled.connect(lambda enabled:self.change_desktop(enabled=enabled))
        row.addWidget(self.desktop_button)
        self.export_button=QToolButton()
        self.export_button.setObjectName('exportAction')
        self.export_button.setText(tr('导出'))
        self.export_button.setToolTip(tr('导出当前记录或批量导出多条历史记录；Ctrl+E 快速导出当前记录'))
        self.export_button.clicked.connect(self.open_export)
        self.settings_button=QToolButton()
        self.settings_button.setText(tr('设置'))
        self.settings_button.setToolTip(tr('打开设置 · Ctrl+,'))
        self.settings_button.clicked.connect(self.open_settings)

        self.collapse_button=QToolButton()
        self.collapse_button.setObjectName('panelControl')
        self.collapse_button.setText(tr('折叠'))
        self.collapse_button.setToolTip(tr('折叠或展开顶部控制栏')+' · '+tr('字幕轨道'))
        self.collapse_button.clicked.connect(self.toggle_header)
        for button in (self.settings_button,self.export_button):
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            row.addWidget(button)
        self.titlebar=bar
        bar.installEventFilter(self)
        main.addWidget(bar)

    def build_capture_bar(self,main):
        dock=QFrame();dock.setObjectName('captureBar')
        row=QHBoxLayout(dock);row.setContentsMargins(6,4,0,0);row.setSpacing(10)
        self.preview_frame=QFrame();self.preview_frame.setObjectName('preview')
        self.preview_layout=QVBoxLayout(self.preview_frame)
        self.preview_layout.setContentsMargins(0,0,0,0)
        preview_heading=QHBoxLayout();preview_heading.setSpacing(7)
        self.preview_icon=QLabel()
        preview_heading.addWidget(self.preview_icon)
        caption=QLabel(tr('实时预览'));caption.setObjectName('previewTitle')
        preview_heading.addWidget(caption)
        self.meter=QProgressBar()
        self.meter.setRange(0,100);self.meter.setValue(0)
        self.meter.setTextVisible(False);self.meter.setFixedHeight(4)
        self.meter.setMinimumWidth(26);self.meter.setMaximumWidth(112)
        preview_heading.addWidget(self.meter,1)
        preview_heading.addStretch()
        self.preview_layout.addLayout(preview_heading)
        self.partial=QTextBrowser()
        self.partial.setFrameShape(QFrame.Shape.NoFrame)
        self.partial.document().setDocumentMargin(0)
        self.partial.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.preview_layout.addWidget(self.partial)
        row.addWidget(self.preview_frame,1)
        self.subtitle=QLabel()
        self.subtitle.setObjectName('recordInfo')
        self.subtitle.setTextFormat(Qt.TextFormat.PlainText)
        self.subtitle.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        row.addWidget(self.subtitle,1)
        # Leave the microphone and stop button accessible even in reading mode.
        row.addStretch(0)
        self.source_summary=SourceButton()
        self.source_summary.setObjectName('sourceButton')
        self.source_summary.setAccessibleName(tr('选择音频来源'))
        self.source_summary.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.source_summary.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.source_menu=QMenu(self.source_summary)
        self.source_menu.aboutToShow.connect(self.populate_source_menu)
        self.source_summary.setMenu(self.source_menu)
        row.addWidget(self.source_summary)
        self.start=QPushButton(tr('开始收音'))
        self.start.setObjectName('captureAction')
        self.start.setMinimumWidth(132)
        self.start.setEnabled(False)
        self.start.clicked.connect(self.toggle)
        row.addWidget(self.start)
        main.addWidget(dock)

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
        self.render()

    def sync_caption_visibility(self):
        for control,visible in zip((self.hide_source,self.hide_translation),caption_visibility(self.settings)):
            control.blockSignals(True);control.setChecked(visible);control.blockSignals(False)
        self.show_timestamp_box.blockSignals(True)
        self.show_timestamp_box.setChecked(self.settings.get('show_timestamp',True) is not False)
        self.show_timestamp_box.blockSignals(False)

    def change_caption_visibility(self,*_):
        old=(*caption_visibility(self.settings),self.settings.get('show_timestamp',True) is not False)
        self.settings.update(
            show_source=self.hide_source.isChecked(),
            show_translation=self.hide_translation.isChecked(),
            show_timestamp=self.show_timestamp_box.isChecked(),
        )
        try:save_settings(self.settings)
        except OSError:
            self.settings.update(zip(('show_source','show_translation','show_timestamp'),old));self.sync_caption_visibility()
            self.notify(tr('字幕显示选项未能保存，请检查本机存储空间'));return
        # A settings dialog can remain open while the global controls change.
        if self.dialog:
            self.dialog.settings.update(
                show_source=self.settings['show_source'],
                show_translation=self.settings['show_translation'],
                show_timestamp=self.settings['show_timestamp'],
            )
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

    def style_workspace(self):
        c=self.colors
        rail=sidebar_colors(c)
        for widget,name,color,size in (
            (self.new_button,'plus',rail['title'],19),(self.files_button,'folder',rail['text'],18),
            (self.search_all_button,'search_all',rail['muted'],18),
            (self.sidebar_collapse,'panel_left',rail['muted'],19),(self.sidebar_restore,'panel_left',c['muted'],19),
            (self.retry_button,'refresh',rail['muted'],17),(self.resegment_button,'split',rail['muted'],17),
            (self.undo_resegment_button,'undo',rail['muted'],17),
            (self.export_button,'export',c['accent_text'],17),(self.settings_button,'settings',c['text'],17)):
            widget.setIcon(icon(name,color))
            widget.setIconSize(QSize(size,size))
        self.track_icon.setPixmap(icon('captions',c['accent']).pixmap(19,19))
        self.search_icon.setIcon(icon('search',rail['muted']))
        self.history_symbol.setPixmap(icon('history',rail['muted']).pixmap(30,30))
        self.preview_icon.setPixmap(icon('waveform',c['accent']).pixmap(18,18))
        self.collapse_button.setIcon(icon('chevron_down' if self.header.isHidden() else 'chevron_up',c['muted']))
        for index in range(self.live_model.count()):
            self.live_model.setItemIcon(index,icon('chip',c['accent']))
        target_width=max(110,min(202,self.translation_target.fontMetrics().horizontalAdvance(tr('简体中文'))+44))
        for field,width in ((self.live_model,168),(self.live_language,112),(self.translation_target,target_width)):
            field.setFixedWidth(round(width*min(1.35,max(1,field.fontMetrics().height()/18))))
            widest=max((field.fontMetrics().horizontalAdvance(field.itemText(i)) for i in range(field.count())),default=0)
            field.view().setMinimumWidth(max(field.width(),widest+48))
        self.header.adapt()
        self.refresh_source_summary()

    def refresh_source_summary(self):
        job=self.file_queue.find(self.file_queue.active) if self.file_queue.active else None
        self.source_choices[self.settings['audio_source']['kind']]=dict(self.settings['audio_source'])
        source=self.active_source if self.capturing and self.active_source else self.settings['audio_source']
        desktop=source['kind']=='desktop'
        glyph='monitor' if desktop else 'mic'
        self.chooser.set_source(self.settings['audio_source']['kind'])
        self.welcome.set_source(source['kind'])
        self.source_summary.setIcon(icon('file_audio' if job else glyph,self.colors['text']))
        self.source_summary.setIconSize(QSize(18,18))
        self.source_summary.setText(tr('本地文件') if job else (tr('桌面音频') if desktop else tr('麦克风')))
        if job:
            detail=job['name']+tr('；收音设备选择在文件任务结束后生效')
        else:
            detail=source_label(source)+tr('；点击切换麦克风或桌面音频，具体设备在设置 → 收音设置中选择')
            if self.capturing and source!=self.settings['audio_source']:detail+=tr('（新选择在下次收音生效）')
        self.source_summary.setToolTip(detail)
        self.refresh_capture_action()

    def refresh_capture_action(self):
        busy=bool(self.capturing or self.file_queue.active or self.downloading)
        if self.start.property('busy')!=busy:
            self.start.setProperty('busy',busy)
            self.start.style().unpolish(self.start);self.start.style().polish(self.start)
        self.start.setIcon(icon('stop' if busy else 'record',self.colors['accent_text']))
        self.start.setIconSize(QSize(20,20))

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
            self.settings['audio_source']=old
            self.refresh_source_summary()
            self.notify(tr('音频来源未能保存，请检查本机存储空间'));return
        self.refresh_source_summary()
        self.notify((tr('已选择')+source_label(source))+tr('；')+(tr('下次收音生效') if self.capturing else tr('点击开始收音即可使用')))

    def change_desktop(self,**changes):
        if self.closing:return
        if self.dialog:
            try:options=self.dialog.desktop_editor.values()
            except ValueError:options=dict(self.desktop.options)
            self.dialog.desktop_editor.set_values(dict(options,**changes),emit=True)
            return
        options=normalize_desktop_captions(dict(self.settings['desktop_captions'],**changes))
        self.settings['desktop_captions']=options
        save_settings(self.settings)
        self.desktop.configure(options)
        self.sync_desktop_controls()
        self.refresh_desktop()

    def desktop_position_changed(self,position):
        if self.dialog:
            self.dialog.desktop_editor.set_position(position)
        else:
            self.settings['desktop_captions'].update(position)
            save_settings(self.settings)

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
        margin=max(6,t['content_margin']-5)
        self.main_layout.setContentsMargins(margin,8,margin,4)
        self.main_layout.setSpacing(max(3,t['layout_gap']-3))
        self.sidebar_layout.setSpacing(max(4,t['layout_gap']-2))
        self.preview_layout.setSpacing(5)
        self.style_workspace()
        self.notice.setStyleSheet(f'color:{self.colors["success"]};padding:0;')
        self.translation_warning.setStyleSheet(f'color:{self.colors["warning"]};padding:0;')
        self.render_now(force=force)

    def preview_typography(self,appearance):
        self.appearance=dict(appearance)
        self.apply_colors(self.colors)

    def change_size(self,amount):
        for field in ('english_size','chinese_size'):
            self.settings[field]=max(12,min(72,self.settings[field]+amount))
        save_settings(self.settings)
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
        self.translation_target.lineEdit().setCursorPosition(0)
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
        self.last_partial=''
        self.sessions.clearSelection()
        self.partial.setText(tr('准备就绪。点击开始收音。') if self.ready else tr('正在加载 NPU…'))
        self.render()

    def refresh_sessions(self):
        records=self.history.sessions(self.search.text(),self.session_limit)
        self.history_pages.setCurrentWidget(self.sessions if records else self.no_history)
        if not records:
            self.history_hint.setText(tr('没有匹配的记录') if self.search.text().strip() else tr('暂无历史记录'))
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
        if follow:
            if self.row_limit!=100:self.row_limit=100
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

    def load_more_sessions(self):
        self.session_limit+=100
        self.refresh_sessions()

    def start_command_server(self):
        """Accept command line requests on a pipe scoped to this data directory."""
        from command_line import socket_name
        name=socket_name()
        self._command_buffers={}
        self.command_server=QLocalServer(self)
        self.command_server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        # The caller already owns application.lock before cleaning a stale pipe.
        QLocalServer.removeServer(name)
        self.command_server.newConnection.connect(self.on_command_connection)
        self.command_server.listen(name)

    def on_command_connection(self):
        socket=self.command_server.nextPendingConnection()
        socket.readyRead.connect(lambda s=socket:self.on_command_ready(s))
        socket.disconnected.connect(lambda s=socket:self._command_buffers.pop(id(s),None))
        # The request may already be buffered before readyRead is connected.
        self.on_command_ready(socket)

    def on_command_ready(self,socket):
        data=bytes(socket.readAll()).decode('utf-8','replace')
        if not data:return
        buffer=self._command_buffers.get(id(socket),'')+data
        if len(buffer)>1024*1024:
            self._command_buffers.pop(id(socket),None)
            socket.write((json.dumps({'ok':False,'error':'request too large'},ensure_ascii=False)+'\n').encode('utf-8'))
            socket.flush();socket.disconnectFromServer();return
        if '\n' not in buffer:
            self._command_buffers[id(socket)]=buffer;return
        self._command_buffers.pop(id(socket),None)
        try:
            request=json.loads(buffer.split('\n',1)[0])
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
            if not args:raise ValueError('用法：model <模型ID>')
            self.set_live_asr(args[0],self.settings.get('source_language','auto'))
            return {'asr_model':self.settings.get('asr_model'),'source_language':self.settings.get('source_language')}
        if command=='language':
            if not args:raise ValueError('用法：language <语言ID>')
            self.set_live_asr(self.settings.get('asr_model','parakeet'),args[0])
            return {'asr_model':self.settings.get('asr_model'),'source_language':self.settings.get('source_language')}
        if command=='file-model':
            if not args:raise ValueError('用法：file-model <模型ID>')
            self.file_queue.set_asr_options(args[0],self.file_queue.asr_options['source_language'])
            return dict(self.file_queue.asr_options)
        if command=='file-language':
            if not args:raise ValueError('用法：file-language <语言ID>')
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
            if not self.history.session(args[0]):raise ValueError(tr('请选择一条历史记录'))
            if args[0] in self.history_rows:self.select_session_id(args[0])
            else:self.view_session=args[0];self.row_limit=100;self.render()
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
        if len(text)>40:self.state.setToolTip(text)
        self.state.setVisible(text!=tr('准备就绪'))

    def restart_application(self):
        """Relaunch without shell parsing once the single-instance lock is released."""
        command=([sys.executable,'--delay-launch','3'] if getattr(sys,'frozen',False)
            else [sys.executable,str(Path(sys.argv[0]).resolve()),'--delay-launch','3'])
        flags=(subprocess.CREATE_NO_WINDOW|subprocess.CREATE_NEW_PROCESS_GROUP) if os.name=='nt' else 0
        subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,close_fds=True,creationflags=flags)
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
        self.subtitle.setVisible(reading)
        # Header controls (model, language, audio source, desktop captions) stay
        # visible in every mode; only the bottom live preview and meter hide.
        for widget in (self.preview_frame,self.meter):
            widget.setVisible(not reading)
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
        # Keep the expand action reachable when the options row is hidden.
        if visible:
            self.header_row.addWidget(self.collapse_button,0,Qt.AlignmentFlag.AlignTop)
        else:
            self.titlebar.layout().insertWidget(self.titlebar.layout().indexOf(self.settings_button),self.collapse_button)
        self.collapse_button.show()
        self.header_line.setVisible(visible)
        self.track_panel.setVisible(visible)
        self.collapse_button.setText(tr('折叠') if visible else tr('展开'))
        self.collapse_button.setIcon(icon('chevron_up' if visible else 'chevron_down',self.colors['muted']))

    def eventFilter(self,watched,event):
        if watched is getattr(self,'titlebar',None) and event.type()==QEvent.Type.Resize:
            mode=(Qt.ToolButtonStyle.ToolButtonIconOnly if watched.width()<990
                  else Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            for button in (self.export_button,self.settings_button):
                button.setToolButtonStyle(mode)
        return super().eventFilter(watched,event)

    def seek_caption(self,ident):
        if not self.browser.reveal_row(ident):
            self.notify(tr('目标字幕已被删除，无法定位'))

    def on_caption_scrolled(self,value):
        """Prepend older rows while a paused reader approaches the top."""
        if self.closing or self._loading_older or self.browser.following or not self.more_rows.isVisible():return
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
                    self.browser.request_rebase()
                    self.track.set_segments(older+visible,self.settings)
                    self.browser.set_captions(older+visible,self.colors,dict(self.settings,**self.appearance),
                        reset=False,rebase=True)
                    self._caption_session=sid
                    self.more_rows.setVisible(min(row.get('seq') or 0 for row in older+visible)>1)
                    self.update_partial()
                    return
            self.more_rows.hide()
            return
        self.row_limit+=300
        self.browser.request_rebase()
        self.render()

    def select_session(self,item):
        self._jump=None
        self.view_session=item.data(Qt.ItemDataRole.UserRole)
        self.row_limit=100
        self.retry_button.setEnabled(True)
        self.render()

    def choose_audio(self):
        if self.closing:return
        self.open_files()
        self.file_dialog.choose_files()

    def queue_audio(self,paths):
        if self.closing or not paths:return
        self.open_files()
        self.file_dialog.add_paths(paths)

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
        sid=self.history.create_session(tr('文件 · ')+job['name'],self.profile(),kind='file')
        job['session']=sid;self.file_queue.save()
        self.current_session=self.view_session=sid;self.row_limit=100;self.last_partial=''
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
            self.new_button.setText(tr('新建字幕'));self.meter.setValue(0);self.refresh_source_summary()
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
            'confirmation_wait':self.settings.get('confirmation_wait',3.),
            'final_delivery_enabled':self.settings.get('final_delivery_enabled',True),
            'final_delivery_wait':self.settings.get('final_delivery_wait',4.),
            'final_delivery_words':self.settings.get('final_delivery_words',35),
            'progressive_translation':self.settings.get('progressive_translation',True),
            'progressive_translation_limit':self.settings.get('progressive_translation_limit',2),
            'progressive_translation_interval':self.settings.get('progressive_translation_interval',1.),
            'asr_model':self.settings['asr_model'],'source_language':self.settings['source_language'],
            'feature_backend':self.settings.get('feature_backend','numpy'),'domain_bias':self.settings.get('domain_bias')}))

    def on_event(self,kind,value):
        if kind=='file_event':
            self.on_file_event(value);return
        if kind=='download':
            if not self.downloading:
                self._badge_before_download=self.badge.text()
                self.badge.setText(tr('NPU 加载中'))
            self.downloading=True;self.start.setText(tr('取消下载'));self.start.setEnabled(True)
            total=max(1,value['total']);percent=min(100,int(value['completed']*100/total))
            verb=tr('校验') if value['stage'] in ('verify','verified') else tr('下载')
            self.set_state(f'{verb} {value["model"]} · {percent}%')
            self.state.setToolTip(value['file'])
            self.meter.setValue(percent)
            self.diagnostics.setText(tr('模型 {0:.1f} / {1:.1f} MB').format(value["completed"]/1048576, total/1048576))
        elif kind=='download_done':
            if self.downloading:self.badge.setText(self._badge_before_download)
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
            deferred=isinstance(value,dict) and value.get('deferred')
            self.badge.setText(tr('准备就绪') if deferred else tr('NPU 就绪'))
            self.set_state(tr('准备就绪'))
            self.state.setToolTip('')
            self.partial.setText(tr('等待收音…'))
            self.start.setEnabled(True)
            if isinstance(value,dict) and value.get('load_error'):
                self.set_state(tr('模型加载失败 · 可点击开始收音重试，或在设置中切换模型'))
                self.state.setToolTip(value['load_error'])
                self.notify(tr('完整原因见状态文字提示及本机 model-load-error.log（设置 → 存储与配置可打开目录）'))
                self.badge.setText(tr('需重新加载模型'))
                self.autostart=False
                if value.get('download_cancelled'):
                    self.set_state(tr('下载已取消 · 点击开始收音继续'));self.notify(value['load_error'])
            if self.autostart:
                self.autostart=False
                self.toggle()
            self.file_queue.set_available(bool(self.worker) and not self.capturing and not self.closing)
        elif kind=='listening':
            self.monitor.begin()
            self.refresh_capture_action()
            self.set_state(tr('●  正在收音'))
            self.state.setToolTip('')
            self.badge.setText(tr('NPU 识别中'))
            self.partial.setText(tr('正在聆听…'))
        elif kind=='level':
            if not self._in_tray:
                self.monitor.push_level(value)
                self.meter.setValue(value)
        elif kind=='partial':
            self.last_partial=value['text']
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
            self._maybe_revise_tail(self.current_session)
            self.pump(self.current_session)
            self.schedule_sessions_refresh()
            self.render()
        elif kind=='metrics':
            level=(f' · {value["input_dbfs"]:.0f} → {value["output_dbfs"]:.0f} dBFS' if 'input_dbfs' in value else '')
            self.diagnostics.setText(tr('NPU {0:.0f} ms · 增益 {1:+.1f} dB').format(value["infer_ms"], value.get("gain_db",0))+level)
            self.diagnostics.setToolTip(self.diagnostics.text())
        elif kind=='stopped':
            self.monitor.end()
            self.capturing=False
            self.drafts.entries={k:r for k,r in self.drafts.entries.items() if k[0]!=self.current_session or r['final_id']}
            self.refresh_source_summary()
            self.history.finish(self.current_session)
            self.start.setEnabled(self.ready and not self.closing)
            self.start.setText(tr('开始收音'))
            self.new_button.setText(tr('新建字幕'))
            self.meter.setValue(0)
            self.last_partial=''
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
        if kind in ('download','download_done','download_cancelled'):
            self.refresh_capture_action()
        if kind in ('ready','listening','stopped','error','download','download_done','download_cancelled'):self.sync_tray()

    def update_partial(self):
        if self._in_tray:
            self.workbench_dirty=True;return
        t=normalize_typography(self.appearance.get('typography'))
        self.partial.setFixedHeight(t['preview_height'])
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
            text=tr('已停止收音。') if self.view_session else tr('等待收音…')
        key=(text,self.colors['preview_text'],tuple((k,v) for k,v in t.items() if k.startswith('preview_')))
        if key==self._partial_key:return
        self._partial_key=key
        self.partial.setStyleSheet(f'color:{self.colors["preview_text"]};font-size:{t["preview_size"]}px;')
        self.partial.setPlainText(text)
        self.partial.document().setDocumentMargin(0)
        cursor=QTextCursor(self.partial.document());cursor.select(QTextCursor.SelectionType.Document)
        block=QTextBlockFormat();block.setLineHeight(t['preview_line']*100,QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
        cursor.mergeBlockFormat(block)
        char=QTextCharFormat();char.setFont(make_font(t,'preview',t['preview_size']));char.setForeground(QColor(self.colors['preview_text']))
        cursor.mergeCharFormat(char)

    def offer_draft(self,value):
        if not self.capturing or not self.current_session or not self.settings.get('progressive_translation',True):return
        old=self.drafts.entries.get((self.current_session,value['sentence_id']))
        old_id=old['id'] if old else None
        if value.get('withdraw'):
            self.drafts.add(self.current_session,value)
            if old_id:self.translator.cancel_queued(segment=old_id)
            self.refresh_desktop();self.render();return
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
        self.refresh_desktop()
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
            rev=int(row.get('revision') or 0)
            job_id=f"{row['id']}::r{rev}" if rev>0 else row['id']
            if job_id in self.active_jobs:continue
            row_profile=dict(profile,source_language=row.get('source_language') or 'auto')
            try:self.translator.enqueue(sid,job_id,row['en'],self.history.context(row['id']),row_profile,key)
            except queue.Full:break
            self.active_jobs.add(job_id)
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
        for batch in self.history.pending_batches(sid,run_id,1):
            if self.file_batches.jobs.qsize()>=64:break
            record=self.history.claim_batch(sid,run_id,batch['batch_id'])
            if not record:continue
            job=job_from_record(record,context['rows'],context['profile'],context['key'],
                context['source'],context['target'],context['domain'],history=self.history)
            if not job:
                failed=self.history.fail_batch(sid,run_id,batch['batch_id'],record['claim'],
                    tr('源字幕已变化，本批次未写入译文'))
                if failed.get('run_finished'):
                    self.batch_active_runs.pop(run_id,None);self.batch_contexts.pop(run_id,None)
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
        if current and current.get('target_language')==target:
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
        revision=self.history.translation_revision(sid)
        run=self.history.batch_run(sid)
        retranslate_all=any(row.get('zh') and row.get('target_language',target)!=target for row in rows)
        if run:
            if run.get('target_language')!=target:
                retranslate_all=True;run=None
            elif run['run_id'] in self.batch_active_runs:
                self._fill_batch_queues()
                return True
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
            elif run.get('source_revision')!=revision:
                run=None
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
        if not run or run.get('status')=='completed':return False
        self.file_batches.cancel_run(sid,run['run_id'])
        self.batch_active_runs.pop(run['run_id'],None);self.batch_contexts.pop(run['run_id'],None)
        self.history.cancel_batch_run(sid)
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
            except Exception:continue

    def on_translation(self,sid,ident,text,success):
        if sid.startswith('test:'):
            if self.dialog and self.dialog.isVisible():self.dialog.test_result(text,success)
            else:self.notify((tr('连接正常 · ') if success else tr('连接失败 · '))+text)
            return
        if ident.startswith('draft:'):
            if self.drafts.translated(ident,text,success):
                self.set_translation_status(success,'' if success else text)
                self.refresh_desktop()
                if sid==self.view_session:self.render()
            return
        self.active_jobs.discard(ident)
        base_id,sent_rev=ident,0
        if '::r' in ident:
            cand_id,cand_rev=ident.rsplit('::r',1)
            if cand_rev.isdigit():
                base_id,sent_rev=cand_id,int(cand_rev)
        if ident in self.stale_translation_jobs or base_id in self.stale_translation_jobs or self.history.batch_run(sid):
            self.stale_translation_jobs.discard(ident)
            if ident==base_id:self.stale_translation_jobs.discard(base_id)
            self.pump(sid);self.pump_waiting()
            return
        seg=self.history.segment(base_id)
        if not seg:
            # A deleted session must not strand other work behind a formerly full queue.
            for active_sid in {self.current_session,self.view_session}:
                if active_sid:self.pump(active_sid)
            self.pump_waiting()
            return
        if int(seg.get('revision') or 0)!=sent_rev:
            # Stale reply for an earlier boundary revision; drop it cleanly.
            self.pump(sid);self.pump_waiting()
            return
        self.history.update(base_id,'done' if success else 'failed',text if success else '', '' if success else text)
        if success:self.drafts.finish(base_id)
        self.set_translation_status(success,'' if success else text)
        self.pump(sid)
        if self.current_session and self.current_session!=sid:self.pump(self.current_session)
        self.pump_waiting()
        self.refresh_desktop()
        if sid==self.view_session:self.render()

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

    def _maybe_revise_tail(self,sid):
        """Opportunistically heal the last <=2 live rows without touching older history."""
        if not sid or self.closing or self.resegment_busy(sid):
            return
        if self.settings.get('legacy_segmentation'):
            return
        # history.rows() already returns chronological order (ORDER BY seq).
        tail=self.history.rows(sid,3)
        if len(tail)<2:
            return
        mode=self.settings.get('segmentation','balanced')
        language=self.settings.get('source_language','auto')
        action=None
        used_npu=False
        if mode in ('sentence','record'):
            if not hasattr(self,'_npu_punctuator'):
                self._npu_punctuator=NPUPunctuator()
            if self._npu_punctuator._ensure_loaded():
                used_npu=True
                action=plan_npu_tail_revision(tail,self._npu_punctuator,language=language)
        if not used_npu and action is None:
            action=plan_tail_revision(tail,language=language)
        if not action:
            return
        old_revs={r['id']:int(r.get('revision') or 0) for r in tail if r.get('id') in action['row_ids']}
        queued_status='queued' if self.settings['translate'] else 'disabled'
        updated=self.history.apply_tail_revision(sid,action,queued_status=queued_status)
        if not updated:
            return
        for rid,old_rev in old_revs.items():
            old_job_id=f'{rid}::r{old_rev}' if old_rev>0 else rid
            for _,jid,*_ in self.translator.cancel_queued(session=sid,segment=old_job_id):
                self.active_jobs.discard(jid)
            self.drafts.finish(rid)
        if hasattr(self,'browser'):
            self.browser.request_rebase()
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
        from PySide6.QtWidgets import QProgressDialog
        rows=self.history.rows(sid)
        if not rows:
            self.notify(tr('当前会话没有可重新分句的字幕'));return
        if getattr(self,'_resegment_worker',None) and self._resegment_worker.isRunning():
            self.notify(tr('正在运行本地 AI 重新分句，请稍候'));return
        sample_text=' '.join((r.get('en') or '') for r in rows[:10])
        if is_cjk_text(sample_text):
            self.notify(tr('本地 NPU 标点模型（punctuate-all）暂不支持中文；请使用英文/欧洲语言会话'));return
        if needs_download(PUNCT_MODEL_ID):
            ans=QMessageBox.question(
                self,
                tr('下载本地 NPU 标点模型'),
                tr('重新分句仅使用本地离线 Intel NPU 模型（punctuate-all-fp16，约 555 MB），不会上传字幕文本到云端。\n是否现在下载并继续？'),
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Yes,
            )
            if ans!=QMessageBox.StandardButton.Yes:return
        language=rows[0].get('source_language') or 'auto'
        if not hasattr(self,'_npu_punctuator'):
            self._npu_punctuator=NPUPunctuator()
        progress_dlg=QProgressDialog(tr('正在准备本地 NPU 语义标点模型…'),tr('取消'),0,0,self)
        progress_dlg.setWindowTitle(tr('本地 AI 重新分句'))
        progress_dlg.setWindowModality(Qt.WindowModality.WindowModal)
        progress_dlg.setMinimumDuration(0)
        progress_dlg.show()
        worker=NPUResegmentWorker(rows,language=language,punctuator=self._npu_punctuator,parent=self)
        self._resegment_worker=worker
        progress_dlg.canceled.connect(worker.cancel)

        def _on_progress(label,done,total):
            progress_dlg.setLabelText(label)
            if total>0:
                scale=max(1,total//10000) if total>100000 else 1
                progress_dlg.setMaximum(max(1,total//scale))
                progress_dlg.setValue(min(progress_dlg.maximum(),done//scale))
            else:
                progress_dlg.setMaximum(0)

        def _on_done(new_rows,error,cancelled):
            progress_dlg.hide();progress_dlg.deleteLater()
            self._resegment_worker=None
            if cancelled:
                self.notify(tr('已取消重新分句'));return
            if error or not new_rows:
                QMessageBox.warning(self,tr('重新分句失败'),error or tr('本地 NPU 模型未能生成有效的分句结果'))
                return
            old_texts=[(r.get('en') or '').strip() for r in rows]
            new_texts=[r['text'].strip() for r in new_rows]
            if old_texts==new_texts:
                self.notify(tr('重新分句结果与当前一致'));return
            engine_label=tr('Intel NPU 语义标点模型（4×重叠概率融合）')
            dlg=ResegmentDialog(parent=self,new_rows=new_rows,old_count=len(rows),engine_label=engine_label)
            if dlg.exec()!=ResegmentDialog.DialogCode.Accepted:return
            queued_status='queued' if self.settings['translate'] else 'disabled'
            self.history.apply_full_resegment(sid,new_rows,queued_status=queued_status)
            self.browser.request_rebase();self.render_now()
            if self.settings['translate']:
                self.start_file_translation(sid)
                self.notify(tr('已重新分句（{0} → {1} 条，{2}）并提交重译，可撤销').format(len(rows),len(new_rows),engine_label))
            else:
                self.notify(tr('已重新分句（{0} → {1} 条，{2}），可撤销').format(len(rows),len(new_rows),engine_label))

        worker.progress.connect(_on_progress)
        worker.completed.connect(_on_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()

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
            self.apply_translation_settings(self.dialog.settings)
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
        self.export_dialog.refresh(self.view_session or self.current_session)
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
            QTimer.singleShot(100,self.render_now)

    def render_now(self,force=False):
        self.render_pending=False
        if self.closing:return
        self.apply_reading_mode()
        self.refresh_desktop()
        if self._in_tray or self.isMinimized() or (self.dialog and self.dialog.isVisible() and not force):
            self.workbench_dirty=True
            return
        self.workbench_dirty=False
        c=self.colors
        sid=self.view_session
        session=self.history.session(sid) if sid else None
        self.pages.setCurrentWidget(self.browser if session else self.welcome)
        for button in (self.retry_button,self.resegment_button,self.undo_resegment_button):
            button.setEnabled(bool(session))
        if not session:
            self._jump=None
            self.refresh_translation_warning()
            self._caption_key=None
            self._caption_session=None
            self.browser.clear_state()
            self.track.set_segments([])
            self.subtitle.setText(tr('本地 NPU 转录，云端多语言翻译'))
            self.subtitle.setToolTip('')
            if self._empty_key is None:
                self._empty_key=True
                self.browser.setPlainText(tr('准备好开始了'))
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
                rows=self.history.rows(sid) if self.session_settled(sid) else self.history.rows_around(sid,target['seq'],60,60)
                rows=self.drafts.rows(sid,rows)
                self.refresh_translation_warning(rows)
                seqs=[row.get('seq') for row in rows if row.get('seq') is not None]
                self.more_rows.setVisible(bool(seqs) and min(seqs)>1)
                self._caption_session=sid
                self.browser.consume_rebase()
                self.browser.set_captions(rows,c,dict(self.settings,**self.appearance),reset=True)
                self.track.set_segments(rows,self.settings)
                self.track.set_position(target['start_ms'])
                if not self.browser.reveal_row(jump['id']):
                    self.notify(tr('已打开记录，但目标字幕当前不可见'))
                self.update_partial()
                return
        reset=sid!=self._caption_session
        rebase=self.browser.consume_rebase()
        if reset or self.browser.following or rebase:
            tail_rows=self.history.rows(sid,None if self.session_settled(sid) else self.row_limit)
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
            rows=[by_key.get(row_identity(row),row) for row in visible]
            self.refresh_translation_warning(rows)
            seqs=[row.get('seq') for row in rows if row.get('seq') is not None]
            if seqs:self.more_rows.setVisible(min(seqs)>1)
        self._caption_session=sid
        self.browser.set_captions(rows,c,dict(self.settings,**self.appearance),reset=reset,rebase=rebase)
        self.track.set_segments(rows,self.settings)
        if rows and self.browser.following and sid==self.current_session and (self.capturing or self.file_queue.active):
            self.track.set_position(rows[-1]['start_ms'])
        self.update_partial()

    def changeEvent(self,event):
        super().changeEvent(event)
        if event.type()==QEvent.Type.WindowStateChange:
            if self.isMinimized() and not getattr(self,'closing',False) and getattr(self,'settings',{}).get('minimize_to_tray',True):
                QTimer.singleShot(0,self.hide_to_tray)
            elif getattr(self,'workbench_dirty',False) and not self.isMinimized():self.render()

    def closeEvent(self,event):
        if self._closed:event.accept();return
        self._sessions_refresh_timer.stop()
        if not self._exit_requested and not self.closing and self.settings.get('close_to_tray',True):
            if self.hide_to_tray():event.ignore();return
        inventory=getattr(QApplication.instance(),'_audio_inventory',None)
        running=(self.worker and self.worker.isRunning()) or self.translator.isRunning() or self.file_batches.isRunning() or bool(self.batch_active_runs) or (inventory and inventory.isRunning())
        if running:
            if not self.closing:
                self.closing=True
                self.file_queue.pause(True);self.file_queue.set_available(False)
                if self.file_dialog:self.file_dialog.hide()
                if self.worker:
                    self.worker.quit_requested.set()
                    self.worker.download_cancel.set()
                    self.worker.stop_capture.set()
                    self.worker.file_cancel.set()
                    self.worker.commands.put(None)
                self.interrupt_active_file_translations()
                self.file_batches.stop()
                # Bounded wait: the HTTP helper is daemonized, so the QThread
                # should leave quickly even when a socket is still blocked.
                self.file_batches.wait(1000)
                if hasattr(self.translator,'stop'):self.translator.stop()
                self.sync_tray()
            self.set_state(tr('正在保存并退出…'))
            event.ignore()
            QTimer.singleShot(200,self.close)
        else:
            self.closing=True
            self.file_batches.stop();self.file_batches.wait(1000)
            if self.file_dialog:
                self.file_dialog.close()
                self.file_dialog.deleteLater()
                self.file_dialog=None
            if self.search_dialog:self.search_dialog.close()
            for dialog in list(self.review_dialogs.values()):dialog.close()
            self.desktop.shutdown()
            if self.tray:self.tray.shutdown()
            self.history.finish(self.current_session)
            self.history.close()
            self._closed=True;self.exited.emit()
            event.accept()


def main():
    if '--delay-launch' in sys.argv:
        import time
        index=sys.argv.index('--delay-launch')
        try:delay=float(sys.argv[index+1]) if index+1<len(sys.argv) else 3.0
        except ValueError:delay=3.0
        time.sleep(max(0.0,min(10.0,delay)))
        del sys.argv[index:index+(2 if index+1<len(sys.argv) else 1)]
    # DirectWrite can render thin CJK strokes unevenly at common Windows scales.
    # Respect explicit Qt platform selection, including headless test platforms.
    if sys.platform=='win32' and 'QT_QPA_PLATFORM' not in os.environ and not any(
        arg=='-platform' or arg.startswith('-platform=') for arg in sys.argv[1:]):
        os.environ['QT_QPA_PLATFORM']='windows:fontengine=freetype'
    application=QApplication(sys.argv)
    application.setApplicationName(tr('实时字幕'));application.setApplicationDisplayName(tr('实时字幕'))
    application.setFont(QFont('Microsoft YaHei UI',10))
    application.setStyleSheet(STYLE)
    application.setQuitOnLastWindowClosed(False)
    DATA.mkdir(parents=True,exist_ok=True)
    lock=QLockFile(str(DATA/'application.lock'))
    if not lock.tryLock(0):
        from instance_activation import activate_existing
        if activate_existing():return 0
        QMessageBox.information(None,tr('实时字幕'),tr('程序正在运行或启动中，请点击系统托盘图标恢复窗口；退出后可重新打开。'))
        return 0
    window=Window('--autostart' in sys.argv,start_workers='--ui-test' not in sys.argv,
                  defer_model='--defer-model' in sys.argv)
    from instance_activation import InstanceActivation
    activation=InstanceActivation(window)
    window.exited.connect(activation.close);window.exited.connect(application.quit)
    window.show()
    return application.exec()


if __name__=='__main__':sys.exit(main())
