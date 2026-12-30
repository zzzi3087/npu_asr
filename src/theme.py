"""Shared application palette, including rich-text subtitles and Qt controls."""
from i18n import tr
import re
from PySide6.QtGui import QColor,QPalette
from typography import normalize_typography,make_font

# All visible application colors resolve through these user-editable roles.
COLOR_ROLES = [
    (tr('背景'),'window_bg',tr('主窗口背景'),'#111824'),
    (tr('背景'),'sidebar_bg',tr('侧栏背景'),'#0b121c'),
    (tr('背景'),'panel_bg',tr('工具栏与面板背景'),'#162131'),
    (tr('背景'),'subtitle_bg',tr('字幕区域背景'),'#111824'),
    (tr('背景'),'preview_bg',tr('实时预览背景'),'#162131'),
    (tr('背景'),'input_bg',tr('输入框与下拉框背景'),'#111c2a'),
    (tr('背景'),'menu_bg',tr('菜单背景'),'#182537'),
    (tr('文字'),'text',tr('全局普通文字'),'#dce5f0'),
    (tr('文字'),'heading',tr('标题与品牌文字'),'#f3f7fc'),
    (tr('文字'),'muted',tr('辅助说明文字'),'#8495ad'),
    (tr('文字'),'disabled_text',tr('禁用状态文字'),'#596c85'),
    (tr('字幕'),'english',tr('原文字幕文字'),'#eff5fc'),
    (tr('字幕'),'chinese',tr('译文字幕文字'),'#85ddc4'),
    (tr('字幕'),'preview_text',tr('实时预览文字'),'#9cafc7'),
    (tr('字幕'),'subtitle_meta',tr('字幕时间与标记文字'),'#627c99'),
    (tr('字幕'),'warning',tr('边界待核与警告文字'),'#d2ad76'),
    (tr('强调与状态'),'accent',tr('强调色、焦点与音量条'),'#78ddc5'),
    (tr('强调与状态'),'accent_hover',tr('强调按钮悬停背景'),'#a3efdd'),
    (tr('强调与状态'),'accent_text',tr('强调按钮文字'),'#092c25'),
    (tr('强调与状态'),'accent_bg',tr('NPU 状态底色'),'#12332f'),
    (tr('强调与状态'),'success',tr('就绪与操作提示文字'),'#67d6bd'),
    (tr('控件'),'button_bg',tr('普通按钮背景'),'#1a2535'),
    (tr('控件'),'hover_bg',tr('按钮与列表悬停背景'),'#25354a'),
    (tr('控件'),'disabled_bg',tr('禁用控件背景'),'#172030'),
    (tr('控件'),'selected_bg',tr('选中项与文字选区背景'),'#1c303b'),
    (tr('控件'),'selected_text',tr('选中项与文字选区文字'),'#e7fcf5'),
    (tr('控件'),'border',tr('边框与分隔线'),'#29394e'),
    (tr('控件'),'border_hover',tr('悬停边框'),'#46627f'),
    (tr('控件'),'scrollbar',tr('滚动条'),'#34475d'),
    (tr('控件'),'track',tr('音量条底色'),'#233247'),
    (tr('提示'),'tooltip_bg',tr('工具提示背景'),'#182537'),
    (tr('提示'),'tooltip_text',tr('工具提示文字'),'#dce5f0'),
]
# Four complete palettes, in light/dark pairs. Keep color semantics consistent:
# neutral reading surfaces, restrained translated text, and a distinct action color.
PALETTE_VALUES={
    # role                 Mist       Ink        Paper      Stone
    'window_bg':('#e4e7ea','#101113','#f4f0e9','#211f1d'),
    'sidebar_bg':('#ffffff','#202125','#eae4da','#1b1917'),
    'panel_bg':('#ffffff','#202125','#fbf7f0','#2b2824'),
    'subtitle_bg':('#f6f8fa','#101113','#fbf7f0','#25221f'),
    'preview_bg':('#ffffff','#202125','#eee7dc','#302b26'),
    'input_bg':('#eff2f5','#303136','#fffaf3','#211e1b'),
    'menu_bg':('#ffffff','#28292d','#fbf7f0','#2b2824'),
    'text':('#24282d','#e4e5e7','#403b35','#e0d7ce'),
    'heading':('#14181a','#f5f6f7','#292621','#f3eae0'),
    'muted':('#545b65','#a5a8af','#6d6459','#b0a396'),
    'disabled_text':('#80878f','#787b83','#978c7e','#7f7369'),
    'english':('#161b21','#f3f4f7','#292621','#f3eae0'),
    'chinese':('#006964','#47dfda','#79583d','#d3b99b'),
    'preview_text':('#434a51','#d1d3d9','#6e5c49','#c6b4a2'),
    'subtitle_meta':('#636872','#9a9ea7','#7b6d5d','#aa9b8c'),
    'warning':('#ad272f','#ff797f','#915523','#e8b57e'),
    'accent':('#007772','#00e4da','#985737','#dfb18b'),
    'accent_hover':('#006560','#55eee5','#7e442a','#ecc6a5'),
    'accent_text':('#ffffff','#081917','#ffffff','#302319'),
    'accent_bg':('#d9f5e9','#183735','#e4e9de','#2c3529'),
    'success':('#106748','#60e6c0','#4d6947','#b4c7a4'),
    'button_bg':('#f3f5f7','#333439','#faf6ef','#302b26'),
    'hover_bg':('#e5eaed','#3b3c42','#e8ddce','#40362d'),
    'disabled_bg':('#eaedf1','#2c2d32','#eae3d9','#2b2622'),
    'selected_bg':('#ceefed','#163c3c','#ebdccb','#493829'),
    'selected_text':('#005653','#78fff5','#65442e','#f2dfcc'),
    'border':('#dfe3e6','#343539','#dcd2c5','#443c34'),
    'border_hover':('#a4acb3','#60636c','#a68d76','#99816b'),
    'scrollbar':('#b5bcc3','#53555c','#b9a792','#716151'),
    'track':('#e9ecf0','#393b41','#e3d8c9','#46392d'),
    'tooltip_bg':('#22272b','#3b3d43','#403b35','#433a31'),
    'tooltip_text':('#f6f7f8','#f2f4f6','#fbf7f0','#f3eae0'),
}
PRESET_NAMES=('雾白','墨夜','米纸','暖岩')
PRESETS={name:{key:values[index] for key,values in PALETTE_VALUES.items()}
    for index,name in enumerate(PRESET_NAMES)}
THEME_FAMILIES={'neutral':(tr('中性黑白'),'雾白','墨夜'),'warm':(tr('柔和暖色'),'米纸','暖岩')}
PRESET_DESCRIPTIONS=(tr('浅灰 · 湖绿'),tr('深灰 · 青绿'),tr('米白 · 棕褐'),tr('暖灰 · 琥珀'))
DEFAULT_COLORS=PRESETS['墨夜']
# The retired blue-tinted dark palette, kept only to migrate saved settings.
LEGACY_INK={'window_bg': '#181b20', 'sidebar_bg': '#14171b', 'panel_bg': '#22262d', 'subtitle_bg': '#1c2026', 'preview_bg': '#242a33', 'input_bg': '#1a1e24', 'menu_bg': '#242830', 'text': '#d6dce5', 'heading': '#edf1f7', 'muted': '#9ca7b7', 'disabled_text': '#687383', 'english': '#edf1f7', 'chinese': '#a4bddc', 'preview_text': '#b0bfd3', 'subtitle_meta': '#99a4b4', 'warning': '#e9bf7a', 'accent': '#9bbbe8', 'accent_hover': '#bad0ef', 'accent_text': '#18263a', 'accent_bg': '#22332f', 'success': '#9bc9b5', 'button_bg': '#272d36', 'hover_bg': '#323c4b', 'disabled_bg': '#22272e', 'selected_bg': '#2b3b53', 'selected_text': '#dce8fa', 'border': '#353c47', 'border_hover': '#75869d', 'scrollbar': '#566375', 'track': '#343e4e', 'tooltip_bg': '#353f4d', 'tooltip_text': '#edf1f7'}



# Only exact matches for the old built-ins migrate. Preserve all edited palettes.
LEGACY_MIST={
    'window_bg':'#f4f5f7','sidebar_bg':'#eceef2','panel_bg':'#fafbfc','subtitle_bg':'#fafbfc',
    'preview_bg':'#e9edf3','input_bg':'#ffffff','menu_bg':'#fafbfc','text':'#303945',
    'heading':'#202833','muted':'#626d7b','disabled_text':'#87909b','english':'#202833',
    'chinese':'#476584','preview_text':'#52647b','subtitle_meta':'#647182','warning':'#966015',
    'accent':'#355f98','accent_hover':'#294d80','accent_text':'#ffffff','accent_bg':'#e3ecea',
    'success':'#2e685a','button_bg':'#f9fafc','hover_bg':'#e2e7ef','disabled_bg':'#e9edf1',
    'selected_bg':'#dce5f2','selected_text':'#2c4567','border':'#d6dce4','border_hover':'#8c9cb2',
    'scrollbar':'#a3afbf','track':'#dfe5ed','tooltip_bg':'#303945','tooltip_text':'#fafbfc',
}
LEGACY_NIGHT={
    'window_bg':'#0d0d0e','sidebar_bg':'#111112','panel_bg':'#18181a','subtitle_bg':'#0f0f10',
    'preview_bg':'#1b1b1d','input_bg':'#1d1d1f','menu_bg':'#1c1c1e','text':'#e8e8ea',
    'heading':'#ffffff','muted':'#a0a0a4','disabled_text':'#6a6a6e','english':'#f5f5f7',
    'chinese':'#f0c987','preview_text':'#b0b0b4','subtitle_meta':'#8a8a8e','warning':'#e6a93c',
    'accent':'#e08a3c','accent_hover':'#f0a45a','accent_text':'#1c1206','accent_bg':'#2b1f10',
    'success':'#8fd0a0','button_bg':'#222224','hover_bg':'#2d2d30','disabled_bg':'#1a1a1c',
    'selected_bg':'#333336','selected_text':'#ffffff','border':'#2e2e31','border_hover':'#4d4d51',
    'scrollbar':'#424246','track':'#28282b','tooltip_bg':'#242427','tooltip_text':'#f2f2f4',
}


LEGACY_LILAC={
    'window_bg':'#f6f7fb','sidebar_bg':'#eef0fa','panel_bg':'#ffffff','subtitle_bg':'#ffffff',
    'preview_bg':'#ffffff','input_bg':'#ffffff','menu_bg':'#ffffff','text':'#30364b',
    'heading':'#181d34','muted':'#646b82','disabled_text':'#858ba1','english':'#1c2139',
    'chinese':'#5147bb','preview_text':'#606882','subtitle_meta':'#697287','warning':'#ad4a26',
    'accent':'#5b50df','accent_hover':'#483dc9','accent_text':'#ffffff','accent_bg':'#dcf6ec',
    'success':'#117357','button_bg':'#ffffff','hover_bg':'#ebebfa','disabled_bg':'#eef0f7',
    'selected_bg':'#e0e2ff','selected_text':'#4539bd','border':'#dfe3ef','border_hover':'#a7aecc',
    'scrollbar':'#c4c9de','track':'#e7e9f4','tooltip_bg':'#222742','tooltip_text':'#f7f7ff',
}
LEGACY_VIOLET={
    'window_bg':'#14151c','sidebar_bg':'#191b25','panel_bg':'#1f212c','subtitle_bg':'#1f212c',
    'preview_bg':'#1f212c','input_bg':'#262938','menu_bg':'#252836','text':'#e3e5f3',
    'heading':'#f6f6ff','muted':'#a6aec6','disabled_text':'#848ca5','english':'#f4f5ff',
    'chinese':'#aea5ff','preview_text':'#bbc1d7','subtitle_meta':'#969db6','warning':'#ffbc8b',
    'accent':'#afa4ff','accent_hover':'#c5bdff','accent_text':'#191538','accent_bg':'#153a35',
    'success':'#79e4c2','button_bg':'#252735','hover_bg':'#303345','disabled_bg':'#242634',
    'selected_bg':'#39355e','selected_text':'#f0eeff','border':'#35394b','border_hover':'#687293',
    'scrollbar':'#555d78','track':'#373b50','tooltip_bg':'#33384d','tooltip_text':'#f5f6ff',
}


def migrate_colors(colors):
    if isinstance(colors,dict):
        for old,name in ((LEGACY_MIST,'墨夜'),(LEGACY_LILAC,'墨夜'),(LEGACY_INK,'墨夜'),
                         (LEGACY_NIGHT,'墨夜'),(LEGACY_VIOLET,'墨夜')):
            if all(colors.get(key)==value for key,value in old.items()):
                return dict(PRESETS[name])
    return colors


COLOR_ROLES=[(group,key,label,DEFAULT_COLORS[key]) for group,key,label,_ in COLOR_ROLES]


def normalize_theme(value=None,strict=False):
    if value is None:return {'follow_system':False,'family':'neutral'}
    if not isinstance(value,dict):
        if strict:raise ValueError(tr('配色模式必须是对象'))
        value={}
    follow=value.get('follow_system',False);family=value.get('family','neutral')
    if type(follow) is not bool:
        if strict:raise ValueError(tr('跟随系统须为布尔值'))
        follow=False
    if not isinstance(family,str) or family not in THEME_FAMILIES:
        if strict:raise ValueError(tr('不支持的配色组'))
        family='neutral'
    return {'follow_system':follow,'family':family}


def effective_colors(colors,options=None,dark=False):
    options=normalize_theme(options)
    if options['follow_system']:
        return dict(PRESETS[THEME_FAMILIES[options['family']][2 if dark else 1]])
    return normalize_colors(colors)


def normalize_colors(values=None):
    result=dict(DEFAULT_COLORS)
    if isinstance(values,dict):
        for key in result:
            value=values.get(key)
            if isinstance(value,str) and re.fullmatch(r'#[0-9a-fA-F]{6}',value.strip()):
                result[key]=value.strip().lower()
    return result


def sidebar_colors(colors):
    """Derive the tool pane colors from the active theme."""
    return dict(title=colors['heading'],text=colors['text'],muted=colors['muted'],quiet=colors['disabled_text'],
                line=colors['border'],field=colors['input_bg'],hover=colors['hover_bg'],
                selected=colors['selected_bg'],active=colors['accent'])


STYLE_TEMPLATE='''
QWidget {background:@window_bg; color:@text; font-family:"Microsoft YaHei UI"; font-size:12px;}
QFrame#sidebar {background:@sidebar_bg; border:0; border-radius:6px;}
QFrame#sidebar QWidget {background:transparent;}
QLabel#brand {font-size:16px; font-weight:700; color:@heading; background:transparent;}
QFrame#sidebar QPushButton#panelControl:hover {background:@rail_hover;}
QFrame#sidebar QPushButton#quietButton {color:@rail_muted;}
QLabel#muted {color:@muted; font-size:11px; background:transparent;}
QLabel#trackIcon {background:transparent;}
QLabel#sectionHeading {font-size:16px; font-weight:600; color:@heading;}
QLabel#dialogHeading {font-size:19px; font-weight:700; padding-bottom:4px;}
QLabel#heading {font-size:20px; font-weight:700; color:@heading;}
QLabel#badge {color:@accent; background:@selected_bg; border:0; border-radius:4px; min-height:16px; padding:3px 9px 3px 22px; font-size:12px; font-weight:600;}
QLabel#badge[state="ready"] {color:@success; background:@accent_bg;}
QLabel#badge[state="warning"] {color:@warning; background:@panel_bg;}
QLabel#eyebrow {color:@accent; font-size:11px; font-weight:600; letter-spacing:1px;}
QPushButton,QToolButton {background:@button_bg; border:1px solid @border; border-radius:6px; padding:4px 10px; color:@text;}
QPushButton:hover,QToolButton:hover {background:@hover_bg; border-color:@border_hover;}
QPushButton:disabled,QToolButton:disabled {color:@disabled_text; background:@disabled_bg; border-color:@border;}
QPushButton#primary {background:@accent; color:@accent_text; border-color:@accent; font-weight:700;}
QPushButton#primary:hover {background:@accent_hover;}
QPushButton#primary:disabled {background:@disabled_bg; color:@disabled_text; border-color:@border;}
QPushButton#quietButton {background:transparent; border:0; color:@muted; padding:2px 5px;}
QPushButton#quietButton:hover {color:@accent;}
QLineEdit,QComboBox,QSpinBox,QDoubleSpinBox,QPlainTextEdit {background:@input_bg; border:1px solid @border; border-radius:6px; padding:8px; selection-background-color:@selected_bg; selection-color:@selected_text;}
QComboBox QLineEdit {padding:0 2px; border:0; background:transparent;}
QLineEdit:focus,QComboBox:focus,QSpinBox:focus,QDoubleSpinBox:focus,QPlainTextEdit:focus {border-color:@accent;}
QAbstractItemView {background:@input_bg; color:@text; selection-background-color:@selected_bg; selection-color:@selected_text;}
QListWidget {background:transparent; border:0; outline:0; padding:1px;}
QListWidget::item {padding:6px 9px; border-radius:6px; margin:1px 0; color:@muted;}
QListWidget::item:selected {background:@selected_bg; color:@selected_text; border-left:3px solid @accent;}
QListWidget::item:hover {background:@hover_bg;}
QListWidget#settingsNavigation::item {padding:9px 9px; margin:2px 0; border-radius:8px; font-size:13px;}
QListWidget#settingsNavigation::item:selected {border:0; background:@selected_bg; color:@selected_text;}
QLineEdit#settingsSearch {padding:7px 5px; border-radius:8px;}
QListWidget#historyList::item {padding:0; margin:2px 0; border-radius:4px;}
QListWidget#historyList::item:selected {border:0; background:@rail_selected;}
QListWidget#historyList::item:!selected:hover {background:@rail_hover;}
QFrame#sidebar QListWidget#historyList {background:transparent; selection-background-color:@rail_selected;}
QFrame#sidebar QToolButton#historyMenu {color:@rail_muted;}
QFrame#sidebar QToolButton#historyMenu:hover {background:@rail_field; color:@rail_title;}
QFrame#historyRow {background:transparent; border:0;}
QFrame#historyRow QLabel {background:transparent;}
QLabel#historyTitle {color:@rail_text; font-weight:600; font-size:13px;}
QLabel#historyDetail {color:@rail_muted; font-size:11px;}
QFrame#historyRow[selected="true"] QLabel {color:@rail_title;}
QToolButton#historyMenu {background:transparent; border:0; padding:0; font-weight:700;}
QToolButton#historyMenu:hover {background:@hover_bg; color:@accent;}
QDialogButtonBox QPushButton {border-radius:8px; min-width:72px; font-size:13px; padding:7px 12px;}
QFrame#rule {background:@border; border:0;}
QFrame#sidebar QFrame#rule {background:@rail_line;}
QPushButton#panelControl,QToolButton#panelControl {
    background:transparent; border:1px solid transparent; border-radius:8px; padding:0;
    min-width:30px; min-height:30px;
}
QPushButton#panelControl:hover,QToolButton#panelControl:hover {background:@selected_bg;}
QFrame#sidebar QPushButton#queueAction {
    font-size:13px; padding:6px 4px; border:0; border-radius:4px; color:@rail_text;
}
QFrame#sidebar QPushButton#queueAction:hover {background:@rail_hover;}
QPushButton#sessionAction {text-align:left; font-size:12px; padding:6px 8px; background:transparent; border:0; border-radius:4px; color:@text;}
QPushButton#sessionAction:hover {background:@hover_bg;}
QPushButton#sessionAction:disabled {color:@disabled_text;}
QFrame#sidebar QLabel#sourceHeading,QLabel#trackHeading {font-size:14px; font-weight:600; color:@heading; background:transparent;}
QFrame#sidebar QLabel#sourceHeading {color:@rail_active;}
QFrame#sidebar AudioChooser {font-size:13px;}
QFrame#sidebar QLabel#historyHeading {font-size:13px; color:@rail_muted; font-weight:600; padding-left:2px;}
QFrame#sidebar QLabel#historyHint {font-size:13px; color:@rail_muted;}
QFrame#sidebar QLineEdit#historySearch {color:@rail_text; background:@rail_field; font-size:13px; border:1px solid transparent; border-radius:4px; padding:6px 4px; placeholder-text-color:@rail_muted;}
QFrame#sidebar QLineEdit#historySearch:focus {border-color:@rail_active;}
QFrame#workspaceTitlebar,QFrame#trackPanel {background:@panel_bg; border:0; border-radius:6px;}
QFrame#workspaceTitlebar QLabel#workspaceTitle {font-size:14px; font-weight:600; color:@heading; background:transparent;}
QFrame#workspaceTitlebar QToolButton,QFrame#workspaceTitlebar QPushButton#newSession {
    background:transparent; border:1px solid transparent; border-radius:4px; padding:5px 9px; font-size:13px;
}
QFrame#workspaceTitlebar QPushButton#newSession {background:@button_bg;}
QFrame#workspaceTitlebar QToolButton:hover,QFrame#workspaceTitlebar QPushButton#newSession:hover {background:@hover_bg;}
QFrame#workspaceTitlebar QToolButton:focus {border-color:@border_hover;}
QFrame#workspaceTitlebar QToolButton#exportAction {background:@accent; color:@accent_text; font-weight:600; padding:5px 16px;}
QFrame#workspaceTitlebar QToolButton#exportAction:hover {background:@accent_hover;}
QFrame#workspaceTitlebar QToolButton#panelControl,QFrame#transcriptSheet QToolButton#panelControl {padding:0;}
QFrame#workspaceTitlebar SwitchButton,QWidget#workspaceHeader SwitchButton {font-size:13px; background:transparent;}
QFrame#transcriptSheet {background:@panel_bg; border:0; border-radius:6px;}
QWidget#workspaceHeader,QWidget#liveAsrSelection,QWidget#captionVisibility,
QWidget#welcome QLabel,QWidget#workspaceHeader SwitchButton,QWidget#translationControls {background:transparent;}
QFrame#transcriptSheet QStackedWidget,QWidget#welcome {background:@subtitle_bg; border-radius:4px;}
QFrame#transcriptSheet QFrame#rule {background:@border;}
QWidget#workspaceHeader QComboBox {
    border:1px solid transparent; border-radius:4px; background:@input_bg;
    font-size:13px; padding:4px 8px; min-height:20px;
}
QWidget#workspaceHeader QComboBox:hover {border-color:@border_hover;}
QWidget#workspaceHeader QComboBox:focus {border-color:@accent;}
QWidget#workspaceHeader QComboBox::drop-down {width:21px; border:0;}
QWidget#workspaceHeader QComboBox::down-arrow {image:none; border:0;}
QWidget#workspaceHeader QComboBox QLineEdit {font-size:13px; padding:0; border:0; background:transparent;}
QWidget#workspaceHeader QComboBox QAbstractItemView {
    background:@menu_bg; color:@text; padding:4px; border:1px solid @border;
    outline:0; selection-background-color:@selected_bg; selection-color:@selected_text;
}
QWidget#workspaceHeader QComboBox QAbstractItemView::item {min-height:27px;}
QWidget#captionVisibility QCheckBox {font-size:13px; spacing:6px; padding:4px 0;}
QWidget#captionVisibility QCheckBox::indicator {width:13px; height:13px; border-radius:3px;}
QWidget#captionVisibility QCheckBox:hover {color:@accent;}
QWidget#welcome QLabel#welcomeTitle {font-size:18px; color:@heading; font-weight:600;}
QWidget#welcome QLabel#sourceDescription {font-size:13px; color:@muted;}
QFrame#captureBar {background:@preview_bg; border:0;}
QFrame#captureBar QFrame#preview {background:transparent; border:0;}
QFrame#captureBar QLabel#recordInfo {background:transparent; color:@muted; font-size:13px;}
QFrame#captureBar QLabel#previewTitle {font-size:13px; color:@heading; font-weight:600;}
QToolButton#sourceButton {border-radius:4px; padding:7px 27px 7px 12px; min-width:76px; min-height:20px; font-size:14px;}
QToolButton#sourceButton::menu-indicator {image:none; width:0; height:0;}
QPushButton#captureAction {background:@accent; border:1px solid @accent; border-radius:4px; color:@accent_text; min-height:20px; padding:7px 14px; font-weight:600; font-size:14px;}
QPushButton#captureAction:hover {background:@accent_hover; border-color:@accent_hover;}
QPushButton#captureAction[busy="true"] {background:@warning; border-color:@warning;}
QPushButton#captureAction:disabled {background:@disabled_bg; border-color:@border; color:@disabled_text;}
QPushButton:focus,QToolButton:focus {border-color:@border_hover;}
QFrame#workspaceFooter {background:@window_bg; border:0;}
QFrame#workspaceFooter QLabel {background:transparent; font-size:12px; padding:0;}
QTextBrowser {background:@subtitle_bg; border:0; padding:0; selection-background-color:@selected_bg; selection-color:@selected_text;}
QTextBrowser#transcriptView {padding:12px 16px; border-radius:4px;}
QFrame#toolbar {background:@panel_bg; border:1px solid @border; border-radius:9px;}
QFrame#preview QLabel {background:transparent;}
QProgressBar {border:0; background:@track; border-radius:2px;}
QProgressBar::chunk {background:@accent; border-radius:2px;}
QCheckBox {spacing:5px; background:transparent; color:@text;}
QCheckBox::indicator {width:13px; height:13px; border:1px solid @border_hover; border-radius:3px; background:@input_bg;}
QCheckBox::indicator:checked {background:@accent; border-color:@accent;}
QCheckBox:disabled {color:@disabled_text;}
QTabWidget::pane {border:1px solid @border; border-radius:7px;}
QTabBar::tab {background:@panel_bg; color:@muted; padding:6px 11px; border-bottom:2px solid transparent;}
QTabBar::tab:selected {color:@accent; border-bottom-color:@accent;}
QMenu {background:@menu_bg; border:1px solid @border; padding:5px; font-size:13px;}
QMenu::item {padding:5px 18px 5px 10px; border-radius:4px; color:@text;}
QMenu::item:selected {background:@selected_bg; color:@selected_text;}
QMenu::separator {height:1px; background:@border; margin:3px;}
QScrollBar:vertical {background:transparent; width:6px; margin:0;}
QScrollBar::handle:vertical {background:@scrollbar; min-height:24px; border-radius:3px;}
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0;}
QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical {background:none;}
QScrollBar:horizontal {background:transparent; height:6px;}
QScrollBar::handle:horizontal {background:@scrollbar; min-width:24px; border-radius:3px;}
QSplitter::handle {background:@window_bg; width:5px;}
QToolTip {background:@tooltip_bg; color:@tooltip_text; border:1px solid @border; padding:4px;}
QScrollArea#colorScroll {border:0; background:transparent;}
QFrame#themeSample {background:@subtitle_bg; border:1px solid @border; border-radius:6px;}
QFrame#themeSample QLabel {background:transparent;}
QLabel#colorValidation {color:@warning;}
'''


def stylesheet(colors=None,typography=None):
    colors=normalize_colors(colors)
    t=normalize_typography(typography)
    roles={**colors,**{'rail_'+k:v for k,v in sidebar_colors(colors).items()}}
    style=re.sub(r'@(\w+)',lambda match:roles[match[1]],STYLE_TEMPLATE)
    style=style.replace('font-family:"Microsoft YaHei UI";',f'font-family:"{t["ui_font"]}"; letter-spacing:{t["ui_letter"]}px;')
    style=re.sub(r'font-size:(\d+)px',lambda m:f'font-size:{round(int(m[1])*t["ui_size"]/12)}px',style)
    style=style.replace('padding:8px;',f'padding:{t["control_padding"]}px;')
    return style+'\nQFrame#preview QTextBrowser {background:transparent;}\n'


STYLE=stylesheet()


def apply_theme(application,colors,typography=None):
    colors=normalize_colors(colors)
    t=normalize_typography(typography)
    # Caption fonts/spacing do not change widget CSS. Avoid regenerating CSS and
    # repolishing every control and font picker for an unrelated subtitle edit.
    theme_key=(tuple(sorted(colors.items())),t['ui_font'],t['ui_size'],t['ui_letter'],t['control_padding'])
    if getattr(application,'_parakeet_theme_key',None)==theme_key:
        cached_style=getattr(application,'_parakeet_stylesheet',None)
        if cached_style is not None and application.styleSheet()==cached_style:return False
    style=stylesheet(colors,t)
    if getattr(application,'_parakeet_theme_key',None)==theme_key and application.styleSheet()==style:
        application._parakeet_stylesheet=style
        return False
    palette=QPalette()
    roles={'Window':'window_bg','WindowText':'text','Base':'input_bg','AlternateBase':'panel_bg',
        'Text':'text','Button':'button_bg','ButtonText':'text','BrightText':'heading',
        'Highlight':'selected_bg','HighlightedText':'selected_text','ToolTipBase':'tooltip_bg',
        'ToolTipText':'tooltip_text','PlaceholderText':'muted','Link':'accent','LinkVisited':'chinese',
        'Light':'border_hover','Midlight':'panel_bg','Mid':'border','Dark':'border','Shadow':'border'}
    for role,key in roles.items():
        palette.setColor(getattr(QPalette.ColorRole,role),QColor(colors[key]))
    palette.setColor(QPalette.ColorGroup.Disabled,QPalette.ColorRole.Text,QColor(colors['disabled_text']))
    palette.setColor(QPalette.ColorGroup.Disabled,QPalette.ColorRole.ButtonText,QColor(colors['disabled_text']))
    if application.palette()!=palette:application.setPalette(palette)
    font=make_font(t,'ui',t['ui_size'])
    if application.font()!=font:application.setFont(font)
    application.setStyleSheet(style)
    application._parakeet_theme_key=theme_key
    application._parakeet_stylesheet=style
    return True
