"""Small, palette-aware toolbar glyphs drawn on a 24-unit grid."""
from functools import lru_cache
from math import cos, radians, sin

from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap


def _glyph(name):
    path = QPainterPath()

    def line(x, y, *points):
        path.moveTo(x, y)
        for i in range(0, len(points), 2):
            path.lineTo(points[i], points[i + 1])

    def box(x, y, w, h, radius=2):
        path.addRoundedRect(QRectF(x, y, w, h), radius, radius)

    if name == 'waveform':
        for x, h in zip((3, 7.5, 12, 16.5, 21), (3, 7, 10, 5, 2)):
            line(x, 12 - h, x, 12 + h)
    elif name == 'mic':
        box(9, 2, 6, 12, 3)
        line(5, 10, 5, 11)
        path.arcTo(QRectF(5, 4, 14, 14), 180, 180)
        path.lineTo(19, 10)
        line(12, 18, 12, 22)
    elif name == 'monitor':
        box(2, 3, 20, 14)
        line(12, 17, 12, 21)
        line(8, 21, 16, 21)
    elif name == 'plus':
        line(4, 12, 20, 12)
        line(12, 4, 12, 20)
    elif name == 'folder':
        line(4, 4, 9, 4, 12, 7, 20, 7)
        path.quadTo(22, 7, 22, 9)
        path.lineTo(22, 18)
        path.quadTo(22, 20, 20, 20)
        path.lineTo(4, 20)
        path.quadTo(2, 20, 2, 18)
        path.lineTo(2, 6)
        path.quadTo(2, 4, 4, 4)
    elif name in ('search', 'search_all'):
        path.addEllipse(QRectF(3, 3, 15, 15))
        line(16, 16, 21.5, 21.5)
        if name == 'search_all':
            line(7.5, 9, 13.5, 9)
            line(7.5, 12.5, 11.5, 12.5)
    elif name == 'history':
        path.arcMoveTo(QRectF(3, 3, 18, 18), 156)
        path.arcTo(QRectF(3, 3, 18, 18), 156, -321)
        line(3, 3, 3, 9, 9, 9)
        line(12, 7, 12, 12, 15.5, 14)
    elif name == 'panel_left':
        box(2, 3.5, 20, 17, 2.5)
        line(9, 4, 9, 20)
    elif name in ('export', 'upload'):
        line(12, 15, 12, 3)
        line(6.5, 8.5, 12, 3, 17.5, 8.5)
        if name == 'export':
            line(3, 14, 3, 18.5)
            path.quadTo(3, 21, 5.5, 21)
            path.lineTo(18.5, 21)
            path.quadTo(21, 21, 21, 18.5)
            path.lineTo(21, 14)
        else:
            line(4, 20, 20, 20)
    elif name == 'settings':
        for angle in range(0, 360, 45):
            for offset, radius in ((-15, 8), (-9, 10.3), (9, 10.3), (15, 8)):
                a = radians(angle + offset)
                point = (12 + radius * cos(a), 12 + radius * sin(a))
                if angle == 0 and offset == -15:
                    path.moveTo(*point)
                else:
                    path.lineTo(*point)
        path.closeSubpath()
        path.addEllipse(QRectF(8.6, 8.6, 6.8, 6.8))
    elif name == 'file_audio':
        line(6, 2, 14, 2, 20, 8, 20, 20)
        path.quadTo(20, 22, 18, 22)
        path.lineTo(6, 22)
        path.quadTo(4, 22, 4, 20)
        path.lineTo(4, 4)
        path.quadTo(4, 2, 6, 2)
        line(14, 2, 14, 8, 20, 8)
        line(8.5, 13, 8.5, 16)
        line(12, 11, 12, 18)
        line(15.5, 13.5, 15.5, 15.5)
    elif name == 'captions':
        box(2, 4, 20, 16, 2.5)
        line(6, 10.5, 8, 10.5)
        line(11.5, 10.5, 18, 10.5)
        line(6, 15, 13, 15)
        line(16.5, 15, 18, 15)
    elif name == 'refresh':
        for angle in (24, 204):
            path.arcMoveTo(QRectF(3, 3, 18, 18), angle)
            path.arcTo(QRectF(3, 3, 18, 18), angle, 145)
        line(21, 3, 21, 9, 15, 9)
        line(3, 21, 3, 15, 9, 15)
    elif name == 'split':
        line(3, 5, 21, 5)
        line(3, 11, 9, 11)
        line(3, 19, 11, 19)
        line(21, 10, 21, 15, 14, 15)
        line(17, 12, 14, 15, 17, 18)
    elif name == 'undo':
        line(9, 4, 3, 10, 9, 16)
        line(3, 10, 14, 10)
        path.quadTo(21, 10, 21, 17)
        path.lineTo(21, 20)
    elif name == 'chevron_up':
        line(6, 15, 12, 9, 18, 15)
    elif name == 'chevron_down':
        line(6, 9, 12, 15, 18, 9)
    elif name == 'record':
        path.addEllipse(QRectF(5, 5, 14, 14))
    elif name == 'play':
        line(6, 4, 20, 12, 6, 20)
        path.closeSubpath()
    elif name == 'stop':
        box(5, 5, 14, 14)
    elif name == 'chip':
        box(5, 5, 14, 14, 2.5)
        box(9, 9, 6, 6, 1)
        for pos in (9, 15):
            line(pos, 2, pos, 5)
            line(pos, 19, pos, 22)
            line(2, pos, 5, pos)
            line(19, pos, 22, pos)
    elif name == 'languages':
        line(2, 5, 14, 5)
        line(8, 2, 8, 5)
        path.moveTo(12, 5)
        path.quadTo(10, 13, 3, 16)
        path.moveTo(5, 8)
        path.quadTo(6, 11, 10.5, 14)
        line(12, 21, 17, 10, 22, 21)
        line(14, 17, 20, 17)
    else:
        raise ValueError(f'Unknown icon: {name}')
    return path


@lru_cache(maxsize=128)
def _render(name, rgba):
    color = QColor.fromRgba(rgba)
    path = _glyph(name)
    pen = QPen(color, 2.4 if name == 'waveform' else 1.9)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    result = QIcon()
    for size in (16, 18, 20, 24, 28, 32, 36, 40, 48, 64, 96):
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        with QPainter(pixmap) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.scale(size / 24, size / 24)
            painter.setPen(pen)
            if name in ('play', 'stop', 'record'):
                painter.setBrush(color)
            painter.drawPath(path)
        result.addPixmap(pixmap)
    return result


def icon(name: str, color: str | QColor) -> QIcon:
    """Return an independent icon with cached raster sizes for desktop scaling."""
    return QIcon(_render(name, QColor(color).rgba()))
