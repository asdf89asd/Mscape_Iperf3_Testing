"""基于纯 QPainter 的零依赖实时吞吐趋势折线图组件。

同时兼容 PySide6 / PyQt6 / PyQt5，无需安装 matplotlib 或 pyqtgraph，
可在 Windows 与 Jetson Linux 上以极低 CPU 占用实时绘制每秒打流曲线。
"""
from __future__ import annotations

from typing import List, Optional, Tuple

from .models import IntervalSample
from .qt_compat import (
    ALIGN_CENTER,
    ALIGN_LEFT,
    ALIGN_RIGHT,
    ANTIALIASING,
    DASH_LINE,
    NO_PEN,
    SOLID_LINE,
    QBrush,
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QRectF,
    QtWidgets,
    make_pen,
)


class ThroughputChart(QtWidgets.QWidget):
    """实时吞吐速率曲线图（支持单向、双向 TX/RX 及参考阈值线）。"""

    def __init__(self, parent: Optional[QtWidgets.QWidget] = None, max_points: int = 600):
        super().__init__(parent)
        self.max_points = max_points
        self._times: List[float] = []
        self._totals: List[float] = []  # Mbps
        self._txs: List[Optional[float]] = []
        self._rxs: List[Optional[float]] = []
        self._threshold_mbps: Optional[float] = None
        self._dark: bool = False
        self.setMinimumHeight(185)

    def set_dark(self, dark: bool) -> None:
        self._dark = bool(dark)
        self.update()

    def clear(self) -> None:
        self._times.clear()
        self._totals.clear()
        self._txs.clear()
        self._rxs.clear()
        self.update()

    def set_threshold(self, min_mbps: Optional[float]) -> None:
        self._threshold_mbps = min_mbps
        self.update()

    def add_sample(self, sample: IntervalSample) -> None:
        t = sample.sec_end
        # 服务端新连接重置时间轴时，顺延连续递增横轴便于观察
        if self._times and t <= self._times[-1]:
            t = self._times[-1] + max(0.5, sample.sec_end - sample.sec_start)
        self._times.append(t)
        self._totals.append(sample.bits_per_second / 1e6)
        self._txs.append(sample.tx_bits_per_second / 1e6 if sample.tx_bits_per_second is not None else None)
        self._rxs.append(sample.rx_bits_per_second / 1e6 if sample.rx_bits_per_second is not None else None)

        if len(self._times) > self.max_points:
            self._times = self._times[-self.max_points :]
            self._totals = self._totals[-self.max_points :]
            self._txs = self._txs[-self.max_points :]
            self._rxs = self._rxs[-self.max_points :]
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(ANTIALIASING)

        w = self.width()
        h = self.height()

        # 背景面板（浅色默认 / 暗色自适应）
        dark = self._dark
        c_border = "#334155" if dark else "#cbd5e1"
        c_bg = "#0b1220" if dark else "#ffffff"
        c_grid = "#1e293b" if dark else "#e2e8f0"
        c_text = "#94a3b8" if dark else "#475569"
        c_empty = "#64748b" if dark else "#64748b"
        c_line = "#38bdf8" if dark else "#0284c7"
        c_dot_ring = "#ffffff" if dark else "#0f172a"
        c_legend = "#cbd5e1" if dark else "#0f172a"

        bg_rect = QRectF(0.5, 0.5, max(1.0, w - 1.0), max(1.0, h - 1.0))
        painter.setPen(make_pen(c_border, 1.0))
        painter.setBrush(QBrush(QColor(c_bg)))
        painter.drawRoundedRect(bg_rect, 8, 8)

        pad_l, pad_r, pad_t, pad_b = 64.0, 20.0, 28.0, 26.0
        plot_w = max(10.0, w - pad_l - pad_r)
        plot_h = max(10.0, h - pad_t - pad_b)
        plot_rect = QRectF(pad_l, pad_t, plot_w, plot_h)

        font_small = QFont()
        font_small.setPointSize(9)
        painter.setFont(font_small)

        if not self._totals:
            painter.setPen(QColor(c_empty))
            painter.drawText(bg_rect, ALIGN_CENTER, "实时吞吐曲线（启动打流后每秒自动刷新）")
            return

        # 计算纵轴上限（留 15% 余量并取整）
        max_val = max(self._totals)
        if self._threshold_mbps is not None:
            max_val = max(max_val, self._threshold_mbps)
        y_max = self._nice_upper(max_val)

        # 绘制水平网格线与纵轴刻度
        grid_steps = 4
        grid_pen = make_pen(c_grid, 1.0, SOLID_LINE)
        text_color = QColor(c_text)
        for i in range(grid_steps + 1):
            frac = i / grid_steps
            y = pad_t + plot_h * (1.0 - frac)
            painter.setPen(grid_pen)
            painter.drawLine(int(pad_l), int(y), int(pad_l + plot_w), int(y))

            val = y_max * frac
            label = f"{val / 1000:.2f}G" if y_max >= 2000 else (f"{val:.0f}M" if y_max >= 10 else f"{val:.2f}M")
            painter.setPen(text_color)
            painter.drawText(QRectF(4, y - 9, pad_l - 10, 18), ALIGN_RIGHT, label)

        # 横轴起止时间刻度
        t_min = self._times[0]
        t_max = self._times[-1]
        t_span = max(1.0, t_max - t_min)
        painter.setPen(text_color)
        painter.drawText(QRectF(pad_l, h - pad_b + 4, 80, 18), ALIGN_LEFT, f"{t_min:.0f}s")
        painter.drawText(QRectF(pad_l + plot_w - 80, h - pad_b + 4, 80, 18), ALIGN_RIGHT, f"{t_max:.0f}s")

        def to_xy(idx: int, value_mbps: float) -> Tuple[float, float]:
            if len(self._times) == 1:
                x = pad_l + plot_w
            else:
                x = pad_l + ((self._times[idx] - t_min) / t_span) * plot_w
            clamped = max(0.0, min(value_mbps, y_max))
            y = pad_t + plot_h * (1.0 - clamped / y_max)
            return x, y

        # 绘制参考阈值虚线
        if self._threshold_mbps is not None and self._threshold_mbps > 0:
            ty = pad_t + plot_h * (1.0 - min(self._threshold_mbps, y_max) / y_max)
            painter.setPen(make_pen("#22c55e", 1.2, DASH_LINE))
            painter.drawLine(int(pad_l), int(ty), int(pad_l + plot_w), int(ty))
            painter.drawText(
                QRectF(pad_l + 6, max(pad_t, ty - 16), 160, 16),
                ALIGN_LEFT,
                f"参考线 {self._threshold_mbps:.0f} Mbps",
            )

        # 绘制总吞吐面积渐变 + 曲线
        path = QPainterPath()
        area = QPainterPath()
        for i, val in enumerate(self._totals):
            x, y = to_xy(i, val)
            if i == 0:
                path.moveTo(x, y)
                area.moveTo(x, pad_t + plot_h)
                area.lineTo(x, y)
            else:
                path.lineTo(x, y)
                area.lineTo(x, y)
        last_x, last_y = to_xy(len(self._totals) - 1, self._totals[-1])
        area.lineTo(last_x, pad_t + plot_h)
        area.closeSubpath()

        grad = QLinearGradient(0, pad_t, 0, pad_t + plot_h)
        if dark:
            grad.setColorAt(0.0, QColor(56, 189, 248, 85))
            grad.setColorAt(1.0, QColor(56, 189, 248, 5))
        else:
            grad.setColorAt(0.0, QColor(2, 132, 199, 60))
            grad.setColorAt(1.0, QColor(2, 132, 199, 5))
        painter.setPen(NO_PEN)
        painter.setBrush(QBrush(grad))
        painter.drawPath(area)

        painter.setPen(make_pen(c_line, 2.2))
        painter.setBrush(QBrush(QColor(0, 0, 0, 0)))
        painter.drawPath(path)

        # 双向模式下额外绘制 TX / RX 分量曲线
        has_bidir = any(x is not None for x in self._txs) and any(x is not None for x in self._rxs)
        if has_bidir:
            self._draw_optional_series(painter, self._txs, to_xy, "#10b981")
            self._draw_optional_series(painter, self._rxs, to_xy, "#f59e0b")

        # 平均值虚线
        avg_val = sum(self._totals) / len(self._totals)
        avg_y = pad_t + plot_h * (1.0 - min(avg_val, y_max) / y_max)
        painter.setPen(make_pen("#7c3aed" if not dark else "#a78bfa", 1.2, DASH_LINE))
        painter.drawLine(int(pad_l), int(avg_y), int(pad_l + plot_w), int(avg_y))

        # 末尾实心点
        painter.setPen(make_pen(c_dot_ring, 1.5))
        painter.setBrush(QBrush(QColor(c_line)))
        painter.drawEllipse(QRectF(last_x - 3.5, last_y - 3.5, 7.0, 7.0))

        # 顶部图例栏
        legend = f"总吞吐: {self._totals[-1]:.2f} Mbps  |  均值: {avg_val:.2f} Mbps  |  峰值: {max(self._totals):.2f} Mbps"
        if has_bidir:
            tx_cur = self._txs[-1] or 0.0
            rx_cur = self._rxs[-1] or 0.0
            legend = f"总计(蓝): {self._totals[-1]:.1f}  |  发送TX(绿): {tx_cur:.1f}  |  接收RX(橙): {rx_cur:.1f} Mbps"
        painter.setPen(QColor(c_legend))
        painter.drawText(QRectF(pad_l, 5, plot_w, 20), ALIGN_RIGHT, legend)

    @staticmethod
    def _draw_optional_series(
        painter: QPainter,
        values: List[Optional[float]],
        to_xy,
        color: str,
    ) -> None:
        path = QPainterPath()
        started = False
        for i, val in enumerate(values):
            if val is None:
                started = False
                continue
            x, y = to_xy(i, val)
            if not started:
                path.moveTo(x, y)
                started = True
            else:
                path.lineTo(x, y)
        painter.setPen(make_pen(color, 1.6))
        painter.drawPath(path)

    @staticmethod
    def _nice_upper(val: float) -> float:
        if val <= 0:
            return 10.0
        padded = val * 1.15
        for step in (1, 2, 5, 10, 20, 50, 100, 200, 300, 500, 1000, 1200, 1500, 2000, 2500, 5000, 10000, 15000, 25000, 40000, 50000, 100000):
            if padded <= step:
                return float(step)
        return float(int(padded * 1.1) + 1)
