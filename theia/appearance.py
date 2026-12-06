from math import cos, radians, sin

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient,
)
from PySide6.QtWidgets import QWidget


STYLE = """
QMainWindow, QWidget#root, QDialog { background: #090b12; }
QWidget { color: #e2e8f5; font-size: 13px; }
QFrame#card { background: #0e121e; border: 1px solid #1b2236; border-radius: 14px; }
QLabel#brand { color: #f8fafc; font-size: 20px; font-weight: 700; letter-spacing: 0.6px; }
QLabel#heading { color: #cbd5e1; font-size: 11px; font-weight: 700; letter-spacing: 1.2px; }
QLabel#muted, QLabel#metricName { color: #7e8ba8; font-size: 11px; font-weight: 600; }
QLabel#metricValue { color: #cbd5e1; font-size: 11px; font-weight: 700; }
QLabel#chatMode {
    color: #5eead4; background: #0b1c26; border: 1px solid #163b4b;
    border-radius: 9px; padding: 3px 9px; font-size: 10px; font-weight: 700; letter-spacing: 0.6px;
}
QLabel#status { color: #8b98b8; font-size: 11px; font-weight: 700; letter-spacing: 0.5px; }
QLabel#status[active="true"] { color: #5eead4; }
QTextBrowser#transcript { border: none; background: transparent; color: #e2e8f5; }
QPlainTextEdit#heard {
    background: #080a11; border: 1px solid #1e263d; border-radius: 8px;
    padding: 5px 8px; color: #cbd5e1; font-size: 12px;
}
QLineEdit, QListWidget, QComboBox, QPlainTextEdit {
    background: #080a11; border: 1px solid #1e263d; border-radius: 9px;
    color: #e2e8f5; selection-background-color: #4f46e5;
}
QLineEdit { min-height: 20px; padding: 8px 12px; }
QComboBox { padding: 5px 10px; }
QPushButton {
    background: #14192b; color: #cbd5e1; border: 1px solid #242d47;
    border-radius: 8px; padding: 6px 12px; font-weight: 600;
}
QPushButton:hover { background: #1b2238; border-color: #3b4b75; color: #f8fafc; }
QPushButton:pressed { background: #232c47; }
QPushButton[variant="ghost"] {
    background: transparent; border-color: transparent; color: #8e9bb8;
    padding: 5px 10px; font-size: 12px;
}
QPushButton[variant="ghost"]:hover { background: #14192b; border-color: #222b45; color: #f1f5f9; }
QPushButton[variant="micro"] {
    background: #111626; border: 1px solid #1e263d; color: #8e9bb8;
    border-radius: 6px; padding: 3px 9px; font-size: 11px; font-weight: 600;
}
QPushButton[variant="micro"]:hover { border-color: #38bdf8; color: #e2e8f5; background: #151c30; }
QPushButton#send {
    background: #9d8df7; color: #090b12; border-color: #9d8df7;
    min-width: 58px; font-weight: 700;
}
QPushButton#send:hover { background: #b4a7ff; border-color: #b4a7ff; }
QPushButton#record {
    background: #141b30; color: #ddd6fe; border: 1px solid #5243a6;
    min-height: 20px; padding: 8px 14px; font-weight: 700;
}
QPushButton#record:hover { background: #1c2440; border-color: #8b5cf6; color: #f5f3ff; }
QPushButton#record[recording="true"] {
    background: #5eead4; color: #06181c; border-color: #5eead4;
}
QPushButton#stopVoice {
    background: #25131f; color: #fda4af; border: 1px solid #6b243b;
    padding: 6px 12px; font-weight: 600;
}
QPushButton#stopVoice:hover { background: #34182a; border-color: #fb7185; }
QPushButton:disabled, QPushButton#record:disabled, QPushButton#send:disabled, QPushButton[variant="micro"]:disabled {
    color: #4b556e; background: #0d101b; border-color: #171d2e;
}
QPushButton:focus, QLineEdit:focus { border: 1px solid #5eead4; }
QCheckBox { color: #cbd5e1; spacing: 8px; font-size: 12px; }
QCheckBox::indicator {
    width: 14px; height: 14px; border-radius: 4px;
    background: #0a0d16; border: 1px solid #2b3554;
}
QCheckBox::indicator:hover { border-color: #5eead4; }
QCheckBox::indicator:checked { background: #2dd4bf; border-color: #5eead4; }
QProgressBar { background: #171d30; border: none; border-radius: 2px; }
QProgressBar::chunk { background: #a78bfa; border-radius: 2px; }
QProgressBar#RAM::chunk { background: #5eead4; }
QProgressBar#Disk::chunk { background: #38bdf8; }
QScrollBar:vertical { background: transparent; width: 6px; margin: 4px 0; }
QScrollBar::handle:vertical { background: #252f4a; border-radius: 3px; min-height: 24px; }
QScrollBar::handle:vertical:hover { background: #3b4b75; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
"""


class BrandMark(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(32, 32)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("#242e4a"), 1.0))
        painter.setBrush(QColor("#111626"))
        painter.drawRoundedRect(QRectF(0.5, 0.5, 31, 31), 9, 9)
        painter.setPen(QPen(QColor("#a78bfa"), 1.4))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        path = QPainterPath(QPointF(16, 6))
        for point in ((25, 16), (16, 26), (7, 16), (16, 6)):
            path.lineTo(*point)
        painter.drawPath(path)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#5eead4"))
        painter.drawEllipse(QPointF(16, 16), 2.5, 2.5)


class VoiceOrb(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(88)
        self.setMaximumHeight(220)
        self.phase = 0
        self.active = False
        self.level = 0.0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.advance)
        self.timer.start(50)

    def set_level(self, level):
        clamped = max(0.0, min(1.0, float(level)))
        if clamped > self.level:
            self.level = clamped
        else:
            self.level = self.level * 0.7 + clamped * 0.3

    def showEvent(self, event):
        super().showEvent(event)
        if not self.timer.isActive():
            self.timer.start(50)

    def hideEvent(self, event):
        super().hideEvent(event)
        self.timer.stop()

    def advance(self):
        self.phase = (self.phase + (5 if self.active else 1)) % 360
        if self.level > 0.01:
            self.level *= 0.85
        else:
            self.level = 0.0
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        center = QRectF(self.rect()).center()
        radius = min(self.width(), self.height()) * 0.43
        painter.translate(center)
        painter.scale(radius / 80, radius / 80)

        halo = QRadialGradient(0, 0, 84)
        halo.setColorAt(0.0, QColor("#183c4a" if self.active else "#181933"))
        halo.setColorAt(0.55, QColor("#0f1b2d" if self.active else "#111426"))
        halo.setColorAt(1.0, QColor(14, 18, 30, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(halo)
        painter.drawEllipse(QPointF(), 84, 84)

        painter.setBrush(Qt.BrushStyle.NoBrush)
        for size, color in ((75, "#1d263f"), (61, "#242b47"), (47, "#2a3556")):
            painter.setPen(QPen(QColor(color), 0.8))
            painter.drawEllipse(QPointF(), size, size)

        painter.setPen(QPen(QColor("#334166"), 1.0))
        for deg in (0, 90, 180, 270):
            rad = radians(deg)
            painter.drawLine(
                QPointF(71 * cos(rad), 71 * sin(rad)),
                QPointF(78 * cos(rad), 78 * sin(rad)),
            )

        painter.setPen(QPen(QColor("#5eead4" if self.active else "#7c6ae6"), 1.6))
        painter.drawArc(QRectF(-75, -75, 150, 150), self.phase * 16, 68 * 16)
        painter.drawArc(QRectF(-75, -75, 150, 150), (self.phase + 180) * 16, 68 * 16)

        painter.setPen(QPen(QColor("#38bdf8" if self.active else "#4c5f8f"), 1.2))
        painter.drawArc(QRectF(-61, -61, 122, 122), (240 - self.phase * 2) * 16, 84 * 16)

        surface = QLinearGradient(-44, -44, 44, 44)
        surface.setColorAt(0.0, QColor("#8b5cf6"))
        surface.setColorAt(0.5, QColor("#38bdf8"))
        surface.setColorAt(1.0, QColor("#5eead4"))
        painter.setPen(QPen(surface, 1.15))
        for width in (44, 24):
            painter.drawEllipse(QPointF(), width, 44)
        painter.drawEllipse(QPointF(), 44, 18)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#5eead4" if self.active else "#a78bfa"))
        angle = radians(self.phase)
        painter.drawEllipse(QPointF(75 * cos(angle), -75 * sin(angle)), 2.6, 2.6)
        if self.level > 0.02:
            pulse_r = 12 + 24 * self.level
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(94, 234, 212, int(180 * self.level)), 1.4))
            painter.drawEllipse(QPointF(), pulse_r, pulse_r)
            painter.setPen(Qt.PenStyle.NoPen)
        core_r = 3.2 + (1.1 * abs(sin(radians(self.phase * 2))) if self.active else 0.0) + 2.2 * self.level
        painter.setBrush(QColor("#99f6e4" if self.active else "#ddd6fe"))
        painter.drawEllipse(QPointF(), core_r, core_r)
