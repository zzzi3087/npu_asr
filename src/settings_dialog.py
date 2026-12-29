from i18n import tr,LANGUAGES as UI_LANGUAGES
import copy
import json
import uuid
from PySide6.QtCore import Signal, QUrl, Qt, QThread,QEvent
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QHBoxLayout,QFormLayout,QWidget,
    QComboBox,QLineEdit,QPlainTextEdit,QLabel,QPushButton,QCheckBox,QSpinBox,QDoubleSpinBox,QDialogButtonBox,QMessageBox,QFileDialog,QScrollArea,QSizePolicy,QAbstractSpinBox)
from storage import DATA, save_settings, final_delivery_enabled, final_delivery_wait, final_delivery_words
from translation import get_key,save_key,validate_profile,endpoint,capability_status
from theme_editor import ThemeEditor
from typography_editor import TypographyEditor
from config_io import export_configuration,import_configuration
from audio_gain import normalize_agc
from languages import LANGUAGES,TARGETS,ASR_MODELS,PARAKEET_MODELS,supported_language,source_languages,source_language_for_model
from desktop_caption_editor import DesktopCaptionEditor
from settings_pages import SettingsPages,Foldout
from audio_source_editor import AudioSourceEditor
from app_paths import VERSION


class SettingsSave(QThread):
    """Validate optional BPE context and persist credentials/config off the UI thread."""
    def __init__(self,settings,secrets,parent=None):
        super().__init__(parent);self.settings=settings;self.secrets=secrets;self.error='';self.error_page=None
        self.saved_secret_ids={pid for pid,value in (secrets or {}).items() if value}
    def run(self):
        previous_keys={}
        saved_profiles=[]
        try:
            for p in self.settings['profiles']:
                secret=self.secrets.get(p['id'])
                if secret:
                    try:previous_keys[p['id']]=(p,get_key(p))
                    except Exception:previous_keys[p['id']]=(p,None)
                    save_key(p,secret)
                    saved_profiles.append(p['id'])
            save_settings(self.settings)
        except Exception as error:
            for pid in reversed(saved_profiles):
                prof,old_value=previous_keys.get(pid,(None,None))
                if prof is not None and old_value is not None:
                    try:save_key(prof,old_value)
                    except Exception:pass
            self.error=str(error) if isinstance(error,(ValueError,KeyError)) else tr('保存失败，请检查凭据管理器和存储目录')
        finally:self.secrets.clear()


def scroll_page(widget):
    area=QScrollArea();area.setWidgetResizable(True);area.setWidget(widget)
    area.setFrameShape(QScrollArea.Shape.NoFrame)
    area.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Ignored)
    return area


class SettingsDialog(QDialog):
    test_requested = Signal(object,str)
    theme_preview = Signal(object)
    typography_preview = Signal(object)
    gain_preview = Signal(object)
    desktop_preview = Signal(object)

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr('设置 · 实时字幕'))
        self.setMinimumSize(860,620)
        self.resize(1000,740)
        self.settings = copy.deepcopy(settings)
        self.secrets = {}
        self.extra_text = {}
        self.current = None
        self.loading = False
        self.save_job=None
        root = QVBoxLayout(self)
        root.setContentsMargins(24,20,24,20)
        heading = QLabel(tr('工作台设置'))
        heading.setObjectName('dialogHeading')
        heading_row=QHBoxLayout();heading_row.addWidget(heading,1)
        self.app_version_label=QLabel(tr('当前版本：')+VERSION)
        self.app_version_label.setObjectName('muted')
        self.app_version_label.setAccessibleName(tr('当前程序版本'))
        self.app_version_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        heading_row.addWidget(self.app_version_label)
        root.addLayout(heading_row)
        tabs = SettingsPages()
        self.tabs=tabs
        root.addWidget(tabs,1)
        service = QWidget()
        form = QFormLayout(service)
        form.setContentsMargins(16,20,16,16)
        form.setVerticalSpacing(13)
        self.profile = QComboBox()
        self.profile.currentIndexChanged.connect(self.switch_profile)
        add = QPushButton(tr('＋ 新服务'))
        add.clicked.connect(self.new_profile)
        line = QHBoxLayout()
        line.addWidget(self.profile,1)
        line.addWidget(add)
        form.addRow(tr('服务配置'),line)
        self.name = QLineEdit()
        form.addRow(tr('服务名称'),self.name)
        self.protocol = QComboBox()
        self.protocol.addItem('OpenAI · Chat Completions','openai')
        self.protocol.addItem('Anthropic · Messages','anthropic')
        form.addRow(tr('接口格式'),self.protocol)
        self.url = QLineEdit()
        self.url.setPlaceholderText(tr('https://your-api.example/v1 或完整接口地址'))
        form.addRow(tr('API 地址'),self.url)
        self.model = QLineEdit()
        self.model.setPlaceholderText(tr('填写该服务提供的模型 ID'))
        form.addRow(tr('模型 ID'),self.model)
        self.reasoning = QComboBox()
        for text,value in [(tr('自动 · 按服务与模型启用'),'auto'),(tr('关闭思考'),'off'),
                (tr('低推理强度'),'low'),(tr('中推理强度'),'medium'),(tr('高推理强度'),'high'),
                (tr('最高强度 max / 最大预算'),'max')]:
            self.reasoning.addItem(text,value)
        self.reasoning.setToolTip(tr('仅用于本地音频文件的批量翻译；实时字幕保持现有行为。无法确认能力的第三方服务在自动或强度模式下会明确报错，不会静默降级为非思考。'))
        form.addRow(tr('思考模式 · 文件批量翻译'),self.reasoning)
        self.reasoning_status=QLabel(tr('填写 API 地址和模型 ID 后显示实际发送的思考参数。'))
        self.reasoning_status.setWordWrap(True);self.reasoning_status.setObjectName('muted')
        form.addRow(self.reasoning_status)
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow(tr('API 密钥'),self.key)
        advanced = QWidget()
        advanced_form = QFormLayout(advanced)
        advanced_form.setContentsMargins(20,24,20,20)
        advanced_form.setVerticalSpacing(18)
        self.auth = QComboBox()
        for text,value in [(tr('自动选择'),'auto'),('Authorization: Bearer','bearer'),('x-api-key','x-api-key'),('api-key','api-key'),(tr('无需密钥（本地服务）'),'none')]:
            self.auth.addItem(text,value)
        advanced_form.addRow(tr('认证方式'),self.auth)
        self.version = QLineEdit()
        advanced_form.addRow(tr('Anthropic 版本'),self.version)
        self.workspace = QLineEdit()
        self.workspace.setPlaceholderText(tr('可选 · anthropic-workspace-id'))
        advanced_form.addRow(tr('Anthropic 工作区'),self.workspace)
        self.extra = QPlainTextEdit()
        self.extra.setMinimumHeight(150)
        self.extra.setMaximumHeight(220)
        self.extra.setPlaceholderText('{"max_tokens": 1200}')
        advanced_form.addRow(tr('额外参数 · JSON'),self.extra)
        advanced_note = QLabel(tr('可填写服务支持的采样、输出长度等参数。model、messages、system 和 stream 由程序管理。'))
        advanced_note.setWordWrap(True)
        advanced_note.setObjectName('muted')
        advanced_form.addRow(advanced_note)
        self.enabled = QCheckBox(tr('启用云端字幕翻译'))
        self.enabled.setChecked(settings['translate'])
        form.insertRow(0,self.enabled)
        self.file_translate_default=QCheckBox(tr('新添加的本地文件默认转录后翻译'))
        self.file_translate_default.setChecked(settings.get('file_translate_default',True))
        self.file_translate_default.setToolTip(tr('每个文件仍可在队列中单独勾选；关闭后可在查看字幕时手动补译。'))
        form.addRow(self.file_translate_default)
        self.progressive=QCheckBox(tr('临时字幕与预译 · 确认后替换'))
        self.progressive.setChecked(settings.get('progressive_translation',True))
        self.progressive.setToolTip(tr('有效句号立即临时显示并尝试预译，句号改变时可修订或撤销。自然从句在约 3 秒且前缀稳定后显示，无标点约 6 秒兜底。原文显示独立于翻译是否可用；确认后的整句译文成功后替换。下次收音生效。'))
        self.show_pending_source=QCheckBox(tr('隐藏原文时，翻译完成前暂时显示原文'))
        self.show_pending_source.setChecked(settings.get('show_pending_source') is True)
        self.show_pending_source.setToolTip(tr('同时用于历史记录与桌面字幕。关闭时等待译文；开启时先显示原文，译文完成后替换。翻译明确失败时仍显示原文。'))
        form.addRow(self.show_pending_source)
        form.insertRow(1,self.progressive)
        self.progressive_limit=QSpinBox();self.progressive_limit.setRange(1,10)
        self.progressive_limit.setValue(settings.get('progressive_translation_limit',2));self.progressive_limit.setSuffix(tr(' 次'))
        self.progressive_limit.setEnabled(self.progressive.isChecked())
        self.progressive.toggled.connect(self.progressive_limit.setEnabled)
        self.progressive_limit.setToolTip(tr('每句最多额外预译的次数，默认 2 次；只限制翻译请求，不限制临时原文的显示修订。整句确认后的翻译不计入。提高次数会增加翻译 API 请求。'))
        form.insertRow(2,tr('每句最多预译'),self.progressive_limit)
        self.progressive_interval=QDoubleSpinBox();self.progressive_interval.setRange(.5,5.)
        self.progressive_interval.setSingleStep(.5);self.progressive_interval.setDecimals(1);self.progressive_interval.setSuffix(tr(' 秒'))
        self.progressive_interval.setValue(settings.get('progressive_translation_interval',1.))
        self.progressive_interval.setEnabled(self.progressive.isChecked())
        self.progressive.toggled.connect(self.progressive_interval.setEnabled)
        self.progressive_interval.setToolTip(tr('默认 1 秒，只限制预译请求的最短间隔，不限制临时原文的显示修订。不额外运行 ASR；实际预译还取决于识别更新和翻译服务。'))
        form.insertRow(3,tr('预译最短间隔'),self.progressive_interval)
        self.test = QPushButton(tr('测试连接'))
        self.test.clicked.connect(self.test_connection)
        self.test_status = QLabel(tr('密钥只保存到 Windows 凭据管理器。更换域名不会沿用旧密钥。'))
        self.test_status.setWordWrap(True)
        self.test_status.setObjectName('muted')
        row = QHBoxLayout()
        row.addWidget(self.test)
        row.addWidget(self.test_status,1)
        form.addRow(row)
        tabs.addTab(scroll_page(service),'翻译服务')
        display = QWidget()
        appearance = QFormLayout(display);self.appearance=appearance
        appearance.setContentsMargins(20,24,20,20)
        appearance.setVerticalSpacing(20)
        self.audio_source_editor=AudioSourceEditor(settings.get('audio_source'))
        appearance.addRow(self.audio_source_editor)
        self.asr_model=QComboBox()
        for name,value in ASR_MODELS:self.asr_model.addItem(tr(name),value)
        self.asr_model.setCurrentIndex(max(0,self.asr_model.findData(settings.get('asr_model','parakeet'))))
        self.asr_model.setToolTip(tr('仅控制实时收音字幕；本地音频文件请在“音频文件 · 队列”中单独选择模型。'))
        appearance.addRow(tr('实时字幕模型'),self.asr_model)
        self.source_language=QComboBox()
        for value,label,_ in LANGUAGES:self.source_language.addItem(tr(label),value)
        self.source_language.setCurrentIndex(max(0,self.source_language.findData(settings.get('source_language','auto'))))
        self.source_language.setToolTip(tr('实时收音的源语言；文件转录语言在本地音频界面独立选择。'))
        appearance.addRow(tr('实时转录语言'),self.source_language)
        self.target_language=QComboBox();self.target_language.setEditable(True)
        for value,label in TARGETS:self.target_language.addItem(tr(label),value)
        selected=settings.get('target_language','简体中文')
        index=self.target_language.findData(selected)
        if index>=0:self.target_language.setCurrentIndex(index)
        else:self.target_language.setEditText(selected)
        form.insertRow(1,tr('翻译目标语言'),self.target_language)
        model_note=QLabel();self.model_note=model_note
        model_note.setWordWrap(True);model_note.setObjectName('muted');appearance.addRow(model_note)
        self.feature_backend=QComboBox()
        self.feature_backend.addItem(tr('CPU · 默认'), 'numpy')
        self.feature_backend.addItem(tr('GPU · FP32 · 实验'), 'gpu')
        self.feature_backend.setCurrentIndex(max(0,self.feature_backend.findData(settings.get('feature_backend','numpy'))))
        feature_note=QLabel(tr('GPU 选项只处理 Parakeet v2 的频谱特征。全部转录网络仍使用 NPU。整机省电效果需结合实际负载测试。下次收音生效。'))
        feature_note.setWordWrap(True);feature_note.setObjectName('muted');self.feature_note=feature_note
        self.typography_editor=TypographyEditor(settings)
        self.typography_editor.changed.connect(self.typography_preview.emit)
        self.en_size=self.typography_editor.fields['english_size']
        self.zh_size=self.typography_editor.fields['chinese_size']
        self.opacity = QSpinBox()
        self.opacity.setRange(40,100)
        self.opacity.setSuffix(' %')
        self.opacity.setValue(settings['opacity'])
        self.topmost = QCheckBox(tr('工作台窗口始终置顶'))
        self.topmost.setChecked(settings['topmost'])
        workbench=QWidget();workbench_layout=QVBoxLayout(workbench);window_form=QFormLayout()
        self.ui_language=QComboBox()
        for code,label in UI_LANGUAGES:self.ui_language.addItem(label,code)
        self.ui_language.setCurrentIndex(max(0,self.ui_language.findData(settings.get('ui_language','zh'))))
        self.ui_language.setToolTip(tr('界面文字的语言；保存后重新启动程序生效。'))
        window_form.addRow(tr('界面语言'),self.ui_language)
        window_form.addRow(tr('工作台不透明度'),self.opacity);window_form.addRow(self.topmost)
        workbench_layout.addLayout(window_form);workbench_layout.addWidget(self.typography_editor,1)
        gain_page=QWidget();gain_form=QFormLayout(gain_page);gain_form.setVerticalSpacing(14)
        self.quiet = QCheckBox(tr('轻声检测增强（下次收音生效）'))
        self.quiet.setChecked(settings['quiet'])
        gain_form.addRow(self.quiet)
        self.interval = QComboBox()
        for title,value in [(tr('目标 0.5 秒 · 自适应'),'0.5'),(tr('目标 0.75 秒 · 自适应'),'0.75'),(tr('目标 1 秒'),'1.0'),(tr('目标 1.5 秒'),'1.5'),(tr('目标 2 秒'),'2.0')]:
            self.interval.addItem(title,float(value))
        self.interval.setCurrentIndex(max(0,self.interval.findData(settings['interval'])))
        self.interval.setToolTip(tr('Parakeet：0.5/0.75 秒会自适应刷新，并在每句最多提前复核两次；其他档位按固定目标刷新。设置是期望节奏，不包含推理和云端翻译耗时，繁忙时会自动放慢。保存后下次收音生效。'))
        appearance.addRow(tr('目标预览间隔'),self.interval)
        self.segmentation=QComboBox()
        for title,value in [(tr('均衡 · 标点与停顿'),'balanced'),(tr('整句优先 · 更少切分'),'sentence'),(tr('低延迟 · 更快提交'),'fast'),
                (tr('记录模式 · 只按完整句提交'),'record')]:
            self.segmentation.addItem(title,value)
        self.segmentation.setCurrentIndex(max(0,self.segmentation.findData(settings.get('segmentation','balanced'))))
        self.segmentation.setToolTip(tr('完整句子优先提交，未完成短语跨停顿拼接。整句优先保留更长上下文；低延迟更早确认停顿。保存后下次收音生效。'))
        appearance.addRow(tr('分句策略'),self.segmentation)
        self.legacy_segmentation=QCheckBox(tr('旧版切分（更碎，备份）'))
        self.legacy_segmentation.setChecked(settings.get('legacy_segmentation') is True)
        self.legacy_segmentation.setToolTip(tr('恢复优化前的切分行为：句中停顿和尚未确认的句号会更早提交，强制提交等待回到 4 秒，字幕更碎。'))
        appearance.addRow(self.legacy_segmentation)
        self.show_uncertain_marks=QCheckBox(tr('显示“边界待核”标记'))
        self.show_uncertain_marks.setChecked(settings.get('show_uncertain_marks') is True)
        self.show_uncertain_marks.setToolTip(tr('默认不显示；开启后在边界不可靠的字幕时间旁显示“边界待核”。'))
        appearance.addRow(self.show_uncertain_marks)
        self.confirmation_wait=QDoubleSpinBox();self.confirmation_wait.setRange(.5,6.)
        self.confirmation_wait.setSingleStep(.5);self.confirmation_wait.setDecimals(1);self.confirmation_wait.setSuffix(tr(' 秒'))
        self.confirmation_wait.setValue(settings.get('confirmation_wait',3.))
        self.confirmation_wait.setToolTip(tr('仅实时 Parakeet v2/v3：默认 3 秒。稳定句子提前提交；降低会更早采用仍可能修正的词，并标记边界待核。是等待目标，不包含识别刷新、推理和翻译耗时；没有可靠句界时仍会保护未完成短语。保存后下次收音生效。'))
        appearance.addRow(tr('Parakeet 字幕确认等待上限'),self.confirmation_wait)
        self.final_delivery=QCheckBox(tr('正式字幕强制提交'))
        self.final_delivery.setChecked(final_delivery_enabled(settings.get('final_delivery_enabled',True)))
        self.final_delivery.setToolTip(tr('对所有实时模型生效。启用后，已说出或已识别但尚未提交的内容按下面两个阈值强制形成正式字幕；任一严格超过即提交。阈值是触发条件，不是单条字幕长度硬上限；完整句末标点仍优先。临时字幕和预译不会因此重置。保存后下次收音生效。'))
        appearance.addRow(self.final_delivery)
        self.final_delivery_wait=QDoubleSpinBox();self.final_delivery_wait.setRange(.5,60.)
        self.final_delivery_wait.setSingleStep(.5);self.final_delivery_wait.setDecimals(1)
        self.final_delivery_wait.setValue(final_delivery_wait(settings.get('final_delivery_wait',6.)))
        self.final_delivery_wait.setToolTip(tr('默认 6 秒。计时从检测到说话开始；仅正式提交会重置计时。需已有可提交文本才会触发；持续 ASR 推理可能延后实际提交。范围 0.5–60 秒。'))
        appearance.addRow(tr('最长等待（秒）'),self.final_delivery_wait)
        self.final_delivery_words=QSpinBox();self.final_delivery_words.setRange(1,500)
        self.final_delivery_words.setValue(final_delivery_words(settings.get('final_delivery_words',35)))
        self.final_delivery_words.setToolTip(tr('默认 35。已识别但尚未提交的英文词数严格超过该阈值即强制提交。阈值是触发条件，不是正式字幕长度上限；完整句末标点仍优先，句子可以超过该词数。按英文词计，不按字母或子词；缩写与连字符复合词计 1 个；中文、泰文等无空格文本按保守词法片段计数，不把单个字符计作英文词，计时阈值仍照常生效。范围 1–500。'))
        appearance.addRow(tr('待提交词数阈值'),self.final_delivery_words)
        self.final_delivery.toggled.connect(self.final_delivery_wait.setEnabled)
        self.final_delivery.toggled.connect(self.final_delivery_words.setEnabled)
        self.final_delivery_wait.setEnabled(self.final_delivery.isChecked())
        self.final_delivery_words.setEnabled(self.final_delivery.isChecked())
        final_note=QLabel(tr('仅统计已说出/已识别但尚未提交的内容：先按句子标点，其次逗号等从句标点，最后按词法边界提交。等待或词数任一严格超过阈值即触发；词数阈值不是字幕长度上限，完整句末标点仍优先。持续 ASR 推理可能延后实际等待。词数按英文词计，缩写和连字符复合词计 1 个；中文、泰文等无空格文本按保守词法片段计数，不把单个字符计作英文词，计时阈值照常生效。'))
        final_note.setWordWrap(True);final_note.setObjectName('muted')
        appearance.addRow(final_note)
        agc=normalize_agc(settings.get('agc'))
        self.agc_enabled=QCheckBox(tr('自动动态增益'));self.agc_enabled.setChecked(agc['enabled'])
        gain_form.addRow(self.agc_enabled)
        gain_advanced=QWidget();gain_advanced_form=QFormLayout(gain_advanced)
        self.agc_fields={}
        for key,label,lo,hi in [('target_db',tr('目标语音电平'),-36,-16),('max_gain_db',tr('最大自动增益'),0,48),
            ('manual_db',tr('手动增益偏置'),-24,24),('ceiling_db',tr('输出峰值上限'),-6,-.2)]:
            field=QDoubleSpinBox();field.setRange(lo,hi);field.setDecimals(1);field.setSuffix(' dBFS' if key in ('target_db','ceiling_db') else ' dB')
            field.setKeyboardTracking(False)
            field.setValue(agc[key]);self.agc_fields[key]=field
            (gain_form if key=='manual_db' else gain_advanced_form).addRow(label,field)
        gain_form.addRow(Foldout(tr('自动增益高级参数'),gain_advanced))
        self.agc_enabled.toggled.connect(lambda:self.gain_preview.emit(self.agc_values()))
        for field in self.agc_fields.values():field.valueChanged.connect(lambda:self.gain_preview.emit(self.agc_values()))
        gain_note=QLabel(tr('自动与手动增益实时作用于音频，取消会恢复。轻声检测增强在下次收音生效。静音时不主动抬升增益，突发大声会限制峰值；增益不能恢复已丢失的信噪比。'))
        gain_note.setWordWrap(True);gain_note.setObjectName('muted');gain_form.addRow(gain_note)
        note = QLabel(tr('音频来源、模型、源语言、更新间隔与分句策略在保存后下次收音生效。翻译目标语言在“翻译服务”；音量增益在本页的折叠面板中。'))
        note.setWordWrap(True)
        note.setObjectName('muted')
        appearance.addRow(note)
        appearance.addRow(tr('Parakeet 音频特征计算'),self.feature_backend);appearance.addRow(feature_note)
        appearance.insertRow(1,Foldout(tr('音量增益'),gain_page))
        tabs.addTab(scroll_page(display),'收音设置')
        tabs.addTab(workbench,'工作台字体')
        self.theme_editor=ThemeEditor(settings.get('colors'),themes=settings.get('saved_themes',[]),options=settings.get('theme'))
        self.theme_editor.preview_changed.connect(self.theme_preview.emit)
        tabs.addTab(self.theme_editor,'工作台配色')
        tabs.addTab(scroll_page(advanced),'接口高级参数')
        history = QWidget()
        history_layout = QVBoxLayout(history)
        history_layout.setContentsMargins(22,26,22,22)
        label = QLabel(tr('历史记录自动保存'))
        label.setObjectName('sectionHeading')
        history_layout.addWidget(label)
        description = QLabel(tr('确认的原文、译文、时间轴和翻译状态保存在本机。重启后可搜索、补译和导出。\n\n原始麦克风音频不录制、不保存。启用云端翻译时，仅发送待翻译文本及少量上下文。'))
        description.setWordWrap(True)
        history_layout.addWidget(description)
        folder = QLabel(str(DATA))
        folder.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        folder.setWordWrap(True)
        folder.setObjectName('muted')
        history_layout.addWidget(folder)
        open_folder = QPushButton(tr('打开本机存储文件夹'))
        open_folder.clicked.connect(lambda:QDesktopServices.openUrl(QUrl.fromLocalFile(str(DATA))))
        history_layout.addWidget(open_folder)
        config_title=QLabel(tr('配置备份与迁移'));config_title.setObjectName('sectionHeading')
        history_layout.addWidget(config_title)
        config_note=QLabel(tr('导出字体、间距、配色方案、收音与服务参数，不含 API 密钥和字幕历史。导入先载入草稿，保存后生效；密钥仍保留在本机凭据管理器。'))
        config_note.setWordWrap(True);config_note.setObjectName('muted');history_layout.addWidget(config_note)
        config_row=QHBoxLayout()
        export_button=QPushButton(tr('导出配置…'));export_button.clicked.connect(self.export_config)
        import_button=QPushButton(tr('导入配置…'));import_button.clicked.connect(self.import_config)
        config_row.addWidget(export_button);config_row.addWidget(import_button);history_layout.addLayout(config_row)
        self.config_status=QLabel('');self.config_status.setWordWrap(True);self.config_status.setObjectName('muted')
        history_layout.addWidget(self.config_status);history_layout.addStretch()
        tabs.addTab(scroll_page(history),'存储与配置')
        self.desktop_editor=DesktopCaptionEditor(settings.get('desktop_captions'))
        self.desktop_editor.changed.connect(self.desktop_preview.emit)
        self.finished.connect(self.desktop_editor.timer.stop)
        self.desktop_tab=tabs.addTab(scroll_page(self.desktop_editor),'桌面字幕')
        background=QWidget();background_layout=QVBoxLayout(background);background_layout.setContentsMargins(16,20,16,16)
        self.close_to_tray=QCheckBox(tr('关闭主窗口时继续在托盘运行'))
        self.close_to_tray.setChecked(settings.get('close_to_tray',True));background_layout.addWidget(self.close_to_tray)
        self.minimize_to_tray=QCheckBox(tr('最小化时隐藏到托盘，不在任务栏显示'))
        self.minimize_to_tray.setChecked(settings.get('minimize_to_tray',True));background_layout.addWidget(self.minimize_to_tray)
        tray_note=QLabel(tr('隐藏窗口后，当前收音、翻译、历史保存和桌面字幕继续运行。\n\n点击托盘图标可恢复窗口；右键菜单可停止收音、显示或隐藏桌面字幕、打开设置或完全退出。\n\n完全退出请在托盘菜单选择“退出”。若系统托盘不可用，关闭窗口会正常退出。'))
        tray_note.setWordWrap(True);tray_note.setObjectName('muted');background_layout.addWidget(tray_note)
        background_layout.addStretch();tabs.addTab(background,'后台与托盘')
        tabs.finalize(['收音设置','翻译服务','接口高级参数','桌面字幕','后台与托盘','工作台字体','工作台配色','存储与配置'])
        tabs.setCurrentIndex(1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(tr('保存设置'))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr('取消'))
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        self.buttons=buttons
        self.save_status=QLabel(tr('所有页面共用草稿；保存后保留，取消撤销。'))
        self.save_status.setObjectName('muted');self.save_status.setWordWrap(True);root.addWidget(self.save_status)
        root.addWidget(buttons)
        for editor in (self.typography_editor,self.theme_editor):self.finished.connect(editor.timer.stop)
        for profile in self.settings['profiles']:
            self.profile.addItem(profile['name'],profile['id'])
        self.profile.setCurrentIndex(max(0,self.profile.findData(settings['selected_profile'])))
        if self.current is None:
            self.switch_profile()
        for field in self.findChildren(QAbstractSpinBox):field.setKeyboardTracking(False)
        for field in self.findChildren(QWidget):
            if isinstance(field,(QAbstractSpinBox,QComboBox)):
                field.setFocusPolicy(Qt.FocusPolicy.StrongFocus);field.installEventFilter(self)
            if isinstance(field,QComboBox):
                field.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
                field.setMinimumContentsLength(12)
        for form in self.findChildren(QFormLayout):
            form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.asr_model.currentIndexChanged.connect(self.update_model_dependencies)
        self.protocol.currentIndexChanged.connect(self.update_dependencies)
        self.protocol.currentIndexChanged.connect(self.update_reasoning_status)
        self.url.textChanged.connect(self.update_reasoning_status)
        self.model.textChanged.connect(self.update_reasoning_status)
        self.reasoning.currentIndexChanged.connect(self.update_reasoning_status)
        self.extra.textChanged.connect(self.update_reasoning_status)
        self.agc_enabled.toggled.connect(self.update_dependencies)
        self.update_model_dependencies()
        self.update_dependencies()

    def update_model_dependencies(self,*_):
        model=self.asr_model.currentData()
        current=source_language_for_model(model,self.source_language.currentData())
        self.source_language.blockSignals(True);self.source_language.clear()
        for value,label,_ in source_languages(model):self.source_language.addItem(tr(label),value)
        self.source_language.setCurrentIndex(self.source_language.findData(current));self.source_language.blockSignals(False)
        parakeet=model in PARAKEET_MODELS
        self.appearance.setRowVisible(self.interval,True)
        self.appearance.setRowVisible(self.confirmation_wait,parakeet)
        self.appearance.setRowVisible(self.feature_backend,model=='parakeet')
        self.appearance.setRowVisible(self.feature_note,model=='parakeet')
        if parakeet:
            self.interval.setToolTip(tr('Parakeet：0.5/0.75 秒会自适应刷新，并在每句最多提前复核两次；其他档位按固定目标刷新。设置是期望节奏，不包含推理和云端翻译耗时，繁忙时会自动放慢。保存后下次收音生效。'))
        else:
            self.interval.setToolTip(tr('期望刷新节奏。首个预览需先累积约 3 秒音频，推理耗时另计；之后实际间隔会按单次推理耗时自动放慢，0.5/0.75 秒不保证达到。停顿或停止后重新说话，首个预览重新从约 3 秒音频开始；只有连续长语音才保留放慢。不包含云端翻译。保存后下次收音生效。'))
        notes={
            'parakeet':tr('Parakeet v2 仅支持英语；转录神经网络使用 NPU。'),
            'parakeet-v3':tr('Parakeet v3 只能自动识别 25 种欧洲语言（模型没有语言条件输入，无法强制指定单一语言）；需要强制语言请选择 Qwen3-ASR 或 Mega-ASR。转录神经网络使用 NPU。'),
            'qwen3-asr-1.7b':tr('Qwen 支持多语言；首个预览需先累积约 3 秒音频，推理耗时另计。之后按“目标预览间隔”刷新，实际会随推理耗时自动放慢；0.5/0.75 秒不保证达到。时间轴为近似值，转录神经网络使用 NPU。'),
            'mega-asr':tr('Mega 支持多语言与抗噪；首个预览需先累积约 3 秒音频，推理耗时另计。之后按“目标预览间隔”刷新，实际会随推理耗时自动放慢；0.5/0.75 秒不保证达到。时间轴为近似值，转录神经网络使用 NPU。')}
        self.model_note.setText(notes.get(model,''))

    def update_dependencies(self,*_):
        anthropic=self.protocol.currentData()=='anthropic'
        self.version.setEnabled(anthropic);self.workspace.setEnabled(anthropic)
        for key,field in self.agc_fields.items():field.setEnabled(key=='manual_db' or self.agc_enabled.isChecked())

    def update_reasoning_status(self,*_):
        if self.loading or not hasattr(self,'reasoning_status'):return
        if not self.url.text().strip() or not self.model.text().strip():
            self.reasoning_status.setText(tr('填写 API 地址和模型 ID 后显示实际发送的思考参数。'));return
        candidate=dict(self.current or {},protocol=self.protocol.currentData(),
            base_url=self.url.text().strip(),model=self.model.text().strip(),
            reasoning=self.reasoning.currentData())
        try:
            extra=json.loads(self.extra.toPlainText() or '{}')
            if isinstance(extra,dict):candidate['extra']=extra
        except ValueError:pass
        try:self.reasoning_status.setText(capability_status(candidate))
        except Exception:self.reasoning_status.setText(tr('⚠ 无法读取思考能力；自动模式不会静默降级。'))

    def eventFilter(self,field,event):
        if event.type()==QEvent.Type.Wheel and not field.hasFocus():
            parent=field.parentWidget()
            while parent and not isinstance(parent,QScrollArea):parent=parent.parentWidget()
            if parent:
                delta=event.pixelDelta().y() or event.angleDelta().y()/2
                bar=parent.verticalScrollBar();bar.setValue(bar.value()-int(delta));event.accept();return True
        return super().eventFilter(field,event)

    def stash(self):
        if self.loading or not self.current:
            return
        p = self.current
        p.update(name=self.name.text().strip(),protocol=self.protocol.currentData(),base_url=self.url.text().strip(),
            model=self.model.text().strip(),auth=self.auth.currentData(),api_version=self.version.text().strip(),
            workspace=self.workspace.text().strip(),reasoning=self.reasoning.currentData())
        self.secrets[p['id']] = self.key.text().strip()
        self.extra_text[p['id']] = self.extra.toPlainText().strip() or '{}'
        idx=self.profile.findData(p['id'])
        if idx>=0 and self.profile.itemText(idx)!=p['name']:
            self.profile.setItemText(idx,p['name'])
        try:p['extra'] = json.loads(self.extra_text[p['id']])
        except ValueError:pass

    def switch_profile(self,*_):
        self.stash()
        ident = self.profile.currentData()
        self.current = next((p for p in self.settings['profiles'] if p['id']==ident),None)
        if not self.current:return
        self.loading = True
        p = self.current
        self.name.setText(p['name'])
        self.protocol.setCurrentIndex(max(0,self.protocol.findData(p['protocol'])))
        self.url.setText(p['base_url'])
        self.model.setText(p['model'])
        self.key.setText(self.secrets.get(p['id'],''))
        self.key.setPlaceholderText(tr('留空保留本机已有密钥；新服务请填写密钥'))
        self.auth.setCurrentIndex(max(0,self.auth.findData(p.get('auth','auto'))))
        self.version.setText(p.get('api_version','2023-06-01'))
        self.workspace.setText(p.get('workspace',''))
        self.reasoning.setCurrentIndex(max(0,self.reasoning.findData(p.get('reasoning','auto'))))
        self.extra.setPlainText(self.extra_text.get(p['id'],json.dumps(p.get('extra',{}),ensure_ascii=False,indent=2)))
        self.loading = False
        self.update_reasoning_status()

    def new_profile(self):
        self.stash()
        p = {'id':uuid.uuid4().hex,'name':tr('自定义服务'),'protocol':'openai','base_url':'','model':'',
             'auth':'auto','api_version':'2023-06-01','workspace':'','reasoning':'auto','extra':{}}
        self.settings['profiles'].append(p)
        self.profile.addItem(p['name'],p['id'])
        self.profile.setCurrentIndex(self.profile.count()-1)

    def current_valid(self):
        self.stash()
        self.current['extra'] = json.loads(self.extra.toPlainText() or '{}')
        validate_profile(self.current)
        return copy.deepcopy(self.current)

    def test_connection(self):
        try:
            profile = self.current_valid()
            profile.update(self.language_values())
            key = self.key.text().strip() or get_key(profile)
        except Exception as error:
            self.test_status.setText(str(error) if isinstance(error,(ValueError,KeyError)) else tr('无法读取密钥，请重新填写'))
            return
        self.test.setEnabled(False)
        self.test_status.setText(tr('正在测试…'))
        self.test_requested.emit(profile,key)

    def test_result(self,text,success):
        self.test.setEnabled(True)
        self.test_status.setText((tr('连接成功 · ') if success else tr('连接失败 · '))+text)

    def agc_values(self):
        return normalize_agc(dict(enabled=self.agc_enabled.isChecked(),**{key:field.value() for key,field in self.agc_fields.items()}))

    def language_values(self):
        current=self.target_language.currentData()
        target=current if self.target_language.currentIndex()>=0 and self.target_language.currentText()==self.target_language.itemText(self.target_language.currentIndex()) else self.target_language.currentText().strip()
        if not target or len(target)>80:raise ValueError(tr('请填写有效目标语言'))
        source=self.source_language.currentData();model=self.asr_model.currentData()
        if not supported_language(model,source):raise ValueError(tr('所选模型不支持此转录语言'))
        return dict(asr_model=model,source_language=source,target_language=target,agc=self.agc_values(),feature_backend=self.feature_backend.currentData())

    def draft(self):
        self.stash()
        result=copy.deepcopy(self.settings)
        for profile in result['profiles']:
            try:
                profile['extra']=json.loads(self.extra_text.get(profile['id'],json.dumps(profile.get('extra',{}))))
                if not isinstance(profile['extra'],dict):raise ValueError('JSON object required')
            except ValueError:
                self.profile.setCurrentIndex(self.profile.findData(profile['id']));self.tabs.setCurrentIndex(4)
                raise ValueError(tr('服务“')+profile['name']+tr('”的额外 JSON 参数格式无效')) from None
        result.update(self.typography_editor.values())
        result.update(self.language_values())
        result['desktop_captions']=self.desktop_editor.values()
        result['audio_source']=self.audio_source_editor.values()
        result.update(selected_profile=self.current['id'],translate=self.enabled.isChecked(),
            file_translate_default=self.file_translate_default.isChecked(),
            show_pending_source=self.show_pending_source.isChecked(),
            progressive_translation=self.progressive.isChecked(),
            progressive_translation_limit=self.progressive_limit.value(),
            progressive_translation_interval=self.progressive_interval.value(),
            close_to_tray=self.close_to_tray.isChecked(),minimize_to_tray=self.minimize_to_tray.isChecked(),
            ui_language=self.ui_language.currentData(),
            opacity=self.opacity.value(),topmost=self.topmost.isChecked(),quiet=self.quiet.isChecked(),
            interval=self.interval.currentData(),segmentation=self.segmentation.currentData(),
            legacy_segmentation=self.legacy_segmentation.isChecked(),
            show_uncertain_marks=self.show_uncertain_marks.isChecked(),
            confirmation_wait=self.confirmation_wait.value(),
            final_delivery_enabled=self.final_delivery.isChecked(),
            final_delivery_wait=self.final_delivery_wait.value(),
            final_delivery_words=self.final_delivery_words.value(),
            colors=self.theme_editor.validated_colors(),theme=dict(self.theme_editor.options),
            saved_themes=copy.deepcopy(self.theme_editor.saved_themes))
        return result

    def export_config(self):
        path,_=QFileDialog.getSaveFileName(self,tr('导出工作台配置'),tr('实时字幕配置.json'),tr('工作台配置 (*.json)'))
        if not path:return
        if not path.lower().endswith('.json'):path+='.json'
        try:export_configuration(self.draft(),path)
        except (OSError,ValueError,TypeError) as error:
            self.config_status.setText(str(error) if isinstance(error,ValueError) else tr('导出失败，请检查文件路径和设置'));return
        self.config_status.setText(tr('已导出配置（不含密钥与历史记录）'))

    def load_draft(self,settings):
        self.settings=copy.deepcopy(settings);self.current=None;self.secrets={};self.extra_text={}
        self.profile.blockSignals(True);self.profile.clear()
        for profile in settings['profiles']:self.profile.addItem(profile['name'],profile['id'])
        self.profile.setCurrentIndex(self.profile.findData(settings['selected_profile']));self.profile.blockSignals(False)
        self.switch_profile()
        self.enabled.setChecked(settings['translate']);self.opacity.setValue(settings['opacity'])
        self.ui_language.setCurrentIndex(max(0,self.ui_language.findData(settings.get('ui_language','zh'))))
        self.file_translate_default.setChecked(settings.get('file_translate_default',True))
        self.progressive.setChecked(settings.get('progressive_translation',True))
        self.show_pending_source.setChecked(settings.get('show_pending_source') is True)
        self.progressive_limit.setValue(settings.get('progressive_translation_limit',2))
        self.progressive_interval.setValue(settings.get('progressive_translation_interval',1.))
        self.topmost.setChecked(settings['topmost']);self.quiet.setChecked(settings['quiet'])
        self.close_to_tray.setChecked(settings.get('close_to_tray',True));self.minimize_to_tray.setChecked(settings.get('minimize_to_tray',True))
        self.interval.setCurrentIndex(max(0,self.interval.findData(settings['interval'])))
        self.segmentation.setCurrentIndex(self.segmentation.findData(settings['segmentation']))
        self.legacy_segmentation.setChecked(settings.get('legacy_segmentation') is True)
        self.show_uncertain_marks.setChecked(settings.get('show_uncertain_marks') is True)
        self.confirmation_wait.setValue(settings.get('confirmation_wait',3.))
        self.final_delivery.setChecked(final_delivery_enabled(settings.get('final_delivery_enabled',True)))
        self.final_delivery_wait.setValue(final_delivery_wait(settings.get('final_delivery_wait',6.)))
        self.final_delivery_words.setValue(final_delivery_words(settings.get('final_delivery_words',35)))
        self.final_delivery_wait.setEnabled(self.final_delivery.isChecked())
        self.final_delivery_words.setEnabled(self.final_delivery.isChecked())
        self.asr_model.blockSignals(True)
        self.asr_model.setCurrentIndex(self.asr_model.findData(settings.get('asr_model','parakeet')))
        self.asr_model.blockSignals(False)
        self.feature_backend.setCurrentIndex(max(0,self.feature_backend.findData(settings.get('feature_backend','numpy'))))
        model=self.asr_model.currentData()
        self.source_language.blockSignals(True);self.source_language.clear()
        for value,label,_ in source_languages(model):self.source_language.addItem(tr(label),value)
        self.source_language.setCurrentIndex(max(0,self.source_language.findData(source_language_for_model(model,settings.get('source_language','auto')))))
        self.source_language.blockSignals(False)
        index=self.target_language.findData(settings.get('target_language','简体中文'))
        if index>=0:self.target_language.setCurrentIndex(index)
        else:self.target_language.setEditText(settings['target_language'])
        agc=normalize_agc(settings.get('agc'));self.agc_enabled.setChecked(agc['enabled'])
        for key,field in self.agc_fields.items():field.setValue(agc[key])
        self.typography_editor.set_values(settings,emit=False)
        self.theme_editor.set_themes(settings['saved_themes'])
        self.theme_editor.set_configuration(settings['colors'],settings.get('theme'))
        self.desktop_editor.set_values(settings.get('desktop_captions'),emit=True)
        self.audio_source_editor.set_values(settings.get('audio_source'))
        self.update_model_dependencies()
        self.update_dependencies()

    def import_config(self):
        path,_=QFileDialog.getOpenFileName(self,tr('导入工作台配置'),'',tr('工作台配置 (*.json)'))
        if not path:return
        try:settings=import_configuration(path)
        except (OSError,ValueError,TypeError,RecursionError) as error:
            self.config_status.setText(str(error) if isinstance(error,ValueError) else tr('导入失败，请检查文件与格式'));return
        self.load_draft(settings)
        self.config_status.setText(tr('已载入配置草稿。可检查服务地址及外观，点击“保存设置”后生效；取消则撤销。'))

    def save(self):
        if self.save_job and self.save_job.isRunning():return
        try:
            try:self.language_values()
            except ValueError:
                current_t=self.target_language.currentData()
                target_t=current_t if self.target_language.currentIndex()>=0 and self.target_language.currentText()==self.target_language.itemText(self.target_language.currentIndex()) else self.target_language.currentText().strip()
                if not target_t or len(target_t)>80:
                    self.tabs.setCurrentIndex(0)
                else:
                    self.tabs.setCurrentIndex(1)
                raise
            try:self.typography_editor.values()
            except ValueError:
                self.tabs.setCurrentWidget(self.typography_editor)
                raise
            try:self.desktop_editor.values()
            except ValueError:
                self.tabs.setCurrentIndex(self.desktop_tab)
                raise
            try:self.audio_source_editor.values()
            except ValueError:
                self.tabs.setCurrentIndex(1)
                raise
            try:self.theme_editor.validated_colors()
            except ValueError:
                self.tabs.setCurrentWidget(self.theme_editor)
                raise
            candidate=self.draft()
            if self.enabled.isChecked():
                validate_profile(next(p for p in candidate['profiles'] if p['id']==candidate['selected_profile']))
            for p in candidate['profiles']:
                if self.secrets.get(p['id']):
                    endpoint(p)
        except Exception as error:
            self.save_status.setText(str(error) if isinstance(error,(ValueError,KeyError)) else tr('设置未保存，请检查输入'))
            return
        self.tabs.setEnabled(False);self.buttons.setEnabled(False);self.save_status.setText(tr('正在验证并保存设置…'))
        for editor in (self.typography_editor,self.theme_editor,self.desktop_editor):editor.timer.stop()
        self.save_job=SettingsSave(candidate,dict(self.secrets),self)
        self.save_job.finished.connect(self.saved)
        self.save_job.start()

    def saved(self):
        if self.save_job.error:
            self.tabs.setEnabled(True);self.buttons.setEnabled(True);self.save_status.setText(self.save_job.error)
            if self.save_job.error_page is not None:self.tabs.setCurrentIndex(self.save_job.error_page)
            return
        self.settings=self.save_job.settings;self.secrets.clear();self.key.clear();self.accept()

    def reject(self):
        if self.save_job and self.save_job.isRunning():
            self.save_status.setText(tr('正在完成保存，请稍候…'));return
        super().reject()
