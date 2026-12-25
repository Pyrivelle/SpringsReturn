"""Verify one model with an ephemeral picture, independent of chat attachments."""
from __future__ import annotations

import random
import re

from PySide6.QtCore import QBuffer, QIODevice, Signal
from PySide6.QtGui import QColor, QImage, QPainter

from ..llm.model_probe import describe_probe_error, probe_model
from .settings_worker import SettingsWorker


def color_challenge() -> tuple[str, str]:
    colors = {"红": "#ff0000", "绿": "#00ff00", "蓝": "#0000ff",
              "黄": "#ffff00", "黑": "#000000", "白": "#ffffff"}
    order = "".join(random.sample(list(colors), 4))
    picture = QImage(320, 128, QImage.Format_RGB32)
    with QPainter(picture) as painter:
        for index, name in enumerate(order):
            painter.fillRect(index * 80, 0, 80, 128, QColor(colors[name]))
    buffer = QBuffer()
    if not buffer.open(QIODevice.WriteOnly) or not picture.save(buffer, "PNG"):
        raise ValueError("无法生成色块测试图")
    return "data:image/png;base64," + bytes(buffer.data().toBase64()).decode("ascii"), order


class ImageProbeWorker(SettingsWorker):
    checked = Signal(bool, str)

    def __init__(self, connection, model):
        super().__init__()
        self.connection = connection
        self.model = model

    def run(self):
        try:
            url, expected = color_challenge()
            result = probe_model(self.connection, self.model, image_data_url=url)
            observed = re.sub(r"[\s色，、,。]+", "", result.answer)
            if observed == expected:
                self.checked.emit(True, f"识图通过，色块顺序为「{expected}」。保存后启用图片输入。")
            else:
                self.checked.emit(False, "返回的颜色顺序与测试图不符，未更改图片输入设置。")
        except (OSError, ValueError, RuntimeError) as error:
            self.checked.emit(False, describe_probe_error(error))
