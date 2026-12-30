"""Live input levels and elapsed capture time. No audio samples are retained."""
from collections import deque

from PySide6.QtCore import QElapsedTimer, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QFont, QPainter, QPalette
from PySide6.QtWidgets import QSizePolicy, QWidget


class LiveMonitor(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._levels = deque(maxlen=20)
        self._clock = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._tick)
        self._time = '00:00:00'
        self.hide()

    def sizeHint(self):
        return QSize(180, 34)

    def minimumSizeHint(self):
        return QSize(85, 30)

    def begin(self):
        self._levels.clear()
        self._clock.start()
        self.show()
        self._tick()

    def push_level(self, value):
        if self._clock.isValid() and self.isVisible():
            self._levels.append(max(0, min(100, int(value))))
            self.update()

    def end(self):
        self._timer.stop()
        self._clock.invalidate()
        self._levels.clear()
        self._time = '00:00:00'
        self.hide()

    def showEvent(self, event):
        super().showEvent(event)
        self._tick()

    def hideEvent(self, event):
        self._timer.stop()
        self._levels.clear()
        super().hideEvent(event)

    def _tick(self):
        if not self._clock.isValid() or not self.isVisible():
            return
        # A hidden window can skip many ticks. Always derive time from the clock.
        seconds, remainder = divmod(self._clock.elapsed(), 1000)
        hours, seconds = divmod(seconds, 3600)
        minutes, seconds = divmod(seconds, 60)
        self._time = f'{hours:02d}:{minutes:02d}:{seconds:02d}'
        self._timer.start(1000 - remainder)
        self.update()

    def paintEvent(self, event):
        palette = self.palette()
        ink = palette.color(QPalette.ColorRole.WindowText)
        accent = palette.color(QPalette.ColorRole.Link)
        font = QFont('Consolas')
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPixelSize(16)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setFont(font)
            p.setPen(ink)
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       self._time)
            room = self.width() - p.fontMetrics().horizontalAdvance(self._time) - 14
            if room < 40:
                return
            step = min(room / self._levels.maxlen, 4.5)
            width = step * .6
            p.setPen(Qt.PenStyle.NoPen)
            ink.setAlphaF(.18)
            for index in range(self._levels.maxlen):
                level = self._levels[-1-index] if index < len(self._levels) else 0
                x = room - step * (index + .5)
                height = width + (self.height() - 10 - width) * level / 100
                p.setBrush(accent if level else ink)
                p.drawRoundedRect(QRectF(x - width/2, (self.height()-height)/2, width, height),
                                  width/2, width/2)
