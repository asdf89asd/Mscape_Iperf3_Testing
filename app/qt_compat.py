"""跨版本 Qt 兼容层：优先加载 PySide6，自动回退至 PyQt6 或 PyQt5。

用于同时兼容 Windows 打包环境以及 Jetson Linux (Ubuntu 20.04/22.04/24.04) 各类 apt 源自带的 Qt 绑定。
"""
from __future__ import annotations

import importlib
import os
from typing import Any, Tuple

QT_BINDING: str = ""
QT_VERSION: str = ""

_env_pref = os.environ.get("IPERF3_QT_BINDING", "").strip()
_candidates: Tuple[str, ...] = (
    (_env_pref, "PySide6", "PyQt6", "PyQt5") if _env_pref else ("PySide6", "PyQt6", "PyQt5")
)

for _candidate in _candidates:
    if not _candidate:
        continue
    try:
        importlib.import_module(f"{_candidate}.QtWidgets")
        QT_BINDING = _candidate
        break
    except ImportError:
        continue

if not QT_BINDING:
    raise ImportError(
        "未检测到可用的 Qt Python 绑定，请安装 PySide6、PyQt6 或 PyQt5。\n"
        "Jetson / Ubuntu 可执行：sudo apt install python3-pyqt5 或 python3-pyqt6 或 python3-pyside6"
    )

if QT_BINDING == "PySide6":
    from PySide6 import QtCore, QtGui, QtWidgets
    from PySide6.QtCore import QObject, QProcess, QRectF, Qt, QThread, QTimer, Signal, Slot
    from PySide6.QtGui import (
        QAction,
        QBrush,
        QColor,
        QFont,
        QLinearGradient,
        QPainter,
        QPainterPath,
        QPen,
    )
elif QT_BINDING == "PyQt6":
    from PyQt6 import QtCore, QtGui, QtWidgets
    from PyQt6.QtCore import (
        QObject,
        QProcess,
        QRectF,
        Qt,
        QThread,
        QTimer,
        pyqtSignal as Signal,
        pyqtSlot as Slot,
    )
    from PyQt6.QtGui import (
        QAction,
        QBrush,
        QColor,
        QFont,
        QLinearGradient,
        QPainter,
        QPainterPath,
        QPen,
    )
else:
    from PyQt5 import QtCore, QtGui, QtWidgets
    from PyQt5.QtCore import (
        QObject,
        QProcess,
        QRectF,
        Qt,
        QThread,
        QTimer,
        pyqtSignal as Signal,
        pyqtSlot as Slot,
    )
    from PyQt5.QtGui import (
        QBrush,
        QColor,
        QFont,
        QLinearGradient,
        QPainter,
        QPainterPath,
        QPen,
    )
    from PyQt5.QtWidgets import QAction

QT_VERSION = QtCore.qVersion()


def prepare_high_dpi() -> None:
    """在创建 QApplication 前为 PyQt5 开启高分屏缩放（Qt6 默认已开启）。"""
    if QT_BINDING == "PyQt5":
        for attr_name in ("AA_EnableHighDpiScaling", "AA_UseHighDpiPixmaps"):
            attr = getattr(Qt, attr_name, None)
            if attr is not None:
                QtWidgets.QApplication.setAttribute(attr, True)

# 统一枚举常量，屏蔽 Qt5 与 Qt6 枚举命名空间差异
if QT_BINDING == "PyQt5":
    ALIGN_LEFT = Qt.AlignLeft
    ALIGN_RIGHT = Qt.AlignRight
    ALIGN_CENTER = Qt.AlignCenter
    ALIGN_VCENTER = Qt.AlignVCenter
    ORIENT_HORIZONTAL = Qt.Horizontal
    ORIENT_VERTICAL = Qt.Vertical
    WA_DELETE_ON_CLOSE = Qt.WA_DeleteOnClose
    FRAME_NO_FRAME = QtWidgets.QFrame.NoFrame
    TEXT_CURSOR_END = QtGui.QTextCursor.End
    USER_ROLE = Qt.UserRole
    ITEM_IS_USER_CHECKABLE = Qt.ItemIsUserCheckable
    CHECKED = Qt.Checked
    UNCHECKED = Qt.Unchecked
    SOLID_LINE = Qt.SolidLine
    DASH_LINE = Qt.DashLine
    NO_PEN = Qt.NoPen
    ANTIALIASING = QPainter.Antialiasing
    MERGED_CHANNELS = QProcess.MergedChannels
    PROC_NOT_RUNNING = QProcess.NotRunning
    PROC_STARTING = QProcess.Starting
    PROC_RUNNING = QProcess.Running
    NO_WRAP = QtWidgets.QPlainTextEdit.NoWrap
    SINGLE_SELECTION = QtWidgets.QAbstractItemView.SingleSelection
    SELECT_ROWS = QtWidgets.QAbstractItemView.SelectRows
    NO_EDIT_TRIGGERS = QtWidgets.QAbstractItemView.NoEditTriggers
    DIALOG_ACCEPTED = QtWidgets.QDialog.Accepted
    DIALOG_OK = QtWidgets.QDialogButtonBox.Ok
    DIALOG_CANCEL = QtWidgets.QDialogButtonBox.Cancel
    MSG_YES = QtWidgets.QMessageBox.Yes
    MSG_NO = QtWidgets.QMessageBox.No
    HEADER_STRETCH = QtWidgets.QHeaderView.Stretch
    HEADER_RESIZE_TO_CONTENTS = QtWidgets.QHeaderView.ResizeToContents
    POLICY_EXPANDING = QtWidgets.QSizePolicy.Expanding
    POLICY_PREFERRED = QtWidgets.QSizePolicy.Preferred
    POLICY_FIXED = QtWidgets.QSizePolicy.Fixed
else:
    ALIGN_LEFT = Qt.AlignmentFlag.AlignLeft
    ALIGN_RIGHT = Qt.AlignmentFlag.AlignRight
    ALIGN_CENTER = Qt.AlignmentFlag.AlignCenter
    ALIGN_VCENTER = Qt.AlignmentFlag.AlignVCenter
    ORIENT_HORIZONTAL = Qt.Orientation.Horizontal
    ORIENT_VERTICAL = Qt.Orientation.Vertical
    WA_DELETE_ON_CLOSE = Qt.WidgetAttribute.WA_DeleteOnClose
    FRAME_NO_FRAME = QtWidgets.QFrame.Shape.NoFrame
    TEXT_CURSOR_END = QtGui.QTextCursor.MoveOperation.End
    USER_ROLE = Qt.ItemDataRole.UserRole
    ITEM_IS_USER_CHECKABLE = Qt.ItemFlag.ItemIsUserCheckable
    CHECKED = Qt.CheckState.Checked
    UNCHECKED = Qt.CheckState.Unchecked
    SOLID_LINE = Qt.PenStyle.SolidLine
    DASH_LINE = Qt.PenStyle.DashLine
    NO_PEN = Qt.PenStyle.NoPen
    ANTIALIASING = QPainter.RenderHint.Antialiasing
    MERGED_CHANNELS = QProcess.ProcessChannelMode.MergedChannels
    PROC_NOT_RUNNING = QProcess.ProcessState.NotRunning
    PROC_STARTING = QProcess.ProcessState.Starting
    PROC_RUNNING = QProcess.ProcessState.Running
    NO_WRAP = QtWidgets.QPlainTextEdit.LineWrapMode.NoWrap
    SINGLE_SELECTION = QtWidgets.QAbstractItemView.SelectionMode.SingleSelection
    SELECT_ROWS = QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows
    NO_EDIT_TRIGGERS = QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers
    DIALOG_ACCEPTED = QtWidgets.QDialog.DialogCode.Accepted
    DIALOG_OK = QtWidgets.QDialogButtonBox.StandardButton.Ok
    DIALOG_CANCEL = QtWidgets.QDialogButtonBox.StandardButton.Cancel
    MSG_YES = QtWidgets.QMessageBox.StandardButton.Yes
    MSG_NO = QtWidgets.QMessageBox.StandardButton.No
    HEADER_STRETCH = QtWidgets.QHeaderView.ResizeMode.Stretch
    HEADER_RESIZE_TO_CONTENTS = QtWidgets.QHeaderView.ResizeMode.ResizeToContents
    POLICY_EXPANDING = QtWidgets.QSizePolicy.Policy.Expanding
    POLICY_PREFERRED = QtWidgets.QSizePolicy.Policy.Preferred
    POLICY_FIXED = QtWidgets.QSizePolicy.Policy.Fixed


def exec_app(app: QtWidgets.QApplication) -> int:
    """兼容 PyQt5 的 exec_() 与 Qt6 的 exec()。"""
    if hasattr(app, "exec"):
        return int(app.exec())
    return int(app.exec_())


def exec_dialog(dialog: Any) -> int:
    """兼容 PyQt5/Qt6 的对话框模态运行。"""
    if hasattr(dialog, "exec"):
        return int(dialog.exec())
    return int(dialog.exec_())


def process_is_running(proc: QProcess) -> bool:
    """判断 QProcess 是否仍在运行或启动中。"""
    return proc.state() != PROC_NOT_RUNNING


def make_pen(color: str, width: float = 1.0, style: Any = SOLID_LINE) -> QPen:
    """跨 PySide6 / PyQt6 / PyQt5 安全构造 QPen（PyQt5 要求首参为 QBrush）。"""
    return QPen(QBrush(QColor(color)), float(width), style)


__all__ = [
    "QT_BINDING",
    "QT_VERSION",
    "prepare_high_dpi",
    "QtCore",
    "QtGui",
    "QtWidgets",
    "QObject",
    "QProcess",
    "QRectF",
    "Qt",
    "QThread",
    "QTimer",
    "Signal",
    "Slot",
    "QAction",
    "QBrush",
    "QColor",
    "QFont",
    "QLinearGradient",
    "QPainter",
    "QPainterPath",
    "QPen",
    "ALIGN_LEFT",
    "ALIGN_RIGHT",
    "ALIGN_CENTER",
    "ALIGN_VCENTER",
    "ORIENT_HORIZONTAL",
    "ORIENT_VERTICAL",
    "WA_DELETE_ON_CLOSE",
    "FRAME_NO_FRAME",
    "TEXT_CURSOR_END",
    "USER_ROLE",
    "ITEM_IS_USER_CHECKABLE",
    "CHECKED",
    "UNCHECKED",
    "SOLID_LINE",
    "DASH_LINE",
    "NO_PEN",
    "ANTIALIASING",
    "MERGED_CHANNELS",
    "PROC_NOT_RUNNING",
    "PROC_STARTING",
    "PROC_RUNNING",
    "NO_WRAP",
    "SINGLE_SELECTION",
    "SELECT_ROWS",
    "NO_EDIT_TRIGGERS",
    "DIALOG_ACCEPTED",
    "DIALOG_OK",
    "DIALOG_CANCEL",
    "MSG_YES",
    "MSG_NO",
    "HEADER_STRETCH",
    "HEADER_RESIZE_TO_CONTENTS",
    "POLICY_EXPANDING",
    "POLICY_PREFERRED",
    "POLICY_FIXED",
    "exec_app",
    "exec_dialog",
    "process_is_running",
    "make_pen",
]
