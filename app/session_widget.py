"""可复用的双端会话面板（SessionPanel）与独立会话窗口（SessionWindow）。

无论是主窗口内嵌的“快速打流工作台”，还是多开的独立会话窗口，
均支持一键切换客户端 / 服务端、本机全网口选择、同网段对端扫描与网口拉取、
实时吞吐曲线绘制以及安全释放子进程。
"""
from __future__ import annotations

import ipaddress
import uuid
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from .chart import ThroughputChart
from .iperf import IperfProcess, build_args, find_iperf, pretty_command, validate_profile
from .models import AppSettings, IntervalSample, SessionSummary, TestProfile
from .network import (
    NetworkInterface,
    is_local_port_free,
    list_network_interfaces,
    ping_host,
    tcp_probe,
)
from .peer import PeerInfo, discover_lan_peers, query_peer_info, send_peer_command
from .qt_compat import (
    FRAME_NO_FRAME,
    NO_WRAP,
    ORIENT_HORIZONTAL,
    ORIENT_VERTICAL,
    QThread,
    QtWidgets,
    Signal,
    TEXT_CURSOR_END,
    WA_DELETE_ON_CLOSE,
)
from .storage import export_result_json, export_results_csv, export_results_html


class AsyncCallThread(QThread):
    """通用后台线程封装，防止网络探测/对端联动阻塞 Qt 界面线程。"""

    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, fn: Callable[[], Any], parent: Optional[QtWidgets.QWidget] = None):
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            res = self._fn()
            self.completed.emit(res)
        except Exception as exc:
            self.failed.emit(str(exc))


class SessionPanel(QtWidgets.QWidget):
    """完整双端打流控制面板：同时支持客户端模式与服务端模式，可自由切换。"""

    state_changed = Signal(str, str, float)  # session_id, status_text, current_mbps
    session_completed = Signal(object)  # SessionSummary
    role_changed = Signal(str)  # "client" | "server"
    maximize_requested = Signal(str)  # session_id
    close_requested = Signal(str)  # session_id

    def __init__(
        self,
        profile: TestProfile,
        settings_provider: Callable[[], AppSettings],
        local_peer_id_provider: Callable[[], str],
        profiles_provider: Optional[Callable[[], List[TestProfile]]] = None,
        session_id: Optional[str] = None,
        parent: Optional[QtWidgets.QWidget] = None,
    ):
        super().__init__(parent)
        self.session_id = session_id or uuid.uuid4().hex[:8]
        self._profile = TestProfile.from_dict(profile.to_dict())
        self._settings_provider = settings_provider
        self._local_peer_id_provider = local_peer_id_provider
        self._profiles_provider = profiles_provider

        self.runner: Optional[IperfProcess] = None
        self.last_summary: Optional[SessionSummary] = None
        self._local_interfaces: List[NetworkInterface] = []
        self._peers: List[PeerInfo] = []
        self._workers: List[AsyncCallThread] = []
        self._samples_mbps: List[float] = []
        self._current_mbps: float = 0.0
        self._current_status: str = "待启动"
        self._suppress_refresh = False
        self._density: str = "full"  # "full" | "medium" | "compact"
        self._is_maximized: bool = False
        self._params_visible: bool = True
        try:
            self._dark: bool = getattr(self._settings_provider(), "theme", "light") == "dark"
        except Exception:
            self._dark = False

        self._build_ui()
        self.chart.set_dark(self._dark)
        self.refresh_local_interfaces(initial=True)
        self.load_profile(self._profile)

    def set_dark(self, dark: bool) -> None:
        self._dark = bool(dark)
        self.chart.set_dark(self._dark)
        self.set_density(self._density)

    def _build_ui(self) -> None:
        self.setObjectName("embeddedPane")
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        # ---- 顶部内嵌窗口标题栏（角色切换 + 快捷预设 + 参数折叠/放大/关闭）----
        top_bar = QtWidgets.QHBoxLayout()
        top_bar.setSpacing(4)

        self.btn_role_client = QtWidgets.QPushButton("客户端")
        self.btn_role_server = QtWidgets.QPushButton("服务端")
        self.btn_role_client.setCheckable(True)
        self.btn_role_server.setCheckable(True)
        self.btn_role_client.clicked.connect(lambda: self.set_role("client"))
        self.btn_role_server.clicked.connect(lambda: self.set_role("server"))
        top_bar.addWidget(self.btn_role_client)
        top_bar.addWidget(self.btn_role_server)

        self.pane_title_lbl = QtWidgets.QLabel("")
        self.pane_title_lbl.setObjectName("paneTitle")
        top_bar.addWidget(self.pane_title_lbl, 1)

        self.preset_combo = QtWidgets.QComboBox()
        self.preset_combo.setMaximumWidth(190)
        self.preset_combo.activated.connect(self._on_preset_activated)
        top_bar.addWidget(self.preset_combo)

        self.state_badge = QtWidgets.QLabel("待启动")
        self.state_badge.setObjectName("stateBadge")
        top_bar.addWidget(self.state_badge)

        self.btn_toggle_params = QtWidgets.QPushButton("收起参数")
        self.btn_toggle_params.setToolTip("展开或收起左侧参数配置区")
        self.btn_toggle_params.clicked.connect(self.toggle_params_visible)
        top_bar.addWidget(self.btn_toggle_params)

        self.btn_maximize = QtWidgets.QPushButton("放大")
        self.btn_maximize.setToolTip("单窗放大或还原多窗平铺")
        self.btn_maximize.clicked.connect(lambda: self.maximize_requested.emit(self.session_id))
        top_bar.addWidget(self.btn_maximize)

        self.btn_close_pane = QtWidgets.QPushButton("×")
        self.btn_close_pane.setObjectName("closePaneBtn")
        self.btn_close_pane.setToolTip("关闭此内嵌窗口")
        self.btn_close_pane.clicked.connect(lambda: self.close_requested.emit(self.session_id))
        top_bar.addWidget(self.btn_close_pane)

        root.addLayout(top_bar)

        # ---- 主体左右分割：左侧配置区 + 右侧实时监控区 ----
        self.main_splitter = QtWidgets.QSplitter(ORIENT_HORIZONTAL)
        root.addWidget(self.main_splitter, 1)

        # 左侧配置容器（加滚动区防止 Jetson 小屏被挤压）
        self.left_scroll = QtWidgets.QScrollArea()
        left_scroll = self.left_scroll
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(FRAME_NO_FRAME)
        left_widget = QtWidgets.QWidget()
        left_layout = QtWidgets.QVBoxLayout(left_widget)
        left_layout.setContentsMargins(2, 2, 6, 2)
        left_layout.setSpacing(8)

        # 1. 本机网口选择分组（客户端/服务端通用）
        self.grp_local_nic = QtWidgets.QGroupBox("本机网口选择（-B 绑定指定网口）")
        local_l = QtWidgets.QVBoxLayout(self.grp_local_nic)
        local_row = QtWidgets.QHBoxLayout()
        self.local_nic_combo = QtWidgets.QComboBox()
        self.local_nic_combo.setEditable(True)
        self.local_nic_combo.currentIndexChanged.connect(self._on_config_changed)
        self.local_nic_combo.editTextChanged.connect(self._on_config_changed)
        self.btn_refresh_nic = QtWidgets.QPushButton("刷新网口")
        self.btn_refresh_nic.clicked.connect(lambda: self.refresh_local_interfaces(initial=False))
        self.btn_copy_local_ip = QtWidgets.QPushButton("复制IP")
        self.btn_copy_local_ip.clicked.connect(self._copy_local_ip)
        local_row.addWidget(self.local_nic_combo, 1)
        local_row.addWidget(self.btn_refresh_nic)
        local_row.addWidget(self.btn_copy_local_ip)
        local_l.addLayout(local_row)

        self.server_addr_hint = QtWidgets.QLabel("")
        self.server_addr_hint.setWordWrap(True)
        self.server_addr_hint.setObjectName("serverCard")
        local_l.addWidget(self.server_addr_hint)
        left_layout.addWidget(self.grp_local_nic)

        # 2. 客户端专属：对端发现与目标网口 IP 选择
        self.grp_peer = QtWidgets.QGroupBox("对端设备与目标网口 IP（支持同网段静态直连自动获取）")
        peer_l = QtWidgets.QVBoxLayout(self.grp_peer)

        peer_btn_row = QtWidgets.QHBoxLayout()
        self.btn_scan_peers = QtWidgets.QPushButton("扫描同网段对端")
        self.btn_scan_peers.setObjectName("accentButton")
        self.btn_scan_peers.clicked.connect(self.scan_lan_peers)
        self.btn_fetch_peer_nics = QtWidgets.QPushButton("拉取该IP全部网口")
        self.btn_fetch_peer_nics.clicked.connect(self.fetch_peer_interfaces_by_ip)
        self.btn_probe = QtWidgets.QPushButton("探测连通性")
        self.btn_probe.clicked.connect(self.probe_target_connectivity)
        peer_btn_row.addWidget(self.btn_scan_peers)
        peer_btn_row.addWidget(self.btn_fetch_peer_nics)
        peer_btn_row.addWidget(self.btn_probe)
        peer_l.addLayout(peer_btn_row)

        peer_form = QtWidgets.QFormLayout()
        self.peer_combo = QtWidgets.QComboBox()
        self.peer_combo.addItem("（手动输入 IP 或点击“扫描同网段对端”）", None)
        self.peer_combo.currentIndexChanged.connect(self._on_peer_selected)

        self.target_ip_combo = QtWidgets.QComboBox()
        self.target_ip_combo.setEditable(True)
        self.target_ip_combo.currentIndexChanged.connect(self._on_config_changed)
        self.target_ip_combo.editTextChanged.connect(self._on_config_changed)

        peer_form.addRow("发现的对端主机", self.peer_combo)
        peer_form.addRow("目标服务端网口IP", self.target_ip_combo)
        peer_l.addLayout(peer_form)

        self.auto_link_chk = QtWidgets.QCheckBox("启动打流前自动联动对端在所选网口启动服务端")
        self.auto_link_chk.setChecked(self._settings_provider().auto_link_peer)
        peer_l.addWidget(self.auto_link_chk)

        self.btn_reverse_swap = QtWidgets.QPushButton("对端反测（自动本机开服务端 + 通知对端向本机打流）")
        self.btn_reverse_swap.clicked.connect(self.trigger_peer_reverse_client)
        peer_l.addWidget(self.btn_reverse_swap)

        self.peer_status_lbl = QtWidgets.QLabel("提示：纯内网/网线静态直连即可发现对端全部网口，无需外网。")
        self.peer_status_lbl.setWordWrap(True)
        self.peer_status_lbl.setObjectName("muted")
        peer_l.addWidget(self.peer_status_lbl)
        left_layout.addWidget(self.grp_peer)

        # 3. 测试参数配置分组（双列紧凑排版，一屏看完无需滚动）
        self.grp_params = QtWidgets.QGroupBox("打流 / 监听参数")
        p_grid = QtWidgets.QGridLayout(self.grp_params)
        p_grid.setContentsMargins(8, 8, 8, 6)
        p_grid.setHorizontalSpacing(6)
        p_grid.setVerticalSpacing(5)

        self.port_spin = QtWidgets.QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(5201)
        self.port_spin.valueChanged.connect(self._on_config_changed)

        self.btn_check_port = QtWidgets.QPushButton("查空闲")
        self.btn_check_port.clicked.connect(self._check_local_port)

        self.protocol_combo = QtWidgets.QComboBox()
        self.protocol_combo.addItem("TCP", "tcp")
        self.protocol_combo.addItem("UDP (-u)", "udp")
        self.protocol_combo.currentIndexChanged.connect(self._on_config_changed)

        self.direction_combo = QtWidgets.QComboBox()
        self.direction_combo.addItem("正向/上行", "forward")
        self.direction_combo.addItem("反向/下行(-R)", "reverse")
        self.direction_combo.addItem("双向(--bidir)", "bidir")
        self.direction_combo.currentIndexChanged.connect(self._on_config_changed)

        self.duration_spin = QtWidgets.QSpinBox()
        self.duration_spin.setRange(0, 86400)
        self.duration_spin.setSpecialValueText("0(持续)")
        self.duration_spin.valueChanged.connect(self._on_config_changed)

        self.parallel_spin = QtWidgets.QSpinBox()
        self.parallel_spin.setRange(1, 128)
        self.parallel_spin.valueChanged.connect(self._on_config_changed)

        self.bandwidth_edit = QtWidgets.QLineEdit()
        self.bandwidth_edit.setPlaceholderText("50M / 1G / 0极限")
        self.bandwidth_edit.textChanged.connect(self._on_config_changed)

        self.packet_spin = QtWidgets.QSpinBox()
        self.packet_spin.setRange(0, 65535)
        self.packet_spin.setSpecialValueText("默认")
        self.packet_spin.valueChanged.connect(self._on_config_changed)

        self.omit_spin = QtWidgets.QSpinBox()
        self.omit_spin.setRange(0, 60)
        self.omit_spin.setSpecialValueText("0")
        self.omit_spin.valueChanged.connect(self._on_config_changed)

        self.interval_spin = QtWidgets.QDoubleSpinBox()
        self.interval_spin.setRange(0.0, 60.0)
        self.interval_spin.setDecimals(1)
        self.interval_spin.setSingleStep(0.5)
        self.interval_spin.setValue(1.0)
        self.interval_spin.valueChanged.connect(self._on_config_changed)

        self.one_off_chk = QtWidgets.QCheckBox("单次测试后退出 (-1)")
        self.one_off_chk.toggled.connect(self._on_config_changed)

        self.extra_edit = QtWidgets.QLineEdit()
        self.extra_edit.setPlaceholderText("可选：-A 0 --connect-timeout 5000")
        self.extra_edit.textChanged.connect(self._on_config_changed)

        # 第 0 行：端口 + 查空闲 / 协议
        port_wrap = QtWidgets.QWidget()
        port_row = QtWidgets.QHBoxLayout(port_wrap)
        port_row.setContentsMargins(0, 0, 0, 0)
        port_row.setSpacing(4)
        port_row.addWidget(self.port_spin, 1)
        port_row.addWidget(self.btn_check_port)
        p_grid.addWidget(QtWidgets.QLabel("端口(-p)"), 0, 0)
        p_grid.addWidget(port_wrap, 0, 1)

        lbl_proto = QtWidgets.QLabel("协议")
        p_grid.addWidget(lbl_proto, 0, 2)
        p_grid.addWidget(self.protocol_combo, 0, 3)

        # 第 1 行：方向 + 并行流
        lbl_dir = QtWidgets.QLabel("方向")
        lbl_par = QtWidgets.QLabel("并行(-P)")
        p_grid.addWidget(lbl_dir, 1, 0)
        p_grid.addWidget(self.direction_combo, 1, 1)
        p_grid.addWidget(lbl_par, 1, 2)
        p_grid.addWidget(self.parallel_spin, 1, 3)

        # 第 2 行：时长 + 忽略预热
        lbl_dur = QtWidgets.QLabel("时长(s)")
        lbl_omit = QtWidgets.QLabel("预热(-O)")
        p_grid.addWidget(lbl_dur, 2, 0)
        p_grid.addWidget(self.duration_spin, 2, 1)
        p_grid.addWidget(lbl_omit, 2, 2)
        p_grid.addWidget(self.omit_spin, 2, 3)

        # 第 3 行：带宽 + 包长
        lbl_bw = QtWidgets.QLabel("带宽(-b)")
        lbl_pkt = QtWidgets.QLabel("包长(-l)")
        p_grid.addWidget(lbl_bw, 3, 0)
        p_grid.addWidget(self.bandwidth_edit, 3, 1)
        p_grid.addWidget(lbl_pkt, 3, 2)
        p_grid.addWidget(self.packet_spin, 3, 3)

        self._client_param_rows: List[Tuple[QtWidgets.QWidget, QtWidgets.QWidget]] = [
            (lbl_proto, self.protocol_combo),
            (lbl_dir, self.direction_combo),
            (lbl_par, self.parallel_spin),
            (lbl_dur, self.duration_spin),
            (lbl_omit, self.omit_spin),
            (lbl_bw, self.bandwidth_edit),
            (lbl_pkt, self.packet_spin),
        ]

        # 第 4 行：间隔 + 服务端单次退出
        p_grid.addWidget(QtWidgets.QLabel("间隔(-i)"), 4, 0)
        p_grid.addWidget(self.interval_spin, 4, 1)
        p_grid.addWidget(self.one_off_chk, 4, 2, 1, 2)

        # 第 5 行：附加参数
        p_grid.addWidget(QtWidgets.QLabel("附加参数"), 5, 0)
        p_grid.addWidget(self.extra_edit, 5, 1, 1, 3)

        # 第 6 行：参考标准
        self.threshold_lbl = QtWidgets.QLabel("")
        self.threshold_lbl.setWordWrap(True)
        self.threshold_lbl.setObjectName("muted")
        p_grid.addWidget(self.threshold_lbl, 6, 0, 1, 4)

        left_layout.addWidget(self.grp_params)
        left_layout.addStretch()
        left_scroll.setWidget(left_widget)
        self.main_splitter.addWidget(left_scroll)

        # ---- 右侧：命令预览、控制按钮、KPI 卡片/紧凑条、可拖拽曲线+日志 ----
        right_widget = QtWidgets.QWidget()
        right_l = QtWidgets.QVBoxLayout(right_widget)
        right_l.setContentsMargins(4, 0, 0, 0)
        right_l.setSpacing(5)

        # 命令预览栏（多窗紧凑模式下自动隐藏以腾出空间）
        self.cmd_bar_widget = QtWidgets.QWidget()
        cmd_row = QtWidgets.QHBoxLayout(self.cmd_bar_widget)
        cmd_row.setContentsMargins(0, 0, 0, 0)
        cmd_row.setSpacing(4)
        cmd_row.addWidget(QtWidgets.QLabel("命令"))
        self.cmd_edit = QtWidgets.QLineEdit()
        self.cmd_edit.setReadOnly(True)
        self.btn_copy_cmd = QtWidgets.QPushButton("复制")
        self.btn_copy_cmd.clicked.connect(lambda: QtWidgets.QApplication.clipboard().setText(self.cmd_edit.text()))
        cmd_row.addWidget(self.cmd_edit, 1)
        cmd_row.addWidget(self.btn_copy_cmd)
        right_l.addWidget(self.cmd_bar_widget)

        # 启动/停止操作栏
        ctrl_row = QtWidgets.QHBoxLayout()
        ctrl_row.setSpacing(4)
        self.btn_start = QtWidgets.QPushButton("启动打流")
        self.btn_start.setObjectName("primaryButton")
        self.btn_start.clicked.connect(self.start)

        self.btn_stop = QtWidgets.QPushButton("停止")
        self.btn_stop.setObjectName("dangerButton")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.stop)

        self.btn_clear = QtWidgets.QPushButton("清空")
        self.btn_clear.clicked.connect(self._clear_output)

        self.btn_export = QtWidgets.QPushButton("导出")
        self.btn_export.clicked.connect(self.export_current)

        self.autoscroll_chk = QtWidgets.QCheckBox("滚屏")
        self.autoscroll_chk.setChecked(True)

        # 多窗紧凑模式下的单行实时指标条（替代 5 个大卡片）
        self.compact_kpi_lbl = QtWidgets.QLabel("实时: —  |  均值: —  |  峰值: —")
        self.compact_kpi_lbl.setObjectName("compactKpi")
        self.compact_kpi_lbl.setVisible(False)

        ctrl_row.addWidget(self.btn_start)
        ctrl_row.addWidget(self.btn_stop)
        ctrl_row.addWidget(self.btn_clear)
        ctrl_row.addWidget(self.btn_export)
        ctrl_row.addWidget(self.compact_kpi_lbl, 1)
        ctrl_row.addStretch()
        ctrl_row.addWidget(self.autoscroll_chk)
        right_l.addLayout(ctrl_row)

        # 5 项 KPI 实时指标卡（单窗/双窗显示，4 窗自动切为单行紧凑条）
        self.kpi_container = QtWidgets.QWidget()
        kpi_grid = QtWidgets.QGridLayout(self.kpi_container)
        kpi_grid.setContentsMargins(0, 0, 0, 0)
        kpi_grid.setSpacing(5)
        self.kpi_cur = self._make_kpi_card("实时吞吐", "—")
        self.kpi_avg = self._make_kpi_card("平均吞吐", "—")
        self.kpi_max = self._make_kpi_card("峰值吞吐", "—")
        self.kpi_loss_retr = self._make_kpi_card("重传 / 丢包", "—")
        self.kpi_jitter_pps = self._make_kpi_card("抖动 / PPS", "—")
        for idx, card in enumerate((self.kpi_cur, self.kpi_avg, self.kpi_max, self.kpi_loss_retr, self.kpi_jitter_pps)):
            kpi_grid.addWidget(card[0], 0, idx)
        right_l.addWidget(self.kpi_container)

        # 曲线图 + 原始日志使用可拖拽垂直分隔条，空间占比自由调节
        self.monitor_splitter = QtWidgets.QSplitter(ORIENT_VERTICAL)
        self.chart = ThroughputChart()
        self.monitor_splitter.addWidget(self.chart)

        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setLineWrapMode(NO_WRAP)
        self.log.setMaximumBlockCount(20000)
        self.log.setPlaceholderText("iperf3 实时输出日志会显示在此处（已默认启用 --forceflush 防缓冲）…")
        self.monitor_splitter.addWidget(self.log)
        self.monitor_splitter.setStretchFactor(0, 3)
        self.monitor_splitter.setStretchFactor(1, 5)
        right_l.addWidget(self.monitor_splitter, 1)

        self.main_splitter.addWidget(right_widget)
        self.main_splitter.setSizes([350, 820])

        self.refresh_presets()
        self.set_density("full")

    def set_params_visible(self, visible: bool) -> None:
        self._params_visible = visible
        self.left_scroll.setVisible(visible)
        self.btn_toggle_params.setText("收起参数" if visible else "参数")

    def toggle_params_visible(self) -> None:
        self.set_params_visible(not self._params_visible)

    def set_maximized_state(self, maximized: bool) -> None:
        self._is_maximized = maximized
        self.btn_maximize.setText("还原" if maximized else "放大")

    def set_closable(self, closable: bool) -> None:
        self.btn_close_pane.setVisible(closable)

    def set_density(self, density: str) -> None:
        """根据同屏窗口数量/尺寸自适应调节字体、徽标、按钮、曲线与日志大小。"""
        if density not in ("full", "medium", "compact"):
            density = "full"
        self._density = density
        if density == "full":
            role_px, pad_v, pad_h = 12, 4, 10
            title_px, kpi_t_px, kpi_v_px = 13, 11, 15
            log_px, chart_h, ctrl_h = 12, 165, 32
            self.preset_combo.setVisible(True)
            self.cmd_bar_widget.setVisible(True)
            self.kpi_container.setVisible(True)
            self.compact_kpi_lbl.setVisible(False)
            self.autoscroll_chk.setVisible(True)
        elif density == "medium":
            role_px, pad_v, pad_h = 11, 3, 8
            title_px, kpi_t_px, kpi_v_px = 12, 10, 13
            log_px, chart_h, ctrl_h = 11, 125, 28
            self.preset_combo.setVisible(True)
            self.cmd_bar_widget.setVisible(True)
            self.kpi_container.setVisible(True)
            self.compact_kpi_lbl.setVisible(False)
            self.autoscroll_chk.setVisible(True)
        else:
            role_px, pad_v, pad_h = 10, 2, 6
            title_px, kpi_t_px, kpi_v_px = 11, 9, 11
            log_px, chart_h, ctrl_h = 10, 88, 24
            self.preset_combo.setVisible(False)
            self.cmd_bar_widget.setVisible(False)
            self.kpi_container.setVisible(False)
            self.compact_kpi_lbl.setVisible(True)
            self.autoscroll_chk.setVisible(False)

        title_color = "#e2e8f0" if self._dark else "#0f172a"
        kpi_val_color = "#7dd3fc" if self._dark else "#0369a1"
        kpi_lbl_color = "#94a3b8" if self._dark else "#475569"

        role_style = f"font-size: {role_px}px; padding: {pad_v}px {pad_h}px;"
        self.btn_role_client.setStyleSheet(role_style)
        self.btn_role_server.setStyleSheet(role_style)
        self.pane_title_lbl.setStyleSheet(f"font-size: {title_px}px; font-weight: 600; color: {title_color};")
        self.state_badge.setStyleSheet(f"font-size: {role_px}px; padding: {pad_v}px {pad_h}px;")
        small_btn_style = f"font-size: {role_px}px; padding: {pad_v}px {max(4, pad_h - 2)}px;"
        for b in (self.btn_toggle_params, self.btn_maximize, self.btn_close_pane):
            b.setStyleSheet(small_btn_style)
        for b in (self.btn_start, self.btn_stop, self.btn_clear, self.btn_export):
            b.setMinimumHeight(ctrl_h)
            b.setStyleSheet(f"font-size: {max(10, role_px)}px; padding: {pad_v}px {pad_h}px;")

        for frame, val_lbl in (self.kpi_cur, self.kpi_avg, self.kpi_max, self.kpi_loss_retr, self.kpi_jitter_pps):
            val_lbl.setStyleSheet(f"font-size: {kpi_v_px}px; font-weight: 700; color: {kpi_val_color}; background: transparent;")
            t_lbl = frame.layout().itemAt(0).widget()
            if t_lbl is not None:
                t_lbl.setStyleSheet(f"font-size: {kpi_t_px}px; color: {kpi_lbl_color}; background: transparent;")

        self.chart.setMinimumHeight(chart_h)
        self.log.setStyleSheet(f'font-family: Consolas, "DejaVu Sans Mono", "Courier New", monospace; font-size: {log_px}px;')

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        w = self.width()
        target = "compact" if w < 560 else ("medium" if w < 860 else "full")
        if target != self._density:
            self.set_density(target)

    @staticmethod
    def _make_kpi_card(title: str, value: str) -> Tuple[QtWidgets.QFrame, QtWidgets.QLabel]:
        frame = QtWidgets.QFrame()
        frame.setObjectName("kpiCard")
        lay = QtWidgets.QVBoxLayout(frame)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(2)
        t_lbl = QtWidgets.QLabel(title)
        t_lbl.setObjectName("kpiTitle")
        v_lbl = QtWidgets.QLabel(value)
        v_lbl.setObjectName("kpiValue")
        lay.addWidget(t_lbl)
        lay.addWidget(v_lbl)
        return frame, v_lbl

    def refresh_presets(self) -> None:
        """同步场景库下拉框。"""
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        self.preset_combo.addItem("— 选择预置测试场景快速填充 —", None)
        if self._profiles_provider is not None:
            for p in self._profiles_provider():
                tag = "服务端" if p.role == "server" else "客户端"
                self.preset_combo.addItem(f"[{tag}] {p.name}", p)
        self.preset_combo.blockSignals(False)

    def _on_preset_activated(self, idx: int) -> None:
        p = self.preset_combo.itemData(idx)
        if isinstance(p, TestProfile):
            # 保留当前已选中的目标 IP（若预设写的是默认 127.0.0.1 且当前已选了局域网对端 IP）
            cur_target = self._extract_combo_ip(self.target_ip_combo)
            cur_bind = self._extract_combo_ip(self.local_nic_combo)
            merged = TestProfile.from_dict(p.to_dict())
            if merged.role == "client" and merged.host == "127.0.0.1" and cur_target and cur_target != "127.0.0.1":
                merged.host = cur_target
            if not merged.bind and cur_bind:
                merged.bind = cur_bind
            self.load_profile(merged)

    def refresh_local_interfaces(self, initial: bool = False) -> None:
        """扫描并更新本机所有网口 IP 选项。"""
        prev_ip = "" if initial else self._extract_combo_ip(self.local_nic_combo)
        self._local_interfaces = list_network_interfaces(include_loopback=True)

        self._suppress_refresh = True
        self.local_nic_combo.clear()
        default_label = "0.0.0.0（监听全部网口）" if self._profile.role == "server" else "自动路由（不强制 -B）"
        self.local_nic_combo.addItem(default_label, "")
        for iface in self._local_interfaces:
            self.local_nic_combo.addItem(iface.display_label, iface.ip)

        target_ip = prev_ip or self._profile.bind
        if target_ip:
            idx = self.local_nic_combo.findData(target_ip)
            if idx >= 0:
                self.local_nic_combo.setCurrentIndex(idx)
            else:
                self.local_nic_combo.setCurrentText(target_ip)
        else:
            self.local_nic_combo.setCurrentIndex(0)
        self._suppress_refresh = False
        self._update_server_addr_hint()
        self._refresh_command()

    def load_profile(self, profile: TestProfile) -> None:
        """把测试场景参数填充到当前面板。"""
        self._profile = TestProfile.from_dict(profile.to_dict())
        self._suppress_refresh = True

        self.port_spin.setValue(self._profile.port)
        self.protocol_combo.setCurrentIndex(1 if self._profile.protocol.lower() == "udp" else 0)
        dir_map = {"forward": 0, "reverse": 1, "bidir": 2}
        self.direction_combo.setCurrentIndex(dir_map.get(self._profile.direction, 0))
        self.duration_spin.setValue(self._profile.duration)
        self.parallel_spin.setValue(max(1, self._profile.parallel))
        self.bandwidth_edit.setText(self._profile.bandwidth)
        self.packet_spin.setValue(self._profile.packet_length)
        self.omit_spin.setValue(self._profile.omit)
        self.interval_spin.setValue(self._profile.interval)
        self.one_off_chk.setChecked(self._profile.one_off)
        self.extra_edit.setText(self._profile.extra_args)

        # 目标 IP（尽量保留已有下拉项）
        if self._profile.host and self._profile.role == "client":
            idx = self.target_ip_combo.findData(self._profile.host)
            if idx >= 0:
                self.target_ip_combo.setCurrentIndex(idx)
            else:
                self.target_ip_combo.setCurrentText(self._profile.host)

        # 本地绑定 IP
        if self._profile.bind:
            idx = self.local_nic_combo.findData(self._profile.bind)
            if idx >= 0:
                self.local_nic_combo.setCurrentIndex(idx)
            else:
                self.local_nic_combo.setCurrentText(self._profile.bind)
        else:
            self.local_nic_combo.setCurrentIndex(0)

        th_txt = self._profile.threshold or "无固定阈值（观察实测数据）"
        if self._profile.notes:
            th_txt += f"\n备注：{self._profile.notes}"
        self.threshold_lbl.setText(th_txt)
        self.chart.set_threshold(self._profile.min_mbps)

        self._suppress_refresh = False
        self.set_role(self._profile.role)

    def set_role(self, role: str) -> None:
        """在客户端与服务端之间实时切换。"""
        if self.is_running():
            return
        role = "server" if role == "server" else "client"
        self._profile.role = role
        is_client = role == "client"

        self.btn_role_client.setChecked(is_client)
        self.btn_role_server.setChecked(not is_client)
        self.btn_role_client.setObjectName("roleActive" if is_client else "roleInactive")
        self.btn_role_server.setObjectName("roleActive" if not is_client else "roleInactive")
        self._repolish(self.btn_role_client)
        self._repolish(self.btn_role_server)

        self.grp_peer.setVisible(is_client)
        self.server_addr_hint.setVisible(not is_client)
        self.btn_check_port.setVisible(not is_client)

        for lbl, w in self._client_param_rows:
            lbl.setVisible(is_client)
            w.setVisible(is_client)
        self.one_off_chk.setVisible(not is_client)

        self.grp_local_nic.setTitle(
            "本机出站网口（-B，可选：多网口时强制从指定口发流）"
            if is_client
            else "本机监听网口（-B，指定服务端绑定哪个网口 IP）"
        )
        if self.local_nic_combo.count() > 0:
            self.local_nic_combo.setItemText(
                0,
                "自动路由（不强制 -B）" if is_client else "0.0.0.0（监听全部网口）",
            )
        self.btn_start.setText("启动客户端打流" if is_client else "启动服务端监听")
        self._update_server_addr_hint()
        self._refresh_command()
        self.role_changed.emit(role)

    @staticmethod
    def _repolish(widget: QtWidgets.QWidget) -> None:
        widget.style().unpolish(widget)
        widget.style().polish(widget)

    def _extract_combo_ip(self, combo: QtWidgets.QComboBox) -> str:
        text = combo.currentText().strip()
        idx = combo.currentIndex()
        if idx >= 0 and combo.itemText(idx) == text:
            data = combo.itemData(idx)
            return str(data or "").strip()
        if any(k in text for k in ("自动", "全部网口")):
            return ""
        # 如果用户选中了带描述的字符串但编辑区有空格，尝试提取 IPv4
        for token in text.replace("·", " ").split():
            try:
                ipaddress.IPv4Address(token)
                return token
            except ValueError:
                continue
        return text

    def current_profile(self) -> TestProfile:
        role = self._profile.role
        bind_ip = self._extract_combo_ip(self.local_nic_combo)
        target_ip = self._extract_combo_ip(self.target_ip_combo) if role == "client" else (bind_ip or "0.0.0.0")
        direction = str(self.direction_combo.currentData() or "forward")
        return TestProfile(
            name=self._profile.name,
            category=self._profile.category,
            role=role,
            host=target_ip or ("0.0.0.0" if role == "server" else "127.0.0.1"),
            port=self.port_spin.value(),
            protocol=str(self.protocol_combo.currentData() or "tcp"),
            duration=self.duration_spin.value() if role == "client" else 0,
            parallel=self.parallel_spin.value() if role == "client" else 1,
            reverse=(direction == "reverse") if role == "client" else False,
            bidir=(direction == "bidir") if role == "client" else False,
            bandwidth=self.bandwidth_edit.text().strip() if role == "client" else "",
            packet_length=self.packet_spin.value() if role == "client" else 0,
            interval=self.interval_spin.value(),
            omit=self.omit_spin.value() if role == "client" else 0,
            bind=bind_ip,
            one_off=self.one_off_chk.isChecked() if role == "server" else False,
            extra_args=self.extra_edit.text().strip(),
            threshold=self._profile.threshold,
            min_mbps=self._profile.min_mbps,
            max_loss_percent=self._profile.max_loss_percent,
            notes=self._profile.notes,
        )

    def _on_config_changed(self, *_args) -> None:
        if self._suppress_refresh:
            return
        self._update_server_addr_hint()
        self._refresh_command()

    def _update_server_addr_hint(self) -> None:
        port = self.port_spin.value()
        bind_ip = self._extract_combo_ip(self.local_nic_combo)
        if bind_ip:
            self.server_addr_hint.setText(
                f"服务端将仅绑定 {bind_ip}:{port}，对端客户端请输入此 IP 和端口。"
            )
            return
        up_ips = [i for i in self._local_interfaces if i.is_up and i.kind != "loopback"]
        if up_ips:
            lines = [f"• {i.name} ({i.kind_label}): {i.ip}:{port}" for i in up_ips[:6]]
            self.server_addr_hint.setText("对端客户端可连接以下任一本机地址：\n" + "\n".join(lines))
        else:
            self.server_addr_hint.setText(f"未检测到活动外部网口，当前可本机回环测试 127.0.0.1:{port}。")

    def _refresh_command(self) -> None:
        p = self.current_profile()
        exe = find_iperf(self._settings_provider().iperf3_path)
        self.cmd_edit.setText(pretty_command(exe, build_args(p)))
        if p.role == "server":
            bind_txt = p.bind or "0.0.0.0"
            self.pane_title_lbl.setText(f"{bind_txt}:{p.port}")
        else:
            self.pane_title_lbl.setText(f"→ {p.host}:{p.port} ({p.protocol.upper()})")

    def _copy_local_ip(self) -> None:
        ip = self._extract_combo_ip(self.local_nic_combo)
        if not ip:
            up_ips = [i.ip for i in self._local_interfaces if i.is_up and i.kind != "loopback"]
            ip = up_ips[0] if up_ips else "127.0.0.1"
        QtWidgets.QApplication.clipboard().setText(ip)
        self._append_info(f"已复制本机 IP：{ip}")

    def _check_local_port(self) -> None:
        port = self.port_spin.value()
        bind_ip = self._extract_combo_ip(self.local_nic_combo) or "0.0.0.0"
        if is_local_port_free(port, bind_ip):
            self._append_info(f"端口 {bind_ip}:{port} 当前空闲，可正常监听。")
        else:
            self._append_info(f"[提示] 端口 {bind_ip}:{port} 已被占用，建议更换端口（例如 {port + 1}）。")

    # ---- 对端扫描、网口拉取与连通性探测 ----
    def _run_bg(self, fn: Callable[[], Any], on_ok: Callable[[Any], None], on_err: Optional[Callable[[str], None]] = None) -> None:
        worker = AsyncCallThread(fn, self)
        self._workers.append(worker)

        def _cleanup() -> None:
            if worker in self._workers:
                self._workers.remove(worker)
            worker.deleteLater()

        worker.completed.connect(on_ok)
        if on_err is not None:
            worker.failed.connect(on_err)
        else:
            worker.failed.connect(lambda msg: self._append_info(f"[错误] {msg}"))
        worker.finished.connect(_cleanup)
        worker.start()

    def scan_lan_peers(self) -> None:
        """广播扫描同网段（含静态 IP 网线直连）的其他上位机并获取其全部网口 IP。"""
        settings = self._settings_provider()
        self.btn_scan_peers.setEnabled(False)
        self.peer_status_lbl.setText("正在向本机所有活动网口发送局域网探测…")
        my_id = self._local_peer_id_provider()

        def _work() -> List[PeerInfo]:
            return discover_lan_peers(
                discovery_port=settings.discovery_port,
                timeout=1.2,
                exclude_peer_id=my_id,
                include_loopback=False,
            )

        def _done(peers: List[PeerInfo]) -> None:
            self.btn_scan_peers.setEnabled(True)
            self._peers = peers
            self.peer_combo.blockSignals(True)
            self.peer_combo.clear()
            if not peers:
                self.peer_combo.addItem("（未发现同网段对端上位机，可手动输入 IP）", None)
                self.peer_combo.blockSignals(False)
                self.peer_status_lbl.setText(
                    "未发现同网段其他上位机。请确认：1) 对端也已打开本软件且开启联动服务；"
                    "2) 两端在同一网段；3) Windows 防火墙已放行；或直接输入 IP 后点“拉取该IP全部网口”。"
                )
                return

            for peer in peers:
                self.peer_combo.addItem(peer.display_label, peer)
            self.peer_combo.blockSignals(False)
            self.peer_combo.setCurrentIndex(0)
            self._on_peer_selected(0)
            self.peer_status_lbl.setText(
                f"发现 {len(peers)} 台同网段对端！已在下方列出对端全部网口 IP，直接选择即可打流。"
            )

        self._run_bg(_work, _done, lambda e: (self.btn_scan_peers.setEnabled(True), self.peer_status_lbl.setText(f"扫描异常：{e}")))

    def fetch_peer_interfaces_by_ip(self) -> None:
        """按已输入的 IP 直连 TCP 控制端口，拉取对端全部网口 IP（无视广播限制）。"""
        ip = self._extract_combo_ip(self.target_ip_combo)
        if not ip:
            self.peer_status_lbl.setText("请先在“目标服务端网口IP”中输入对端任一可达 IP。")
            return
        settings = self._settings_provider()
        bind_ip = self._extract_combo_ip(self.local_nic_combo)
        self.btn_fetch_peer_nics.setEnabled(False)
        self.peer_status_lbl.setText(f"正在从 {ip}:{settings.control_port} 拉取对端全部网口…")

        def _work():
            return query_peer_info(ip, control_port=settings.control_port, timeout=2.5, bind_ip=bind_ip)

        def _done(result: Tuple[Optional[PeerInfo], str]) -> None:
            self.btn_fetch_peer_nics.setEnabled(True)
            peer, msg = result
            if peer is None:
                self.peer_status_lbl.setText(f"拉取失败：{msg}（若对端仅运行命令行 iperf3 -s，直接点启动即可）")
                return
            self._peers = [p for p in self._peers if p.peer_id != peer.peer_id]
            self._peers.insert(0, peer)
            self.peer_combo.blockSignals(True)
            self.peer_combo.clear()
            for item in self._peers:
                self.peer_combo.addItem(item.display_label, item)
            self.peer_combo.blockSignals(False)
            self.peer_combo.setCurrentIndex(0)
            self._populate_peer_interfaces(peer, preferred_ip=ip)
            self.peer_status_lbl.setText(
                f"已获取对端 {peer.hostname} ({peer.platform}) 的 {len(peer.interfaces)} 个网口 IP。"
            )

        self._run_bg(_work, _done, lambda e: (self.btn_fetch_peer_nics.setEnabled(True), self.peer_status_lbl.setText(f"拉取异常：{e}")))

    def _on_peer_selected(self, idx: int) -> None:
        peer = self.peer_combo.itemData(idx)
        if isinstance(peer, PeerInfo):
            self._populate_peer_interfaces(peer)

    def _populate_peer_interfaces(self, peer: PeerInfo, preferred_ip: str = "") -> None:
        self._suppress_refresh = True
        self.target_ip_combo.clear()
        seen = set()
        for iface in peer.interfaces:
            seen.add(iface.ip)
            self.target_ip_combo.addItem(f"[对端] {iface.display_label}", iface.ip)
        if peer.source_ip and peer.source_ip not in seen:
            self.target_ip_combo.addItem(f"[对端来源] {peer.source_ip}", peer.source_ip)

        pick_ip = preferred_ip or peer.source_ip
        idx = self.target_ip_combo.findData(pick_ip)
        if idx >= 0:
            self.target_ip_combo.setCurrentIndex(idx)
        elif self.target_ip_combo.count() > 0:
            self.target_ip_combo.setCurrentIndex(0)
        self._suppress_refresh = False
        self._refresh_command()

    def probe_target_connectivity(self) -> None:
        """执行 Ping + iperf3 端口 TCP 探测。"""
        ip = self._extract_combo_ip(self.target_ip_combo)
        port = self.port_spin.value()
        bind_ip = self._extract_combo_ip(self.local_nic_combo)
        if not ip:
            self.peer_status_lbl.setText("请先填写或选择目标服务端 IP。")
            return
        self.btn_probe.setEnabled(False)
        self.peer_status_lbl.setText(f"正在探测 {ip}（Ping + TCP:{port}）…")

        def _work():
            p_ok, _p_rtt, p_msg = ping_host(ip, timeout=1.5)
            t_ok, _t_rtt, t_msg = tcp_probe(ip, port, timeout=1.5, bind_ip=bind_ip)
            return p_ok, p_msg, t_ok, t_msg

        def _done(res) -> None:
            self.btn_probe.setEnabled(True)
            p_ok, p_msg, t_ok, t_msg = res
            self.peer_status_lbl.setText(f"{p_msg}  |  {t_msg}")
            self._append_info(f"[探测] {p_msg}；{t_msg}")
            if p_ok and not t_ok:
                self._append_info("[提示] 主机 Ping 通但 iperf3 端口未监听，请确认对端已启动服务端或开启“自动联动对端”。")

        self._run_bg(_work, _done, lambda e: (self.btn_probe.setEnabled(True), self.peer_status_lbl.setText(f"探测异常：{e}")))

    def _active_peer_control_target(self, fallback_ip: str) -> Tuple[str, int]:
        settings = self._settings_provider()
        peer = self.peer_combo.currentData()
        if isinstance(peer, PeerInfo):
            return peer.source_ip or fallback_ip, peer.control_port
        return fallback_ip, settings.control_port

    def _pick_matching_local_ip(self, peer_ip: str) -> str:
        """当用户未显式绑定本机出站 IP 时，自动匹配与对端处于同一子网的本机网口 IP。"""
        chosen = self._extract_combo_ip(self.local_nic_combo)
        if chosen:
            return chosen
        try:
            target_addr = ipaddress.IPv4Address(peer_ip)
            for iface in self._local_interfaces:
                if not iface.is_up or iface.kind == "loopback":
                    continue
                try:
                    net = ipaddress.IPv4Interface(f"{iface.ip}/{iface.netmask}").network
                    if target_addr in net:
                        return iface.ip
                except ValueError:
                    continue
        except ValueError:
            pass
        for iface in self._local_interfaces:
            if iface.is_up and iface.kind != "loopback":
                return iface.ip
        return "127.0.0.1"

    def trigger_peer_reverse_client(self) -> None:
        """一键角色互换：本端自动切换并启动服务端，通知对端作为客户端向本端打流。"""
        if self.is_running():
            QtWidgets.QMessageBox.information(self, "会话运行中", "请先停止当前正在运行的会话。")
            return
        client_profile = self.current_profile()
        peer_ip = client_profile.host
        if not peer_ip:
            QtWidgets.QMessageBox.warning(self, "缺少对端 IP", "请先扫描或输入对端 IP。")
            return

        local_ip = self._pick_matching_local_ip(peer_ip)
        ctrl_ip, ctrl_port = self._active_peer_control_target(peer_ip)
        port = client_profile.port

        # 构造对端要执行的客户端配置（指向本机选定网口 IP）
        remote_profile = TestProfile.from_dict(client_profile.to_dict())
        remote_profile.role = "client"
        remote_profile.host = local_ip
        remote_profile.bind = peer_ip if peer_ip != "127.0.0.1" else ""
        remote_profile.name = f"联动反测 → {local_ip}"

        # 本端切换为服务端并立刻开始监听
        self.set_role("server")
        idx = self.local_nic_combo.findData(local_ip)
        if idx >= 0:
            self.local_nic_combo.setCurrentIndex(idx)
        else:
            self.local_nic_combo.setCurrentText(local_ip)
        self.port_spin.setValue(port)
        self._start_local_iperf(self.current_profile())

        self._append_info(f"[联动反测] 本端已在 {local_ip}:{port} 启动服务端，正在通知对端 {ctrl_ip}:{ctrl_port} 发起客户端打流…")

        def _work():
            return send_peer_command(
                host=ctrl_ip,
                control_port=ctrl_port,
                payload={"action": "start_client", "profile": remote_profile.to_dict()},
                timeout=4.0,
                bind_ip=local_ip if local_ip != "127.0.0.1" else "",
            )

        def _done(resp: Dict[str, Any]) -> None:
            if resp.get("ok"):
                self._append_info(f"[联动反测] 对端已启动客户端打流：{resp.get('message') or resp.get('command', '')}")
            else:
                self._append_info(f"[联动反测失败] {resp.get('message', '对端未响应')}；本端服务端仍保持监听，您可在对端手工启动客户端。")

        self._run_bg(_work, _done)

    # ---- 启动 / 停止 / 实时解析 ----
    def is_running(self) -> bool:
        return self.runner is not None and self.runner.is_running()

    def start(self) -> None:
        if self.is_running():
            return
        profile = self.current_profile()
        err = validate_profile(profile)
        if err:
            QtWidgets.QMessageBox.warning(self, "参数无效", err)
            return

        # 若为客户端且开启自动联动对端，先尝试通过局域网控制通道确保对端服务端已启动
        if profile.role == "client" and self.auto_link_chk.isChecked():
            ctrl_ip, ctrl_port = self._active_peer_control_target(profile.host)
            self.btn_start.setEnabled(False)
            self._set_state_ui("联动对端中…")
            self._append_info(f"[联动] 正在通知对端 {ctrl_ip}:{ctrl_port} 确保 {profile.host}:{profile.port} 服务端就绪…")

            def _work():
                return send_peer_command(
                    host=ctrl_ip,
                    control_port=ctrl_port,
                    payload={
                        "action": "start_server",
                        "port": profile.port,
                        "bind": profile.host,
                        "interval": profile.interval,
                        "one_off": False,
                    },
                    timeout=2.5,
                    bind_ip=profile.bind,
                )

            def _done(resp: Dict[str, Any]) -> None:
                if resp.get("ok"):
                    self._append_info(f"[联动] 对端服务端已就绪：{resp.get('message', '')}")
                else:
                    self._append_info(
                        f"[提示] 未连上对端联动服务（{resp.get('message', '')}），将直接按标准 iperf3 客户端发起连接。"
                    )
                self._start_local_iperf(profile)

            self._run_bg(_work, _done, lambda e: (self._append_info(f"[提示] 联动跳过（{e}），直接启动客户端…"), self._start_local_iperf(profile)))
        else:
            self._start_local_iperf(profile)

    def _start_local_iperf(self, profile: TestProfile) -> None:
        self._profile = profile
        self._samples_mbps.clear()
        self._current_mbps = 0.0
        self.chart.clear()
        self.chart.set_threshold(profile.min_mbps)
        self._reset_kpis()

        custom_exe = self._settings_provider().iperf3_path
        self.runner = IperfProcess(profile, self.session_id, custom_iperf_path=custom_exe, parent=self)
        self.runner.output.connect(self._on_output)
        self.runner.sample.connect(self._on_sample)
        self.runner.error.connect(self._on_error)
        self.runner.state_changed.connect(self._set_state_ui)
        self.runner.finished.connect(self._on_finished)
        self.runner.server_connection.connect(self._on_server_connection)

        self.cmd_edit.setText(self.runner.command)
        self._append_info(f"启动：{self.runner.command}")

        self.btn_start.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.btn_role_client.setEnabled(False)
        self.btn_role_server.setEnabled(False)
        self.runner.start()

    def stop(self) -> None:
        if self.runner is not None and self.runner.is_running():
            self._append_info("正在停止会话…")
            self.runner.stop()

    def stop_and_wait(self) -> None:
        """用于关闭窗口/退出程序前同步清理子进程与后台线程。"""
        if self.runner is not None:
            self.runner.stop_blocking()
        for worker in list(self._workers):
            if worker.isRunning():
                worker.wait(800)

    def _clear_output(self) -> None:
        self.log.clear()
        self.chart.clear()
        self._samples_mbps.clear()
        self._reset_kpis()

    def _reset_kpis(self) -> None:
        self.kpi_cur[1].setText("—")
        self.kpi_avg[1].setText("—")
        self.kpi_max[1].setText("—")
        self.kpi_loss_retr[1].setText("—")
        self.kpi_jitter_pps[1].setText("—")
        self.compact_kpi_lbl.setText("实时: —  |  均值: —  |  峰值: —")

    def _append_info(self, text: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log.appendPlainText(f"[{stamp}] {text}")
        if self.autoscroll_chk.isChecked():
            bar = self.log.verticalScrollBar()
            bar.setValue(bar.maximum())

    def _on_output(self, chunk: str) -> None:
        cursor = self.log.textCursor()
        cursor.movePosition(TEXT_CURSOR_END)
        cursor.insertText(chunk)
        if self.autoscroll_chk.isChecked():
            bar = self.log.verticalScrollBar()
            bar.setValue(bar.maximum())

    def _on_server_connection(self, line: str) -> None:
        # 服务端收到新客户端连接时清空曲线，便于清晰观察新一轮打流波形
        self._samples_mbps.clear()
        self.chart.clear()

    def _on_sample(self, sample: IntervalSample) -> None:
        mbps = sample.bits_per_second / 1e6
        self._current_mbps = mbps
        self._samples_mbps.append(mbps)
        self.chart.add_sample(sample)

        if sample.tx_bits_per_second is not None and sample.rx_bits_per_second is not None:
            self.kpi_cur[1].setText(f"{mbps:.1f} M (↑{sample.tx_bits_per_second/1e6:.0f}/↓{sample.rx_bits_per_second/1e6:.0f})")
        else:
            self.kpi_cur[1].setText(f"{mbps:.2f} Mbps")

        avg_m = sum(self._samples_mbps) / len(self._samples_mbps)
        max_m = max(self._samples_mbps)
        self.kpi_avg[1].setText(f"{avg_m:.2f} Mbps")
        self.kpi_max[1].setText(f"{max_m:.2f} Mbps")
        self.compact_kpi_lbl.setText(f"实时 {mbps:.1f}M  |  均值 {avg_m:.1f}M  |  峰值 {max_m:.1f}M")

        if sample.lost_percent is not None:
            self.kpi_loss_retr[1].setText(f"丢包 {sample.lost_percent:.3f}%")
        elif sample.retransmits is not None:
            self.kpi_loss_retr[1].setText(f"重传 {sample.retransmits}")

        if sample.jitter_ms is not None and sample.pps is not None:
            self.kpi_jitter_pps[1].setText(f"{sample.jitter_ms:.2f}ms · {sample.pps:.0f}pps")
        elif sample.jitter_ms is not None:
            self.kpi_jitter_pps[1].setText(f"抖动 {sample.jitter_ms:.3f} ms")
        elif sample.pps is not None:
            self.kpi_jitter_pps[1].setText(f"{sample.pps:.0f} PPS")
        else:
            self.kpi_jitter_pps[1].setText(f"采样 {len(self._samples_mbps)} 次")

        self.state_changed.emit(self.session_id, self._current_status, self._current_mbps)

    def _on_error(self, msg: str) -> None:
        self._append_info(f"[进程错误] {msg}")
        self.btn_start.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.btn_role_client.setEnabled(True)
        self.btn_role_server.setEnabled(True)

    def _set_state_ui(self, status: str) -> None:
        self._current_status = status
        self.state_badge.setText(status)
        if status in ("完成", "已停止", "错误") or status.startswith("退出码"):
            self.btn_start.setEnabled(True)
            self.btn_stop.setEnabled(False)
            self.btn_role_client.setEnabled(True)
            self.btn_role_server.setEnabled(True)
        self.state_changed.emit(self.session_id, status, self._current_mbps)

    def _on_finished(self, _code: int, _status: str, summary: SessionSummary) -> None:
        self.last_summary = summary
        self.btn_start.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.btn_role_client.setEnabled(True)
        self.btn_role_server.setEnabled(True)

        if summary.bits_per_second is not None:
            avg_txt = f"{summary.bits_per_second / 1e6:.2f} Mbps"
            if summary.tx_bits_per_second is not None and summary.rx_bits_per_second is not None:
                avg_txt = f"{summary.bits_per_second / 1e6:.1f} M (↑{summary.tx_bits_per_second/1e6:.0f}/↓{summary.rx_bits_per_second/1e6:.0f})"
            self.kpi_avg[1].setText(avg_txt)
            self._current_mbps = summary.bits_per_second / 1e6
        if summary.max_bits_per_second is not None:
            self.kpi_max[1].setText(f"{summary.max_bits_per_second / 1e6:.2f} Mbps")
        if summary.lost_percent is not None:
            self.kpi_loss_retr[1].setText(f"丢包 {summary.lost_percent:.3f}%")
        elif summary.retransmits is not None:
            self.kpi_loss_retr[1].setText(f"重传 {summary.retransmits}")
        if summary.jitter_ms is not None and summary.pps is not None:
            self.kpi_jitter_pps[1].setText(f"{summary.jitter_ms:.2f}ms · {summary.pps:.0f}pps")
        elif summary.jitter_ms is not None:
            self.kpi_jitter_pps[1].setText(f"抖动 {summary.jitter_ms:.3f} ms")
        elif summary.pps is not None:
            self.kpi_jitter_pps[1].setText(f"{summary.pps:.0f} PPS")

        self._append_info(f"会话结束：{summary.status}（参考判定：{summary.verdict}）")
        self.session_completed.emit(summary)

    def export_current(self) -> None:
        summary = self.last_summary or (self.runner.summary if self.runner else None)
        if summary is None:
            QtWidgets.QMessageBox.information(self, "暂无结果", "请先运行至少一次打流或监听会话。")
            return
        if self.runner is not None and not summary.raw_output:
            summary.raw_output = self.log.toPlainText()
        target, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "导出本次测试结果",
            f"iperf3-{self.session_id}.html",
            "HTML 报告 (*.html);;JSON (*.json);;CSV (*.csv)",
        )
        if not target:
            return
        low = target.lower()
        if low.endswith(".csv"):
            export_results_csv([summary], target)
        elif low.endswith(".json"):
            export_result_json(summary, target)
        else:
            export_results_html([summary], target)
        self._append_info(f"已导出结果：{target}")


class SessionWindow(QtWidgets.QMainWindow):
    """独立可多开的会话窗口，关闭时自动优雅终止 iperf3 子进程，绝不残留僵尸进程。"""

    closed = Signal(str)  # session_id

    def __init__(
        self,
        profile: TestProfile,
        settings_provider: Callable[[], AppSettings],
        local_peer_id_provider: Callable[[], str],
        profiles_provider: Optional[Callable[[], List[TestProfile]]] = None,
        auto_start: bool = False,
        parent: Optional[QtWidgets.QWidget] = None,
    ):
        super().__init__(parent)
        self.setAttribute(WA_DELETE_ON_CLOSE)
        self.panel = SessionPanel(
            profile=profile,
            settings_provider=settings_provider,
            local_peer_id_provider=local_peer_id_provider,
            profiles_provider=profiles_provider,
            parent=self,
        )
        self.session_id = self.panel.session_id
        self.setCentralWidget(self.panel)
        self.resize(1120, 740)
        self.panel.role_changed.connect(self._update_title)
        self._update_title(profile.role)
        self.statusBar().showMessage("独立会话窗口就绪")
        if auto_start:
            self.panel.start()

    def _update_title(self, role: str) -> None:
        tag = "客户端" if role == "client" else "服务端"
        p = self.panel.current_profile()
        self.setWindowTitle(f"[{tag}] {p.name} · 端口 {p.port} · #{self.session_id}")

    def closeEvent(self, event) -> None:
        self.panel.stop_and_wait()
        self.closed.emit(self.session_id)
        super().closeEvent(event)
