"""A time ruler and a navigable lane of actual caption intervals."""
from bisect import bisect_right
from html import escape

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPalette, QPen, QPolygonF
from PySide6.QtWidgets import QScrollBar, QSizePolicy, QWidget

from caption_visibility import caption_visibility, visible_caption_pair
from i18n import tr


def _stamp(ms):
    minutes, seconds = divmod(ms // 1000, 60)
    hours, minutes = divmod(minutes, 60)
    return (f'{hours:02d}:' if hours else '') + f'{minutes:02d}:{seconds:02d}'


def _fade(color, alpha):
    copy = QColor(color)
    copy.setAlphaF(alpha)
    return copy


class CaptionTrack(QWidget):
    # Durable segments have UUID strings and drafts use prefixed IDs.
    seekRequested = Signal(object)
    _margin = 14
    _scale = 48 / 1000  # pixels per millisecond

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('captionTrack')
        self.setMinimumHeight(96)
        self.setMaximumHeight(130)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._clips = []
        self._starts = []
        self._position = 0
        self._session = None
        self._hover = -1
        self._scroll = QScrollBar(Qt.Orientation.Horizontal, self)
        self._scroll.setStyleSheet('QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {width:0;}')
        self._scroll.setSingleStep(1000)
        self._scroll.valueChanged.connect(self._clear_hover)
        self._scroll.hide()

    def sizeHint(self):
        return QSize(640, 108)

    def set_segments(self, rows, settings=None):
        settings = settings or {}
        visibility = caption_visibility(settings)
        clips = []
        for row in rows:
            start = max(0, int(row['start_ms']))
            end = max(start + 1, int(row['end_ms']))
            pair = visible_caption_pair(row.get('en'), row.get('zh'), *visibility,
                status=row.get('status'), show_pending_source=settings.get('show_pending_source') is True)
            lines = tuple(' '.join(text.split()) for text in pair if text)
            clips.append((start, end, row['id'], lines))
        clips.sort(key=lambda clip: clip[0])
        session = rows[0].get('session_id') if clips else None
        if self._clips == clips and self._session == session:
            return
        if session != self._session or not clips:
            self._position = 0
            self._scroll.setValue(0)
        self._session, self._clips = session, clips
        self._starts = [clip[0] for clip in clips]
        self._clear_hover()
        self._fit_scroll()
        if clips and self._position < self._starts[0] and self._starts[0] > self._span():
            self.set_position(self._starts[0])
        self.update()

    def set_position(self, ms):
        self._position = max(0, int(ms))
        self._fit_scroll()
        offset = self._scroll.value()
        if not offset <= self._position <= offset + self._span():
            self._scroll.setValue(self._position - self._span() // 2)
        self.update()

    def _span(self):
        return max(1, int((self.width() - 2 * self._margin) / self._scale))

    def _fit_scroll(self):
        span = self._span()
        end = max(self._position, self._clips[-1][1] if self._clips else 0)
        self._scroll.setPageStep(span)
        self._scroll.setRange(0, max(0, end - span))
        self._scroll.setVisible(end > span)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        follow = self._scroll.value() <= self._position <= self._scroll.value() + self._scroll.pageStep()
        self._scroll.setGeometry(self._margin, self.height()-8, self.width()-2*self._margin, 6)
        self._fit_scroll()
        if follow and self._position > self._scroll.value() + self._span():
            self._scroll.setValue(self._position - self._span() // 2)

    def _x(self, ms):
        return self._margin + (ms - self._scroll.value()) * self._scale

    def _hit(self, point):
        if (point.y() < 38 or point.y() > self.height()-12 or
                point.x() < self._margin or point.x() > self.width()-self._margin):
            return -1
        ms = self._scroll.value() + (point.x() - self._margin) / self._scale
        index = bisect_right(self._starts, ms) - 1
        return index if index >= 0 and ms < self._clips[index][1] else -1

    def _clear_hover(self):
        self._hover = -1
        self.unsetCursor()
        self.setToolTip('')
        self.update()

    def leaveEvent(self, event):
        self._clear_hover()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event):
        index = self._hit(event.position())
        if index == self._hover:
            return
        if index < 0:
            self._clear_hover()
            return
        self._hover = index
        start, end, _, lines = self._clips[index]
        self.setToolTip('<br>'.join([f'{_stamp(start)} – {_stamp(end)}', *map(escape, lines)]))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update()

    def _seek(self, index):
        start, _, ident, _ = self._clips[index]
        self.set_position(start)
        self.seekRequested.emit(ident)

    def mousePressEvent(self, event):
        index = self._hit(event.position())
        if index >= 0 and event.button() == Qt.MouseButton.LeftButton:
            self._seek(index)
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if self._clips and event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            index = bisect_right(self._starts, self._position) - 1
            index += 1 if event.key() == Qt.Key.Key_Right else -1
            self._seek(max(0, min(len(self._clips)-1, index)))
            event.accept()
            return
        super().keyPressEvent(event)

    def wheelEvent(self, event):
        if self._scroll.maximum():
            self._scroll.wheelEvent(event)
        else:
            super().wheelEvent(event)

    def paintEvent(self, event):
        palette = self.palette()
        ink = palette.color(QPalette.ColorRole.WindowText)
        dark = ink.lightnessF() > .5
        teal = palette.color(QPalette.ColorRole.Link)
        pointer = QColor('#f6f8fa' if dark else '#23272b')
        offset = self._scroll.value()
        right = offset + self._span()
        lane = QRectF(self._margin, 38, self.width()-2*self._margin, self.height()-50)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            font = QFont('Consolas')
            font.setPixelSize(11)
            p.setFont(font)
            for ms in range((offset+199)//200*200, right+1, 200):
                x = self._x(ms)
                major = ms % 2000 == 0
                p.setPen(_fade(ink, .45 if major else .2))
                p.drawLine(QPointF(x, 31), QPointF(x, 22 if major else 27))
                if major:
                    stamp = _stamp(ms)
                    label_end = x+10+p.fontMetrics().horizontalAdvance(stamp)
                    if label_end < self.width() and not x+4 < self._x(self._position) < label_end+6:
                        p.setPen(_fade(ink, .72))
                        p.drawText(QPointF(x+10, 17), stamp)

            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_fade(ink, .07 if dark else .05))
            p.drawRoundedRect(lane, 5, 5)
            font = self.font()
            font.setPixelSize(12)
            p.setFont(font)
            if not self._clips:
                p.setPen(_fade(ink, .62))
                p.drawText(lane, Qt.AlignmentFlag.AlignCenter, tr('还没有字幕片段'))
            p.save()
            p.setClipRect(lane)
            first = max(0, bisect_right(self._starts, offset)-1)
            for index in range(first, bisect_right(self._starts, right)):
                start, end, _, lines = self._clips[index]
                active = start <= self._position < end or index == self._hover
                width = max(1, (end-start)*self._scale - 2)
                rect = QRectF(self._x(start)+1, lane.top()+1, width, lane.height()-2)
                p.setBrush(_fade(teal, .33 if active else .18))
                p.setPen(QPen(_fade(teal, 1 if active else .45), 1))
                p.drawRoundedRect(rect, 4, 4)
                text_rect = rect.intersected(lane).adjusted(8, 0, -6, 0)
                if text_rect.width() < 16:
                    continue
                for n, text in enumerate(lines):
                    y = (n - (len(lines)-1)/2) * 18
                    p.setPen(ink if n == 0 else _fade(ink, .78))
                    p.drawText(text_rect.translated(0, y), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                               p.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, int(text_rect.width())))
            p.restore()
            if offset <= self._position <= right:
                x = self._x(self._position)
                p.setPen(QPen(pointer, 1.2))
                p.drawLine(QPointF(x, 17), QPointF(x, lane.bottom()+3))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(pointer)
                p.drawPolygon(QPolygonF([QPointF(x+dx,y) for dx,y in
                                         ((-5,5),(5,5),(5,13),(0,19),(-5,13))]))
