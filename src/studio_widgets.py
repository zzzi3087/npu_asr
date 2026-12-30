"""Small theme-aware controls for the transcription workspace."""
from PySide6.QtCore import Qt, QPointF, QRectF, QSize
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import QCheckBox, QComboBox, QLabel, QSizePolicy, QStyle, QStyleOptionButton, QToolButton, QWidget

from i18n import tr
from studio_icons import icon


class BrandMark(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(27, 28)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(self.palette().link())
            for i, h in enumerate((10, 22, 32, 18, 8)):
                p.drawRoundedRect(QRectF(i * 5.6 + .4, (28 - h*.8) / 2, 3.8, h*.8), 1.9, 1.9)


def draw_chevron(widget):
    with QPainter(widget) as painter:
        color = widget.palette().color(QPalette.ColorRole.Text)
        icon('chevron_down', color).paint(painter, widget.width()-24, (widget.height()-16)//2, 16, 16)


class Selector(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        draw_chevron(self)


class SourceButton(QToolButton):
    def paintEvent(self, event):
        super().paintEvent(event)
        draw_chevron(self)


class VisibilityCheck(QCheckBox):
    """Retain a real checkbox and its accessibility state, adding a legible tick."""
    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.isChecked():
            return
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        rect = self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, opt, self)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.translate(QRectF(rect).center())
            color = self.palette().color(QPalette.ColorRole.Link)
            pen = QPen(QColor('#ffffff' if color.greenF() < .68 and color.lightnessF() < .7 else '#192038'), 1.7)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            path = QPainterPath(QPointF(-3.6, .1))
            path.lineTo(-1.1, 2.8)
            path.lineTo(3.8, -2.8)
            painter.drawPath(path)


class FittedLabel(QLabel):
    """Keep fixed controls usable even with long translations or large fonts."""
    def __init__(self, text):
        super().__init__(text)
        self.setToolTip(text)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)

    def minimumSizeHint(self):
        return QSize(0, super().minimumSizeHint().height())

    def paintEvent(self, event):
        rect = self.contentsRect()
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, rect.width())
        with QPainter(self) as p:
            p.setPen(self.palette().windowText().color())
            p.drawText(rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)


class StatusBadge(QLabel):
    """Use the actual engine status, including warmup and load failures."""
    def setText(self, text):
        super().setText(text)
        if text == tr('需重新加载模型'):
            state = 'warning'
        elif text in (tr('NPU 就绪'), tr('准备就绪')):
            state = 'ready'
        else:
            state = 'busy'
        if self.property('state') != state:
            self.setProperty('state', state)
            self.style().unpolish(self)
            self.style().polish(self)
            self.updateGeometry()
            self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(self.palette().windowText())
            p.drawEllipse(QPointF(13, self.height()/2), 3.4, 3.4)
