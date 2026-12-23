"""iperf3 双端测试平台自动化单元测试与真实 iperf3 端到端集成测试。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.iperf import (
    IperfOutputAccumulator,
    IperfProcess,
    build_args,
    find_iperf,
    parse_iperf_line,
    probe_iperf_version,
    validate_profile,
)
from app.models import IntervalSample, SessionSummary, TestProfile, evaluate_verdict
from app.network import _classify_interface, detect_device_platform, find_next_free_port, list_network_interfaces
from app.peer import PeerCoordinatorServer, discover_lan_peers, query_peer_info, send_peer_command
from app.qt_compat import QTimer, QtWidgets
from app.storage import export_result_json, export_results_csv, export_results_html


class TestCommandAndParser(unittest.TestCase):
    """测试命令构建合法性与全格式输出解析。"""

    def test_server_args_never_include_client_flags(self) -> None:
        # 回归测试：此前半成品会在服务端模式下错误拼接 -u 导致 iperf3 -s -u 报错崩溃
        p = TestProfile(
            name="服务端回归",
            role="server",
            protocol="udp",
            port=5205,
            duration=60,
            parallel=4,
            reverse=True,
            bidir=False,
            bandwidth="100M",
            packet_length=64,
            bind="192.168.1.10",
            one_off=True,
        )
        args = build_args(p)
        self.assertIn("-s", args)
        self.assertIn("-p", args)
        self.assertIn("5205", args)
        self.assertIn("-B", args)
        self.assertIn("192.168.1.10", args)
        self.assertIn("-1", args)
        self.assertIn("--forceflush", args)
        for forbidden in ("-u", "-t", "-P", "-R", "--bidir", "-b", "-l", "-c"):
            self.assertNotIn(forbidden, args)

    def test_client_args_and_validation(self) -> None:
        p = TestProfile(
            name="客户端校验",
            role="client",
            host="192.168.1.20",
            port=5201,
            protocol="udp",
            duration=30,
            parallel=4,
            bandwidth="50M",
            packet_length=64,
            omit=2,
            bind="192.168.1.10",
        )
        self.assertIsNone(validate_profile(p))
        args = build_args(p)
        self.assertEqual(args[:4], ["-c", "192.168.1.20", "-p", "5201"])
        self.assertIn("-u", args)
        self.assertIn("-P", args)
        self.assertIn("-b", args)
        self.assertIn("-l", args)
        self.assertIn("-O", args)
        self.assertIn("-B", args)
        self.assertIn("--forceflush", args)

        bad = TestProfile(name="冲突", role="client", host="127.0.0.1", reverse=True, bidir=True)
        self.assertIsNotNone(validate_profile(bad))

        json_p = TestProfile(name="JSON", role="client", host="127.0.0.1", extra_args="--json")
        self.assertNotIn("--forceflush", build_args(json_p))

    def test_parse_all_units_and_udp_loss(self) -> None:
        # 低速率 bits/sec、Kbits/sec、Mbits/sec、Gbits/sec 均不能崩溃
        for line, expected_bps in [
            ("[  5]   0.00-1.00   sec  0.00 Bytes   0.00 bits/sec    0", 0.0),
            ("[  5]   0.00-1.00   sec  64.0 KBytes   512 Kbits/sec    1", 512e3),
            ("[  5]   0.00-1.00   sec   112 MBytes   941 Mbits/sec    0", 941e6),
            ("[  5]   0.00-1.00   sec  1.25 GBytes  10.7 Gbits/sec    0", 10.7e9),
        ]:
            res = parse_iperf_line(line, "tcp")
            self.assertIsNotNone(res)
            _sid, sample = res
            self.assertAlmostEqual(sample.bits_per_second, expected_bps, places=1)

        # UDP receiver 丢包与抖动解析
        udp_line = "[  5]   0.00-10.00  sec  59.6 MBytes  50.0 Mbits/sec  0.038 ms  12/976560 (0.0012%)  receiver"
        res = parse_iperf_line(udp_line, "udp")
        self.assertIsNotNone(res)
        _sid, s = res
        self.assertTrue(s.is_summary)
        self.assertAlmostEqual(s.bits_per_second, 50e6, places=1)
        self.assertAlmostEqual(s.jitter_ms, 0.038, places=4)
        self.assertEqual(s.lost_packets, 12)
        self.assertEqual(s.total_packets, 976560)
        self.assertAlmostEqual(s.lost_percent, 0.0012, places=5)
        self.assertAlmostEqual(s.pps, 97656.0, places=1)

    def test_accumulator_multistream_and_bidir(self) -> None:
        # 双向多流汇聚测试
        p = TestProfile(name="双向测试", role="client", parallel=4, bidir=True, min_mbps=1000.0)
        acc = IperfOutputAccumulator(p)
        lines = [
            "[  5][TX-C]   0.00-1.00   sec  30.0 MBytes   250 Mbits/sec    0",
            "[SUM][TX-C]   0.00-1.00   sec   110 MBytes   920 Mbits/sec    1",
            "[SUM][RX-C]   0.00-1.00   sec   108 MBytes   900 Mbits/sec",
            "- - - - - - - - - - - - - - - - - - - - - - - - -",
            "[SUM][TX-C]   0.00-10.00  sec  1.07 GBytes   920 Mbits/sec    3             sender",
            "[SUM][TX-C]   0.00-10.01  sec  1.07 GBytes   918 Mbits/sec                  receiver",
            "[SUM][RX-C]   0.00-10.00  sec  1.05 GBytes   905 Mbits/sec    1             sender",
            "[SUM][RX-C]   0.00-10.01  sec  1.05 GBytes   902 Mbits/sec                  receiver",
        ]
        emitted = [x for ln in lines if (x := acc.feed_line(ln)) is not None]
        self.assertEqual(len(emitted), 1)
        self.assertAlmostEqual(emitted[0].bits_per_second, 1820e6, places=1)

        summary = SessionSummary("s1", p.name, "client", "iperf3 ...")
        acc.apply_to_summary(summary, "\n".join(lines))
        self.assertAlmostEqual(summary.tx_bits_per_second, 918e6, places=1)
        self.assertAlmostEqual(summary.rx_bits_per_second, 902e6, places=1)
        self.assertAlmostEqual(summary.bits_per_second, 1820e6, places=1)
        self.assertEqual(summary.retransmits, 4)
        self.assertEqual(evaluate_verdict(p, summary), "参考达标")


class TestNetworkAndPeer(unittest.TestCase):
    """测试本机网卡枚举与局域网对端发现/控制协议。"""

    def test_network_interfaces(self) -> None:
        ifaces = list_network_interfaces(include_loopback=True)
        self.assertGreater(len(ifaces), 0)
        self.assertTrue(any(i.ip == "127.0.0.1" for i in ifaces))
        self.assertTrue(len(detect_device_platform()) > 0)
        # 验证 Thor / Orin / NX / Windows 全系列常见网卡命名分类
        self.assertEqual(_classify_interface("mgbe0_0", "192.168.10.2"), "ethernet")
        self.assertEqual(_classify_interface("eqos_0", "192.168.1.2"), "ethernet")
        self.assertEqual(_classify_interface("enP8p1s0", "192.168.2.2"), "ethernet")
        self.assertEqual(_classify_interface("eth0", "192.168.1.20"), "ethernet")
        self.assertEqual(_classify_interface("wlan0", "192.168.3.20"), "wifi")
        self.assertEqual(_classify_interface("l4tbr0", "192.168.55.1"), "usb")

    def test_debian_control_universal_deps(self) -> None:
        ctrl = (ROOT / "packaging/debian/control").read_text(encoding="utf-8")
        self.assertIn("Architecture: all", ctrl)
        self.assertIn("python3 (>= 3.8)", ctrl)
        self.assertIn("python3-pyqt5", ctrl)
        self.assertIn("python3-pyqt6", ctrl)
        self.assertIn("python3-pyside6.qtwidgets", ctrl)

    def test_peer_discovery_and_tcp_control(self) -> None:
        disc_port = find_next_free_port(55298)
        ctrl_port = find_next_free_port(disc_port + 1)
        received_actions = []

        def _handler(req):
            received_actions.append(req.get("action"))
            return {"ok": True, "echo": req.get("action")}

        srv = PeerCoordinatorServer(
            discovery_port=disc_port,
            control_port=ctrl_port,
            command_handler=_handler,
        )
        self.assertTrue(srv.start())
        try:
            peer, msg = query_peer_info("127.0.0.1", control_port=ctrl_port, timeout=2.0)
            self.assertIsNotNone(peer, msg)
            assert peer is not None
            self.assertEqual(peer.control_port, ctrl_port)

            found = discover_lan_peers(discovery_port=disc_port, timeout=0.8, include_loopback=True)
            self.assertTrue(any(p.peer_id == srv.peer_id for p in found))

            resp = send_peer_command("127.0.0.1", ctrl_port, {"action": "start_server", "port": 5201})
            self.assertTrue(resp.get("ok"))
            self.assertEqual(received_actions, ["start_server"])
        finally:
            srv.stop()


class TestRealIperfAndHeadlessUI(unittest.TestCase):
    """使用本机真实 iperf3 可执行文件与离屏 Qt 验证完整运行链路。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
        cls.exe = find_iperf()
        cls.has_iperf, cls.iperf_ver = probe_iperf_version(cls.exe)

    def _run_qt_until(self, condition, timeout_ms: int = 10000) -> bool:
        elapsed = 0
        step = 50
        while elapsed < timeout_ms:
            self.app.processEvents()
            if condition():
                return True
            QTimer.singleShot(step, lambda: None)
            import time
            time.sleep(step / 1000.0)
            elapsed += step
        return bool(condition())

    def test_real_iperf_tcp_udp_bidir(self) -> None:
        if not self.has_iperf:
            self.skipTest(f"本机未找到 iperf3：{self.iperf_ver}")

        port = find_next_free_port(54201, "127.0.0.1")
        srv_profile = TestProfile(name="实测服务端", role="server", port=port, bind="127.0.0.1", interval=1.0)
        srv = IperfProcess(srv_profile, "srv1")
        srv_started = []
        srv.started.connect(lambda cmd: srv_started.append(cmd))
        srv.start()
        self.assertTrue(self._run_qt_until(lambda: len(srv_started) > 0, 3000))

        try:
            # 1) TCP 多流 (-P 2 -t 2)
            tcp_p = TestProfile(name="实测TCP", role="client", host="127.0.0.1", port=port, protocol="tcp", duration=2, parallel=2, interval=1.0)
            tcp_cli = IperfProcess(tcp_p, "tcp1")
            tcp_samples = []
            tcp_done = []
            tcp_cli.sample.connect(tcp_samples.append)
            tcp_cli.finished.connect(lambda c, st, sm: tcp_done.append((c, st, sm)))
            tcp_cli.start()
            self.assertTrue(self._run_qt_until(lambda: len(tcp_done) > 0, 10000))
            code, _st, sm = tcp_done[0]
            self.assertEqual(code, 0, sm.raw_output)
            self.assertGreater(len(tcp_samples), 0)
            self.assertIsNotNone(sm.bits_per_second)
            self.assertGreater(sm.bits_per_second, 0)
            self.assertTrue(len(sm.raw_output) > 50)

            # 2) UDP (-u -b 20M -l 1024 -t 2)
            udp_p = TestProfile(name="实测UDP", role="client", host="127.0.0.1", port=port, protocol="udp", duration=2, bandwidth="20M", packet_length=1024, interval=1.0)
            udp_cli = IperfProcess(udp_p, "udp1")
            udp_done = []
            udp_cli.finished.connect(lambda c, st, sm: udp_done.append((c, st, sm)))
            udp_cli.start()
            self.assertTrue(self._run_qt_until(lambda: len(udp_done) > 0, 10000))
            code, _st, usm = udp_done[0]
            self.assertEqual(code, 0, usm.raw_output)
            self.assertIsNotNone(usm.bits_per_second)
            self.assertIsNotNone(usm.jitter_ms)
            self.assertIsNotNone(usm.lost_percent)
            self.assertIsNotNone(usm.pps)
            self.assertTrue(len(usm.raw_output) > 50)

            # 3) 双向 (--bidir -t 2)
            bi_p = TestProfile(name="实测双向", role="client", host="127.0.0.1", port=port, protocol="tcp", duration=2, bidir=True, interval=1.0)
            bi_cli = IperfProcess(bi_p, "bi1")
            bi_done = []
            bi_cli.finished.connect(lambda c, st, sm: bi_done.append((c, st, sm)))
            bi_cli.start()
            self.assertTrue(self._run_qt_until(lambda: len(bi_done) > 0, 10000))
            code, _st, bsm = bi_done[0]
            self.assertEqual(code, 0, bsm.raw_output)
            self.assertIsNotNone(bsm.tx_bits_per_second)
            self.assertIsNotNone(bsm.rx_bits_per_second)
            self.assertGreater(bsm.bits_per_second, bsm.tx_bits_per_second)

            # 验证导出 JSON / CSV / HTML 全部正常生成
            with tempfile.TemporaryDirectory() as td:
                j_path = str(Path(td) / "out.json")
                c_path = str(Path(td) / "out.csv")
                h_path = str(Path(td) / "out.html")
                export_result_json(usm, j_path)
                export_results_csv([sm, usm, bsm], c_path)
                export_results_html([sm, usm, bsm], h_path, device_label="TestHost")
                self.assertIn("raw_output", Path(j_path).read_text(encoding="utf-8"))
                self.assertIn("实测UDP", Path(c_path).read_text(encoding="utf-8-sig"))
                self.assertIn("实测双向", Path(h_path).read_text(encoding="utf-8"))
        finally:
            srv.stop_blocking()
            self.assertFalse(srv.is_running())

    def test_headless_main_window_and_remote_link(self) -> None:
        from app.ui import MainWindow, apply_theme

        apply_theme(self.app)
        win = MainWindow()
        try:
            # 切换客户端与服务端角色
            win.workbench.set_role("server")
            self.assertEqual(win.workbench.current_profile().role, "server")
            self.assertNotIn("-u", win.workbench.cmd_edit.text())

            win.workbench.set_role("client")
            self.assertEqual(win.workbench.current_profile().role, "client")

            # 喂入 25Gbps 高带宽样本并绘制曲线，确保高量程与跨 Qt 画笔无异常
            win.workbench.chart.set_threshold(22500.0)
            win.workbench.chart.add_sample(
                IntervalSample(0.0, 1.0, 23800e6, tx_bits_per_second=12000e6, rx_bits_per_second=11800e6)
            )
            win.workbench.chart.add_sample(
                IntervalSample(1.0, 2.0, 24100e6, tx_bits_per_second=12100e6, rx_bits_per_second=12000e6)
            )
            pix = win.workbench.chart.grab()
            self.assertFalse(pix.isNull())

            # 验证内嵌式 4 窗服务端 2x2 自适应平铺、字号密度切换、放大/还原与关闭重排
            win.open_quick_window("server")
            win.open_quick_window("server")
            win.open_quick_window("server")
            self.assertEqual(len(win.panes), 4)
            self.assertIn("2×2", win.ws_layout_lbl.text())
            self.assertEqual(win.panes[0]._density, "compact")
            self.assertFalse(win.panes[0]._params_visible)

            # 单窗放大与还原
            win._toggle_maximize_pane(win.panes[1].session_id)
            self.assertEqual(win.panes[1]._density, "full")
            win._restore_grid_layout()
            self.assertEqual(win.panes[1]._density, "compact")

            # 关闭一个内嵌窗，剩余 3 窗仍正常平铺
            win._close_embedded_pane(win.panes[-1].session_id)
            self.assertEqual(len(win.panes), 3)

            # 使用独立空闲端口重启测试用的联动服务，避免与桌面已打开的正式程序冲突
            if self.has_iperf:
                win.settings.discovery_port = find_next_free_port(55398, "127.0.0.1")
                win.settings.control_port = find_next_free_port(win.settings.discovery_port + 1, "127.0.0.1")
                win._start_or_restart_peer_server()
            if win.peer_server and win.peer_server.running and self.has_iperf:
                ctrl_port = win.peer_server.control_port
                test_port = find_next_free_port(54301, "127.0.0.1")
                resp_holder = []
                before_cnt = len(win.panes)

                import threading
                def _call():
                    resp_holder.append(
                        send_peer_command(
                            "127.0.0.1",
                            ctrl_port,
                            {"action": "start_server", "port": test_port, "bind": "127.0.0.1"},
                            timeout=4.0,
                        )
                    )

                t = threading.Thread(target=_call, daemon=True)
                t.start()
                self.assertTrue(self._run_qt_until(lambda: len(resp_holder) > 0, 5000))
                t.join(timeout=1.0)
                self.assertTrue(resp_holder[0].get("ok"), resp_holder[0])
                self.assertEqual(len(win.panes), before_cnt + 1)
        finally:
            win.close()
            self.app.processEvents()
            for p in win.panes:
                self.assertFalse(p.is_running())


if __name__ == "__main__":
    unittest.main(verbosity=2)
