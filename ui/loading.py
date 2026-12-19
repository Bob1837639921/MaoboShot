"""Monochrome running cat shared by translation loading indicators."""
import math
import time

from PySide6.QtCore import Qt, QPointF, QRectF
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget


def draw_runner(p, bounds, color):
    """Draw the stride and fading trail on a 96 x 40 logical canvas."""
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    scale = max(.01, min(bounds.width() / 96, bounds.height() / 40))
    p.translate(bounds.center())
    p.scale(-scale, scale)
    p.translate(-48, -20)
    cycle = time.monotonic() / .58 % 1
    phase = cycle * math.tau
    lift = 2.5 * math.cos(phase * 2)
    ink = QColor(color)
    p.setPen(Qt.NoPen)
    p.setBrush(ink)
    for i in range(3):
        age = (cycle + i / 3) % 1
        radius = 2.4 - age * 1.65
        p.setOpacity(.9 * (1 - age))
        p.drawEllipse(QPointF(21 - age * 19, 34 - 6 * age), radius, radius)
    p.setOpacity(1)
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(ink, max(2.5, 1.05 / scale), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.translate(0, -lift)
    # One continuous outline from the tail base around the ears to the chest.
    path = QPainterPath(QPointF(40, 22))
    path.cubicTo(29, 23 + 3 * math.sin(phase), 27, 8 + 6 * math.sin(phase - .7),
                 18, 14 + 7 * math.sin(phase - 1.4))
    path.moveTo(40, 24)
    path.cubicTo(40, 11, 55, 15, 67, 15)
    path.lineTo(69, 6)
    path.lineTo(76, 11)
    path.lineTo(81, 11)
    path.lineTo(87, 6)
    path.lineTo(88, 16)
    path.quadTo(95, 24, 77, 25)
    path.moveTo(50, 26)
    path.quadTo(60, 29, 69, 26)
    p.drawPath(path)
    p.setPen(Qt.NoPen)
    p.setBrush(ink)
    p.drawEllipse(QPointF(83, 17), 1.6, 1.6)
    p.setBrush(Qt.NoBrush)
    # The leading and trailing paws reach forward, plant, then tuck on return.
    for x, offset, direction in ((50, .52, -1), (69, math.pi + .52, 1),
                                 (40, 0, -1), (77, math.pi, 1)):
        t = phase + offset
        reach = direction * 4 + 8 * math.cos(t)
        y = 35 + min(lift, 0) - 4 * max(0, -math.sin(t))
        p.setPen(QPen(ink, max(2.5, 1.05 / scale), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        paw = QPainterPath(QPointF(x, 24 if x == 40 else 25 if x == 77 else 26))
        paw.quadTo(x + reach * .4 - direction * 2, 29, x + reach, y)
        paw.lineTo(x + reach + 2, y)
        p.drawPath(paw)
    p.restore()


class Runner(QWidget):
    """Transparent inline indicator driven by the parent panel's timer."""
    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAccessibleName("翻译中")
        self.hide()

    def paintEvent(self, event):
        p = QPainter(self)
        draw_runner(p, QRectF(self.rect()), self.color)
        p.end()
