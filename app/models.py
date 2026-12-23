"""核心数据模型：测试场景、实时采样点、会话汇总结果、应用配置与预置报告场景。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class TestProfile:
    """一条可保存、可复用的 iperf3 测试场景配置。"""

    name: str
    category: str = "自定义"
    role: str = "client"  # "client" | "server"
    host: str = "127.0.0.1"
    port: int = 5201
    protocol: str = "tcp"  # "tcp" | "udp"
    duration: int = 60  # 秒，0 表示持续运行直到手动停止
    parallel: int = 1
    reverse: bool = False  # -R 反向（服务端发往客户端）
    bidir: bool = False  # --bidir 双向并发
    bandwidth: str = ""  # -b 带宽上限，UDP 填 0 表示极限
    packet_length: int = 0  # -l 包长（字节）
    interval: float = 1.0  # -i 报告间隔（秒）
    omit: int = 0  # -O 忽略前 N 秒预热数据
    bind: str = ""  # -B 本地绑定网口 IP
    one_off: bool = False  # 仅服务端：-1 接受一次测试后自动退出
    extra_args: str = ""
    threshold: str = ""  # 报告中的参考阈值文字说明
    min_mbps: Optional[float] = None  # 可选：参考吞吐下限（Mbps）
    max_loss_percent: Optional[float] = None  # 可选：参考最大丢包率（%）
    notes: str = ""

    @property
    def direction(self) -> str:
        """返回统一方向标识：forward / reverse / bidir。"""
        if self.bidir:
            return "bidir"
        if self.reverse:
            return "reverse"
        return "forward"

    @property
    def direction_label(self) -> str:
        """返回方向的中文可读名称。"""
        if self.role == "server":
            return "服务端监听"
        if self.bidir:
            return "双向 (--bidir)"
        if self.reverse:
            return "反向/下行 (-R)"
        return "正向/上行"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TestProfile":
        known = set(cls.__dataclass_fields__.keys())
        values = {k: v for k, v in data.items() if k in known}
        # 兼容旧数据可能存在的非法组合：若同时设置了 reverse 与 bidir，优先 bidir
        if values.get("bidir"):
            values["reverse"] = False
        if "protocol" in values and isinstance(values["protocol"], str):
            values["protocol"] = values["protocol"].lower()
        if "role" in values and values["role"] not in ("client", "server"):
            values["role"] = "client"
        return cls(**values)


@dataclass
class IntervalSample:
    """单次时间间隔的实时解析采样点。"""

    sec_start: float
    sec_end: float
    bits_per_second: float
    tx_bits_per_second: Optional[float] = None
    rx_bits_per_second: Optional[float] = None
    retransmits: Optional[int] = None
    jitter_ms: Optional[float] = None
    lost_packets: Optional[int] = None
    total_packets: Optional[int] = None
    lost_percent: Optional[float] = None
    pps: Optional[float] = None
    is_summary: bool = False
    direction_tag: str = ""  # "", "TX", "RX", "SUM"

    @property
    def mbps(self) -> float:
        return self.bits_per_second / 1e6

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SessionSummary:
    """一次 iperf3 会话的完整运行统计与原始输出。"""

    session_id: str
    profile_name: str
    role: str
    command: str
    host: str = ""
    port: int = 5201
    bind: str = ""
    protocol: str = "tcp"
    direction: str = "forward"
    started_at: str = ""
    ended_at: str = ""
    status: str = "待启动"
    exit_code: Optional[int] = None
    bits_per_second: Optional[float] = None  # 最终/平均总吞吐 (bps)
    tx_bits_per_second: Optional[float] = None  # 双向发送吞吐 (bps)
    rx_bits_per_second: Optional[float] = None  # 双向接收吞吐 (bps)
    max_bits_per_second: Optional[float] = None
    min_bits_per_second: Optional[float] = None
    retransmits: Optional[int] = None
    jitter_ms: Optional[float] = None
    lost_packets: Optional[int] = None
    total_packets: Optional[int] = None
    lost_percent: Optional[float] = None
    pps: Optional[float] = None
    threshold: str = ""
    verdict: str = "观察项"  # "参考达标" | "低于参考" | "观察项" | "异常"
    raw_output: str = ""
    error: str = ""
    samples_count: int = 0
    profile: Dict[str, Any] = field(default_factory=dict)

    @property
    def mbps(self) -> Optional[float]:
        if self.bits_per_second is None:
            return None
        return self.bits_per_second / 1e6

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SessionSummary":
        known = set(cls.__dataclass_fields__.keys())
        values = {k: v for k, v in data.items() if k in known}
        return cls(**values)


@dataclass
class AppSettings:
    """软件全局配置（持久化到本地 JSON）。"""

    iperf3_path: str = ""  # 留空表示自动探测
    peer_service_enabled: bool = True  # 是否开启本机局域网对端联动服务
    discovery_port: int = 5298  # UDP 局域网发现端口
    control_port: int = 5299  # TCP 对端控制端口
    auto_link_peer: bool = True  # 客户端启动时是否自动通知已选对端拉起服务端
    default_bind_ip: str = ""  # 默认本地绑定 IP
    last_target_ip: str = "127.0.0.1"
    last_port: int = 5201
    queue_cooldown_sec: int = 3  # 批量队列相邻测试间隔（秒）
    theme: str = "light"  # 界面主题："light"（默认浅色）| "dark"（暗色）

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AppSettings":
        known = set(cls.__dataclass_fields__.keys())
        values = {k: v for k, v in data.items() if k in known}
        return cls(**values)


def evaluate_verdict(profile: TestProfile, summary: SessionSummary) -> str:
    """根据场景中配置的参考数值阈值给出温和的参考判定。

    注意：不同硬件模组与协商速率差异较大，本判定仅作为快速复核参考，不替代测试报告最终人工签核。
    """
    if summary.error or (summary.exit_code is not None and summary.exit_code != 0 and summary.status != "已停止"):
        return "异常"
    if profile.role == "server":
        return "服务端记录"

    checks: List[bool] = []
    if profile.min_mbps is not None and summary.bits_per_second is not None:
        checks.append((summary.bits_per_second / 1e6) >= profile.min_mbps)
    if profile.max_loss_percent is not None and summary.lost_percent is not None:
        checks.append(summary.lost_percent <= profile.max_loss_percent)

    if not checks:
        return "观察项"
    return "参考达标" if all(checks) else "低于参考"


def default_profiles() -> List[TestProfile]:
    """返回覆盖服务端、WiFi、以太网及稳定性回归的预置测试场景。"""
    return [
        # ---- 服务端预设 ----
        TestProfile(
            name="通用服务端监听（端口 5201）",
            category="服务端",
            role="server",
            host="0.0.0.0",
            port=5201,
            protocol="tcp",
            duration=0,
            interval=1.0,
            threshold="同时支持 TCP/UDP 客户端接入",
            notes="双端测试常用主服务端；可在界面指定本机监听网口 (-B)",
        ),
        TestProfile(
            name="第二通道服务端（端口 5202）",
            category="服务端",
            role="server",
            host="0.0.0.0",
            port=5202,
            protocol="tcp",
            duration=0,
            interval=1.0,
            threshold="有线 + WiFi 并行测试第二端口",
            notes="多网口并行打流时，将第二个网口绑定到 5202 端口",
        ),
        # ---- WiFi 场景 ----
        TestProfile(
            name="WiFi 2.4G TCP 上行",
            category="WiFi",
            role="client",
            host="127.0.0.1",
            port=5201,
            protocol="tcp",
            duration=60,
            parallel=4,
            threshold="吞吐 ≥ 标称速率 × 85%",
            notes="TC-WIFI-006；近场 2.4G TCP 上行 4 流并发",
        ),
        TestProfile(
            name="WiFi 5G TCP 上行",
            category="WiFi",
            role="client",
            host="127.0.0.1",
            port=5201,
            protocol="tcp",
            duration=60,
            parallel=4,
            threshold="吞吐 ≥ 标称速率 × 85%",
            notes="TC-WIFI-006；5G 40/80 MHz WiFi5/WiFi6 上行复测",
        ),
        TestProfile(
            name="WiFi 5G TCP 下行 (-R)",
            category="WiFi",
            role="client",
            host="127.0.0.1",
            port=5201,
            protocol="tcp",
            duration=60,
            parallel=4,
            reverse=True,
            threshold="吞吐 ≥ 标称速率 × 90%",
            notes="TC-WIFI-006；iperf3 -R 服务端向客户端下行打流",
        ),
        TestProfile(
            name="WiFi TCP 双向并发 (--bidir)",
            category="WiFi",
            role="client",
            host="127.0.0.1",
            port=5201,
            protocol="tcp",
            duration=60,
            parallel=4,
            bidir=True,
            threshold="双向并发稳定无断连",
            notes="TC-WIFI-006/009；上下行同时满载压测",
        ),
        TestProfile(
            name="WiFi UDP 64B 小包",
            category="WiFi",
            role="client",
            host="127.0.0.1",
            port=5201,
            protocol="udp",
            duration=60,
            bandwidth="50M",
            packet_length=64,
            threshold="丢包率 < 0.1%",
            max_loss_percent=0.1,
            notes="TC-WIFI-006/007；64B 小包与 PPS 模拟",
        ),
        TestProfile(
            name="WiFi UDP 极限吞吐",
            category="WiFi",
            role="client",
            host="127.0.0.1",
            port=5201,
            protocol="udp",
            duration=60,
            bandwidth="0",
            threshold="观察极限吞吐、抖动与丢包",
            notes="TC-WIFI-006；-u -b 0 不限速极限探索",
        ),
        # ---- 以太网场景 ----
        TestProfile(
            name="以太网千兆 TCP 上行",
            category="以太网",
            role="client",
            host="127.0.0.1",
            port=5201,
            protocol="tcp",
            duration=200,
            parallel=4,
            threshold="单向 ≥ 940 Mbps",
            min_mbps=940.0,
            notes="TC-ETH-003；千兆有线单向上行 -P 4",
        ),
        TestProfile(
            name="以太网千兆 TCP 下行 (-R)",
            category="以太网",
            role="client",
            host="127.0.0.1",
            port=5201,
            protocol="tcp",
            duration=200,
            parallel=4,
            reverse=True,
            threshold="单向 ≥ 940 Mbps",
            min_mbps=940.0,
            notes="TC-ETH-003；千兆有线单向下行 -P 4 -R",
        ),
        TestProfile(
            name="以太网双向长跑压力 (--bidir)",
            category="以太网",
            role="client",
            host="127.0.0.1",
            port=5201,
            protocol="tcp",
            duration=600,
            parallel=4,
            bidir=True,
            threshold="合计 ≥ 1000 Mbps；稳定无断连",
            min_mbps=1000.0,
            notes="TC-ETH-004/005；10 分钟全双工压力测试",
        ),
        TestProfile(
            name="以太网 64B 小包 PPS",
            category="以太网",
            role="client",
            host="127.0.0.1",
            port=5201,
            protocol="udp",
            duration=200,
            bandwidth="200M",
            packet_length=64,
            threshold="丢包 < 0.01%；PPS 达规格",
            max_loss_percent=0.01,
            notes="TC-ETH-003/004；UDP 64B 小包吞吐与转发率测试",
        ),
        TestProfile(
            name="高速以太网多流压测（2.5G/10G/25G 通用）",
            category="以太网",
            role="client",
            host="127.0.0.1",
            port=5201,
            protocol="tcp",
            duration=120,
            parallel=8,
            threshold="单向 ≥ 协商速率 × 90%",
            notes="多千兆/万兆/25G 网口（如 eth/mgbe/enP）8 流并发通用测试",
        ),
        TestProfile(
            name="以太网百兆 TCP 回归",
            category="以太网",
            role="client",
            host="127.0.0.1",
            port=5201,
            protocol="tcp",
            duration=60,
            parallel=4,
            threshold="单向 ≥ 94 Mbps",
            min_mbps=94.0,
            notes="TC-ETH-006~009；100M 协商速率回归验证",
        ),
        # ---- 稳定性与快速验证 ----
        TestProfile(
            name="漫游/断电恢复长跑客户端",
            category="稳定性",
            role="client",
            host="127.0.0.1",
            port=5201,
            protocol="tcp",
            duration=600,
            parallel=8,
            threshold="切换后 10s 内恢复至原吞吐 80%",
            notes="TC-WIFI-004/005/007/010/011；漫游/热点/恢复长跑观测",
        ),
        TestProfile(
            name="快速连通性摸底（10 秒 TCP）",
            category="快速调试",
            role="client",
            host="127.0.0.1",
            port=5201,
            protocol="tcp",
            duration=10,
            parallel=4,
            threshold="快速验证链路打通与基准速率",
            notes="正式长跑前推荐先跑 10 秒确认双端网口与防火墙正常",
        ),
    ]
