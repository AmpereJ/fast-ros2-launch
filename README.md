# fast-ros2-launch

[![CI](https://github.com/AmpereJ/fast-ros2-launch/actions/workflows/ci.yml/badge.svg)](https://github.com/AmpereJ/fast-ros2-launch/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)
[![ROS 2](https://img.shields.io/badge/ROS%202-Jazzy-22314E.svg)](https://docs.ros.org/en/jazzy/)

> ROS 2 工作区「启动控制中心」：扫描包 → 浏览 launch/可执行 → 参数表单 → 一键启动 → 进程管理。
> PyQt6 桌面应用，core/gui 分层，可单测，可扩展。由GPT6.3与deepseek合作搭建，本人负责许愿和挑刺。
>
> *A PyQt6 desktop control center for ROS 2 workspaces: scan packages, browse launch files and
> executables, fill in launch arguments, start/stop processes, and orchestrate multi-step stacks
> with a JSON launch protocol (`fast_ros2_launch.json`). Ships native rqt/RViz2 tabs, topic/service
> monitoring and an in-app editor.*

![界面预览](docs/screenshots/v2.2.0-graph.png)

## 远程调试（v2.4.0）

Windows 版双击 Fast-ROS2-Launch.exe，Linux 版点击工具栏 SSH。完整桌面保留原生工具并支持断线恢复。轻量 SSH 用主控浏览器显示话题、服务与激光数据，适合不装桌面的设备。两端均可保存主机、启动时连接并恢复监控。可选用户级托管服务按需启动。文件浏览器和交互终端可在连接页直接打开。详见 [安装、能力边界与操作说明](docs/REMOTE.md)。

## 本地 GUI 环境要求

| 项 | 要求 |
|---|---|
| 系统 | Linux（X11 优先；实测 Ubuntu 24.04） |
| ROS 2 | 实测 Jazzy；参数解析、环境快照与图探针依赖 `/opt/ros/<distro>/setup.bash` |
| Python | ≥ 3.10（实测 3.12） |
| Qt | PyQt6 ≥ 6.5（`pip install -e ".[gui]"`） |
| 系统库 | `libxcb-cursor0`（X11 下 Qt6 需要；无 sudo 时可本地解包兜底，见下） |

Linux 可同时使用本地 GUI 与远程客户端。Windows 提供远程客户端。

## 它解决什么

ROS 2 的启动命令（`ros2 run` / `ros2 launch`）本身简单，但工程一多：

- 记不住哪个包、哪个 launch 文件、要传哪些参数；
- 启动时参数的 `:=` 传值、引号、YAML 列表/布尔/数字的格式容易出错；
- 没有统一入口浏览、筛选、组织工作区里的所有可启动对象；
- 启动后的进程散落在不同终端，难以统一查看/停止。

## 功能（现状）

| 能力 | 状态 |
|---|---|
| 工作区管理（添加/持久化/多工作区） | ✅ v0.3.0 |
| 源码包 + 已安装包扫描（colcon isolated 与 merge 双布局） | ✅ |
| launch 文件 / 可执行文件发现（含 src/inst 徽标） | ✅ |
| **launch 参数表单**（子进程提取 name/default/description/choices，8 秒超时） | ✅ v0.2.0 core |
| **类型推断控件映射**（bool→开关、enum→下拉、int/float→步进、yaml→文本） | ✅ |
| 自由输入 `key:=value` 兜底 | ✅ |
| 一键启动（自动环境快照，无需手动 source） | ✅ |
| 运行面板（状态高亮/分级停止 SIGINT→TERM→KILL/退出码） | ✅ |
| 苹果风格亮/暗双主题 QSS（分组头/hairline/bezel/空状态） | ✅ v0.4.0 |
| .desktop 启动（应用菜单入口，仅指向发布版） | ✅ v0.4.0 |
| 内嵌运行日志（选中行实时输出、双击日志窗、ANSI 剥离） | ✅ v0.7.0 |
| **启动协议 `fast_ros2_launch.json`**（自动发现/加载、按序启动、逆序停止、就绪检查） | ✅ v2.0.0 |
| **协议编排 UI**（点击加入、拖拽排序、步骤参数/变量/环境编辑、预设、保存） | ✅ v2.0.0 |
| **完整作者能力**（空态新建、＋exec/＋write、ready 编辑、变量增删、协议属性；10 个工程协议） | ✅ v2.1.0 |
| installed launch 执行路径修复（统一绝对路径，GUI 选已安装 launch 也能起） | ✅ v2.1.0 |
| 运行模式（9 个学习工程一键切换仅仿真、训练、测试） | ✅ v2.2.0 |
| 原生可视化（6 个 rqt 插件、独立 RViz2） | ✅ v2.2.0 |
| 话题与服务（发布订阅、客户端与服务端、QoS、按需采样、消息预览、频率与流量） | ✅ v2.2.0 |
| 编辑与构建（工作区内 UTF-8 文件、保存冲突保护、colcon 构建与自动重扫） | ✅ v2.2.0 |
| 参数预设/记忆、收藏、最近启动 | 🔜 P1（协议内已有 presets） |
| SSH 完整桌面与轻量调试 | ✅ v2.3.0 |
| 托管 SSH、自动重连、遥测、文件浏览与终端 | ✅ v2.4.0 |
| Docker 面板 / 生成 launch | 🔜 P2 |

## 快速开始

```bash
# 1) 虚拟环境
python3 -m venv .venv
.venv/bin/pip install -e ".[gui,dev]"
.venv/bin/python scripts/prepare-remote.py  # SSH 客户端资源，本地使用可跳过

# 2) 启动（GUI）
.venv/bin/fast-ros2-launch
# 或
.venv/bin/python -m fast_ros2_launch.app
```

先装系统库（Ubuntu，X11 下 Qt6 需要）：

```bash
sudo apt install python3-venv libxcb-cursor0
```

> ⚠️ 若缺系统级 `libxcb-cursor0`（无 sudo）：可用 `apt download libxcb-cursor0` 把 deb 解包到
> `.venv/qt-deps/extracted/`，`scripts/fast-ros2-launch.sh` 启动前 export `LD_LIBRARY_PATH`，
> `app.py` 另有 re-exec 自愈。**`.venv` 不入库**。

装桌面启动器（应用菜单 + 桌面图标，可选）：`bash scripts/install_launcher.sh`（卸载加 `--uninstall`）。
入口包装器会自动 source ROS 环境，**无需手动 source** 即可解析 launch 参数。

首次使用：「＋ 添加」选择工作区根目录（含 `src/` 与 `install/`）→ 自动扫描 →
左侧选包 → 中间选 launch/可执行 → 右侧填参数 → 点「启动」。
单击 launch 会在独立进程中加载描述。双击在成功解析后启动，解析失败或超时需自行确认后手动启动。
**只打开可信工程**。Python launch 的模块和描述工厂会运行代码，环境脚本与构建脚本也能执行工程代码。进程隔离只用于故障恢复。

### 开发工作流（v2.2.0）

1. 在主窗按 `Ctrl+F` 搜索，选中源码包或 launch。多根工程先选目标子工作区中的包。
2. 按 `Ctrl+B` 打开「编辑与构建」。已选源码 launch 会直接打开。用 `Ctrl+O` 另选 YAML、Python、C++ 等文本，用 `Ctrl+F` 查找、回车跳到下一处，`Ctrl+S` 保存。文件发生外部修改时会拒绝覆盖。
3. 核对顶部构建目录，选择整个工作区或「至某包（含依赖）」，按 `Ctrl+Enter` 保存并构建。可查看日志或取消构建，成功自动重扫。可用 `F5` 手动刷新。已运行的节点需按需重启才能加载改动。
4. 按 `Ctrl+M` 打开「话题采样」，以话题、消息类型或节点名筛选。选中一行可看发布节点 → 话题 → 订阅节点和 QoS。点击「开始采样」看实际收到的消息、Hz、字节速率。切换话题停止原采样，关窗释放探针。
5. 协议启动时监控会切到本次运行的域，含自动分配的 ROS_DOMAIN_ID。停止后仍可观察该域，点「重新连接」回到当前上下文。底部进程和输出可拖动分隔条调整，点「清除已结束」批量收起历史。

6. 按 `Ctrl+G` 查看原生 `rqt_graph`。需要查服务时，在 `Ctrl+M` 窗口左上角切换到「服务」，输入节点名。例如筛选 `sac_agent`，点击 `/step_comm` 可见客户端与服务端。服务视图只读，不发送请求。
7. 从「ROS 工具」打开实时曲线、日志筛选、节点参数、话题浏览、图像预览和 RViz2。工具继承协议环境。协议启动后，已打开的图和采样窗口自动重连。其他页保留当前操作，点「重连当前域」切换。
8. 在「启动协议」页顶部选择仅仿真、训练或测试。测试模式自动定位会话和回合。修改参数后直接启动即可，点击「保存协议」才写入文件。训练会在目标工程指定的目录生成模型和日志，请先核对输出路径。

[浏览 14 张界面截图](docs/screenshots/v2.2.0-ackman/index.html)

**原生工具依赖**   X11 下通过系统 Python 和 Qt5 运行 `rqt_graph`、`rqt_plot`、`rqt_console`、`rqt_reconfigure`、`rqt_topic`、`rqt_image_view`，以原生窗口嵌入页签。可切换为独立窗口。其他显示后端走独立窗口，RViz2 一律独立。需本机已安装对应插件或命令，工具页显示启动失败原因。关闭工具页会结束该页启动的进程。

**范围**   监控依赖宿主 `/usr/bin/python3` 的 Jazzy、rclpy、rosidl_runtime_py 和相应消息包。图表示发现的端点，实际收包以采样为准。Best Effort 采样可能漏帧，超过 16 KiB 的消息只统计速率与计数。编辑器面向已有的单个 UTF-8 普通文件（≤1 MiB），跳过隐藏路径、链接和 build / install / log，保留 BOM、LF 或 CRLF 与权限位。构建需要 colcon 和含 src 的工作区。

### 启动协议（V2）

- 在 ROS 工程根或 colcon 工作区根放一份 `fast_ros2_launch.json`（规范见 [docs/PROTOCOL.md](docs/PROTOCOL.md)）。
- app 打开工作区 → 自动发现并加载协议（右侧「启动协议」tab）→ 点「▶ 启动全部」按协议顺序起栈；
  「■ 停止」/运行面板「全部停止」按启动逆序收尾。
- 没有现成协议时：选中 launch/可执行 → 中间「＋ 加入协议」→ 在「启动协议」tab 拖动排序、
  改参数/变量/环境 → 「保存协议」生成 `fast_ros2_launch.json`。
- 协议里的 `${...}` 变量、`auto`（空闲 ROS_DOMAIN_ID / run_id）、`ready` 就绪检查、
  `presets`（变量 + 步骤开关）见 [docs/PROTOCOL.md](docs/PROTOCOL.md)。
- 示例：把 `fast_ros2_launch.json` 放在 ROS 工程根目录或 colcon 工作区根，打开该工作区即自动发现。

## 测试

```bash
# 单测（含 GUI 逻辑；offscreen 无需显示器）。未加载 ROS 时 427 collected，423 passed / 4 skipped
(cd src && env -u PYTHONPATH QT_QPA_PLATFORM=offscreen ../.venv/bin/python -m pytest tests/ -q)

# 启用 Jazzy 的全套回归。禁用第三方 pytest 自动插件，避免本机 launch_testing 插件冲突
# 以下命令均从仓库根目录执行
(source /opt/ros/jazzy/setup.bash && cd src && PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 QT_QPA_PLATFORM=offscreen ../.venv/bin/python -m pytest tests/ -q)

# GUI 冒烟（offscreen）
QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/gui_smoke.py

# 代码规范（必须零问题）
.venv/bin/ruff check src/

# 端到端（会真的起停一个 talker；需 source ROS）
source /opt/ros/jazzy/setup.bash && QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/e2e_gui_launch.py
```

## 架构

```
src/fast_ros2_launch/
├── app.py            # 进程入口（库自愈 → QApplication → 主窗）
├── log.py            # 双通道日志（app.log + stderr）
├── core/             # 无 UI 依赖，可单测（禁 import PyQt6）
│   ├── atomic.py              # 共享原子保存
│   ├── development.py         # 小文件、构建范围、可取消的 colcon
│   ├── monitor.py             # 图探针的进程管理
│   ├── ros_tools.py           # 原生工具环境、命令与退出
│   ├── graph_probe.py         # ROS 系统 Python 图发现与按需采样
│   ├── workspace.py           # 包/launch/可执行扫描（双布局 + 排除 + build_type 推断）
│   ├── workspace_registry.py  # 工作区列表 I/O + 显示名去重
│   ├── launch_args.py         # LaunchArg、类型推断、argv/shell 双模式格式化
│   ├── launch_cmd.py          # ros2 launch / ros2 run 命令构造
│   ├── launch_parser.py       # 子进程加载受信任的 launch 描述
│   ├── env.py                 # 环境快照（bash source + JSON dump；distro 优先级）
│   ├── discovery.py           # 工作区根判定/发现
│   ├── proc.py                # 进程组启动/分级停止（stop_many 整批分阶段）/输出缓冲
│   ├── template.py            # 协议模板渲染 + auto 生成器
│   ├── protocol.py            # 启动协议模型/校验/发现/原子保存/变量求值
│   ├── planner.py             # 协议环境快照计划 + 步骤 argv/cwd/env/ready 计划
│   └── runner.py              # 协议会话：按序启动/就绪/监控/取消/逆序停止 + 事件
└── gui/              # PyQt6
    ├── dev_tools.py      # 会话与工具窗口协调
    ├── editor.py         # 编辑与构建
    ├── native_tools.py   # ROS 工具页签与窗口管理
    ├── rqt_host.py       # 由系统 Python 加载 rqt
    ├── monitor.py        # 话题采样与服务端点
    ├── protocol_widgets.py # 协议控件、变量校验、显示格式
    ├── themes.py         # 苹果风格亮/暗 QSS（token 驱动；current_tokens）
    ├── main_window.py    # 三栏主窗口 + 交互接线 + 协议自动加载/会话接线
    ├── workspace_tree.py # 包树渲染/过滤/空态（无业务状态）
    ├── arg_form.py       # 参数表单（类型→控件映射 + raw 切换）
    ├── run_panel.py      # 运行面板（状态轮询/停止/内嵌输出；全部停止 hook）
    ├── protocol_panel.py # 启动协议面板（序列/参数/环境 + 拖拽重排 + 保存）
    ├── protocol_worker.py# 协议会话 QThread（RunnerEvent → Qt 信号）
    └── workers.py        # QThread 封装（阻塞调用挪出 GUI 线程）
```

核心算法（参数解析与格式化、扫描排除、进程生命周期）全部有单元测试，
`core/` 不 import 任何 Qt 符号，未来可平移到 FastAPI + Web 形态（见 docs/EXTENSIONS.md）。

## 文档

| 想了解什么 | 看哪里 |
|---|---|
| 需求分级（P0/P1/P2）与验收标准 | [docs/REQUIREMENTS.md](docs/REQUIREMENTS.md) |
| 5 个参考工程蒸馏（必抄/必避） | [docs/REFERENCE_ANALYSIS.md](docs/REFERENCE_ANALYSIS.md) |
| 拓展弹药库（预设/组合/SSH/日志…） | [docs/EXTENSIONS.md](docs/EXTENSIONS.md) |
| 架构、数据流与移植指南 | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| **启动协议规范（v1.0）** | [docs/PROTOCOL.md](docs/PROTOCOL.md) |

## 界面预览

### v2.2 开发工具

![ackman-SAC 真实训练中的原生话题图](docs/screenshots/v2.2.0-ackman/rqt_graph.png)

![服务客户端与服务端](docs/screenshots/v2.2.0-ackman/services.png)

![话题、信息流与采样](docs/screenshots/v2.2.0-monitor.png)

![编辑与构建](docs/screenshots/v2.2.0-editor.png)

![紧凑窗口与运行面板](docs/screenshots/v2.2.0-small.png)

### 历史界面

![亮色主题](docs/screenshots/gui-light.png)

![暗色主题](docs/screenshots/gui-dark.png)

### V2 启动协议

![V2 亮色 · 启动协议](docs/screenshots/v2.0.0-light-protocol.png)

![V2 暗色 · 启动协议](docs/screenshots/v2.0.0-dark-protocol.png)

![V2 运行中 · 真实 ddpg 栈](docs/screenshots/v2.0.0-running.png)

### V2.1 协议作者能力与多工程

![V2.1 · 阿克曼小车协议（真实 X11）](docs/screenshots/v2.1.0-authoring.png)

![V2.1 · 阿克曼小车运行中（真实 X11）](docs/screenshots/v2.1.0-running.png)

> 旧 Foxy 容器使用隔离网络，宿主 Jazzy 的图工具无法发现它。

> 安装启动器（应用菜单 + 桌面图标）：`bash scripts/install_launcher.sh`（卸载加 `--uninstall`）。
> 桌面图标装在 XDG 桌面目录（本机 `~/桌面`），已自动 chmod +x 并标记 trusted，双击即可启动。
> 入口包装器会自动 source ROS 环境，**无需手动 source** 即可解析 launch 参数。

## 许可

[MIT](LICENSE)。本仓库不含第三方参考工程代码；`docs/REFERENCE_ANALYSIS.md` 里的设计参考
均为公开项目的思路总结，未拷贝其实现。

## 开发与质量

```bash
# 单测（GUI 逻辑用 offscreen，无显示器也能跑）
(cd src && env -u PYTHONPATH QT_QPA_PLATFORM=offscreen ../.venv/bin/python -m pytest tests/ -q)

# 代码规范（必须在零问题状态提交）
.venv/bin/ruff check src/

# GUI 冒烟 / 端到端（端到端会真的起停一个 talker）
QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/gui_smoke.py
source /opt/ros/jazzy/setup.bash && QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/e2e_gui_launch.py
```

- **架构与移植**：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)（分层、数据流、扩展点、怎么搬到别的项目）
- **测试与脚本不会碰你的真实配置**：它们把 `FRL_CONFIG_DIR` 指到临时目录

## 参与贡献

见 [CONTRIBUTING.md](CONTRIBUTING.md)。提 issue 时请带上 ROS 2 发行版、PyQt6 版本与
`~/.cache/fast_ros2_launch/{app,launch}.log` 的关键片段。
