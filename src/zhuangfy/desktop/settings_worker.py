"""Run one settings request without keeping the desktop alive on exit."""
from __future__ import annotations

from threading import Thread

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication


class SettingsWorker(QObject):
    """UI-owned signals, even if a dialog closes during account authorization."""

    finished = Signal()

    def __init__(self):
        super().__init__(QApplication.instance())
        self.finished.connect(self.deleteLater)

    def start(self):
        Thread(target=self._execute, name="SpringsReturn.settings", daemon=True).start()

    def _execute(self):
        try:
            self.run()
        except RuntimeError:
            # Qt may have destroyed the signal owner during application shutdown.
            if not QApplication.closingDown():
                raise
        finally:
            try:
                self.finished.emit()
            except RuntimeError:
                pass

    def run(self):
        raise NotImplementedError
