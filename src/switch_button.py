"""Accessible static toggle; redraw only on normal widget/input changes."""
from i18n import tr
from PySide6.QtCore import Qt,QSize,QRectF
from PySide6.QtGui import QPainter,QPen,QPalette
from PySide6.QtWidgets import QAbstractButton


class SwitchButton(QAbstractButton):
    def __init__(self,text,parent=None):
        super().__init__(parent);self.setText(text);self.setCheckable(True);self.compact=False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus);self.setCursor(Qt.CursorShape.PointingHandCursor)
    def set_compact(self,compact):
        compact=bool(compact)
        if self.compact==compact:return
        self.compact=compact;self.updateGeometry();self.update()
    def _label(self):
        if self.compact:return self.text()
        return self.text()+(tr(' · 开') if self.isChecked() else tr(' · 关'))
    def sizeHint(self):return self.minimumSizeHint()
    def minimumSizeHint(self):
        height=max(32 if self.compact else 36,self.fontMetrics().height()+16)
        return QSize(self.fontMetrics().horizontalAdvance(self._label())+(52 if self.compact else 72),height)
    def paintEvent(self,event):
        painter=QPainter(self);painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        p=self.palette();label=self._label()
        track_w=36 if self.compact else 44;track_h=20 if self.compact else 24
        left=1 if self.compact else 4;right=-(track_w+5) if self.compact else -60
        painter.setPen(p.color(QPalette.ColorRole.WindowText));painter.drawText(self.rect().adjusted(left,0,right,0),Qt.AlignmentFlag.AlignVCenter|Qt.AlignmentFlag.AlignLeft,label)
        track=QRectF(self.width()-track_w-4,(self.height()-track_h)/2,track_w,track_h)
        painter.setPen(Qt.PenStyle.NoPen);painter.setBrush(p.color(QPalette.ColorRole.Link if self.isChecked() else QPalette.ColorRole.Mid))
        painter.drawRoundedRect(track,track_h/2,track_h/2)
        handle=track_h-6
        painter.setBrush(p.color(QPalette.ColorRole.Window if self.isChecked() else QPalette.ColorRole.WindowText));x=track.right()-handle-3 if self.isChecked() else track.left()+3
        painter.drawEllipse(QRectF(x,track.top()+3,handle,handle))
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush);painter.setPen(QPen(p.color(QPalette.ColorRole.Link),1,Qt.PenStyle.DashLine));painter.drawRoundedRect(self.rect().adjusted(1,1,-1,-1),5,5)
