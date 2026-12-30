# Linux 桌面使用指南

[返回首页](../README.md) · [SSH 远程调试](REMOTE.md) · [启动协议](PROTOCOL.md) · [English](../README.en.md)

本地 GUI 使用 PyQt6。可以逐个运行 launch 或节点，也可以把多个步骤保存成启动协议，在同一窗口里查看日志、编辑参数和构建。

## 本地 GUI 环境要求

| 项 | 要求 |
|---|---|
| 系统 | Linux（X11 优先；实测 Ubuntu 24.04） |
| ROS 2 | 实测 Jazzy；参数解析、环境快照与图探针依赖 `/opt/ros/<distro>/setup.bash` |
| Python | ≥ 3.10（实测 3.12） |
| Qt | PyQt6 ≥ 6.5（`pip install -e ".[gui]"`） |
| 系统库 | `libxcb-cursor0`（X11 下 Qt6 需要；无 sudo 时可本地解包兜底，见下） |

## 快速开始

在 Ubuntu 上安装系统依赖，进入下载并解压的项目根目录，然后运行以下命令。建议使用已装有 ROS 2 Jazzy 的 Ubuntu 24.04。

```bash
sudo apt install python3-venv libxcb-cursor0
python3 -m venv .venv
.venv/bin/pip install -e ".[gui]"
.venv/bin/python scripts/prepare-remote.py  # 只做本地开发可跳过
.venv/bin/fast-ros2-launch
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

## 编辑、构建和监控

1. 在主窗按 `Ctrl+F` 搜索，选中源码包或 launch。多根工程先选目标子工作区中的包。
2. 按 `Ctrl+B` 打开「编辑与构建」。已选源码 launch 会直接打开。用 `Ctrl+O` 另选 YAML、Python、C++ 等文本，用 `Ctrl+F` 查找、回车跳到下一处，`Ctrl+S` 保存。文件发生外部修改时会拒绝覆盖。
3. 核对顶部构建目录，选择整个工作区或「至某包（含依赖）」，按 `Ctrl+Enter` 保存并构建。可查看日志或取消构建，成功自动重扫。可用 `F5` 手动刷新。已运行的节点需按需重启才能加载改动。
4. 按 `Ctrl+M` 打开「话题采样」，以话题、消息类型或节点名筛选。选中一行可看发布节点 → 话题 → 订阅节点和 QoS。点击「开始采样」看实际收到的消息、Hz、字节速率。切换话题停止原采样，关窗释放探针。
5. 协议启动时监控会切到本次运行的域，含自动分配的 ROS_DOMAIN_ID。停止后仍可观察该域，点「重新连接」回到当前上下文。底部进程和输出可拖动分隔条调整，点「清除已结束」批量收起历史。
6. 按 `Ctrl+G` 查看原生 `rqt_graph`。需要查服务时，在 `Ctrl+M` 窗口左上角切换到「服务」，输入节点名。例如筛选 `sac_agent`，点击 `/step_comm` 可见客户端与服务端。服务视图只读，不发送请求。
7. 从「ROS 工具」打开实时曲线、日志筛选、节点参数、话题浏览、图像预览和 RViz2。工具继承协议环境。协议启动后，已打开的图和采样窗口自动重连。其他页保留当前操作，点「重连当前域」切换。
8. 若协议配置了训练和测试步骤，在「启动协议」页顶部选择仅仿真、训练或测试。测试模式自动定位会话和回合。修改参数后直接启动即可，点击「保存协议」才写入文件。训练会在目标工程指定的目录生成模型和日志，请先核对输出路径。

[浏览 14 张界面截图](screenshots/v2.2.0-ackman)

**原生工具依赖**   X11 下通过系统 Python 和 Qt5 运行 `rqt_graph`、`rqt_plot`、`rqt_console`、`rqt_reconfigure`、`rqt_topic`、`rqt_image_view`，以原生窗口嵌入页签。可切换为独立窗口。其他显示后端走独立窗口，RViz2 一律独立。需本机已安装对应插件或命令，工具页显示启动失败原因。关闭工具页会结束该页启动的进程。

**范围**   监控依赖宿主 `/usr/bin/python3` 的 Jazzy、rclpy、rosidl_runtime_py 和相应消息包。图表示发现的端点，实际收包以采样为准。Best Effort 采样可能漏帧，超过 16 KiB 的消息只统计速率与计数。编辑器面向已有的单个 UTF-8 普通文件（≤1 MiB），跳过隐藏路径、链接和 build / install / log，保留 BOM、LF 或 CRLF 与权限位。构建需要 colcon 和含 src 的工作区。

## 启动协议

- 在 ROS 工程根或 colcon 工作区根放一份 `fast_ros2_launch.json`（规范见 [PROTOCOL.md](PROTOCOL.md)）。
- app 打开工作区 → 自动发现并加载协议（右侧「启动协议」tab）→ 点「▶ 启动全部」按协议顺序起栈；
  「■ 停止」/运行面板「全部停止」按启动逆序收尾。
- 没有现成协议时：选中 launch/可执行 → 中间「＋ 加入协议」→ 在「启动协议」tab 拖动排序、
  改参数/变量/环境 → 「保存协议」生成 `fast_ros2_launch.json`。
- 协议里的 `${...}` 变量、`auto`（空闲 ROS_DOMAIN_ID / run_id）、`ready` 就绪检查、
  `presets`（变量 + 步骤开关）见 [PROTOCOL.md](PROTOCOL.md)。
- 示例：把 `fast_ros2_launch.json` 放在 ROS 工程根目录或 colcon 工作区根，打开该工作区即自动发现。

## 界面预览

### v2.2 开发工具

![话题图](screenshots/v2.2.0-graph.png)

![ackman-SAC 真实训练中的原生话题图](screenshots/v2.2.0-ackman/rqt_graph.png)

![服务客户端与服务端](screenshots/v2.2.0-ackman/services.png)

![话题、信息流与采样](screenshots/v2.2.0-monitor.png)

![编辑与构建](screenshots/v2.2.0-editor.png)

![紧凑窗口与运行面板](screenshots/v2.2.0-small.png)

### 历史界面

![亮色主题](screenshots/gui-light.png)

![暗色主题](screenshots/gui-dark.png)

### V2 启动协议

![V2 亮色 · 启动协议](screenshots/v2.0.0-light-protocol.png)

![V2 暗色 · 启动协议](screenshots/v2.0.0-dark-protocol.png)

![V2 运行中 · 真实 ddpg 栈](screenshots/v2.0.0-running.png)

### V2.1 协议作者能力与多工程

![V2.1 · 阿克曼小车协议（真实 X11）](screenshots/v2.1.0-authoring.png)

![V2.1 · 阿克曼小车运行中（真实 X11）](screenshots/v2.1.0-running.png)

> 旧 Foxy 容器使用隔离网络，宿主 Jazzy 的图工具无法发现它。

## 开发者检查

在仓库根目录运行。先用 `.venv/bin/pip install -e ".[gui,dev]"` 安装开发依赖。

```bash
# 单测（含 GUI 逻辑；offscreen 无需显示器），无 ROS 时部分测试跳过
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

## 更多资料

- [系统架构与数据流](ARCHITECTURE.md)
- [需求和验收标准](REQUIREMENTS.md)
- [设计参考](REFERENCE_ANALYSIS.md)
- [功能规划](EXTENSIONS.md)
- [参与贡献](../CONTRIBUTING.md)
