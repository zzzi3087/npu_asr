"""Input controls and the idle canvas for the subtitle workspace."""
from math import exp, pi, sin
from pathlib import Path

from PySide6.QtCore import Qt, QPointF, QRectF, QSize, Signal
from PySide6.QtGui import (QColor, QLinearGradient, QPainter, QPainterPath,
    QPalette, QPen, QRadialGradient)
from PySide6.QtWidgets import (QAbstractButton, QButtonGroup, QHBoxLayout, QLabel,
    QSizePolicy, QVBoxLayout, QWidget)

from i18n import tr
from studio_icons import icon


def _alpha(color, alpha):
    result = QColor(color)
    result.setAlpha(alpha)
    return result


class SourceChoice(QAbstractButton):
    def __init__(self, kind, title, hint):
        super().__init__()
        self.kind = kind
        self.glyph = 'mic' if kind == 'microphone' else 'monitor'
        self.setText(title)
        self.setToolTip(hint)
        self.setAccessibleDescription(hint)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def sizeHint(self):
        return QSize(105, 53 + self.fontMetrics().height())

    def paintEvent(self, event):
        pal = self.palette()
        accent = pal.color(QPalette.ColorRole.Link)
        text = pal.color(QPalette.ColorRole.WindowText)
        selected = self.isChecked()
        focus = self.hasFocus() and self.window().testAttribute(Qt.WidgetAttribute.WA_KeyboardFocusChange)
        ink = accent if selected else text
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            border = accent if selected or focus else _alpha(text, 75 if self.underMouse() else 8)
            p.setPen(QPen(border, 1.3 if selected else 1))
            p.setBrush(_alpha(accent if selected else text, 28 if selected or self.underMouse() else 13))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 5, 5)
            icon(self.glyph, ink).paint(p, (self.width()-24)//2, 12, 24, 24)
            p.setPen(ink)
            text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, self.width()-8)
            p.drawText(self.rect().adjusted(2, 36, -2, -5), Qt.AlignmentFlag.AlignCenter, text)


class AudioDrop(QAbstractButton):
    filesDropped = Signal(list)

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.setText(tr('导入音频'))
        self.setAccessibleName(tr('打开音频文件'))
        self.setToolTip(tr('音频文件将加入转录队列'))
        self.setAccessibleDescription(self.toolTip())
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.dragging = False

    def sizeHint(self):
        return QSize(216, 57 + self.fontMetrics().height()*2)

    def paintEvent(self, event):
        pal = self.palette()
        active = self.dragging or self.underMouse() or self.hasFocus()
        accent = pal.color(QPalette.ColorRole.Link)
        ink = pal.color(QPalette.ColorRole.WindowText)
        muted = _alpha(ink, 185)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            pen = QPen(accent if active else _alpha(ink, 65), 1)
            pen.setDashPattern([4, 4])
            p.setPen(pen)
            p.setBrush(_alpha(accent if active else ink, 32 if self.dragging else 16 if active else 8))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 5, 5)
            top = max(3, (self.height()-51-self.fontMetrics().height()*2)//2 + 7)
            icon('upload', accent).paint(p, (self.width()-22)//2, top, 22, 22)
            for index, label in enumerate((self.text(), tr('拖入音频文件，或点击选择'))):
                p.setPen(ink if index == 0 else muted)
                height = self.fontMetrics().height()
                line = self.fontMetrics().elidedText(label, Qt.TextElideMode.ElideRight, self.width()-10)
                p.drawText(0, top+25+index*(height+3), self.width(), height, Qt.AlignmentFlag.AlignCenter, line)

    def dragEnterEvent(self, event):
        self.dragging = bool(event.possibleActions() & Qt.DropAction.CopyAction) and any(
            url.isLocalFile() for url in event.mimeData().urls())
        if self.dragging:
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()
        self.update()

    def dragLeaveEvent(self, event):
        self.dragging = False
        self.update()
        event.accept()

    def dropEvent(self, event):
        self.dragging = False
        self.update()
        files = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        files = [f for f in files if Path(f).is_file()]
        if files and event.possibleActions() & Qt.DropAction.CopyAction:
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            self.filesDropped.emit(files)
        else:
            event.ignore()


class AudioChooser(QWidget):
    sourceRequested = Signal(str)

    def __init__(self):
        super().__init__()
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(10)
        choices = QHBoxLayout()
        choices.setSpacing(8)
        self.group = QButtonGroup(self)
        for kind, title, hint in (('microphone', tr('麦克风'), tr('转录你的声音')),
                                  ('desktop', tr('桌面音频'), tr('转录电脑播放的声音'))):
            button = SourceChoice(kind, title, hint)
            self.group.addButton(button)
            choices.addWidget(button, 1)
        self.group.buttonClicked.connect(lambda button: self.sourceRequested.emit(button.kind))
        column.addLayout(choices)
        self.open_audio = AudioDrop()
        column.addWidget(self.open_audio)

    def set_source(self, kind):
        for button in self.group.buttons():
            if button.kind == kind:
                button.setChecked(True)
                return


class InputGraphic(QWidget):
    """An idle audio motif. Actual capture levels appear on the live meter."""
    glyph = 'mic'

    def sizeHint(self):
        return QSize(610, 146)

    def paintEvent(self, event):
        accent = self.palette().color(QPalette.ColorRole.Link)
        second = QColor(accent)
        second.setHsv((accent.hsvHue()+25) % 360, accent.saturation(), accent.value())
        w, h = self.width(), self.height()
        radius = min(h*.278, 41)
        if radius < 1:
            return
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.translate(w/2, h/2)
            glow = QRadialGradient(QPointF(), radius*1.78)
            glow.setColorAt(0, _alpha(accent, 55))
            glow.setColorAt(1, _alpha(accent, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(glow)
            p.drawEllipse(QPointF(), radius*1.78, radius*1.78)
            p.setBrush(Qt.BrushStyle.NoBrush)
            # Offset curves form a fine ribbon on either side of the source.
            for side in (-1, 1):
                p.save()
                p.scale(side, 1)
                gradient = QLinearGradient(radius, 0, w/2, 0)
                gradient.setColorAt(0, _alpha(accent, 0))
                gradient.setColorAt(.22, _alpha(accent, 115))
                gradient.setColorAt(.55, _alpha(second, 95))
                gradient.setColorAt(1, _alpha(second, 0))
                p.setPen(QPen(gradient, .9))
                for i in range(15):
                    path = QPainterPath()
                    for j in range(121):
                        t = j/120
                        x = radius + t*(w/2-radius)
                        envelope = exp(-((t-.39)/.29)**2)
                        phase = t*4.4*pi + i*.135 + side*.8
                        y = radius*envelope*(sin(phase) + .045*(i-7))
                        if j:
                            path.lineTo(x, y)
                        else:
                            path.moveTo(x, y)
                    p.drawPath(path)
                p.restore()
            p.setBrush(_alpha(accent, 19))
            p.setPen(QPen(_alpha(accent, 145), 1.2))
            p.drawEllipse(QPointF(), radius, radius)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(_alpha(accent, 44), 1))
            p.drawEllipse(QPointF(), radius*1.17, radius*1.17)
            half = int(radius*.48)
            icon(self.glyph, accent).paint(p, -half, -half, half*2, half*2)


class Welcome(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName('welcome')
        self.setAccessibleName(tr('字幕预览'))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(6)
        layout.addStretch(9)
        self.art = InputGraphic()
        self.art.setMaximumSize(620, 150)
        self.art.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.art, 0, Qt.AlignmentFlag.AlignHCenter)
        self.title = QLabel()
        self.title.setObjectName('welcomeTitle')
        hint = QLabel(tr('选择音源后，点击「开始收音」'))
        hint.setObjectName('sourceDescription')
        hint.setWordWrap(True)
        for label in (self.title, hint):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(label)
        layout.addStretch(12)

    def set_source(self, kind):
        desktop = kind == 'desktop'
        self.art.glyph = 'monitor' if desktop else 'mic'
        self.art.update()
        self.title.setText(tr('桌面音频') if desktop else tr('麦克风'))
