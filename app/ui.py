"""主窗口（MainWindow）：整合双端快速打流工作台、场景库与批量队列、多会话管理与历史测试报告。"""
from __future__ import annotations

import math
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional

from . import __version__
from .dialogs import LogDetailDialog, ProfileDialog, SettingsDialog
from .iperf import find_iperf, probe_iperf_version
from .models import AppSettings, SessionSummary, TestProfile, default_profiles
from .network import detect_device_platform, find_next_free_port, list_network_interfaces
from .peer import PeerCoordinatorServer
from .qt_compat import (
    DIALOG_ACCEPTED,
    HEADER_RESIZE_TO_CONTENTS,
    HEADER_STRETCH,
    MSG_YES,
    NO_EDIT_TRIGGERS,
    ORIENT_HORIZONTAL,
    QAction,
    QTimer,
    QT_BINDING,
    QtCore,
    QtGui,
    QtWidgets,
    SELECT_ROWS,
    SINGLE_SELECTION,
    Signal,
    USER_ROLE,
    exec_dialog,
)
from .session_widget import SessionPanel, SessionWindow
from .storage import (
    export_profiles_file,
    export_result_json,
    export_results_csv,
    export_results_html,
    import_profiles_file,
    load_history,
    load_profiles,
    load_settings,
    save_history,
    save_profiles,
    save_settings,
)

ACCENT = "#3b82f6"
BG = "#0f172a"
PANEL = "#172033"
TEXT = "#e5e7eb"
MUTED = "#94a3b8"


class MainWindow(QtWidgets.QMainWindow):
    """Windows & Jetson Linux 通用双端 iperf3 测试平台主窗口。"""

    _peer_cmd_signal = Signal(object, object, object)

    def __init__(self):
        super().__init__()
        self.device_platform = detect_device_platform()
        self.setWindowTitle(f"iperf3 双端测试平台 v{__version__} · {self.device_platform}")
        # 按屏幕可用区域自适应宽敞窗口尺寸，兼顾 1080p/2K/4K Windows 与小屏 Jetson
        screen = QtWidgets.QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            w = max(1120, min(1560, int(geo.width() * 0.88)))
            h = max(720, min(960, int(geo.height() * 0.86)))
            self.resize(w, h)
        else:
            self.resize(1380, 860)

        self.settings: AppSettings = load_settings()
        loaded_profiles = load_profiles()
        self.profiles: List[TestProfile] = loaded_profiles or default_profiles()
        if not loaded_profiles:
            save_profiles(self.profiles)
        self.history: List[SessionSummary] = load_history()

        self.panes: List[SessionPanel] = []
        self._maximized_pane_id: Optional[str] = None
        self._session_states: Dict[str, Dict[str, Any]] = {}

        # 批量队列执行状态
        self._queue_profiles: List[TestProfile] = []
        self._queue_running = False
        self._queue_index = 0
        self._queue_timer = QTimer(self)
        self._queue_timer.setSingleShot(True)
        self._queue_timer.timeout.connect(self._run_next_queue_step)

        self._iperf_ok, self._iperf_ver = probe_iperf_version(find_iperf(self.settings.iperf3_path))

        # 局域网双端发现与控制服务端
        self.peer_server: Optional[PeerCoordinatorServer] = None
        self._peer_cmd_signal.connect(self._on_peer_command_main_thread)

        self._dark: bool = getattr(self.settings, "theme", "light") == "dark"
        self._build_ui()
        self._apply_current_theme(save=False)
        self._start_or_restart_peer_server()
        self._reload_profile_list()
        self._reload_history_table()
        self._refresh_sessions_table()

    # ---- 构建主界面 ----
    def _build_ui(self) -> None:
        self.setStatusBar(QtWidgets.QStatusBar())
        self._build_menu()

        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        root = QtWidgets.QVBoxLayout(central)
        root.setContentsMargins(6, 4, 6, 4)
        root.setSpacing(4)

        # ---- 顶部单行纤细工具栏（释放更多垂直空间给工作区）----
        header = QtWidgets.QHBoxLayout()
        header.setSpacing(6)

        title_lbl = QtWidgets.QLabel("iperf3 双端测试平台")
        title_lbl.setObjectName("title")
        plat_pill = QtWidgets.QLabel(f"{self.device_platform} · {QT_BINDING}")
        plat_pill.setObjectName("infoPill")
        self.peer_badge = QtWidgets.QLabel("联动：初始化中")
        self.peer_badge.setObjectName("peerBadge")

        header.addWidget(title_lbl)
        header.addWidget(plat_pill)
        header.addWidget(self.peer_badge)
        header.addStretch()

        self.ws_layout_lbl = QtWidgets.QLabel("1 窗 · 1×1")
        self.ws_layout_lbl.setObjectName("muted")
        header.addWidget(self.ws_layout_lbl)

        btn_new_client = QtWidgets.QPushButton("+ 内嵌客户端")
        btn_new_client.setObjectName("primaryButton")
        btn_new_client.clicked.connect(lambda: self.open_quick_window("client"))
        btn_new_server = QtWidgets.QPushButton("+ 内嵌服务端")
        btn_new_server.setObjectName("accentButton")
        btn_new_server.clicked.connect(lambda: self.open_quick_window("server"))
        btn_ws_restore = QtWidgets.QPushButton("平铺")
        btn_ws_restore.clicked.connect(self._restore_grid_layout)
        btn_ws_stop_all = QtWidgets.QPushButton("全部停止")
        btn_ws_stop_all.setObjectName("dangerButton")
        btn_ws_stop_all.clicked.connect(self.stop_all_sessions)
        btn_settings = QtWidgets.QPushButton("设置")
        btn_settings.clicked.connect(self.open_settings)
        self.btn_theme = QtWidgets.QPushButton("")
        self.btn_theme.setObjectName("BtnThemeIcon")
        self.btn_theme.setFixedSize(30, 30)
        self.btn_theme.setIconSize(QtCore.QSize(19, 19))
        self.btn_theme.setToolTip("当前：浅色模式（点击切换暗灰）")
        self.btn_theme.clicked.connect(self.toggle_theme)

        for b in (btn_new_client, btn_new_server, btn_ws_restore, btn_ws_stop_all, btn_settings, self.btn_theme):
            header.addWidget(b)
        root.addLayout(header)

        # 底部状态栏常驻显示 iperf3 版本状态（不再占用顶部空间）
        self.env_subtitle = QtWidgets.QLabel("")
        self.env_subtitle.setObjectName("muted")
        self.statusBar().addPermanentWidget(self.env_subtitle)

        # ---- 核心功能页签 ----
        self.tabs = QtWidgets.QTabWidget()
        root.addWidget(self.tabs, 1)

        # Tab 1: 内嵌式多窗自适应平铺工作台（直接占满整个页签区域）
        self.workspace_page = QtWidgets.QWidget()
        ws_layout = QtWidgets.QVBoxLayout(self.workspace_page)
        ws_layout.setContentsMargins(2, 2, 2, 2)
        ws_layout.setSpacing(4)

        self.pane_grid_host = QtWidgets.QWidget()
        self.pane_grid = QtWidgets.QGridLayout(self.pane_grid_host)
        self.pane_grid.setContentsMargins(0, 0, 0, 0)
        self.pane_grid.setSpacing(6)
        ws_layout.addWidget(self.pane_grid_host, 1)

        initial_profile = TestProfile(
            name="双端快速工作台",
            category="自定义",
            role="client",
            host=self.settings.last_target_ip or "127.0.0.1",
            port=self.settings.last_port or 5201,
            protocol="tcp",
            duration=10,
            parallel=4,
            bind=self.settings.default_bind_ip,
        )
        self.workbench = self._add_embedded_pane(initial_profile, session_id="main", auto_start=False)
        self.tabs.addTab(self.workspace_page, "双端多窗工作台")

        # Tab 2: 测试场景库与批量测试队列
        self.tabs.addTab(self._build_profiles_tab(), "测试场景库 & 批量队列")

        # Tab 3: 多会话并发总览
        self.tabs.addTab(self._build_sessions_tab(), "多会话并发管理")

        # Tab 4: 历史记录与测试报告导出
        self.tabs.addTab(self._build_history_tab(), "历史记录与报告")

        self._refresh_env_subtitle()

    def _build_menu(self) -> None:
        menu_file = self.menuBar().addMenu("文件")
        act_new = QAction("新建测试场景", self)
        act_new.triggered.connect(self.new_profile)
        act_import = QAction("导入场景集 (JSON)", self)
        act_import.triggered.connect(self.import_profiles)
        act_export = QAction("导出场景集 (JSON)", self)
        act_export.triggered.connect(self.export_profiles)
        act_settings = QAction("环境与联动设置", self)
        act_settings.triggered.connect(self.open_settings)
        act_exit = QAction("退出", self)
        act_exit.triggered.connect(self.close)
        for act in (act_new, act_import, act_export, act_settings, act_exit):
            menu_file.addAction(act)

        menu_session = self.menuBar().addMenu("会话")
        act_c = QAction("新开独立客户端窗口", self)
        act_c.triggered.connect(lambda: self.open_quick_window("client"))
        act_s = QAction("新开独立服务端窗口（自动空闲端口）", self)
        act_s.triggered.connect(lambda: self.open_quick_window("server"))
        act_stop_all = QAction("停止全部运行中的会话", self)
        act_stop_all.triggered.connect(self.stop_all_sessions)
        for act in (act_c, act_s, act_stop_all):
            menu_session.addAction(act)

    def _build_profiles_tab(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setSpacing(8)

        splitter = QtWidgets.QSplitter(ORIENT_HORIZONTAL)
        layout.addWidget(splitter, 1)

        # 左侧：分类筛选 + 场景列表 + 管理按钮
        left = QtWidgets.QWidget()
        ll = QtWidgets.QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 4, 0)

        filter_row = QtWidgets.QHBoxLayout()
        filter_row.addWidget(QtWidgets.QLabel("分类筛选"))
        self.category_filter = QtWidgets.QComboBox()
        self.category_filter.addItems(["全部", "服务端", "WiFi", "以太网", "稳定性", "快速调试", "自定义"])
        self.category_filter.currentTextChanged.connect(self._reload_profile_list)
        filter_row.addWidget(self.category_filter, 1)
        ll.addLayout(filter_row)

        self.profile_list = QtWidgets.QListWidget()
        self.profile_list.setSelectionMode(SINGLE_SELECTION)
        self.profile_list.currentItemChanged.connect(self._show_profile_detail)
        self.profile_list.itemDoubleClicked.connect(lambda _: self.load_selected_to_workbench())
        ll.addWidget(self.profile_list, 1)

        btn_grid = QtWidgets.QGridLayout()
        b_new = QtWidgets.QPushButton("新建")
        b_edit = QtWidgets.QPushButton("编辑")
        b_dup = QtWidgets.QPushButton("复制")
        b_del = QtWidgets.QPushButton("删除")
        b_reset = QtWidgets.QPushButton("恢复默认场景")
        b_new.clicked.connect(self.new_profile)
        b_edit.clicked.connect(self.edit_profile)
        b_dup.clicked.connect(self.duplicate_profile)
        b_del.clicked.connect(self.delete_profile)
        b_reset.clicked.connect(self.reset_default_profiles)
        btn_grid.addWidget(b_new, 0, 0)
        btn_grid.addWidget(b_edit, 0, 1)
        btn_grid.addWidget(b_dup, 1, 0)
        btn_grid.addWidget(b_del, 1, 1)
        btn_grid.addWidget(b_reset, 2, 0, 1, 2)
        ll.addLayout(btn_grid)
        splitter.addWidget(left)

        # 右侧：场景详情 + 启动操作 + 批量测试队列
        right = QtWidgets.QWidget()
        rl = QtWidgets.QVBoxLayout(right)
        rl.setContentsMargins(6, 0, 0, 0)

        self.detail_title = QtWidgets.QLabel("选择一个测试场景")
        self.detail_title.setObjectName("sectionTitle")
        rl.addWidget(self.detail_title)

        action_row = QtWidgets.QHBoxLayout()
        b_load = QtWidgets.QPushButton("载入到快速打流工作台")
        b_load.setObjectName("primaryButton")
        b_load.clicked.connect(self.load_selected_to_workbench)
        b_win = QtWidgets.QPushButton("新增内嵌窗口打开（自动平铺）")
        b_win.clicked.connect(self.open_selected_window)
        b_queue = QtWidgets.QPushButton("+ 加入下方批量队列")
        b_queue.clicked.connect(self.add_selected_to_queue)
        action_row.addWidget(b_load)
        action_row.addWidget(b_win)
        action_row.addWidget(b_queue)
        action_row.addStretch()
        rl.addLayout(action_row)

        self.detail_table = QtWidgets.QTableWidget(0, 2)
        self.detail_table.setHorizontalHeaderLabels(["参数项", "配置值"])
        self.detail_table.horizontalHeader().setStretchLastSection(True)
        self.detail_table.verticalHeader().setVisible(False)
        self.detail_table.setEditTriggers(NO_EDIT_TRIGGERS)
        rl.addWidget(self.detail_table, 1)

        # 批量队列区域
        q_grp = QtWidgets.QGroupBox("批量顺序测试队列（自动沿用工作台已选的对端 IP、本机出站网口与联动开关）")
        ql = QtWidgets.QVBoxLayout(q_grp)

        q_top = QtWidgets.QHBoxLayout()
        self.btn_q_start = QtWidgets.QPushButton("顺序执行队列")
        self.btn_q_start.setObjectName("primaryButton")
        self.btn_q_start.clicked.connect(self.start_queue)
        self.btn_q_stop = QtWidgets.QPushButton("停止队列")
        self.btn_q_stop.setObjectName("dangerButton")
        self.btn_q_stop.setEnabled(False)
        self.btn_q_stop.clicked.connect(self.stop_queue)
        b_q_rm = QtWidgets.QPushButton("移除选中")
        b_q_rm.clicked.connect(self.remove_queue_item)
        b_q_clr = QtWidgets.QPushButton("清空队列")
        b_q_clr.clicked.connect(self.clear_queue)
        self.queue_status_lbl = QtWidgets.QLabel("队列为空")
        self.queue_status_lbl.setObjectName("muted")
        q_top.addWidget(self.btn_q_start)
        q_top.addWidget(self.btn_q_stop)
        q_top.addWidget(b_q_rm)
        q_top.addWidget(b_q_clr)
        q_top.addStretch()
        q_top.addWidget(self.queue_status_lbl)
        ql.addLayout(q_top)

        self.queue_list = QtWidgets.QListWidget()
        self.queue_list.setMaximumHeight(135)
        ql.addWidget(self.queue_list)
        rl.addWidget(q_grp)

        splitter.addWidget(right)
        splitter.setSizes([380, 820])
        return page

    def _build_sessions_tab(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)

        top = QtWidgets.QHBoxLayout()
        b_c = QtWidgets.QPushButton("+ 新建客户端窗口")
        b_c.setObjectName("primaryButton")
        b_c.clicked.connect(lambda: self.open_quick_window("client"))
        b_s = QtWidgets.QPushButton("+ 新建服务端窗口（自动避开占用端口）")
        b_s.clicked.connect(lambda: self.open_quick_window("server"))
        b_focus = QtWidgets.QPushButton("切换到选中会话")
        b_focus.clicked.connect(self._focus_selected_session)
        b_stop = QtWidgets.QPushButton("停止选中")
        b_stop.clicked.connect(self._stop_selected_session)
        b_stop_all = QtWidgets.QPushButton("停止全部会话")
        b_stop_all.setObjectName("dangerButton")
        b_stop_all.clicked.connect(self.stop_all_sessions)
        for w in (b_c, b_s, b_focus, b_stop, b_stop_all):
            top.addWidget(w)
        top.addStretch()
        lay.addLayout(top)

        self.sessions_table = QtWidgets.QTableWidget(0, 7)
        self.sessions_table.setHorizontalHeaderLabels(["会话 ID", "类型/场景", "角色", "本机绑定(-B)", "目标/端口", "状态", "实时吞吐"])
        self.sessions_table.setSelectionBehavior(SELECT_ROWS)
        self.sessions_table.setSelectionMode(SINGLE_SELECTION)
        self.sessions_table.setEditTriggers(NO_EDIT_TRIGGERS)
        self.sessions_table.verticalHeader().setVisible(False)
        self.sessions_table.horizontalHeader().setSectionResizeMode(1, HEADER_STRETCH)
        self.sessions_table.itemDoubleClicked.connect(lambda _: self._focus_selected_session())
        lay.addWidget(self.sessions_table, 1)

        hint = QtWidgets.QLabel(
            "说明：多网口并行打流（如有线以太网 + WiFi 同时跑）时，可打开多个独立服务端窗口（端口自动分配 5201/5202…）与多个客户端窗口，"
            "分别选择对应的网口 IP (-B) 即可同时运行互不干扰。"
        )
        hint.setWordWrap(True)
        hint.setObjectName("muted")
        lay.addWidget(hint)
        return page

    def _build_history_tab(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)

        bar = QtWidgets.QHBoxLayout()
        self.hist_search = QtWidgets.QLineEdit()
        self.hist_search.setPlaceholderText("按场景名 / IP / 协议 / 判定过滤…")
        self.hist_search.textChanged.connect(self._reload_history_table)

        b_view = QtWidgets.QPushButton("查看原始日志")
        b_view.clicked.connect(self._view_selected_history)
        b_html = QtWidgets.QPushButton("导出 HTML 报告")
        b_html.setObjectName("primaryButton")
        b_html.clicked.connect(lambda: self._export_history("html"))
        b_csv = QtWidgets.QPushButton("导出 CSV")
        b_csv.clicked.connect(lambda: self._export_history("csv"))
        b_json = QtWidgets.QPushButton("导出 JSON")
        b_json.clicked.connect(lambda: self._export_history("json"))
        b_del = QtWidgets.QPushButton("删除选中")
        b_del.clicked.connect(self._delete_selected_history)
        b_clr = QtWidgets.QPushButton("清空历史")
        b_clr.clicked.connect(self._clear_history)

        bar.addWidget(self.hist_search, 1)
        for w in (b_view, b_html, b_csv, b_json, b_del, b_clr):
            bar.addWidget(w)
        lay.addLayout(bar)

        self.history_table = QtWidgets.QTableWidget(0, 11)
        self.history_table.setHorizontalHeaderLabels(
            ["时间", "场景", "角色", "链路", "协议/方向", "平均吞吐", "峰值吞吐", "重传", "丢包率", "抖动/PPS", "参考判定"]
        )
        self.history_table.setSelectionBehavior(SELECT_ROWS)
        self.history_table.setSelectionMode(SINGLE_SELECTION)
        self.history_table.setEditTriggers(NO_EDIT_TRIGGERS)
        self.history_table.verticalHeader().setVisible(False)
        self.history_table.horizontalHeader().setSectionResizeMode(1, HEADER_STRETCH)
        self.history_table.itemDoubleClicked.connect(lambda _: self._view_selected_history())
        lay.addWidget(self.history_table, 1)
        return page

    # ---- 环境信息与局域网对端联动服务 ----
    def _refresh_env_subtitle(self) -> None:
        exe = find_iperf(self.settings.iperf3_path)
        self._iperf_ok, self._iperf_ver = probe_iperf_version(exe)
        if self._iperf_ok:
            self.env_subtitle.setText(f"iperf3 就绪：{exe}（{self._iperf_ver}）")
        else:
            self.env_subtitle.setText(f"警告：未找到可用的 iperf3（{exe}：{self._iperf_ver}），请在“环境与联动设置”中指定路径。")

    def _local_peer_id(self) -> str:
        return self.peer_server.peer_id if self.peer_server else ""

    def _start_or_restart_peer_server(self) -> None:
        if self.peer_server is not None:
            self.peer_server.stop()
            self.peer_server = None

        if not self.settings.peer_service_enabled:
            self.peer_badge.setText("局域网联动：已关闭")
            return

        srv = PeerCoordinatorServer(
            discovery_port=self.settings.discovery_port,
            control_port=self.settings.control_port,
            info_provider=self._provide_local_peer_info,
            command_handler=self._handle_peer_command_from_thread,
        )
        ok = srv.start()
        self.peer_server = srv
        if ok:
            self.peer_badge.setText(f"局域网联动：在线 (TCP:{srv.control_port} / UDP:{srv.discovery_port})")
        else:
            self.peer_badge.setText(f"局域网联动：端口受限 ({srv.last_error[:30]})")

    def _provide_local_peer_info(self) -> Dict[str, Any]:
        # 只读快照，线程安全
        servers = []
        for sid, info in list(self._session_states.items()):
            if info.get("role") == "server" and info.get("running"):
                servers.append({"session_id": sid, "port": info.get("port"), "bind": info.get("bind", "")})
        return {
            "iperf3_version": self._iperf_ver if self._iperf_ok else "未安装",
            "running_servers": servers,
        }

    def _handle_peer_command_from_thread(self, req: Dict[str, Any]) -> Dict[str, Any]:
        holder: Dict[str, Any] = {}
        done_evt = threading.Event()
        self._peer_cmd_signal.emit(req, holder, done_evt)
        if not done_evt.wait(timeout=5.0):
            return {"ok": False, "message": "本机界面处理超时"}
        return holder.get("resp") or {"ok": False, "message": "无响应"}

    def _on_peer_command_main_thread(self, req: Dict[str, Any], holder: Dict[str, Any], done_evt: threading.Event) -> None:
        try:
            action = str(req.get("action") or "")
            if action == "start_server":
                holder["resp"] = self._remote_start_server(req)
            elif action == "stop_server":
                holder["resp"] = self._remote_stop_server(req)
            elif action == "start_client":
                holder["resp"] = self._remote_start_client(req)
            elif action == "list_servers":
                holder["resp"] = {"ok": True, "servers": self._provide_local_peer_info().get("running_servers", [])}
            else:
                holder["resp"] = {"ok": False, "message": f"未知联动指令：{action}"}
        except Exception as exc:
            holder["resp"] = {"ok": False, "message": f"执行失败：{exc}"}
        finally:
            done_evt.set()

    def _all_panels(self) -> List[SessionPanel]:
        return list(self.panes)

    def _find_panel(self, session_id: str) -> Optional[SessionPanel]:
        for p in self.panes:
            if p.session_id == session_id:
                return p
        return None

    def _remote_start_server(self, req: Dict[str, Any]) -> Dict[str, Any]:
        port = int(req.get("port") or 5201)
        req_bind = str(req.get("bind") or "").strip()
        interval = float(req.get("interval") or 1.0)
        one_off = bool(req.get("one_off", False))
        remote_ip = str(req.get("_remote_ip") or "")

        # 校验请求的 bind IP 是否确为本机网口 IP，否则自动退回 0.0.0.0 全网口监听
        local_ips = {i.ip for i in list_network_interfaces(include_loopback=True)}
        bind_ip = req_bind if (req_bind and req_bind in local_ips) else ""

        # 若本机已有相同端口兼容的服务端正在运行，直接复用
        for panel in self._all_panels():
            if panel.is_running():
                p = panel.current_profile()
                if p.role == "server" and p.port == port and (not p.bind or p.bind == "0.0.0.0" or p.bind == bind_ip):
                    return {
                        "ok": True,
                        "reused": True,
                        "session_id": panel.session_id,
                        "port": port,
                        "bind": p.bind or "0.0.0.0",
                        "command": panel.runner.command if panel.runner else "",
                        "message": f"复用已运行服务端 {p.bind or '0.0.0.0'}:{port}",
                    }

        profile = TestProfile(
            name=f"联动服务端（来自 {remote_ip or '对端'}）",
            category="服务端",
            role="server",
            host="0.0.0.0",
            port=port,
            interval=interval,
            bind=bind_ip,
            one_off=one_off,
        )
        pane = self._add_embedded_pane(profile, auto_start=True)
        self.statusBar().showMessage(f"[对端联动] 已为 {remote_ip} 启动内嵌服务端 {bind_ip or '0.0.0.0'}:{port}")
        return {
            "ok": True,
            "reused": False,
            "session_id": pane.session_id,
            "port": port,
            "bind": bind_ip or "0.0.0.0",
            "command": pane.runner.command if pane.runner else "",
            "message": f"已启动服务端 {bind_ip or '0.0.0.0'}:{port}",
        }

    def _remote_stop_server(self, req: Dict[str, Any]) -> Dict[str, Any]:
        target_sid = str(req.get("session_id") or "")
        target_port = int(req.get("port") or 0)
        stopped = 0
        for panel in self._all_panels():
            if not panel.is_running():
                continue
            p = panel.current_profile()
            if p.role != "server":
                continue
            if (target_sid and panel.session_id == target_sid) or (target_port and p.port == target_port):
                panel.stop()
                stopped += 1
        return {"ok": True, "stopped": stopped, "message": f"已停止 {stopped} 个服务端会话"}

    def _remote_start_client(self, req: Dict[str, Any]) -> Dict[str, Any]:
        pdata = req.get("profile")
        if not isinstance(pdata, dict):
            return {"ok": False, "message": "缺少客户端配置参数"}
        profile = TestProfile.from_dict(pdata)
        profile.role = "client"
        # 校验 bind 是否为本机有效网口 IP
        local_ips = {i.ip for i in list_network_interfaces(include_loopback=True)}
        if profile.bind and profile.bind not in local_ips:
            profile.bind = ""

        pane = self._add_embedded_pane(profile, auto_start=False)
        pane.auto_link_chk.setChecked(False)  # 对端已启动服务端，避免递归联动
        pane.start()
        self.statusBar().showMessage(f"[对端联动] 已响应反测请求，向 {profile.host}:{profile.port} 发起打流")
        return {
            "ok": True,
            "session_id": pane.session_id,
            "command": pane.runner.command if pane.runner else "",
            "message": f"已启动客户端打流 → {profile.host}:{profile.port}",
        }

    # ---- 设置与场景管理 ----
    def open_settings(self) -> None:
        dlg = SettingsDialog(self.settings, self)
        if exec_dialog(dlg) == DIALOG_ACCEPTED:
            self.settings = dlg.value()
            save_settings(self.settings)
            self._refresh_env_subtitle()
            self._start_or_restart_peer_server()
            self.workbench.auto_link_chk.setChecked(self.settings.auto_link_peer)
            self.workbench._refresh_command()

    def _filtered_profiles(self) -> List[TestProfile]:
        cat = self.category_filter.currentText()
        if cat == "全部":
            return list(self.profiles)
        return [p for p in self.profiles if p.category == cat]

    def _reload_profile_list(self) -> None:
        self.profile_list.clear()
        for p in self._filtered_profiles():
            role_tag = "服务端" if p.role == "server" else "客户端"
            item = QtWidgets.QListWidgetItem(f"[{role_tag}] {p.name}  ·  {p.category}")
            item.setData(USER_ROLE, p)
            self.profile_list.addItem(item)
        if self.profile_list.count() > 0:
            self.profile_list.setCurrentRow(0)
        for p in self.panes:
            p.refresh_presets()

    def _selected_profile(self) -> Optional[TestProfile]:
        item = self.profile_list.currentItem()
        return item.data(USER_ROLE) if item is not None else None

    def _profile_real_index(self, target: Optional[TestProfile]) -> int:
        if target is None:
            return -1
        for i, p in enumerate(self.profiles):
            if p is target:
                return i
        return -1

    def _show_profile_detail(self, current, _prev) -> None:
        p = current.data(USER_ROLE) if current is not None else None
        self.detail_table.clearContents()
        self.detail_table.setRowCount(0)
        if not isinstance(p, TestProfile):
            self.detail_title.setText("选择一个测试场景")
            return
        self.detail_title.setText(f"{p.name}  ·  {p.threshold or '观察项'}")
        rows = [
            ("场景分类", p.category),
            ("默认角色", "客户端（发起打流）" if p.role == "client" else "服务端（监听接收）"),
            ("目标/监听地址", p.host if p.role == "client" else (p.bind or "0.0.0.0（全部网口）")),
            ("端口号 (-p)", str(p.port)),
            ("本机绑定网口 (-B)", p.bind or "自动"),
        ]
        if p.role == "client":
            rows.extend(
                [
                    ("协议", p.protocol.upper()),
                    ("方向", p.direction_label),
                    ("时长 (-t)", f"{p.duration} 秒" if p.duration > 0 else "持续运行"),
                    ("并行流 (-P)", str(p.parallel)),
                    ("目标带宽 (-b)", p.bandwidth or "默认不限"),
                    ("包长 (-l)", f"{p.packet_length} 字节" if p.packet_length else "默认"),
                    ("预热忽略 (-O)", f"{p.omit} 秒" if p.omit else "0"),
                ]
            )
        else:
            rows.append(("单次测试后退出 (-1)", "是" if p.one_off else "否（持续监听）"))
        rows.extend(
            [
                ("统计间隔 (-i)", f"{p.interval} 秒"),
                ("附加参数", p.extra_args or "无"),
                ("参考阈值", p.threshold or "未设置"),
                ("报告备注", p.notes or "无"),
            ]
        )
        self.detail_table.setRowCount(len(rows))
        for r, (k, v) in enumerate(rows):
            self.detail_table.setItem(r, 0, QtWidgets.QTableWidgetItem(k))
            self.detail_table.setItem(r, 1, QtWidgets.QTableWidgetItem(v))
        self.detail_table.horizontalHeader().setSectionResizeMode(0, HEADER_RESIZE_TO_CONTENTS)

    def new_profile(self) -> None:
        dlg = ProfileDialog(parent=self)
        if exec_dialog(dlg) == DIALOG_ACCEPTED:
            self.profiles.append(dlg.value())
            save_profiles(self.profiles)
            self._reload_profile_list()

    def edit_profile(self) -> None:
        p = self._selected_profile()
        idx = self._profile_real_index(p)
        if idx < 0:
            return
        dlg = ProfileDialog(p, parent=self)
        if exec_dialog(dlg) == DIALOG_ACCEPTED:
            self.profiles[idx] = dlg.value()
            save_profiles(self.profiles)
            self._reload_profile_list()

    def duplicate_profile(self) -> None:
        p = self._selected_profile()
        if p is None:
            return
        copy = TestProfile.from_dict({**p.to_dict(), "name": p.name + " 副本"})
        self.profiles.append(copy)
        save_profiles(self.profiles)
        self._reload_profile_list()

    def delete_profile(self) -> None:
        p = self._selected_profile()
        idx = self._profile_real_index(p)
        if idx < 0:
            return
        ans = QtWidgets.QMessageBox.question(self, "确认删除", f"确定删除场景“{p.name}”吗？")
        if ans == MSG_YES:
            self.profiles.pop(idx)
            save_profiles(self.profiles)
            self._reload_profile_list()

    def reset_default_profiles(self) -> None:
        ans = QtWidgets.QMessageBox.question(self, "恢复默认场景", "是否用内置完整测试场景（服务端 / WiFi / 以太网 / 稳定性）重置场景库？")
        if ans == MSG_YES:
            self.profiles = default_profiles()
            save_profiles(self.profiles)
            self._reload_profile_list()

    def import_profiles(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "导入场景集", "", "JSON (*.json)")
        if not path:
            return
        try:
            imported = import_profiles_file(path)
            if not imported:
                return
            self.profiles.extend(imported)
            save_profiles(self.profiles)
            self._reload_profile_list()
            self.statusBar().showMessage(f"已导入 {len(imported)} 个测试场景")
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "导入失败", str(exc))

    def export_profiles(self) -> None:
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "导出场景集", "iperf3-profiles.json", "JSON (*.json)")
        if not path:
            return
        export_profiles_file(self.profiles, path)
        self.statusBar().showMessage(f"已导出场景集：{path}")

    def load_selected_to_workbench(self) -> None:
        p = self._selected_profile()
        if p is None:
            return
        if self.workbench.is_running():
            QtWidgets.QMessageBox.information(self, "工作台运行中", "主工作台正在运行，请先停止，或点击“独立窗口打开”。")
            return
        cur = self.workbench.current_profile()
        merged = TestProfile.from_dict(p.to_dict())
        if merged.role == "client" and merged.host == "127.0.0.1" and cur.host and cur.host != "127.0.0.1":
            merged.host = cur.host
        if not merged.bind and cur.bind:
            merged.bind = cur.bind
        self.workbench.load_profile(merged)
        self.tabs.setCurrentIndex(0)

    # ---- 多会话窗口管理 ----
    def open_selected_window(self) -> None:
        p = self._selected_profile()
        if p is None:
            return
        cur = self.workbench.current_profile()
        merged = TestProfile.from_dict(p.to_dict())
        if merged.role == "client" and merged.host == "127.0.0.1" and cur.host and cur.host != "127.0.0.1":
            merged.host = cur.host
        if merged.role == "server":
            used = self._used_server_ports()
            if merged.port in used:
                merged.port = find_next_free_port(merged.port + 1, exclude=list(used))
                merged.name = f"{merged.name} · {merged.port}"
        self._add_embedded_pane(merged, auto_start=False)
        self.tabs.setCurrentIndex(0)

    def open_quick_window(self, role: str) -> None:
        cur = self.workbench.current_profile()
        if role == "server":
            used = self._used_server_ports()
            port = find_next_free_port(5201, exclude=list(used))
            profile = TestProfile(
                name=f"服务端 · {port}",
                category="服务端",
                role="server",
                host="0.0.0.0",
                port=port,
                bind=cur.bind,
            )
        else:
            profile = TestProfile(
                name="客户端会话",
                category="自定义",
                role="client",
                host=cur.host if cur.role == "client" else (self.settings.last_target_ip or "127.0.0.1"),
                port=cur.port or 5201,
                protocol=cur.protocol,
                duration=cur.duration or 60,
                parallel=max(1, cur.parallel),
                bind=cur.bind,
            )
        self._add_embedded_pane(profile, auto_start=False)
        self.tabs.setCurrentIndex(0)

    def _used_server_ports(self) -> set:
        ports = set()
        for panel in self._all_panels():
            p = panel.current_profile()
            if p.role == "server":
                ports.add(p.port)
        return ports

    def _add_embedded_pane(
        self,
        profile: TestProfile,
        session_id: Optional[str] = None,
        auto_start: bool = False,
    ) -> SessionPanel:
        pane = SessionPanel(
            profile=profile,
            settings_provider=lambda: self.settings,
            local_peer_id_provider=self._local_peer_id,
            profiles_provider=lambda: self.profiles,
            session_id=session_id,
            parent=self.pane_grid_host,
        )
        pane.state_changed.connect(self._on_any_session_state)
        pane.session_completed.connect(self._on_any_session_completed)
        pane.maximize_requested.connect(self._toggle_maximize_pane)
        pane.close_requested.connect(self._close_embedded_pane)
        pane.set_dark(self._dark)
        self.panes.append(pane)
        self._maximized_pane_id = None
        # 当同屏窗口达到 3 个及以上时自动折叠参数区，让多路曲线与日志更宽敞
        if len(self.panes) >= 3:
            for item in self.panes:
                item.set_params_visible(False)
        self._relayout_panes()
        if auto_start:
            pane.start()
        self._refresh_sessions_table()
        return pane

    def _toggle_maximize_pane(self, session_id: str) -> None:
        if self._maximized_pane_id == session_id:
            self._maximized_pane_id = None
        else:
            self._maximized_pane_id = session_id
        self._relayout_panes()

    def _restore_grid_layout(self) -> None:
        self._maximized_pane_id = None
        self._relayout_panes()

    def _close_embedded_pane(self, session_id: str) -> None:
        if len(self.panes) <= 1:
            return
        pane = self._find_panel(session_id)
        if pane is None:
            return
        pane.stop_and_wait()
        self.panes.remove(pane)
        self._session_states.pop(session_id, None)
        if self._maximized_pane_id == session_id:
            self._maximized_pane_id = None
        self.pane_grid.removeWidget(pane)
        pane.setParent(None)
        pane.deleteLater()
        if pane is self.workbench and self.panes:
            self.workbench = self.panes[0]
        self._relayout_panes()
        self._refresh_sessions_table()

    def _relayout_panes(self) -> None:
        """按当前窗口数自适应网格平铺（1x1 / 1x2 / 2x2 / Mx3）并同步字号密度。"""
        while self.pane_grid.count():
            self.pane_grid.takeAt(0)
        for r in range(6):
            self.pane_grid.setRowStretch(r, 0)
        for c in range(4):
            self.pane_grid.setColumnStretch(c, 0)

        total = len(self.panes)
        if total == 0:
            return

        if self._maximized_pane_id is not None:
            target = self._find_panel(self._maximized_pane_id)
            if target is not None:
                for p in self.panes:
                    is_t = p is target
                    p.setVisible(is_t)
                    p.set_maximized_state(is_t)
                    p.set_closable(total > 1)
                target.set_density("full")
                self.pane_grid.addWidget(target, 0, 0)
                self.pane_grid.setRowStretch(0, 1)
                self.pane_grid.setColumnStretch(0, 1)
                self.ws_layout_lbl.setText(f"当前布局：单窗放大（共 {total} 个内嵌会话）")
                return
            self._maximized_pane_id = None

        if total == 1:
            cols, density, desc = 1, "full", "1×1 全屏"
        elif total == 2:
            cols, density, desc = 2, "medium", "1×2 并排"
        elif total <= 4:
            cols, density, desc = 2, "compact", "2×2 自适应"
        else:
            cols, density, desc = 3, "compact", f"{(total + 2) // 3}×3 自适应"

        rows = (total + cols - 1) // cols
        for idx, p in enumerate(self.panes):
            r, c = divmod(idx, cols)
            p.setVisible(True)
            p.set_maximized_state(False)
            p.set_closable(total > 1)
            p.set_density(density)
            self.pane_grid.addWidget(p, r, c)
        for r in range(rows):
            self.pane_grid.setRowStretch(r, 1)
        for c in range(cols):
            self.pane_grid.setColumnStretch(c, 1)
        self.ws_layout_lbl.setText(f"当前布局：{total} 窗（{desc}）")

    def _on_any_session_state(self, session_id: str, status: str, mbps: float) -> None:
        panel = self._find_panel(session_id)
        if panel is None:
            return
        p = panel.current_profile()
        self._session_states[session_id] = {
            "name": "主工作台 · " + p.name if session_id == "main" else p.name,
            "role": p.role,
            "bind": p.bind or "自动",
            "target": f"{p.host}:{p.port}" if p.role == "client" else f"监听 :{p.port}",
            "port": p.port,
            "status": status,
            "mbps": mbps,
            "running": panel.is_running(),
        }
        self._refresh_sessions_table()

    def _on_any_session_completed(self, summary: SessionSummary) -> None:
        # 持久化测试历史
        self.history.insert(0, summary)
        self.history = self.history[:500]
        save_history(self.history)
        self._reload_history_table()

        # 记住最近一次客户端目标地址
        if summary.role == "client" and summary.host:
            self.settings.last_target_ip = summary.host
            self.settings.last_port = summary.port
            save_settings(self.settings)

        # 若批量队列正在主工作台上执行，推进下一项
        if self._queue_running and summary.session_id == "main":
            self._queue_index += 1
            if self._queue_index >= len(self._queue_profiles):
                self._finish_queue("全部队列测试已完成！")
            else:
                cooldown = max(0, int(self.settings.queue_cooldown_sec))
                self.queue_status_lbl.setText(
                    f"第 {self._queue_index}/{len(self._queue_profiles)} 项完成，等待 {cooldown}s 进入下一项…"
                )
                self._queue_timer.start(cooldown * 1000)

    def _refresh_sessions_table(self) -> None:
        if not hasattr(self, "sessions_table"):
            return
        panels = self._all_panels()
        self.sessions_table.setRowCount(len(panels))
        for r, panel in enumerate(panels):
            sid = panel.session_id
            p = panel.current_profile()
            st = self._session_states.get(sid) or {}
            name = "主工作台 · " + p.name if sid == "main" else p.name
            role_txt = "客户端" if p.role == "client" else "服务端"
            bind_txt = p.bind or ("0.0.0.0" if p.role == "server" else "自动")
            target_txt = f"{p.host}:{p.port}" if p.role == "client" else f"监听 :{p.port}"
            status_txt = st.get("status") or ("运行中" if panel.is_running() else "待启动")
            mbps_val = st.get("mbps", 0.0)
            mbps_txt = f"{mbps_val:.2f} Mbps" if mbps_val and mbps_val > 0 else "—"

            items = [sid, name, role_txt, bind_txt, target_txt, status_txt, mbps_txt]
            for c, val in enumerate(items):
                cell = QtWidgets.QTableWidgetItem(val)
                if c == 0:
                    cell.setData(USER_ROLE, sid)
                self.sessions_table.setItem(r, c, cell)

    def _selected_session_id(self) -> Optional[str]:
        row = self.sessions_table.currentRow()
        if row < 0:
            return None
        item = self.sessions_table.item(row, 0)
        return str(item.data(USER_ROLE)) if item is not None else None

    def _focus_selected_session(self) -> None:
        sid = self._selected_session_id()
        if not sid:
            return
        if self._find_panel(sid) is not None:
            self._maximized_pane_id = sid
            self._relayout_panes()
            self.tabs.setCurrentIndex(0)

    def _stop_selected_session(self) -> None:
        sid = self._selected_session_id()
        if not sid:
            return
        panel = self._find_panel(sid)
        if panel is not None:
            panel.stop()

    def stop_all_sessions(self) -> None:
        self.stop_queue()
        for panel in self._all_panels():
            panel.stop()
        self.statusBar().showMessage("已向全部会话发送停止指令")

    # ---- 批量顺序队列 ----
    def add_selected_to_queue(self) -> None:
        p = self._selected_profile()
        if p is None:
            return
        if p.role == "server":
            QtWidgets.QMessageBox.information(self, "提示", "批量测试队列仅支持客户端打流场景；服务端请点击“独立窗口打开”。")
            return
        copy = TestProfile.from_dict(p.to_dict())
        self._queue_profiles.append(copy)
        self._reload_queue_list()

    def remove_queue_item(self) -> None:
        if self._queue_running:
            return
        row = self.queue_list.currentRow()
        if 0 <= row < len(self._queue_profiles):
            self._queue_profiles.pop(row)
            self._reload_queue_list()

    def clear_queue(self) -> None:
        if self._queue_running:
            return
        self._queue_profiles.clear()
        self._reload_queue_list()

    def _reload_queue_list(self) -> None:
        self.queue_list.clear()
        for idx, p in enumerate(self._queue_profiles, 1):
            marker = "▶ " if (self._queue_running and idx - 1 == self._queue_index) else f"{idx}. "
            self.queue_list.addItem(f"{marker}{p.name} ({p.protocol.upper()} {p.direction_label}, {p.duration}s)")
        if not self._queue_running:
            self.queue_status_lbl.setText(f"共 {len(self._queue_profiles)} 项待执行" if self._queue_profiles else "队列为空")

    def start_queue(self) -> None:
        if not self._queue_profiles:
            QtWidgets.QMessageBox.information(self, "队列为空", "请先从左侧场景库选择场景并点击“+ 加入下方批量队列”。")
            return
        if self.workbench.is_running():
            QtWidgets.QMessageBox.information(self, "工作台忙", "请先停止主工作台当前运行的会话再启动批量队列。")
            return
        self._queue_running = True
        self._queue_index = 0
        self.btn_q_start.setEnabled(False)
        self.btn_q_stop.setEnabled(True)
        self.tabs.setCurrentIndex(0)
        self._run_next_queue_step()

    def _run_next_queue_step(self) -> None:
        if not self._queue_running or self._queue_index >= len(self._queue_profiles):
            self._finish_queue("队列执行结束")
            return
        base_cur = self.workbench.current_profile()
        step_profile = TestProfile.from_dict(self._queue_profiles[self._queue_index].to_dict())
        # 自动继承主工作台已选中的对端网口 IP 与本机出站网口
        if step_profile.host == "127.0.0.1" and base_cur.host and base_cur.host != "127.0.0.1":
            step_profile.host = base_cur.host
        if not step_profile.bind and base_cur.bind:
            step_profile.bind = base_cur.bind
        self.queue_status_lbl.setText(f"正在执行第 {self._queue_index + 1}/{len(self._queue_profiles)} 项：{step_profile.name}")
        self._reload_queue_list()
        self.workbench.load_profile(step_profile)
        self.workbench.start()

    def stop_queue(self) -> None:
        if not self._queue_running:
            return
        self._queue_timer.stop()
        self._queue_running = False
        self.workbench.stop()
        self._finish_queue("队列已手动停止")

    def _finish_queue(self, msg: str) -> None:
        self._queue_timer.stop()
        self._queue_running = False
        self.btn_q_start.setEnabled(True)
        self.btn_q_stop.setEnabled(False)
        self.queue_status_lbl.setText(msg)
        self._reload_queue_list()
        self.statusBar().showMessage(msg)

    # ---- 历史记录与报告导出 ----
    def _filtered_history(self) -> List[SessionSummary]:
        kw = self.hist_search.text().strip().lower()
        if not kw:
            return list(self.history)
        out = []
        for item in self.history:
            hay = f"{item.profile_name} {item.host} {item.bind} {item.protocol} {item.verdict} {item.status}".lower()
            if kw in hay:
                out.append(item)
        return out

    def _reload_history_table(self) -> None:
        items = self._filtered_history()
        self.history_table.setRowCount(len(items))
        for r, item in enumerate(items):
            avg_s = f"{item.bits_per_second / 1e6:.2f} Mbps" if item.bits_per_second is not None else "—"
            max_s = f"{item.max_bits_per_second / 1e6:.2f} Mbps" if item.max_bits_per_second is not None else "—"
            retr_s = str(item.retransmits) if item.retransmits is not None else "—"
            loss_s = f"{item.lost_percent:.3f}%" if item.lost_percent is not None else "—"
            jp_parts = []
            if item.jitter_ms is not None:
                jp_parts.append(f"{item.jitter_ms:.2f}ms")
            if item.pps is not None:
                jp_parts.append(f"{item.pps:.0f}pps")
            jp_s = " / ".join(jp_parts) if jp_parts else "—"
            link = f"{item.bind or '自动'} → {item.host}:{item.port}" if item.role == "client" else f"监听 {item.bind or '0.0.0.0'}:{item.port}"

            vals = [
                item.started_at.replace("T", " "),
                item.profile_name,
                "客户端" if item.role == "client" else "服务端",
                link,
                f"{item.protocol.upper()} / {item.direction}",
                avg_s,
                max_s,
                retr_s,
                loss_s,
                jp_s,
                item.verdict,
            ]
            for c, val in enumerate(vals):
                cell = QtWidgets.QTableWidgetItem(val)
                if c == 0:
                    cell.setData(USER_ROLE, item)
                self.history_table.setItem(r, c, cell)

    def _selected_history_item(self) -> Optional[SessionSummary]:
        row = self.history_table.currentRow()
        if row < 0:
            return None
        cell = self.history_table.item(row, 0)
        return cell.data(USER_ROLE) if cell is not None else None

    def _view_selected_history(self) -> None:
        item = self._selected_history_item()
        if item is None:
            return
        dlg = LogDetailDialog(item, self)
        exec_dialog(dlg)

    def _delete_selected_history(self) -> None:
        item = self._selected_history_item()
        if item is None:
            return
        self.history = [x for x in self.history if x is not item]
        save_history(self.history)
        self._reload_history_table()

    def _clear_history(self) -> None:
        if not self.history:
            return
        if QtWidgets.QMessageBox.question(self, "清空历史", "确定清空全部测试历史记录吗？") == MSG_YES:
            self.history.clear()
            save_history(self.history)
            self._reload_history_table()

    def _export_history(self, fmt: str) -> None:
        items = self._filtered_history()
        if not items:
            QtWidgets.QMessageBox.information(self, "暂无记录", "当前没有可导出的历史记录。")
            return
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        ext_map = {
            "html": (f"iperf3-report-{stamp}.html", "HTML 测试报告 (*.html)"),
            "csv": (f"iperf3-report-{stamp}.csv", "CSV 表格 (*.csv)"),
            "json": (f"iperf3-report-{stamp}.json", "JSON (*.json)"),
        }
        default_name, flt = ext_map[fmt]
        target, _ = QtWidgets.QFileDialog.getSaveFileName(self, "导出测试汇总报告", default_name, flt)
        if not target:
            return
        if fmt == "csv":
            export_results_csv(items, target)
        elif fmt == "json":
            import json
            from pathlib import Path
            Path(target).write_text(json.dumps([x.to_dict() for x in items], ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            export_results_html(items, target, device_label=self.device_platform)
        self.statusBar().showMessage(f"已导出 {len(items)} 条测试记录到：{target}")

    @staticmethod
    def _make_theme_icon(dark: bool, size: int = 44) -> QtGui.QIcon:
        pix = QtGui.QPixmap(size, size)
        transparent = getattr(QtCore.Qt, "GlobalColor", QtCore.Qt).transparent
        pix.fill(transparent)
        p = QtGui.QPainter(pix)
        aa = getattr(QtGui.QPainter, "RenderHint", QtGui.QPainter).Antialiasing
        p.setRenderHint(aa, True)
        cx, cy = size / 2.0, size / 2.0
        no_pen = getattr(QtCore.Qt, "PenStyle", QtCore.Qt).NoPen
        round_cap = getattr(QtCore.Qt, "PenCapStyle", QtCore.Qt).RoundCap
        if not dark:
            halo_pen = QtGui.QPen(QtGui.QColor(245, 158, 11, 100), max(1.4, size * 0.04))
            p.setPen(halo_pen)
            p.setBrush(QtGui.QBrush(QtGui.QColor(245, 158, 11, 26)))
            hr = size * 0.36
            p.drawEllipse(QtCore.QRectF(cx - hr, cy - hr, hr * 2, hr * 2))
            p.setPen(no_pen)
            p.setBrush(QtGui.QBrush(QtGui.QColor("#D97706")))
            cr = size * 0.185
            p.drawEllipse(QtCore.QRectF(cx - cr, cy - cr, cr * 2, cr * 2))
            ray_pen = QtGui.QPen(QtGui.QColor("#D97706"), max(2.0, size * 0.068))
            ray_pen.setCapStyle(round_cap)
            p.setPen(ray_pen)
            r1, r2 = size * 0.29, size * 0.43
            for deg in range(0, 360, 45):
                rad = math.radians(deg)
                p.drawLine(
                    QtCore.QPointF(cx + math.cos(rad) * r1, cy + math.sin(rad) * r1),
                    QtCore.QPointF(cx + math.cos(rad) * r2, cy + math.sin(rad) * r2),
                )
        else:
            moon_path = QtGui.QPainterPath()
            r = size * 0.34
            moon_path.addEllipse(QtCore.QRectF(cx - r, cy - r, r * 2, r * 2))
            cut_path = QtGui.QPainterPath()
            cr = size * 0.30
            cut_path.addEllipse(QtCore.QRectF(cx - cr + size * 0.16, cy - cr - size * 0.12, cr * 2, cr * 2))
            p.setPen(no_pen)
            p.setBrush(QtGui.QBrush(QtGui.QColor("#E2E8F0")))
            p.drawPath(moon_path.subtracted(cut_path))
        p.end()
        return QtGui.QIcon(pix)

    def _apply_current_theme(self, save: bool = True) -> None:
        app = QtWidgets.QApplication.instance()
        if app is not None:
            apply_theme(app, dark=self._dark)
        if hasattr(self, "btn_theme"):
            self.btn_theme.setText("")
            self.btn_theme.setIcon(self._make_theme_icon(self._dark))
            self.btn_theme.setToolTip("当前：暗灰模式（点击切换浅色）" if self._dark else "当前：浅色模式（点击切换暗灰）")
            if self._dark:
                self.btn_theme.setStyleSheet(
                    "QPushButton#BtnThemeIcon { background-color: #262e3d; border: 1px solid #475569; border-radius: 15px; padding: 0px; }"
                    "QPushButton#BtnThemeIcon:hover { background-color: #334155; border-color: #94a3b8; }"
                )
            else:
                self.btn_theme.setStyleSheet(
                    "QPushButton#BtnThemeIcon { background-color: #fffbeb; border: 1.5px solid #f59e0b; border-radius: 15px; padding: 0px; }"
                    "QPushButton#BtnThemeIcon:hover { background-color: #fef3c7; border-color: #d97706; }"
                )
        for pane in self.panes:
            pane.set_dark(self._dark)
        if save:
            self.settings.theme = "dark" if self._dark else "light"
            save_settings(self.settings)

    def toggle_theme(self) -> None:
        self._dark = not self._dark
        self._apply_current_theme(save=True)

    # ---- 安全退出清理 ----
    def closeEvent(self, event) -> None:
        self._queue_timer.stop()
        self._queue_running = False
        if self.peer_server is not None:
            self.peer_server.stop()
            self.peer_server = None
        for pane in list(self.panes):
            pane.stop_and_wait()
        super().closeEvent(event)


def build_theme_qss(dark: bool = False) -> str:
    """构建统一浅色（默认）或暗色工程风格 QSS。"""
    if dark:
        p = {
            "bg": "#141821",
            "panel": "#1c222e",
            "input": "#11151d",
            "tab_bg": "#212836",
            "tab_fg": "#cbd5e1",
            "tab_hover": "#2b3446",
            "border": "#333d4f",
            "btn_bg": "#262f40",
            "btn_bd": "#475569",
            "btn_hover": "#323d52",
            "btn_dis_bg": "#1a202c",
            "btn_dis_fg": "#64748b",
            "btn_dis_bd": "#252d3d",
            "text": "#e5e7eb",
            "text_strong": "#ffffff",
            "muted": "#94a3b8",
            "accent": "#38bdf8",
            "group_title": "#93c5fd",
            "kpi_val": "#7dd3fc",
            "info_bg": "#232b3a",
            "info_fg": "#93c5fd",
            "peer_bg": "#064e3b",
            "peer_bd": "#10b981",
            "peer_fg": "#a7f3d0",
            "state_bg": "#1e3a5f",
            "state_bd": "#38bdf8",
            "state_fg": "#dbeafe",
            "srv_bg": "#182232",
            "srv_bd": "#38bdf8",
            "srv_fg": "#bae6fd",
            "pane_bg": "#191f2b",
            "close_bg": "#232b3a",
            "close_fg": "#f87171",
            "role_inact_bg": "#232b3a",
            "role_inact_fg": "#94a3b8",
            "hdr_bg": "#212836",
            "hdr_fg": "#cbd5e1",
            "status_bg": "#11151d",
            "status_bd": "#262f40",
            "sel_bg": "#0284c7",
            "sel_fg": "#ffffff",
        }
    else:
        p = {
            "bg": "#f1f5f9",
            "panel": "#ffffff",
            "input": "#ffffff",
            "tab_bg": "#e2e8f0",
            "tab_fg": "#334155",
            "tab_hover": "#cbd5e1",
            "border": "#cbd5e1",
            "btn_bg": "#ffffff",
            "btn_bd": "#94a3b8",
            "btn_hover": "#f1f5f9",
            "btn_dis_bg": "#f1f5f9",
            "btn_dis_fg": "#94a3b8",
            "btn_dis_bd": "#cbd5e1",
            "text": "#0f172a",
            "text_strong": "#0f172a",
            "muted": "#475569",
            "accent": "#0284c7",
            "group_title": "#0369a1",
            "kpi_val": "#0369a1",
            "info_bg": "#e0f2fe",
            "info_fg": "#0369a1",
            "peer_bg": "#dcfce7",
            "peer_bd": "#16a34a",
            "peer_fg": "#15803d",
            "state_bg": "#e0f2fe",
            "state_bd": "#0284c7",
            "state_fg": "#0369a1",
            "srv_bg": "#f0f9ff",
            "srv_bd": "#0284c7",
            "srv_fg": "#0369a1",
            "pane_bg": "#ffffff",
            "close_bg": "#fef2f2",
            "close_fg": "#dc2626",
            "role_inact_bg": "#f1f5f9",
            "role_inact_fg": "#475569",
            "hdr_bg": "#f1f5f9",
            "hdr_fg": "#334155",
            "status_bg": "#ffffff",
            "status_bd": "#cbd5e1",
            "sel_bg": "#0284c7",
            "sel_fg": "#ffffff",
        }
    return f"""
        QWidget {{ background: {p['bg']}; color: {p['text']}; font-size: 13px; }}
        QMainWindow, QDialog {{ background: {p['bg']}; }}
        QMenuBar {{ background: {p['panel']}; color: {p['text']}; border-bottom: 1px solid {p['border']}; }}
        QMenuBar::item:selected {{ background: {p['info_bg']}; color: {p['info_fg']}; }}
        QMenu {{ background: {p['panel']}; color: {p['text']}; border: 1px solid {p['btn_bd']}; }}
        QMenu::item:selected {{ background: {p['accent']}; color: #ffffff; }}
        QTabWidget::pane {{ border: 1px solid {p['border']}; border-radius: 6px; top: -1px; background: {p['bg']}; }}
        QTabBar::tab {{ background: {p['tab_bg']}; color: {p['tab_fg']}; padding: 6px 14px; border: 1px solid {p['border']}; border-bottom: none; border-top-left-radius: 6px; border-top-right-radius: 6px; margin-right: 3px; font-weight: 600; font-size: 12px; }}
        QTabBar::tab:selected {{ background: {p['accent']}; color: #ffffff; border-color: {p['accent']}; }}
        QTabBar::tab:hover:!selected {{ background: {p['tab_hover']}; }}
        QGroupBox {{ border: 1px solid {p['border']}; border-radius: 7px; margin-top: 9px; padding: 7px 8px 6px 8px; font-weight: 600; font-size: 12px; background: {p['panel']}; }}
        QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 5px; color: {p['group_title']}; }}
        QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QListWidget, QTableWidget {{
            background: {p['input']}; color: {p['text']}; border: 1px solid {p['btn_bd']}; border-radius: 5px; padding: 4px 6px; selection-background-color: {p['sel_bg']}; selection-color: {p['sel_fg']};
        }}
        QComboBox QAbstractItemView {{ background: {p['panel']}; color: {p['text']}; border: 1px solid {p['btn_bd']}; selection-background-color: {p['sel_bg']}; selection-color: {p['sel_fg']}; }}
        QPlainTextEdit {{ font-family: Consolas, "DejaVu Sans Mono", "Courier New", monospace; font-size: 12px; }}
        QPushButton {{ background: {p['btn_bg']}; border: 1px solid {p['btn_bd']}; border-radius: 5px; padding: 4px 10px; color: {p['text']}; font-weight: 600; }}
        QPushButton:hover {{ background: {p['btn_hover']}; border-color: {p['accent']}; }}
        QPushButton:disabled {{ background: {p['btn_dis_bg']}; color: {p['btn_dis_fg']}; border-color: {p['btn_dis_bd']}; }}
        QPushButton#primaryButton {{ background: {p['accent']}; border-color: {p['accent']}; color: #ffffff; font-weight: 600; }}
        QPushButton#primaryButton:hover {{ background: #0369a1; }}
        QPushButton#accentButton {{ background: #0284c7; border-color: #0369a1; color: #ffffff; font-weight: 600; }}
        QPushButton#accentButton:hover {{ background: #0369a1; }}
        QPushButton#dangerButton {{ background: #dc2626; border-color: #b91c1c; color: #ffffff; font-weight: 600; }}
        QPushButton#dangerButton:hover {{ background: #b91c1c; }}
        QPushButton#roleActive {{ background: {p['accent']}; border: 1px solid {p['accent']}; color: #ffffff; font-weight: 700; padding: 4px 10px; }}
        QPushButton#roleInactive {{ background: {p['role_inact_bg']}; border: 1px solid {p['border']}; color: {p['role_inact_fg']}; padding: 4px 10px; }}
        QLabel#title {{ font-size: 16px; font-weight: 700; color: {p['text_strong']}; background: transparent; }}
        QLabel#compactKpi {{ color: {p['kpi_val']}; font-weight: 700; font-size: 11px; padding-left: 6px; background: transparent; }}
        QLabel#sectionTitle {{ font-size: 16px; font-weight: 600; color: {p['text_strong']}; background: transparent; }}
        QLabel#muted {{ color: {p['muted']}; font-size: 12px; background: transparent; }}
        QLabel#infoPill {{ background: {p['info_bg']}; border: 1px solid {p['border']}; padding: 3px 10px; border-radius: 10px; color: {p['info_fg']}; font-size: 12px; }}
        QLabel#peerBadge {{ background: {p['peer_bg']}; border: 1px solid {p['peer_bd']}; padding: 4px 10px; border-radius: 10px; color: {p['peer_fg']}; font-size: 12px; font-weight: 600; }}
        QLabel#stateBadge {{ background: {p['state_bg']}; border: 1px solid {p['state_bd']}; padding: 4px 12px; border-radius: 10px; color: {p['state_fg']}; font-weight: 700; }}
        QLabel#serverCard {{ background: {p['srv_bg']}; border: 1px dashed {p['srv_bd']}; border-radius: 6px; padding: 8px; color: {p['srv_fg']}; font-size: 12px; }}
        QWidget#embeddedPane {{ background: {p['pane_bg']}; border: 1px solid {p['border']}; border-radius: 8px; }}
        QPushButton#closePaneBtn {{ background: {p['close_bg']}; border: 1px solid {p['btn_bd']}; color: {p['close_fg']}; font-weight: 700; }}
        QPushButton#closePaneBtn:hover {{ background: #dc2626; color: #ffffff; }}
        QFrame#kpiCard {{ background: {p['panel']}; border: 1px solid {p['border']}; border-radius: 7px; }}
        QLabel#kpiTitle {{ color: {p['muted']}; font-size: 11px; background: transparent; }}
        QLabel#kpiValue {{ color: {p['kpi_val']}; font-size: 15px; font-weight: 700; background: transparent; }}
        QHeaderView::section {{ background: {p['hdr_bg']}; color: {p['hdr_fg']}; border: 0; border-right: 1px solid {p['border']}; border-bottom: 1px solid {p['border']}; padding: 6px; font-weight: 600; }}
        QStatusBar {{ background: {p['status_bg']}; color: {p['muted']}; border-top: 1px solid {p['status_bd']}; }}
        """


def apply_theme(app: QtWidgets.QApplication, dark: bool = False) -> None:
    """应用统一浅色（默认）或暗色工程风格主题，兼容 PySide6 / PyQt6 / PyQt5。"""
    app.setStyle("Fusion")
    app.setStyleSheet(build_theme_qss(dark=dark))
