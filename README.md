# iperf3 双端测试平台 (v2.0.0)

面向 **Windows** 与 **Jetson Linux（不分 Thor / AGX Orin / Orin NX / Orin Nano / Xavier NX，全系列与 Ubuntu 20.04 / 22.04 / 24.04 统一公用）** 的双端 `iperf3` 图形化打流测试软件。两端运行同一套上位机，**任意一端都可随时切换为客户端或服务端**，支持纯内网/网线静态 IP 直连（无需外网）。

## 核心特性

1. **双端角色自由切换**：主工作台与每个独立会话窗口顶部均提供一键【客户端模式】/【服务端模式】切换，且自动区分客户端与服务端合法参数（杜绝服务端非法传参如 `-s -u`）。
2. **本机全网口 IP 自动识别（`-B`）**：自动枚举 Windows / Jetson 全部网卡（以太网 / WiFi / USB 网卡）名称、IPv4 地址、UP/DOWN 状态与速率，服务端可指定监听网口，客户端也可指定出站发流网口。
3. **同网段自动发现并获取对端全部网口 IP**：
   - **零外网要求**：Windows 与 Jetson 只需处于同一网段（包括静态 IP 网线直连或同一路由器/热点）。
   - 点击 **“扫描同网段对端”**（UDP 定向多网口广播）或输入对端任意可达 IP 点击 **“拉取该IP全部网口”**（TCP 控制通道），客户端即可直接列出对端的全部网口 IP 下拉选择。
   - **可选双端一键联动**：客户端启动前可自动通知对端拉起对应网口/端口的 `iperf3 -s`；也支持点击 **“对端反测”** 一键互换客户端/服务端角色；若对端仅运行命令行 `iperf3 -s`，自动平滑回退纯标准模式。
4. **实时解析与零依赖速率曲线图**：默认启用 `--forceflush` 防输出缓冲，每秒实时绘制总吞吐 / 双向 TX & RX 吞吐曲线，准确解析 TCP 重传、UDP 丢包率、抖动（Jitter）与 PPS。
5. **预置测试场景、多开并发与批量队列**：
   - 预置服务端、WiFi（2.4G/5G 上下行、双向、64B 小包、UDP 极限）、以太网（千兆上下行、双向长跑、64B PPS、百兆回归）与漫游稳定性场景。
   - 支持多窗口并行打流（如有线 + WiFi 同时跑，服务端端口自动避让 5201/5202…）。
   - 支持批量顺序测试队列、持久化历史记录与一键导出 **HTML 汇总测试报告 / CSV / JSON**。
6. **全系列 Jetson 与 Linux 一包公用**：纯 Python `Architecture: all` 打包，**不区分 Thor / Orin / NX / Nano 机型、不绑定特定 JetPack/CUDA 版本**；代码层自动适配 `PySide6 / PyQt6 / PyQt5`、`Python 3.8 ~ 3.12` 及 `eth*/enP*/mgbe*/eqos*/wlan*/l4tbr*` 全系列网口命名，同一份 `.deb` 安装包在 JetPack 5 (Ubuntu 20.04)、JetPack 6 (Ubuntu 22.04)、JetPack 7 (Ubuntu 24.04) 及普通 Ubuntu 上均可直接安装。

## 安装与运行

### Jetson Linux / Ubuntu（推荐直接安装 `.deb` 包）

```bash
sudo apt update
sudo apt install ./dist/iperf3-test-platform_2.0.0_all.deb
iperf3-test-platform
```

或源码直接运行：

```bash
sudo apt install iperf3 python3-pyqt5   # 或 python3-pyqt6 / python3-pyside6
python3 main.py
```

### Windows

- 直接运行打包产物：`dist\Iperf3TestPlatform\Iperf3TestPlatform.exe`
- 或从源码运行：

```powershell
pip install -r requirements.txt
python main.py
```

> 请确保 `iperf3.exe` 位于系统 PATH、程序同目录，或在右上角“环境与联动设置”中手动指定路径。首次在 Windows 启动服务端或联动服务时，如系统防火墙弹窗，请勾选允许“专用网络”访问。

## 双端打包命令

- 构建 Jetson Linux `.deb` 安装包（Windows/Linux 均可直接运行）：
  ```powershell
  python scripts/build_deb.py
  ```
  或在 Ubuntu/Jetson 本机执行：
  ```bash
  bash scripts/build_deb.sh
  ```
- 构建 Windows 可执行包：
  ```powershell
  powershell -ExecutionPolicy Bypass -File scripts/build_windows.ps1
  ```

## 目录结构

```text
iperf3-deb/
  main.py                     # 跨 Qt 绑定入口
  app/
    qt_compat.py              # PySide6 / PyQt6 / PyQt5 兼容层
    models.py                 # 场景、实时采样、汇总与配置模型
    storage.py                # JSON 持久化与 HTML/CSV/JSON 报告导出
    network.py                # 跨平台全网口枚举、Ping/TCP 探测、端口检查
    peer.py                   # 纯局域网 UDP 发现与 TCP 双端联动控制服务
    iperf.py                  # 严格参数构造、实时输出解析与非阻塞 QProcess
    chart.py                  # 零依赖实时吞吐趋势折线图
    dialogs.py                # 场景编辑、环境设置与日志详情弹窗
    session_widget.py         # 双端通用会话面板与独立会话窗口
    ui.py                     # 主窗口（工作台/场景队列/多会话/历史报告）
  tests/
    test_platform.py          # 单元测试与真实 iperf3 端到端集成测试
  scripts/
    build_deb.py              # 跨平台构建标准 LF .deb 安装包
    build_deb.sh              # Linux 本机 dpkg-deb 打包脚本
    build_windows.ps1         # Windows PyInstaller 打包脚本
  packaging/debian/           # Debian 打包元数据与桌面入口
```
