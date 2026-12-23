"""iperf3 可执行程序定位、参数构建、实时输出解析与非阻塞 QProcess 执行器。"""
from __future__ import annotations

import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .models import IntervalSample, SessionSummary, TestProfile, evaluate_verdict
from .qt_compat import (
    MERGED_CHANNELS,
    PROC_NOT_RUNNING,
    QObject,
    QProcess,
    QTimer,
    Signal,
    process_is_running,
)

# 速率单位换算表（全部统一小写查表，防止大小写或 bits/sec 漏匹配）
UNIT_FACTORS: Dict[str, float] = {
    "bits/sec": 1.0,
    "kbits/sec": 1e3,
    "mbits/sec": 1e6,
    "gbits/sec": 1e9,
    "tbits/sec": 1e12,
}

# 匹配 iperf3 标准行：
# [  5]   0.00-1.00   sec   112 MBytes   941 Mbits/sec    0   1.25 MBytes
# [SUM][TX-C]   0.00-10.00  sec  1.10 GBytes   944 Mbits/sec    5             sender
# [  5]   0.00-10.00  sec  59.6 MBytes  50.0 Mbits/sec  0.038 ms  12/976560 (0.0012%)  receiver
_LINE_RE = re.compile(
    r"^\[\s*(?P<sid>SUM|\d+)\s*\](?:\[(?P<dir>[A-Z]{2}-[CS])\])?\s+"
    r"(?P<t0>\d+(?:\.\d+)?)-(?P<t1>\d+(?:\.\d+)?)\s+sec\s+"
    r"(?P<transfer>\d+(?:\.\d+)?)\s+(?P<tunit>[KMGTP]?Bytes)\s+"
    r"(?P<rate>\d+(?:\.\d+)?)\s+(?P<runit>[KMGTP]?bits/sec)"
    r"(?P<rest>.*)$",
    re.IGNORECASE,
)

_UDP_RECV_RE = re.compile(
    r"(?P<jitter>\d+(?:\.\d+)?)\s+ms\s+"
    r"(?P<lost>\d+)\s*/\s*(?P<total>\d+)\s*"
    r"\((?P<loss_pct>[^)%]+)%?\)",
    re.IGNORECASE,
)

_ROLE_TAIL_RE = re.compile(r"\b(sender|receiver)\b", re.IGNORECASE)
_FIRST_INT_RE = re.compile(r"^\s*(\d+)\b")


def find_iperf(custom_path: str = "") -> str:
    """按优先级定位本机 iperf3 可执行文件路径。"""
    candidates_direct = [
        (custom_path or "").strip(),
        os.environ.get("IPERF3_PATH", "").strip(),
    ]
    for path_str in candidates_direct:
        if path_str:
            p = Path(path_str)
            if p.exists() and p.is_file():
                return str(p.resolve())

    names = ["iperf3.exe", "iperf3"] if sys.platform == "win32" else ["iperf3"]
    search_dirs = []
    # 兼容 PyInstaller --onefile 单文件封装解压目录，优先使用内嵌 iperf3.exe
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        search_dirs.append(Path(sys._MEIPASS))
    search_dirs.extend([
        Path(sys.executable).resolve().parent,
        Path.cwd(),
        Path(__file__).resolve().parents[1],
    ])
    if sys.platform != "win32":
        search_dirs.extend([Path("/usr/bin"), Path("/usr/local/bin")])

    for name in names:
        for directory in search_dirs:
            candidate = directory / name
            if candidate.exists() and candidate.is_file():
                return str(candidate.resolve())
        located = shutil.which(name)
        if located:
            return located
    return names[0]


def probe_iperf_version(exe: str) -> Tuple[bool, str]:
    """检测给定 iperf3 是否可执行并提取首行版本信息。"""
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    try:
        proc = subprocess.run(
            [exe, "--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            timeout=3.0,
            creationflags=creationflags,
        )
        first_line = (proc.stdout or "").strip().splitlines()[0] if (proc.stdout or "").strip() else ""
        if proc.returncode == 0 and first_line:
            return True, first_line
        return False, first_line or f"退出码 {proc.returncode}"
    except OSError as exc:
        return False, f"未找到可执行文件（{exc}）"
    except subprocess.SubprocessError as exc:
        return False, f"检测失败（{exc}）"


def validate_profile(profile: TestProfile) -> Optional[str]:
    """启动前校验参数合法性，返回错误信息或 None。"""
    if not (1 <= int(profile.port) <= 65535):
        return "端口号必须在 1 ~ 65535 之间"
    if profile.role == "client":
        if not profile.host.strip():
            return "客户端模式下必须填写服务端 IP 或主机名"
        if profile.reverse and profile.bidir:
            return "反向 (-R) 与双向 (--bidir) 不能同时启用"
        if profile.bandwidth.strip():
            bw = profile.bandwidth.strip()
            if not re.match(r"^\d+(?:\.\d+)?[KMGkmg]?(?:/\d+)?$", bw):
                return f"带宽格式无效：{bw}（示例：50M、1G、0）"
    return None


def build_args(profile: TestProfile) -> List[str]:
    """根据测试场景构建严格合法的 iperf3 命令行参数。"""
    args: List[str] = []
    extra_tokens: List[str] = []
    if profile.extra_args.strip():
        try:
            extra_tokens = shlex.split(profile.extra_args, posix=(sys.platform != "win32"))
        except ValueError:
            extra_tokens = profile.extra_args.split()

    extra_lower = {t.lower() for t in extra_tokens}
    is_json_mode = any(t in extra_lower for t in ("-j", "--json", "--json-stream"))

    if profile.role == "server":
        # 服务端模式：严禁传入 -u / -t / -P / -R / --bidir / -b / -l 等仅客户端参数
        args += ["-s", "-p", str(profile.port)]
        if profile.bind.strip() and profile.bind.strip() != "0.0.0.0":
            args += ["-B", profile.bind.strip()]
        if profile.interval > 0:
            args += ["-i", _fmt_interval(profile.interval)]
        if profile.one_off:
            args.append("-1")
    else:
        args += ["-c", profile.host.strip() or "127.0.0.1", "-p", str(profile.port)]
        if profile.protocol.lower() == "udp":
            args.append("-u")
        # duration == 0 表示持续打流（-t 0）直到手动停止
        args += ["-t", str(max(0, int(profile.duration)))]
        if profile.parallel > 1:
            args += ["-P", str(profile.parallel)]
        if profile.bidir:
            args.append("--bidir")
        elif profile.reverse:
            args.append("-R")
        if profile.bandwidth.strip():
            args += ["-b", profile.bandwidth.strip()]
        if profile.packet_length > 0:
            args += ["-l", str(profile.packet_length)]
        if profile.omit > 0:
            args += ["-O", str(profile.omit)]
        if profile.interval > 0:
            args += ["-i", _fmt_interval(profile.interval)]
        if profile.bind.strip() and profile.bind.strip() != "0.0.0.0":
            args += ["-B", profile.bind.strip()]

    # 非 JSON 模式下自动启用 --forceflush，解决 Windows Cygwin / Linux 管道缓冲导致界面无实时输出的问题
    if not is_json_mode and "--forceflush" not in extra_lower:
        args.append("--forceflush")

    args.extend(extra_tokens)
    return args


def _fmt_interval(val: float) -> str:
    if float(val).is_integer():
        return str(int(val))
    return f"{val:.1f}"


def pretty_command(exe: str, args: List[str]) -> str:
    """格式化命令行便于展示与一键复制。"""
    if sys.platform == "win32":
        parts = [f'"{exe}"' if " " in exe else exe]
        parts.extend(f'"{a}"' if " " in a else a for a in args)
        return " ".join(parts)
    return " ".join(shlex.quote(x) for x in [exe, *args])


def parse_iperf_line(line: str, protocol: str = "tcp") -> Optional[Tuple[str, IntervalSample]]:
    """解析单行 iperf3 标准文本输出。

    返回 (stream_id, IntervalSample)，若该行不是数据行则返回 None。
    stream_id 为 "SUM" 或数字流 ID 字符串。
    """
    m = _LINE_RE.match(line.strip())
    if not m:
        return None

    sid = m.group("sid").upper()
    dir_code = (m.group("dir") or "").upper()
    t0 = float(m.group("t0"))
    t1 = float(m.group("t1"))
    rate_val = float(m.group("rate"))
    rate_unit = m.group("runit").lower()
    factor = UNIT_FACTORS.get(rate_unit)
    if factor is None:
        return None
    bps = rate_val * factor
    rest = m.group("rest") or ""

    role_match = _ROLE_TAIL_RE.search(rest)
    role_tail = role_match.group(1).lower() if role_match else ""
    is_summary = bool(role_tail)

    retransmits: Optional[int] = None
    jitter_ms: Optional[float] = None
    lost_packets: Optional[int] = None
    total_packets: Optional[int] = None
    lost_percent: Optional[float] = None
    pps: Optional[float] = None

    dt = max(t1 - t0, 1e-6)
    udp_m = _UDP_RECV_RE.search(rest)
    if udp_m:
        jitter_ms = float(udp_m.group("jitter"))
        lost_packets = int(udp_m.group("lost"))
        total_packets = int(udp_m.group("total"))
        try:
            pct = float(udp_m.group("loss_pct").strip())
            if math.isfinite(pct):
                lost_percent = pct
        except ValueError:
            if total_packets > 0:
                lost_percent = (lost_packets / total_packets) * 100.0
        if total_packets > 0:
            pps = total_packets / dt
    else:
        int_m = _FIRST_INT_RE.match(rest)
        if int_m:
            val = int(int_m.group(1))
            if protocol.lower() == "udp":
                total_packets = val
                pps = val / dt
            else:
                retransmits = val

    dir_tag = ""
    if dir_code.startswith("TX"):
        dir_tag = "TX"
    elif dir_code.startswith("RX"):
        dir_tag = "RX"
    elif sid == "SUM":
        dir_tag = "SUM"

    sample = IntervalSample(
        sec_start=t0,
        sec_end=t1,
        bits_per_second=bps,
        tx_bits_per_second=bps if dir_tag == "TX" else None,
        rx_bits_per_second=bps if dir_tag == "RX" else None,
        retransmits=retransmits,
        jitter_ms=jitter_ms,
        lost_packets=lost_packets,
        total_packets=total_packets,
        lost_percent=lost_percent,
        pps=pps,
        is_summary=is_summary,
        direction_tag=role_tail if is_summary else dir_tag,
    )
    return sid, sample


class IperfOutputAccumulator:
    """增量收集并聚合单次或多次 iperf3 会话的实时样本与汇总统计。"""

    def __init__(self, profile: TestProfile):
        self.profile = profile
        self.samples: List[IntervalSample] = []
        self._in_summary_section = False
        self._bidir_bucket: Dict[Tuple[float, float], Dict[str, IntervalSample]] = {}
        self._summary_sender: Dict[str, IntervalSample] = {}
        self._summary_receiver: Dict[str, IntervalSample] = {}
        self._saw_sum_line = False

    def reset_for_new_connection(self) -> None:
        """服务端模式下有新客户端接入时重置分段状态。"""
        self._in_summary_section = False
        self._bidir_bucket.clear()
        self._summary_sender.clear()
        self._summary_receiver.clear()
        self._saw_sum_line = False

    def feed_line(self, line: str) -> Optional[IntervalSample]:
        """喂入一行文本，若形成一条可供界面绘制的实时样本则返回该样本。"""
        stripped = line.strip()
        if not stripped:
            return None
        if stripped.startswith("- - - - -"):
            self._in_summary_section = True
            return None
        if stripped.startswith("Accepted connection from"):
            if self.profile.role == "server":
                self.reset_for_new_connection()
            return None

        parsed = parse_iperf_line(stripped, protocol=self.profile.protocol)
        if parsed is None:
            return None
        sid, sample = parsed

        if sid == "SUM":
            self._saw_sum_line = True

        # 若为多流客户端或服务端已出现 SUM 行，则忽略单流明细，只聚合 SUM 行
        expect_sum = (self.profile.role == "client" and self.profile.parallel > 1) or self._saw_sum_line
        if expect_sum and sid != "SUM":
            return None

        # 双向或汇总行区分
        dir_key = "TX" if sample.tx_bits_per_second is not None else ("RX" if sample.rx_bits_per_second is not None else "SINGLE")

        if sample.is_summary or self._in_summary_section:
            if sample.direction_tag == "sender":
                self._summary_sender[dir_key] = sample
            elif sample.direction_tag == "receiver":
                self._summary_receiver[dir_key] = sample
            else:
                self._summary_receiver[dir_key] = sample
            return None

        # 实时区间数据点（支持客户端及服务端观测双向流）
        if (self.profile.bidir or dir_key in ("TX", "RX")) and dir_key in ("TX", "RX"):
            key = (round(sample.sec_start, 2), round(sample.sec_end, 2))
            bucket = self._bidir_bucket.setdefault(key, {})
            bucket[dir_key] = sample
            if "TX" in bucket and "RX" in bucket:
                tx_s = bucket["TX"]
                rx_s = bucket["RX"]
                combined = IntervalSample(
                    sec_start=sample.sec_start,
                    sec_end=sample.sec_end,
                    bits_per_second=tx_s.bits_per_second + rx_s.bits_per_second,
                    tx_bits_per_second=tx_s.bits_per_second,
                    rx_bits_per_second=rx_s.bits_per_second,
                    retransmits=(tx_s.retransmits or 0) + (rx_s.retransmits or 0)
                    if (tx_s.retransmits is not None or rx_s.retransmits is not None)
                    else None,
                    jitter_ms=rx_s.jitter_ms if rx_s.jitter_ms is not None else tx_s.jitter_ms,
                    lost_percent=rx_s.lost_percent if rx_s.lost_percent is not None else tx_s.lost_percent,
                    pps=(tx_s.pps or 0.0) + (rx_s.pps or 0.0)
                    if (tx_s.pps is not None or rx_s.pps is not None)
                    else None,
                    direction_tag="BIDIR",
                )
                self.samples.append(combined)
                return combined
            return None

        self.samples.append(sample)
        return sample

    def apply_to_summary(self, summary: SessionSummary, raw_text: str) -> None:
        """将已解析数据（兼容 --json 与标准文本）写入 SessionSummary。"""
        summary.raw_output = raw_text
        summary.samples_count = len(self.samples)

        # 1. 优先尝试解析 --json 整段输出
        if self._try_parse_json(summary, raw_text):
            return

        # 2. 双向汇总（TX + RX）
        if self.profile.bidir and ("TX" in self._summary_receiver or "TX" in self._summary_sender):
            tx_recv = self._summary_receiver.get("TX") or self._summary_sender.get("TX")
            rx_recv = self._summary_receiver.get("RX") or self._summary_sender.get("RX")
            tx_send = self._summary_sender.get("TX")
            rx_send = self._summary_sender.get("RX")
            tx_bps = tx_recv.bits_per_second if tx_recv else 0.0
            rx_bps = rx_recv.bits_per_second if rx_recv else 0.0
            summary.tx_bits_per_second = tx_bps if tx_recv else None
            summary.rx_bits_per_second = rx_bps if rx_recv else None
            summary.bits_per_second = tx_bps + rx_bps

            retrs = [s.retransmits for s in (tx_send, rx_send) if s and s.retransmits is not None]
            if retrs:
                summary.retransmits = sum(retrs)
            for s in (rx_recv, tx_recv):
                if s and s.jitter_ms is not None:
                    summary.jitter_ms = s.jitter_ms
                if s and s.lost_percent is not None:
                    summary.lost_percent = s.lost_percent
                    summary.lost_packets = s.lost_packets
                    summary.total_packets = s.total_packets
            pps_list = [s.pps for s in (tx_recv, rx_recv) if s and s.pps is not None]
            if pps_list:
                summary.pps = sum(pps_list)
        else:
            # 3. 单向或服务端汇总
            recv = self._summary_receiver.get("SINGLE")
            send = self._summary_sender.get("SINGLE")
            primary = recv or send
            if primary is not None:
                summary.bits_per_second = primary.bits_per_second
                summary.jitter_ms = primary.jitter_ms
                summary.lost_packets = primary.lost_packets
                summary.total_packets = primary.total_packets
                summary.lost_percent = primary.lost_percent
                summary.pps = primary.pps
            if send is not None and send.retransmits is not None:
                summary.retransmits = send.retransmits
            elif recv is not None and recv.retransmits is not None:
                summary.retransmits = recv.retransmits

        # 4. 利用实时采样计算峰值、谷值与兜底均值（例如手动提前停止时无 summary 段）
        if self.samples:
            rates = [s.bits_per_second for s in self.samples]
            summary.max_bits_per_second = max(rates)
            summary.min_bits_per_second = min(rates)
            if summary.bits_per_second is None:
                summary.bits_per_second = sum(rates) / len(rates)
            if summary.retransmits is None:
                retrs = [s.retransmits for s in self.samples if s.retransmits is not None]
                if retrs:
                    summary.retransmits = sum(retrs)
            if summary.jitter_ms is None:
                jitters = [s.jitter_ms for s in self.samples if s.jitter_ms is not None]
                if jitters:
                    summary.jitter_ms = sum(jitters) / len(jitters)
            if summary.lost_percent is None:
                losses = [s.lost_percent for s in self.samples if s.lost_percent is not None]
                if losses:
                    summary.lost_percent = losses[-1]
            if summary.pps is None:
                pps_vals = [s.pps for s in self.samples if s.pps is not None]
                if pps_vals:
                    summary.pps = sum(pps_vals) / len(pps_vals)

    def _try_parse_json(self, summary: SessionSummary, raw_text: str) -> bool:
        stripped = raw_text.strip()
        if not stripped.startswith("{"):
            return False
        try:
            obj = json.loads(stripped)
        except ValueError:
            return False
        end = obj.get("end")
        if not isinstance(end, dict):
            return False

        sum_recv = end.get("sum_received") or end.get("sum") or {}
        sum_sent = end.get("sum_sent") or {}
        sum_recv_bidir = end.get("sum_received_bidir_reverse") or {}
        if sum_recv_bidir:
            tx_bps = float(sum_recv.get("bits_per_second") or 0.0)
            rx_bps = float(sum_recv_bidir.get("bits_per_second") or 0.0)
            summary.tx_bits_per_second = tx_bps
            summary.rx_bits_per_second = rx_bps
            summary.bits_per_second = tx_bps + rx_bps
        elif isinstance(sum_recv, dict) and "bits_per_second" in sum_recv:
            summary.bits_per_second = float(sum_recv["bits_per_second"])
        elif isinstance(sum_sent, dict) and "bits_per_second" in sum_sent:
            summary.bits_per_second = float(sum_sent["bits_per_second"])

        if isinstance(sum_sent, dict) and "retransmits" in sum_sent:
            summary.retransmits = int(sum_sent["retransmits"])
        if isinstance(sum_recv, dict):
            if "jitter_ms" in sum_recv:
                summary.jitter_ms = float(sum_recv["jitter_ms"])
            if "lost_percent" in sum_recv:
                summary.lost_percent = float(sum_recv["lost_percent"])
            if "lost_packets" in sum_recv:
                summary.lost_packets = int(sum_recv["lost_packets"])
            if "packets" in sum_recv:
                summary.total_packets = int(sum_recv["packets"])
                secs = float(sum_recv.get("seconds") or 0.0)
                if secs > 0:
                    summary.pps = summary.total_packets / secs
        return True


class IperfProcess(QObject):
    """基于 QProcess 的异步非阻塞 iperf3 会话控制器。"""

    output = Signal(str)
    sample = Signal(object)  # IntervalSample
    error = Signal(str)
    started = Signal(str)
    finished = Signal(int, str, object)  # exit_code, status_text, SessionSummary
    state_changed = Signal(str)
    server_connection = Signal(str)  # 服务端接收到新客户端接入提示

    def __init__(
        self,
        profile: TestProfile,
        session_id: str,
        custom_iperf_path: str = "",
        parent: Optional[QObject] = None,
    ):
        super().__init__(parent)
        self.profile = profile
        self.session_id = session_id
        self.exe = find_iperf(custom_iperf_path)
        self.args = build_args(profile)
        self.command = pretty_command(self.exe, self.args)

        self.process = QProcess(self)
        self.process.setProcessChannelMode(MERGED_CHANNELS)
        self.process.readyReadStandardOutput.connect(self._read)
        self.process.errorOccurred.connect(self._on_error)
        self.process.started.connect(self._on_started)
        self.process.finished.connect(self._on_finished)

        self.summary = SessionSummary(
            session_id=session_id,
            profile_name=profile.name,
            role=profile.role,
            command=self.command,
            host=profile.host,
            port=profile.port,
            bind=profile.bind,
            protocol=profile.protocol,
            direction=profile.direction,
            threshold=profile.threshold,
            profile=profile.to_dict(),
        )
        self.accumulator = IperfOutputAccumulator(profile)
        self._buffer = ""
        self._line_pending = ""
        self._stopped_by_user = False
        self._kill_timer = QTimer(self)
        self._kill_timer.setSingleShot(True)
        self._kill_timer.timeout.connect(self._force_kill)

    def is_running(self) -> bool:
        return process_is_running(self.process)

    def start(self) -> None:
        self._stopped_by_user = False
        self._buffer = ""
        self._line_pending = ""
        self.summary.started_at = datetime.now().isoformat(timespec="seconds")
        self.summary.status = "启动中"
        self.state_changed.emit("启动中")
        self.process.start(self.exe, self.args)

    def stop(self, immediate: bool = False) -> None:
        """非阻塞优雅停止 iperf3 子进程，避免卡顿主界面。"""
        if not self.is_running():
            return
        self._stopped_by_user = True
        self.state_changed.emit("停止中")
        if immediate or sys.platform == "win32":
            # Windows 上控制台程序 iperf3.exe 无窗口消息循环，terminate() 通常无效，直接 kill 更干脆不卡顿
            self.process.kill()
        else:
            self.process.terminate()
            self._kill_timer.start(800)

    def stop_blocking(self, timeout_ms: int = 1200) -> None:
        """用于窗口退出清理的同步停止，防止残留僵尸进程占用端口。"""
        self._kill_timer.stop()
        if not self.is_running():
            return
        self._stopped_by_user = True
        if sys.platform == "win32":
            self.process.kill()
        else:
            self.process.terminate()
            if not self.process.waitForFinished(timeout_ms):
                self.process.kill()
        self.process.waitForFinished(500)

    def _force_kill(self) -> None:
        if self.is_running():
            self.process.kill()

    def _on_started(self) -> None:
        self.summary.status = "运行中"
        self.state_changed.emit("运行中")
        self.started.emit(self.command)

    def _read(self) -> None:
        raw = self.process.readAllStandardOutput().data().decode("utf-8", "replace")
        if not raw:
            return
        self._buffer += raw
        self.output.emit(raw)

        self._line_pending += raw
        lines = self._line_pending.splitlines(keepends=True)
        self._line_pending = ""
        for item in lines:
            if item.endswith("\n") or item.endswith("\r"):
                self._process_line(item)
            else:
                self._line_pending = item

    def _process_line(self, line: str) -> None:
        if self.profile.role == "server" and "Accepted connection from" in line:
            self.server_connection.emit(line.strip())
        parsed_sample = self.accumulator.feed_line(line)
        if parsed_sample is not None:
            self.sample.emit(parsed_sample)

    def _on_error(self, _err) -> None:
        if self._stopped_by_user:
            return
        msg = self.process.errorString()
        self.summary.error = msg
        self.summary.status = "错误"
        self.error.emit(msg)
        self.state_changed.emit("错误")

    def _on_finished(self, code: int, _status) -> None:
        self._kill_timer.stop()
        self._read()
        if self._line_pending.strip():
            self._process_line(self._line_pending)
            self._line_pending = ""

        self.summary.ended_at = datetime.now().isoformat(timespec="seconds")
        self.summary.exit_code = code
        if self._stopped_by_user:
            self.summary.status = "已停止"
            self.summary.error = ""
        elif code == 0:
            self.summary.status = "完成"
        else:
            self.summary.status = f"退出码 {code}"
            if not self.summary.error:
                # 提取末尾错误行，便于定位参数或连接拒绝原因
                err_lines = [ln.strip() for ln in self._buffer.splitlines() if "error" in ln.lower() or "unable" in ln.lower()]
                if err_lines:
                    self.summary.error = err_lines[-1]

        self.accumulator.apply_to_summary(self.summary, self._buffer)
        self.summary.verdict = evaluate_verdict(self.profile, self.summary)
        self.state_changed.emit(self.summary.status)
        self.finished.emit(code, self.summary.status, self.summary)
