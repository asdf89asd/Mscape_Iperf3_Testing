# iperf3 双端打流平台 (`iperf3-test-platform`) 变更记录

> 本文件随 `04_iperf3打流_deb` 独立项目保存，切换至 `04_iperf3打流_deb` 专属会话或独立 Git 仓库时可直接承接全部改动记录。

## v2.0.2 (2026-12-23)
- **太阳（浅色有光圈）↔ 月亮（暗灰无光圈）小图标主题切换钮**：顶部工具栏改用 `30×30` 圆形矢量 `QPainter` 太阳（带光圈）/ 弯月（无光圈）切换按钮；暗色系调优为柔和暗灰色阶（`#141821`/`#1c222e`）。
- 产物：`dist/iperf3-test-platform_2.0.2_all.deb`。

## v2.0.1 (2026-12-23)

> 注：本版本属于 MSCAPE 全套上位机统一浅/暗双主题同步升级（仍保留原生 Qt 桌面形态，未做 Web 化），后续打流业务迭代请在 `04_iperf3打流_deb` 独立会话/仓库中推进。

### 变更明细
1. **默认浅色主题 + 一键浅/暗切换（含实时吞吐曲线自适应）**
   - `app/models.py`：`AppSettings` 新增 `theme: str = "light"` 配置项并持久化至本地设置 JSON。
   - `app/ui.py`：新增 `build_theme_qss(dark: bool = False)` 与 `apply_theme(app, dark=False)`，顶部工具栏右侧新增「暗色模式 / 浅色模式」切换按钮，一键实时切换全窗口 QSS（浅色默认 `#f1f5f9`/`#ffffff` 高对比按钮边框）。
   - `app/chart.py`：`ThroughputChart` 新增 `set_dark()`，背景、网格线、坐标轴刻度、吞吐曲线与图例实时适配浅/暗双主题。
   - `app/session_widget.py` & `app/dialogs.py`：内嵌会话面板标题、KPI 卡片数值及设置弹窗检测提示全面适配浅/暗双主题。
2. **接入 MSCAPE 标准插件清单与打包升级**
   - `scripts/build_deb.py`、`packaging/debian/control`、`app/__init__.py` 升级至 `2.0.1`，新增 `/etc/mscape-tools.d/iperf3-test-platform.json`。
   - 9 项单元测试全部通过，产物：`dist/iperf3-test-platform_2.0.1_all.deb`。
