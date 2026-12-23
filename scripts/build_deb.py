"""跨平台构建标准 Debian (.deb) 安装包，无需宿主机安装 dpkg-deb。

修复要点：
1. 强制将 control / postinst / prerm / Python 源码 / 启动脚本转为 LF 换行，避免 Windows 下构建后在 Linux 报错。
2. 显式写入标准目录项与 root:root 属主、正确权限及 Installed-Size 字段。
"""
from __future__ import annotations

import io
import math
import tarfile
from pathlib import Path
from typing import List, Tuple

ROOT = Path(__file__).resolve().parents[1]
VERSION = "2.0.2"
OUT = ROOT / "dist"


def _to_lf(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n")


def _add_dir(tar: tarfile.TarFile, name: str, mode: int = 0o755) -> None:
    info = tarfile.TarInfo(name)
    info.type = tarfile.DIRTYPE
    info.mode = mode
    info.mtime = 0
    info.uid = 0
    info.gid = 0
    info.uname = "root"
    info.gname = "root"
    tar.addfile(info)


def _add_file(tar: tarfile.TarFile, name: str, data: bytes, mode: int = 0o644) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = mode
    info.mtime = 0
    info.uid = 0
    info.gid = 0
    info.uname = "root"
    info.gname = "root"
    tar.addfile(info, io.BytesIO(data))


def _make_tar_gz(dirs: List[str], files: List[Tuple[str, bytes, int]]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.GNU_FORMAT) as tar:
        _add_dir(tar, "./", 0o755)
        for d in dirs:
            _add_dir(tar, d, 0o755)
        for name, data, mode in files:
            _add_file(tar, name, data, mode)
    return buf.getvalue()


def _ar_member(name: str, data: bytes) -> bytes:
    # GNU ar 成员头：name(16) mtime(12) uid(6) gid(6) mode(8) size(10) magic(2) = 60 字节
    header = f"{name:<16}{0:<12}{0:<6}{0:<6}{0o100644:<8}{len(data):<10}`\n".encode("ascii")
    if len(header) != 60:
        raise RuntimeError("无效的 ar 文件头长度")
    return header + data + (b"\n" if len(data) % 2 else b"")


def main() -> None:
    OUT.mkdir(exist_ok=True)
    # 清理旧版本 .deb，避免 dist 中残留混淆文件
    for old_deb in OUT.glob("iperf3-test-platform_*.deb"):
        old_deb.unlink(missing_ok=True)

    desktop = _to_lf((ROOT / "packaging/debian/iperf3-test-platform.desktop").read_bytes())
    wrapper = b"#!/bin/sh\nexec python3 /opt/iperf3-test-platform/main.py \"$@\"\n"

    data_dirs = [
        "./etc/",
        "./etc/mscape-tools.d/",
        "./opt/",
        "./opt/iperf3-test-platform/",
        "./opt/iperf3-test-platform/app/",
        "./usr/",
        "./usr/bin/",
        "./usr/share/",
        "./usr/share/applications/",
    ]
    data_files: List[Tuple[str, bytes, int]] = []
    for file in [ROOT / "main.py", ROOT / "README.md", *sorted((ROOT / "app").glob("*.py"))]:
        rel = f"./opt/iperf3-test-platform/{'app/' if file.parent.name == 'app' else ''}{file.name}"
        data_files.append((rel, _to_lf(file.read_bytes()), 0o644))
    import json as _json
    manifest_bytes = (
        _json.dumps(
            {
                "schema_version": 1,
                "package_name": "iperf3-test-platform",
                "display_name": "iperf3 双端打流平台",
                "category": "网络测试",
                "description": "多网卡双端 iperf3 网络带宽压测与稳定性验证工具",
                "version": VERSION,
                "service_name": "",
                "web_port": None,
                "remote_install_dir": "/opt/iperf3-test-platform",
                "desktop_cmd": "/usr/bin/iperf3-test-platform",
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    ).encode("utf-8")
    data_files.append(("./etc/mscape-tools.d/iperf3-test-platform.json", manifest_bytes, 0o644))
    data_files.append(("./usr/bin/iperf3-test-platform", wrapper, 0o755))
    data_files.append(("./usr/share/applications/iperf3-test-platform.desktop", desktop, 0o644))

    installed_kb = max(1, math.ceil(sum(len(d) for _, d, _ in data_files) / 1024))

    control_raw = _to_lf((ROOT / "packaging/debian/control").read_bytes()).decode("utf-8").strip()
    if "Installed-Size:" not in control_raw:
        control_raw = control_raw + f"\nInstalled-Size: {installed_kb}\n"
    else:
        control_raw = control_raw + "\n"
    control = control_raw.encode("utf-8")
    postinst = _to_lf((ROOT / "packaging/debian/postinst").read_bytes())
    prerm = _to_lf((ROOT / "packaging/debian/prerm").read_bytes())

    control_tar = _make_tar_gz(
        [],
        [
            ("./control", control, 0o644),
            ("./postinst", postinst, 0o755),
            ("./prerm", prerm, 0o755),
        ],
    )
    data_tar = _make_tar_gz(data_dirs, data_files)

    deb = (
        b"!<arch>\n"
        + _ar_member("debian-binary", b"2.0\n")
        + _ar_member("control.tar.gz", control_tar)
        + _ar_member("data.tar.gz", data_tar)
    )
    target = OUT / f"iperf3-test-platform_{VERSION}_all.deb"
    target.write_bytes(deb)
    print(f"已生成 Debian 安装包：{target} ({len(deb)} 字节)")


if __name__ == "__main__":
    main()
