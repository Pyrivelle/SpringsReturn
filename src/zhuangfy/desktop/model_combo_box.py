"""Model settings combo box with a single, HiDPI-friendly chevron."""
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QComboBox, QStyle, QStyleOptionComboBox


class ModelComboBox(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        options = QStyleOptionComboBox()
        self.initStyleOption(options)
        arrow = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, options,
            QStyle.SubControl.SC_ComboBoxArrow, self)
        center = arrow.center()
        path = QPainterPath(QPointF(center.x() - 4, center.y() - 2))
        path.lineTo(center.x(), center.y() + 2)
        path.lineTo(center.x() + 4, center.y() - 2)
        pen = QPen(QColor("#536481" if self.isEnabled() else "#8b99b1"))
        pen.setWidthF(1.65)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(pen)
            painter.drawPath(path)
