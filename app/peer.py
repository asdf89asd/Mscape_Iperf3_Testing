"""纯局域网双端发现与轻量联动控制服务（无需外网，支持静态 IP 网线直连）。

包含两项标准库通信机制：
1. UDP 局域网广播发现：按本机每个活动网口的定向广播地址发送探测，自动发现同网段的另一端上位机并获取其全部网口 IP。
2. TCP JSON 控制通道：支持直连查询对端全部网口 IP、远程启停对端 iperf3 服务端、或请求对端反向发起客户端打流。
"""
from __future__ import annotations

import json
import socket
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from .network import NetworkInterface, detect_device_platform, list_network_interfaces

DISCOVERY_MAGIC = "IPERF3_DUAL_PLATFORM_DISCOVER_V1"


@dataclass
class PeerInfo:
    """发现或查询到的对端上位机信息（含对端所有网口 IP）。"""

    peer_id: str
    hostname: str
    platform: str
    control_port: int
    source_ip: str
    iperf3_version: str = ""
    interfaces: List[NetworkInterface] = field(default_factory=list)
    running_servers: List[Dict[str, Any]] = field(default_factory=list)
    last_seen: float = field(default_factory=time.time)

    @property
    def display_label(self) -> str:
        return f"{self.hostname} ({self.platform}) · {self.source_ip}"

    @classmethod
    def from_payload(cls, data: Dict[str, Any], source_ip: str) -> "PeerInfo":
        raw_ifaces = data.get("interfaces") or []
        interfaces = [
            NetworkInterface.from_dict(x)
            for x in raw_ifaces
            if isinstance(x, dict) and x.get("ip")
        ]
        return cls(
            peer_id=str(data.get("peer_id") or source_ip),
            hostname=str(data.get("hostname") or source_ip),
            platform=str(data.get("platform") or "未知系统"),
            control_port=int(data.get("control_port") or 5299),
            source_ip=source_ip,
            iperf3_version=str(data.get("iperf3_version") or ""),
            interfaces=interfaces,
            running_servers=list(data.get("running_servers") or []),
            last_seen=time.time(),
        )


class PeerCoordinatorServer:
    """运行在本机后台的局域网发现应答器与 TCP 控制服务端。"""

    def __init__(
        self,
        discovery_port: int = 5298,
        control_port: int = 5299,
        info_provider: Optional[Callable[[], Dict[str, Any]]] = None,
        command_handler: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
    ):
        self.peer_id = uuid.uuid4().hex[:12]
        self.discovery_port = int(discovery_port)
        self.control_port = int(control_port)
        self._info_provider = info_provider
        self._command_handler = command_handler
        self._stop_event = threading.Event()
        self._udp_sock: Optional[socket.socket] = None
        self._tcp_sock: Optional[socket.socket] = None
        self._threads: List[threading.Thread] = []
        self.running = False
        self.last_error = ""

    def build_local_info(self) -> Dict[str, Any]:
        """构造本机身份、全部网口 IP 与活跃服务端信息。"""
        base: Dict[str, Any] = {
            "peer_id": self.peer_id,
            "hostname": socket.gethostname(),
            "platform": detect_device_platform(),
            "control_port": self.control_port,
            "iperf3_version": "",
            "interfaces": [i.to_dict() for i in list_network_interfaces(include_loopback=False)],
            "running_servers": [],
        }
        if self._info_provider is not None:
            try:
                extra = self._info_provider() or {}
                base.update(extra)
            except Exception:
                pass
        return base

    def start(self) -> bool:
        """启动 UDP 发现监听与 TCP 控制监听。端口冲突时优雅降级不崩溃。"""
        if self.running:
            return True
        self._stop_event.clear()
        self.last_error = ""
        errors: List[str] = []

        # 1. 启动 TCP 控制服务端
        try:
            tcp_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            tcp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            tcp_sock.bind(("0.0.0.0", self.control_port))
            tcp_sock.listen(16)
            tcp_sock.settimeout(0.5)
            self._tcp_sock = tcp_sock
            t_tcp = threading.Thread(target=self._tcp_loop, name="PeerControlTCP", daemon=True)
            t_tcp.start()
            self._threads.append(t_tcp)
        except OSError as exc:
            errors.append(f"控制端口 {self.control_port} 绑定失败：{exc}")

        # 2. 启动 UDP 发现应答服务
        try:
            udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            udp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                udp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            except OSError:
                pass
            udp_sock.bind(("0.0.0.0", self.discovery_port))
            udp_sock.settimeout(0.5)
            self._udp_sock = udp_sock
            t_udp = threading.Thread(target=self._udp_loop, name="PeerDiscoveryUDP", daemon=True)
            t_udp.start()
            self._threads.append(t_udp)
        except OSError as exc:
            errors.append(f"发现端口 {self.discovery_port} 绑定失败：{exc}")

        self.last_error = "；".join(errors)
        self.running = self._tcp_sock is not None
        return self.running

    def stop(self) -> None:
        """停止后台监听线程并释放套接字。"""
        self._stop_event.set()
        self.running = False
        for sock in (self._udp_sock, self._tcp_sock):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
        self._udp_sock = None
        self._tcp_sock = None
        for t in self._threads:
            if t.is_alive():
                t.join(timeout=1.0)
        self._threads.clear()

    def _udp_loop(self) -> None:
        sock = self._udp_sock
        if sock is None:
            return
        while not self._stop_event.is_set():
            try:
                data, addr = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                req = json.loads(data.decode("utf-8", "ignore"))
            except ValueError:
                continue
            if not isinstance(req, dict) or req.get("magic") != DISCOVERY_MAGIC:
                continue
            reply = {
                "magic": DISCOVERY_MAGIC + "_REPLY",
                "nonce": req.get("nonce", ""),
                **self.build_local_info(),
            }
            try:
                sock.sendto(json.dumps(reply, ensure_ascii=False).encode("utf-8"), addr)
            except OSError:
                pass

    def _tcp_loop(self) -> None:
        sock = self._tcp_sock
        if sock is None:
            return
        while not self._stop_event.is_set():
            try:
                conn, addr = sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            t = threading.Thread(
                target=self._handle_client,
                args=(conn, addr),
                daemon=True,
            )
            t.start()

    def _handle_client(self, conn: socket.socket, addr: Any) -> None:
        try:
            conn.settimeout(8.0)
            chunks: List[bytes] = []
            while True:
                buf = conn.recv(65536)
                if not buf:
                    break
                chunks.append(buf)
                if b"\n" in buf or sum(len(c) for c in chunks) > 1024 * 1024:
                    break
            raw = b"".join(chunks).decode("utf-8", "replace").strip()
            if not raw:
                return
            req = json.loads(raw.splitlines()[0])
            if not isinstance(req, dict):
                resp: Dict[str, Any] = {"ok": False, "message": "无效请求格式"}
            else:
                req["_remote_ip"] = addr[0] if addr else ""
                resp = self._dispatch(req)
            conn.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
        except Exception as exc:
            try:
                err = json.dumps({"ok": False, "message": f"处理请求异常：{exc}"}, ensure_ascii=False) + "\n"
                conn.sendall(err.encode("utf-8"))
            except OSError:
                pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _dispatch(self, req: Dict[str, Any]) -> Dict[str, Any]:
        action = str(req.get("action") or "")
        if action == "ping":
            return {"ok": True, "ts": time.time(), "peer_id": self.peer_id}
        if action == "get_info":
            return {"ok": True, "info": self.build_local_info()}
        if self._command_handler is not None:
            return self._command_handler(req)
        return {"ok": False, "message": f"不支持的控制指令：{action}"}


def send_peer_command(
    host: str,
    control_port: int,
    payload: Dict[str, Any],
    timeout: float = 5.0,
    bind_ip: str = "",
) -> Dict[str, Any]:
    """向对端上位机控制端口发送单条 JSON 控制指令并获取响应。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        if bind_ip and bind_ip not in ("0.0.0.0", ""):
            sock.bind((bind_ip, 0))
        sock.connect((host.strip(), int(control_port)))
        wire = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        sock.sendall(wire)
        chunks: List[bytes] = []
        while True:
            buf = conn_read = sock.recv(65536)
            if not conn_read:
                break
            chunks.append(buf)
            if b"\n" in buf:
                break
        text = b"".join(chunks).decode("utf-8", "replace").strip()
        if not text:
            return {"ok": False, "message": "对端返回为空"}
        return json.loads(text.splitlines()[0])
    except OSError as exc:
        return {"ok": False, "message": f"连接对端控制服务 {host}:{control_port} 失败：{exc}"}
    except ValueError as exc:
        return {"ok": False, "message": f"解析对端响应失败：{exc}"}
    finally:
        try:
            sock.close()
        except OSError:
            pass


def query_peer_info(
    host: str,
    control_port: int = 5299,
    timeout: float = 2.5,
    bind_ip: str = "",
) -> Tuple[Optional[PeerInfo], str]:
    """直接按 IP 查询对端上位机的设备信息和全部网口 IP。"""
    resp = send_peer_command(
        host=host,
        control_port=control_port,
        payload={"action": "get_info"},
        timeout=timeout,
        bind_ip=bind_ip,
    )
    if not resp.get("ok"):
        return None, str(resp.get("message") or "查询失败")
    info = resp.get("info")
    if not isinstance(info, dict):
        return None, "对端未返回有效网卡信息"
    return PeerInfo.from_payload(info, host.strip()), "已拉取对端网口列表"


def discover_lan_peers(
    discovery_port: int = 5298,
    timeout: float = 1.2,
    exclude_peer_id: str = "",
    include_loopback: bool = False,
) -> List[PeerInfo]:
    """通过本机每个活动网口发送定向 UDP 广播，发现同网段（含直连静态 IP）对端上位机。"""
    nonce = uuid.uuid4().hex[:8]
    probe = json.dumps({"magic": DISCOVERY_MAGIC, "nonce": nonce}).encode("utf-8")
    peers: Dict[str, PeerInfo] = {}
    lock = threading.Lock()

    local_ifaces = [i for i in list_network_interfaces(include_loopback=include_loopback) if i.is_up]
    targets: List[Tuple[str, str]] = []
    seen_targets = set()

    for iface in local_ifaces:
        for dst in (iface.broadcast, "255.255.255.255"):
            if dst and (iface.ip, dst) not in seen_targets:
                seen_targets.add((iface.ip, dst))
                targets.append((iface.ip, dst))

    if include_loopback and ("127.0.0.1", "127.0.0.1") not in seen_targets:
        targets.append(("127.0.0.1", "127.0.0.1"))

    if not targets:
        targets.append(("", "255.255.255.255"))

    def _probe_single(src_ip: str, dst_ip: str) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            if src_ip:
                sock.bind((src_ip, 0))
            sock.settimeout(0.25)
            sock.sendto(probe, (dst_ip, int(discovery_port)))
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                try:
                    data, addr = sock.recvfrom(8192)
                except socket.timeout:
                    continue
                except OSError:
                    break
                try:
                    payload = json.loads(data.decode("utf-8", "ignore"))
                except ValueError:
                    continue
                if not isinstance(payload, dict):
                    continue
                if payload.get("magic") != DISCOVERY_MAGIC + "_REPLY":
                    continue
                if payload.get("nonce") != nonce:
                    continue
                pid = str(payload.get("peer_id") or "")
                if exclude_peer_id and pid == exclude_peer_id:
                    continue
                peer = PeerInfo.from_payload(payload, addr[0])
                with lock:
                    # 若同一台对端通过多网口被发现，合并其信息
                    peers[peer.peer_id] = peer
        except OSError:
            pass
        finally:
            try:
                sock.close()
            except OSError:
                pass

    threads = [
        threading.Thread(target=_probe_single, args=(s_ip, d_ip), daemon=True)
        for s_ip, d_ip in targets
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=timeout + 0.5)

    return sorted(peers.values(), key=lambda p: (p.hostname.lower(), p.source_ip))
