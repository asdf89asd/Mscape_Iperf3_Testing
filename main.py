"""iperf3 双端测试平台入口（兼容 Windows 与 Jetson Linux / PySide6 / PyQt6 / PyQt5）。"""
from __future__ import annotations

import sys
from pathlib import Path

_APP_ROOT = str(Path(__file__).resolve().parent)
if _APP_ROOT not in sys.path:
    sys.path.insert(0, _APP_ROOT)

from app.qt_compat import QtWidgets, exec_app, prepare_high_dpi
from app.ui import MainWindow, apply_theme


def main() -> int:
    prepare_high_dpi()
    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName("iperf3 双端测试平台")
    app.setOrganizationName("Iperf3TestPlatform")
    apply_theme(app)
    window = MainWindow()
    window.show()
    return exec_app(app)


if __name__ == "__main__":
    raise SystemExit(main())
