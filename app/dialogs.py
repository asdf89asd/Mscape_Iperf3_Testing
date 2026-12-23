"""参数编辑、全局设置与历史日志查看对话框。"""
from __future__ import annotations

from typing import List, Optional

from .iperf import find_iperf, probe_iperf_version
from .models import AppSettings, SessionSummary, TestProfile
from .network import NetworkInterface, list_network_interfaces
from .qt_compat import (
    DIALOG_CANCEL,
    DIALOG_OK,
    NO_WRAP,
    QtWidgets,
)
from .storage import export_result_json, export_results_csv, export_results_html


class ProfileDialog(QtWidgets.QDialog):
    """新建或编辑测试场景配置对话框。"""

    def __init__(
        self,
        profile: Optional[TestProfile] = None,
        interfaces: Optional[List[NetworkInterface]] = None,
        parent: Optional[QtWidgets.QWidget] = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("新建测试场景" if profile is None else "编辑测试场景")
        self.setMinimumWidth(560)
        self.profile = profile or TestProfile("自定义打流场景")
        self.interfaces = interfaces if interfaces is not None else list_network_interfaces(include_loopback=True)

        root = QtWidgets.QVBoxLayout(self)
        form = QtWidgets.QFormLayout()

        self.name = QtWidgets.QLineEdit(self.profile.name)
        self.category = QtWidgets.QComboBox()
        self.category.setEditable(True)
        self.category.addItems(["服务端", "WiFi", "以太网", "稳定性", "快速调试", "自定义"])
        self.category.setCurrentText(self.profile.category)

        self.role = QtWidgets.QComboBox()
        self.role.addItem("客户端（发起打流）", "client")
        self.role.addItem("服务端（监听接收）", "server")
        self.role.setCurrentIndex(0 if self.profile.role == "client" else 1)

        self.host = QtWidgets.QLineEdit(self.profile.host)
        self.host.setPlaceholderText("对端服务端 IP，如 192.168.1.20")

        self.port = QtWidgets.QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(self.profile.port)

        self.bind = QtWidgets.QComboBox()
        self.bind.setEditable(True)
        self.bind.addItem("自动 / 全部网口", "")
        for iface in self.interfaces:
            self.bind.addItem(iface.display_label, iface.ip)
        if self.profile.bind:
            idx = self.bind.findData(self.profile.bind)
            if idx >= 0:
                self.bind.setCurrentIndex(idx)
            else:
                self.bind.setCurrentText(self.profile.bind)

        self.protocol = QtWidgets.QComboBox()
        self.protocol.addItem("TCP", "tcp")
        self.protocol.addItem("UDP (-u)", "udp")
        self.protocol.setCurrentIndex(1 if self.profile.protocol.lower() == "udp" else 0)

        self.direction = QtWidgets.QComboBox()
        self.direction.addItem("正向 / 上行（客户端 → 服务端）", "forward")
        self.direction.addItem("反向 / 下行（-R，服务端 → 客户端）", "reverse")
        self.direction.addItem("双向并发（--bidir）", "bidir")
        dir_map = {"forward": 0, "reverse": 1, "bidir": 2}
        self.direction.setCurrentIndex(dir_map.get(self.profile.direction, 0))

        self.duration = QtWidgets.QSpinBox()
        self.duration.setRange(0, 86400)
        self.duration.setSpecialValueText("0（持续运行直到手动停止）")
        self.duration.setValue(self.profile.duration)

        self.parallel = QtWidgets.QSpinBox()
        self.parallel.setRange(1, 128)
        self.parallel.setValue(self.profile.parallel)

        self.bandwidth = QtWidgets.QLineEdit(self.profile.bandwidth)
        self.bandwidth.setPlaceholderText("可选，例如 50M、200M、1G；UDP 填 0 表示极限不限速")

        self.packet = QtWidgets.QSpinBox()
        self.packet.setRange(0, 65535)
        self.packet.setSpecialValueText("0（使用默认包长）")
        self.packet.setValue(self.profile.packet_length)

        self.interval = QtWidgets.QDoubleSpinBox()
        self.interval.setRange(0.0, 60.0)
        self.interval.setDecimals(1)
        self.interval.setSingleStep(0.5)
        self.interval.setValue(self.profile.interval)

        self.omit = QtWidgets.QSpinBox()
        self.omit.setRange(0, 60)
        self.omit.setSpecialValueText("0（不忽略）")
        self.omit.setValue(self.profile.omit)

        self.one_off = QtWidgets.QCheckBox("接受单次客户端测试后自动退出 (-1)")
        self.one_off.setChecked(self.profile.one_off)

        self.extra = QtWidgets.QLineEdit(self.profile.extra_args)
        self.extra.setPlaceholderText("可选附加参数，如 -A 0 --connect-timeout 5000")

        self.threshold = QtWidgets.QLineEdit(self.profile.threshold)
        self.threshold.setPlaceholderText("报告中的参考标准描述，如 单向 ≥ 940 Mbps")

        self.min_mbps = QtWidgets.QDoubleSpinBox()
        self.min_mbps.setRange(0.0, 100000.0)
        self.min_mbps.setDecimals(1)
        self.min_mbps.setSpecialValueText("未设置")
        self.min_mbps.setValue(self.profile.min_mbps or 0.0)

        self.max_loss = QtWidgets.QDoubleSpinBox()
        self.max_loss.setRange(-1.0, 100.0)
        self.max_loss.setDecimals(4)
        self.max_loss.setSpecialValueText("未设置")
        self.max_loss.setValue(self.profile.max_loss_percent if self.profile.max_loss_percent is not None else -1.0)

        self.notes = QtWidgets.QLineEdit(self.profile.notes)

        form.addRow("场景名称", self.name)
        form.addRow("分类", self.category)
        form.addRow("默认角色", self.role)
        self._row_host_label = QtWidgets.QLabel("服务端 IP / 主机")
        form.addRow(self._row_host_label, self.host)
        form.addRow("端口号 (-p)", self.port)
        form.addRow("本机绑定网口 (-B)", self.bind)

        self._client_rows = []
        for label_txt, widget in (
            ("传输协议", self.protocol),
            ("打流方向", self.direction),
            ("测试时长 (-t 秒)", self.duration),
            ("并行流 (-P)", self.parallel),
            ("目标带宽 (-b)", self.bandwidth),
            ("包长 (-l 字节)", self.packet),
            ("预热忽略 (-O 秒)", self.omit),
        ):
            lbl = QtWidgets.QLabel(label_txt)
            form.addRow(lbl, widget)
            self._client_rows.append((lbl, widget))

        self._server_row_label = QtWidgets.QLabel("服务端选项")
        form.addRow(self._server_row_label, self.one_off)

        form.addRow("报告间隔 (-i 秒)", self.interval)
        form.addRow("附加参数", self.extra)
        form.addRow("参考阈值说明", self.threshold)
        form.addRow("参考最低吞吐 (Mbps)", self.min_mbps)
        form.addRow("参考最大丢包率 (%)", self.max_loss)
        form.addRow("报告用例备注", self.notes)

        root.addLayout(form)
        buttons = QtWidgets.QDialogButtonBox(DIALOG_OK | DIALOG_CANCEL)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self.role.currentIndexChanged.connect(self._sync_role_visibility)
        self._sync_role_visibility()

    def _sync_role_visibility(self) -> None:
        is_client = self.role.currentData() == "client"
        self._row_host_label.setVisible(is_client)
        self.host.setVisible(is_client)
        for lbl, w in self._client_rows:
            lbl.setVisible(is_client)
            w.setVisible(is_client)
        self._server_row_label.setVisible(not is_client)
        self.one_off.setVisible(not is_client)

    def _selected_bind_ip(self) -> str:
        idx = self.bind.currentIndex()
        text = self.bind.currentText().strip()
        if idx >= 0 and self.bind.itemText(idx) == text:
            return str(self.bind.itemData(idx) or "")
        if "自动" in text or "全部" in text:
            return ""
        return text

    def value(self) -> TestProfile:
        role = str(self.role.currentData() or "client")
        direction = str(self.direction.currentData() or "forward")
        min_mbps_val = self.min_mbps.value()
        max_loss_val = self.max_loss.value()
        return TestProfile(
            name=self.name.text().strip() or "未命名场景",
            category=self.category.currentText().strip() or "自定义",
            role=role,
            host=self.host.text().strip() or ("0.0.0.0" if role == "server" else "127.0.0.1"),
            port=self.port.value(),
            protocol=str(self.protocol.currentData() or "tcp"),
            duration=self.duration.value() if role == "client" else 0,
            parallel=self.parallel.value() if role == "client" else 1,
            reverse=(direction == "reverse") if role == "client" else False,
            bidir=(direction == "bidir") if role == "client" else False,
            bandwidth=self.bandwidth.text().strip() if role == "client" else "",
            packet_length=self.packet.value() if role == "client" else 0,
            interval=self.interval.value(),
            omit=self.omit.value() if role == "client" else 0,
            bind=self._selected_bind_ip(),
            one_off=self.one_off.isChecked() if role == "server" else False,
            extra_args=self.extra.text().strip(),
            threshold=self.threshold.text().strip(),
            min_mbps=min_mbps_val if min_mbps_val > 0 else None,
            max_loss_percent=max_loss_val if max_loss_val >= 0 else None,
            notes=self.notes.text().strip(),
        )


class SettingsDialog(QtWidgets.QDialog):
    """环境与局域网双端联动全局设置对话框。"""

    def __init__(self, settings: AppSettings, parent: Optional[QtWidgets.QWidget] = None):
        super().__init__(parent)
        self.setWindowTitle("环境与双端联动设置")
        self.setMinimumWidth(560)
        self._settings = settings

        root = QtWidgets.QVBoxLayout(self)

        # 1. iperf3 可执行文件配置
        grp_iperf = QtWidgets.QGroupBox("iperf3 可执行程序")
        iperf_form = QtWidgets.QFormLayout(grp_iperf)

        path_row = QtWidgets.QHBoxLayout()
        self.iperf_path = QtWidgets.QLineEdit(settings.iperf3_path)
        self.iperf_path.setPlaceholderText("留空则自动探测系统 PATH 或程序所在目录")
        browse_btn = QtWidgets.QPushButton("浏览...")
        browse_btn.clicked.connect(self._browse_iperf)
        test_btn = QtWidgets.QPushButton("检测版本")
        test_btn.clicked.connect(self._test_iperf)
        path_row.addWidget(self.iperf_path, 1)
        path_row.addWidget(browse_btn)
        path_row.addWidget(test_btn)

        self.version_label = QtWidgets.QLabel("")
        self.version_label.setWordWrap(True)
        iperf_form.addRow("iperf3 路径", path_row)
        iperf_form.addRow("检测结果", self.version_label)
        root.addWidget(grp_iperf)

        # 2. 纯局域网双端联动设置
        grp_peer = QtWidgets.QGroupBox("纯局域网双端联动服务（无需外网，支持网线直连静态 IP）")
        peer_form = QtWidgets.QFormLayout(grp_peer)

        self.peer_enabled = QtWidgets.QCheckBox("启用本机局域网被发现与远程联动控制服务")
        self.peer_enabled.setChecked(settings.peer_service_enabled)

        self.auto_link = QtWidgets.QCheckBox("客户端启动打流前，自动通知已选对端启动对应网口的服务端")
        self.auto_link.setChecked(settings.auto_link_peer)

        self.discovery_port = QtWidgets.QSpinBox()
        self.discovery_port.setRange(1024, 65535)
        self.discovery_port.setValue(settings.discovery_port)

        self.control_port = QtWidgets.QSpinBox()
        self.control_port.setRange(1024, 65535)
        self.control_port.setValue(settings.control_port)

        self.cooldown = QtWidgets.QSpinBox()
        self.cooldown.setRange(0, 120)
        self.cooldown.setValue(settings.queue_cooldown_sec)

        peer_form.addRow(self.peer_enabled)
        peer_form.addRow(self.auto_link)
        peer_form.addRow("UDP 发现端口", self.discovery_port)
        peer_form.addRow("TCP 控制端口", self.control_port)
        peer_form.addRow("批量队列间隔（秒）", self.cooldown)
        root.addWidget(grp_peer)

        tip = QtWidgets.QLabel(
            "提示：Windows 与 Jetson 处于同一网段（如静态 IP 192.168.1.10 与 192.168.1.20 直连）即可自动互通。"
            "两端使用相同的发现端口与控制端口即可自动拉取对端所有网口 IP。"
        )
        tip.setWordWrap(True)
        tip.setObjectName("muted")
        root.addWidget(tip)

        buttons = QtWidgets.QDialogButtonBox(DIALOG_OK | DIALOG_CANCEL)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self._test_iperf()

    def _browse_iperf(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "选择 iperf3 可执行文件",
            self.iperf_path.text() or "",
            "可执行文件 (*)",
        )
        if path:
            self.iperf_path.setText(path)
            self._test_iperf()

    def _test_iperf(self) -> None:
        exe = find_iperf(self.iperf_path.text().strip())
        ok, info = probe_iperf_version(exe)
        if ok:
            self.version_label.setText(f"可用：{exe}\n{info}")
            self.version_label.setStyleSheet("color: #16a34a; font-weight: 600;")
        else:
            self.version_label.setText(f"不可用：{exe}\n{info}")
            self.version_label.setStyleSheet("color: #dc2626; font-weight: 600;")

    def value(self) -> AppSettings:
        return AppSettings(
            iperf3_path=self.iperf_path.text().strip(),
            peer_service_enabled=self.peer_enabled.isChecked(),
            discovery_port=self.discovery_port.value(),
            control_port=self.control_port.value(),
            auto_link_peer=self.auto_link.isChecked(),
            default_bind_ip=self._settings.default_bind_ip,
            last_target_ip=self._settings.last_target_ip,
            last_port=self._settings.last_port,
            queue_cooldown_sec=self.cooldown.value(),
            theme=self._settings.theme,
        )


class LogDetailDialog(QtWidgets.QDialog):
    """查看单条历史记录的详细指标与完整原始 iperf3 输出。"""

    def __init__(self, summary: SessionSummary, parent: Optional[QtWidgets.QWidget] = None):
        super().__init__(parent)
        self.summary = summary
        self.setWindowTitle(f"测试详情 · {summary.profile_name} · {summary.session_id}")
        self.resize(860, 620)

        root = QtWidgets.QVBoxLayout(self)

        avg_s = f"{summary.bits_per_second / 1e6:.2f} Mbps" if summary.bits_per_second is not None else "—"
        max_s = f"{summary.max_bits_per_second / 1e6:.2f} Mbps" if summary.max_bits_per_second is not None else "—"
        loss_s = f"{summary.lost_percent:.4f}%" if summary.lost_percent is not None else "—"
        jitter_s = f"{summary.jitter_ms:.3f} ms" if summary.jitter_ms is not None else "—"
        retr_s = str(summary.retransmits) if summary.retransmits is not None else "—"
        pps_s = f"{summary.pps:.1f}" if summary.pps is not None else "—"

        info = QtWidgets.QLabel(
            f"场景：{summary.profile_name}  |  角色：{'客户端' if summary.role == 'client' else '服务端'}  |  状态：{summary.status}  |  参考判定：{summary.verdict}\n"
            f"时间：{summary.started_at} ~ {summary.ended_at}  |  链路：{summary.bind or '自动'} → {summary.host}:{summary.port}\n"
            f"平均吞吐：{avg_s}  |  峰值：{max_s}  |  重传：{retr_s}  |  丢包：{loss_s}  |  抖动：{jitter_s}  |  PPS：{pps_s}"
        )
        info.setWordWrap(True)
        root.addWidget(info)

        cmd_line = QtWidgets.QLineEdit(summary.command)
        cmd_line.setReadOnly(True)
        root.addWidget(cmd_line)

        self.raw_view = QtWidgets.QPlainTextEdit()
        self.raw_view.setReadOnly(True)
        self.raw_view.setLineWrapMode(NO_WRAP)
        self.raw_view.setPlainText(summary.raw_output or summary.error or "（无原始输出）")
        root.addWidget(self.raw_view, 1)

        btn_row = QtWidgets.QHBoxLayout()
        copy_btn = QtWidgets.QPushButton("复制原始输出")
        copy_btn.clicked.connect(lambda: QtWidgets.QApplication.clipboard().setText(self.raw_view.toPlainText()))
        export_btn = QtWidgets.QPushButton("导出本条记录")
        export_btn.clicked.connect(self._export_single)
        close_btn = QtWidgets.QPushButton("关闭")
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(copy_btn)
        btn_row.addWidget(export_btn)
        btn_row.addStretch()
        btn_row.addWidget(close_btn)
        root.addLayout(btn_row)

    def _export_single(self) -> None:
        target, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "导出测试记录",
            f"iperf3-{self.summary.session_id}.html",
            "HTML 报告 (*.html);;JSON (*.json);;CSV (*.csv)",
        )
        if not target:
            return
        low = target.lower()
        if low.endswith(".csv"):
            export_results_csv([self.summary], target)
        elif low.endswith(".json"):
            export_result_json(self.summary, target)
        else:
            export_results_html([self.summary], target)
