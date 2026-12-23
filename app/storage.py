"""配置、场景、测试历史持久化与多格式报告导出（JSON / CSV / HTML）。"""
from __future__ import annotations

import csv
import html
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from .models import AppSettings, SessionSummary, TestProfile

MAX_HISTORY_ITEMS = 500


def config_dir() -> Path:
    """获取跨平台用户配置目录。"""
    if sys.platform == "win32":
        root = Path(os.environ.get("APPDATA", str(Path.home())))
    else:
        root = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
    path = root / "iperf3-test-platform"
    path.mkdir(parents=True, exist_ok=True)
    return path


def profile_path() -> Path:
    return config_dir() / "profiles.json"


def settings_path() -> Path:
    return config_dir() / "settings.json"


def history_path() -> Path:
    return config_dir() / "history.json"


def _atomic_write_json(path: Path, payload: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def load_profiles() -> List[TestProfile]:
    path = profile_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [TestProfile.from_dict(x) for x in data if isinstance(x, dict)]
    except (OSError, ValueError, TypeError):
        pass
    return []


def save_profiles(profiles: List[TestProfile]) -> None:
    _atomic_write_json(profile_path(), [p.to_dict() for p in profiles])


def export_profiles_file(profiles: List[TestProfile], target: str) -> None:
    Path(target).write_text(
        json.dumps([p.to_dict() for p in profiles], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def import_profiles_file(source: str) -> List[TestProfile]:
    data = json.loads(Path(source).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("场景文件必须是 JSON 数组格式")
    return [TestProfile.from_dict(x) for x in data if isinstance(x, dict)]


def load_settings() -> AppSettings:
    path = settings_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return AppSettings.from_dict(data)
    except (OSError, ValueError, TypeError):
        pass
    return AppSettings()


def save_settings(settings: AppSettings) -> None:
    _atomic_write_json(settings_path(), settings.to_dict())


def load_history() -> List[SessionSummary]:
    path = history_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [SessionSummary.from_dict(x) for x in data if isinstance(x, dict)]
    except (OSError, ValueError, TypeError):
        pass
    return []


def save_history(items: List[SessionSummary]) -> None:
    trimmed = items[:MAX_HISTORY_ITEMS]
    _atomic_write_json(history_path(), [x.to_dict() for x in trimmed])


def export_result_json(summary: SessionSummary, target: str) -> None:
    Path(target).write_text(
        json.dumps(summary.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def export_results_csv(items: List[SessionSummary], target: str) -> None:
    fieldnames = [
        "session_id",
        "started_at",
        "ended_at",
        "profile_name",
        "role",
        "bind",
        "host",
        "port",
        "protocol",
        "direction",
        "status",
        "avg_mbps",
        "tx_mbps",
        "rx_mbps",
        "max_mbps",
        "min_mbps",
        "retransmits",
        "jitter_ms",
        "lost_packets",
        "total_packets",
        "lost_percent",
        "pps",
        "threshold",
        "verdict",
        "command",
        "error",
    ]
    with open(target, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for item in items:
            writer.writerow(
                {
                    "session_id": item.session_id,
                    "started_at": item.started_at,
                    "ended_at": item.ended_at,
                    "profile_name": item.profile_name,
                    "role": item.role,
                    "bind": item.bind or "自动",
                    "host": item.host,
                    "port": item.port,
                    "protocol": item.protocol.upper(),
                    "direction": item.direction,
                    "status": item.status,
                    "avg_mbps": f"{item.bits_per_second / 1e6:.2f}" if item.bits_per_second is not None else "",
                    "tx_mbps": f"{item.tx_bits_per_second / 1e6:.2f}" if item.tx_bits_per_second is not None else "",
                    "rx_mbps": f"{item.rx_bits_per_second / 1e6:.2f}" if item.rx_bits_per_second is not None else "",
                    "max_mbps": f"{item.max_bits_per_second / 1e6:.2f}" if item.max_bits_per_second is not None else "",
                    "min_mbps": f"{item.min_bits_per_second / 1e6:.2f}" if item.min_bits_per_second is not None else "",
                    "retransmits": item.retransmits if item.retransmits is not None else "",
                    "jitter_ms": f"{item.jitter_ms:.3f}" if item.jitter_ms is not None else "",
                    "lost_packets": item.lost_packets if item.lost_packets is not None else "",
                    "total_packets": item.total_packets if item.total_packets is not None else "",
                    "lost_percent": f"{item.lost_percent:.4f}" if item.lost_percent is not None else "",
                    "pps": f"{item.pps:.1f}" if item.pps is not None else "",
                    "threshold": item.threshold,
                    "verdict": item.verdict,
                    "command": item.command,
                    "error": item.error,
                }
            )


def export_results_html(items: List[SessionSummary], target: str, device_label: str = "") -> None:
    """导出可直接打印或归档的独立 HTML 测试汇总报告。"""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rows_html: List[str] = []
    details_html: List[str] = []

    for idx, item in enumerate(items, 1):
        avg_s = f"{item.bits_per_second / 1e6:.2f} Mbps" if item.bits_per_second is not None else "—"
        if item.tx_bits_per_second is not None and item.rx_bits_per_second is not None:
            avg_s += f" (TX {item.tx_bits_per_second / 1e6:.1f} / RX {item.rx_bits_per_second / 1e6:.1f})"
        loss_s = f"{item.lost_percent:.3f}%" if item.lost_percent is not None else "—"
        jitter_s = f"{item.jitter_ms:.3f} ms" if item.jitter_ms is not None else "—"
        retr_s = str(item.retransmits) if item.retransmits is not None else "—"
        pps_s = f"{item.pps:.0f}" if item.pps is not None else "—"

        badge_cls = {
            "参考达标": "pass",
            "低于参考": "fail",
            "异常": "fail",
        }.get(item.verdict, "neutral")

        endpoint = f"{item.bind or '自动'} → {item.host}:{item.port}" if item.role == "client" else f"监听 {item.bind or '0.0.0.0'}:{item.port}"

        rows_html.append(
            f"<tr>"
            f"<td>{idx}</td>"
            f"<td>{html.escape(item.started_at)}</td>"
            f"<td>{html.escape(item.profile_name)}</td>"
            f"<td>{html.escape('客户端' if item.role == 'client' else '服务端')}</td>"
            f"<td>{html.escape(endpoint)}</td>"
            f"<td>{html.escape(item.protocol.upper())} / {html.escape(item.direction)}</td>"
            f"<td><strong>{html.escape(avg_s)}</strong></td>"
            f"<td>{html.escape(retr_s)}</td>"
            f"<td>{html.escape(loss_s)}</td>"
            f"<td>{html.escape(jitter_s)}</td>"
            f"<td>{html.escape(pps_s)}</td>"
            f"<td>{html.escape(item.threshold or '—')}</td>"
            f"<td><span class='badge {badge_cls}'>{html.escape(item.verdict)}</span></td>"
            f"</tr>"
        )
        details_html.append(
            f"<details><summary>#{idx} {html.escape(item.profile_name)} ({html.escape(item.started_at)}) — {html.escape(item.command)}</summary>"
            f"<pre>{html.escape(item.raw_output or item.error or '（无原始输出）')}</pre></details>"
        )

    doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>iperf3 双端打流测试报告</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", sans-serif; margin: 24px; color: #0f172a; background: #f8fafc; }}
  h1 {{ margin: 0 0 6px 0; font-size: 22px; }}
  .meta {{ color: #475569; margin-bottom: 18px; font-size: 13px; }}
  table {{ width: 100%; border-collapse: collapse; background: #fff; box-shadow: 0 1px 3px rgba(0,0,0,.08); font-size: 13px; }}
  th, td {{ border: 1px solid #cbd5e1; padding: 8px 10px; text-align: left; }}
  th {{ background: #1e293b; color: #f8fafc; }}
  tr:nth-child(even) {{ background: #f8fafc; }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 10px; font-size: 12px; font-weight: 600; }}
  .badge.pass {{ background: #dcfce7; color: #166534; }}
  .badge.fail {{ background: #fee2e2; color: #991b1b; }}
  .badge.neutral {{ background: #e2e8f0; color: #334155; }}
  h2 {{ margin-top: 28px; font-size: 17px; }}
  details {{ background: #fff; border: 1px solid #cbd5e1; border-radius: 6px; padding: 8px 12px; margin-bottom: 8px; }}
  summary {{ cursor: pointer; font-weight: 600; font-size: 13px; }}
  pre {{ background: #0f172a; color: #e2e8f0; padding: 12px; border-radius: 6px; overflow-x: auto; font-size: 12px; }}
</style>
</head>
<body>
  <h1>iperf3 双端打流测试汇总报告</h1>
  <div class="meta">导出时间：{html.escape(now_str)} ｜ 导出主机：{html.escape(device_label or '本机')} ｜ 测试条数：{len(items)}</div>
  <table>
    <thead>
      <tr>
        <th>#</th><th>开始时间</th><th>测试场景</th><th>角色</th><th>链路/网口</th>
        <th>协议/方向</th><th>平均吞吐</th><th>重传</th><th>丢包率</th><th>抖动</th>
        <th>PPS</th><th>参考阈值</th><th>参考判定</th>
      </tr>
    </thead>
    <tbody>
      {''.join(rows_html)}
    </tbody>
  </table>
  <h2>原始 iperf3 输出留痕</h2>
  {''.join(details_html)}
</body>
</html>
"""
    Path(target).write_text(doc, encoding="utf-8")


# 兼容旧函数名
def export_result(data: Dict[str, Any], target: str) -> None:
    Path(target).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
