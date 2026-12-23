"""跨平台网卡枚举、平台识别、端口占用检测与链路连通性探测。

支持 Windows 与 Jetson Linux (Ubuntu 20.04/22.04/24.04)：
- 优先使用 psutil（若已安装）
- 在未安装 psutil 的 Linux/Jetson 上自动回退读取 `ip` 命令与 `/sys/class/net`
"""
from __future__ import annotations

import ipaddress
import platform
import re
import socket
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    import psutil  # type: ignore
except ImportError:
    psutil = None


@dataclass
class NetworkInterface:
    """本机或对端的单个网络接口信息。"""

    name: str
    ip: str
    netmask: str = "255.255.255.0"
    broadcast: str = "255.255.255.255"
    is_up: bool = True
    speed_mbps: int = 0
    kind: str = "other"  # "ethernet" | "wifi" | "usb" | "loopback" | "virtual" | "other"
    mac: str = ""

    @property
    def kind_label(self) -> str:
        return {
            "ethernet": "有线",
            "wifi": "WiFi",
            "usb": "USB网卡",
            "loopback": "回环",
            "virtual": "虚拟",
            "other": "网口",
        }.get(self.kind, "网口")

    @property
    def display_label(self) -> str:
        status = "UP" if self.is_up else "DOWN"
        speed = f" {self.speed_mbps}Mbps" if self.speed_mbps > 0 else ""
        return f"{self.name} · {self.ip} [{self.kind_label} {status}{speed}]"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "NetworkInterface":
        known = set(cls.__dataclass_fields__.keys())
        return cls(**{k: v for k, v in data.items() if k in known})


def detect_device_platform() -> str:
    """识别当前主机类型，优先识别 NVIDIA Jetson 设备型号。"""
    arch = platform.machine() or "unknown"
    if sys.platform == "win32":
        return f"Windows {platform.release()} ({arch})"

    if sys.platform.startswith("linux"):
        model_file = Path("/proc/device-tree/model")
        if model_file.exists():
            try:
                model = model_file.read_bytes().replace(b"\x00", b"").decode("utf-8", "ignore").strip()
                if model:
                    return f"{model} ({arch})"
            except OSError:
                pass
        if Path("/etc/nv_tegra_release").exists():
            return f"NVIDIA Jetson Linux ({arch})"
        return f"Linux ({arch})"

    return f"{platform.system()} ({arch})"


def _compute_broadcast(ip: str, netmask: str) -> str:
    try:
        iface = ipaddress.IPv4Interface(f"{ip}/{netmask}")
        return str(iface.network.broadcast_address)
    except ValueError:
        return "255.255.255.255"


def _classify_interface(name: str, ip: str) -> str:
    lower = name.lower()
    if ip.startswith("127.") or lower in ("lo", "loopback") or "loopback" in lower:
        return "loopback"
    if any(k in lower for k in ("docker", "veth", "br-", "virbr", "vmnet", "vbox", "wsl", "hyper-v", "vethernet", "tailscale", "tun", "tap", "zt")):
        return "virtual"
    if any(k in lower for k in ("wlan", "wi-fi", "wifi", "wlp", "wlx", "wireless", "无线")):
        return "wifi"
    if sys.platform.startswith("linux") and Path(f"/sys/class/net/{name}/wireless").exists():
        return "wifi"
    if any(k in lower for k in ("usb", "rndis", "l4tbr")):
        return "usb"
    if any(k in lower for k in ("eth", "enp", "eno", "ens", "enx", "mgbe", "eqos", "em", "ethernet", "以太网", "本地连接")):
        return "ethernet"
    return "other"


def _sort_key(iface: NetworkInterface) -> Tuple[int, int, str, str]:
    kind_rank = {
        "ethernet": 0,
        "wifi": 1,
        "usb": 2,
        "other": 3,
        "virtual": 4,
        "loopback": 5,
    }.get(iface.kind, 3)
    return (0 if iface.is_up else 1, kind_rank, iface.name.lower(), iface.ip)


def _list_via_psutil(include_loopback: bool) -> List[NetworkInterface]:
    assert psutil is not None
    addrs = psutil.net_if_addrs()
    stats = psutil.net_if_stats()
    result: List[NetworkInterface] = []

    af_link = getattr(psutil, "AF_LINK", None)
    for name, addr_list in addrs.items():
        st = stats.get(name)
        is_up = bool(st.isup) if st is not None else True
        speed = int(st.speed) if (st is not None and st.speed and st.speed > 0) else 0
        mac = ""
        for a in addr_list:
            if af_link is not None and a.family == af_link:
                mac = a.address or ""
                break
        for a in addr_list:
            if a.family != socket.AF_INET:
                continue
            ip = (a.address or "").strip()
            if not ip or ip.startswith("169.254."):
                # 169.254.x.x 为 Windows APIPA 链路本地无效地址，排在最后或仅在无其他地址时显示
                pass
            if not ip:
                continue
            kind = _classify_interface(name, ip)
            if kind == "loopback" and not include_loopback:
                continue
            netmask = (a.netmask or "255.255.255.0").strip()
            broadcast = (a.broadcast or "").strip() or _compute_broadcast(ip, netmask)
            result.append(
                NetworkInterface(
                    name=name,
                    ip=ip,
                    netmask=netmask,
                    broadcast=broadcast,
                    is_up=is_up,
                    speed_mbps=speed,
                    kind=kind,
                    mac=mac,
                )
            )
    return result


def _list_via_linux_ip(include_loopback: bool) -> List[NetworkInterface]:
    result: List[NetworkInterface] = []
    try:
        out = subprocess.check_output(
            ["ip", "-o", "-4", "addr", "show"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return result

    pattern = re.compile(r"^\d+:\s+(\S+)\s+inet\s+([0-9.]+)/(\d+)(?:.*?\bbrd\s+([0-9.]+))?")
    for line in out.splitlines():
        m = pattern.match(line.strip())
        if not m:
            continue
        name, ip, prefix_str, brd = m.group(1), m.group(2), m.group(3), m.group(4)
        kind = _classify_interface(name, ip)
        if kind == "loopback" and not include_loopback:
            continue
        try:
            iface_obj = ipaddress.IPv4Interface(f"{ip}/{prefix_str}")
            netmask = str(iface_obj.netmask)
            broadcast = brd or str(iface_obj.network.broadcast_address)
        except ValueError:
            netmask = "255.255.255.0"
            broadcast = brd or "255.255.255.255"

        sys_dir = Path("/sys/class/net") / name
        is_up = True
        speed = 0
        mac = ""
        try:
            state = (sys_dir / "operstate").read_text(encoding="utf-8").strip().lower()
            is_up = state in ("up", "unknown")
        except OSError:
            pass
        try:
            spd_val = int((sys_dir / "speed").read_text(encoding="utf-8").strip())
            if spd_val > 0:
                speed = spd_val
        except (OSError, ValueError):
            pass
        try:
            mac = (sys_dir / "address").read_text(encoding="utf-8").strip()
        except OSError:
            pass

        result.append(
            NetworkInterface(
                name=name,
                ip=ip,
                netmask=netmask,
                broadcast=broadcast,
                is_up=is_up,
                speed_mbps=speed,
                kind=kind,
                mac=mac,
            )
        )
    return result


def _list_via_socket_fallback(include_loopback: bool) -> List[NetworkInterface]:
    seen = set()
    result: List[NetworkInterface] = []
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
        for info in infos:
            ip = info[4][0]
            if ip in seen:
                continue
            seen.add(ip)
            kind = _classify_interface("net", ip)
            if kind == "loopback" and not include_loopback:
                continue
            result.append(NetworkInterface(name="本地网卡", ip=ip, kind=kind))
    except OSError:
        pass
    if include_loopback and "127.0.0.1" not in seen:
        result.append(NetworkInterface(name="lo", ip="127.0.0.1", netmask="255.0.0.0", broadcast="127.255.255.255", kind="loopback"))
    return result


def list_network_interfaces(include_loopback: bool = False) -> List[NetworkInterface]:
    """枚举本机所有 IPv4 网卡信息，并按可用物理网口优先排序。"""
    interfaces: List[NetworkInterface] = []
    if psutil is not None:
        try:
            interfaces = _list_via_psutil(include_loopback)
        except Exception:
            interfaces = []
    if not interfaces and sys.platform.startswith("linux"):
        interfaces = _list_via_linux_ip(include_loopback)
    if not interfaces:
        interfaces = _list_via_socket_fallback(include_loopback)

    # 过滤重复的 (name, ip)
    unique: Dict[Tuple[str, str], NetworkInterface] = {}
    for item in interfaces:
        unique[(item.name, item.ip)] = item
    ordered = sorted(unique.values(), key=_sort_key)
    return ordered


def tcp_probe(host: str, port: int, timeout: float = 1.5, bind_ip: str = "") -> Tuple[bool, Optional[float], str]:
    """检测目标 IP:端口 的 TCP 可达性及握手延迟。"""
    host = host.strip()
    if not host:
        return False, None, "目标 IP 不能为空"
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    t0 = time.perf_counter()
    try:
        if bind_ip and bind_ip not in ("0.0.0.0", ""):
            sock.bind((bind_ip, 0))
        sock.connect((host, int(port)))
        rtt_ms = (time.perf_counter() - t0) * 1000.0
        return True, rtt_ms, f"TCP {host}:{port} 可达 ({rtt_ms:.1f} ms)"
    except OSError as exc:
        return False, None, f"TCP {host}:{port} 不可达：{exc}"
    finally:
        try:
            sock.close()
        except OSError:
            pass


def ping_host(host: str, timeout: float = 2.0) -> Tuple[bool, Optional[float], str]:
    """跨平台执行单次 ICMP Ping 测试。"""
    host = host.strip()
    if not host:
        return False, None, "目标 IP 不能为空"
    if sys.platform == "win32":
        cmd = ["ping", "-n", "1", "-w", str(int(timeout * 1000)), host]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        cmd = ["ping", "-c", "1", "-W", str(max(1, int(timeout))), host]
        creationflags = 0

    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            timeout=timeout + 2.0,
            creationflags=creationflags,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        output = proc.stdout or ""
        if proc.returncode == 0:
            m = re.search(r"(?:time|时间)[=<]\s*([0-9.]+)\s*ms", output, re.IGNORECASE)
            rtt = float(m.group(1)) if m else elapsed_ms
            return True, rtt, f"Ping {host} 成功 ({rtt:.1f} ms)"
        return False, None, f"Ping {host} 超时或不可达"
    except (OSError, subprocess.SubprocessError) as exc:
        return False, None, f"Ping 执行失败：{exc}"


def is_local_port_free(port: int, bind_ip: str = "0.0.0.0") -> bool:
    """检查本地 TCP 端口是否空闲。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((bind_ip or "0.0.0.0", int(port)))
        return True
    except OSError:
        return False
    finally:
        try:
            sock.close()
        except OSError:
            pass


def find_next_free_port(
    start_port: int = 5201,
    bind_ip: str = "0.0.0.0",
    exclude: Optional[Sequence[int]] = None,
) -> int:
    """从指定端口开始查找下一个可用端口。"""
    excluded = set(exclude or ())
    candidate = max(1024, int(start_port))
    while candidate < 65535:
        if candidate not in excluded and is_local_port_free(candidate, bind_ip):
            return candidate
        candidate += 1
    return start_port
