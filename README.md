# Fast ROS 2 Launch

**在 Windows 上通过 SSH 调试 Linux 上的 ROS 2，或直接在 Linux 桌面管理本地工程。**

Launch and debug ROS 2 on Linux from a Windows or Linux PC over SSH. The remote client needs no local ROS installation. [English quick start →](README.en.md)

[![CI](https://github.com/AmpereJ/fast-ros2-launch/actions/workflows/ci.yml/badge.svg)](https://github.com/AmpereJ/fast-ros2-launch/actions/workflows/ci.yml)
[![MIT License](https://img.shields.io/badge/license-MIT-27ae84)](LICENSE)
[![ROS 2 Jazzy](https://img.shields.io/badge/ROS%202-Jazzy-22314E)](https://docs.ros.org/en/jazzy/)

**[下载 Windows x64](https://github.com/AmpereJ/fast-ros2-launch/releases/download/v2.4.0/fast-ros2-launch-v2.4.0-windows-x64.zip)** · **[下载 Linux 源码与前端资源](https://github.com/AmpereJ/fast-ros2-launch/releases/download/v2.4.0/fast-ros2-launch-v2.4.0-linux.tar.gz)** · [全部版本与校验文件](https://github.com/AmpereJ/fast-ros2-launch/releases) · [SSH 配置](docs/REMOTE.md)

![Windows 经 SSH 启动 Linux 上的 Gazebo 仿真，查看 /scan 发布与订阅节点、激光点图，并在终端列出话题](assets/remote-demo.gif)

*实录 · Windows → SSH → Ubuntu 24.04 / ROS 2 Jazzy。演示中选中 `/scan`，就能看到谁在发布、谁在订阅，以及激光实际扫到了什么。*

## 先选一种用法

| 你的场景 | 从这里开始 | 需要准备什么 |
| --- | --- | --- |
| 用 Windows 调试 Linux 主机 | 解压 ZIP，运行 `Fast-ROS2-Launch.exe`，选择「轻量 SSH」 | 本机 OpenSSH，远端 Python 3.10+ 和 ROS 2 工程 |
| 用 Linux 调试另一台 Linux | 运行 `fast-ros2-remote`，或点击桌面工具栏的 SSH | [远程客户端安装步骤](docs/REMOTE.md) |
| 在 Linux 本机开发 | 运行 `fast-ros2-launch`，添加工作区 | [本地 GUI 安装与快捷键](docs/LOCAL.md) |
| 在远端用 rqt、RViz2、Gazebo 窗口 | 选择「完整桌面」 | [远端启动器和图形依赖](docs/REMOTE.md#完整桌面主机) |

**首次连接建议先试轻量 SSH。** 无需在远端安装启动器或常驻服务。经常使用同一台机器时，可在「远端服务」安装用户级脚本，改用「托管 SSH」按需启动。Windows 版仅提供远程功能。

## 第一次看到实时数据

1. 在主控电脑运行 `ssh robot@linux-host`，把示例换成自己的登录名和主机。核对主机指纹，再用密钥或 SSH 代理配置免交互登录。自定义端口和跳板机可用 SSH 配置别名。
2. 打开客户端，填入同一个 SSH 目标，选择「轻量 SSH」。填写可信工作区路径，例如 `~/ros2_ws`，勾选「自动连接 ROS 监控」并连接。
3. 在「信息流」选择正在发布的话题。有激光雷达或仿真时可以试 `/scan`。监控会显示端点、QoS、接收频率和消息预览。

<details>
<summary>手边没有机器人？用 ROS 2 自带的 Talker 测试</summary>

在远端已有 ROS 2 Jazzy 和 `demo_nodes_cpp` 的情况下，通过内置终端运行以下命令。

```bash
source /opt/ros/jazzy/setup.bash
ROS_DOMAIN_ID=0 ros2 run demo_nodes_cpp talker
```

收起终端，在空闲工作区的「信息流」中填入域 `0`，点击「连接」，选择 `/chatter`。收到递增的 `Hello World` 消息后，回到终端按 `Ctrl+C` 停止。若列表为空，请检查域、发现范围和消息包。

</details>

## 从启动到调参

| 操作 | 能做什么 |
| --- | --- |
| 启动多个节点 | 扫描包、launch 文件和可执行程序。用 [启动协议](docs/PROTOCOL.md) 保存启动顺序、参数和就绪条件，停止时逆序收尾。 |
| 查话题和服务 | 查看发布者与订阅者、客户端与服务端。图显示发现的端点，采样显示实际收到的消息。 |
| 改参数与构建 | 打开 YAML、Python 或 C++ 文件，保存前检查外部修改，按包运行 `colcon build`。已运行的节点可能需要重启。 |
| 管理远端主机 | 打开 SSH 终端和文件浏览器，查看负载、内存与磁盘。可恢复连接和监控，不自动重放任务。 |

> **使用前请确认工程可信。** 加载 Python launch、环境脚本及构建工程都可能执行代码。轻量和托管模式断线后会请求停止本次任务，完整桌面保留会话。操作真实设备时请先停止并确认状态。

<details>
<summary>查看 Linux 桌面版、rqt 和编辑器截图</summary>

![Linux 桌面中的 ROS 2 话题图](docs/screenshots/v2.2.0-graph.png)

[原生工具与仿真截图](docs/screenshots/v2.2.0-ackman) · [服务端点](docs/screenshots/v2.2.0-ackman/services.png) · [编辑与构建](docs/screenshots/v2.2.0-editor.png) · [完整图库与操作说明](docs/LOCAL.md#界面预览)

</details>

## 文档和反馈

[本地操作](docs/LOCAL.md) · [远程与部署](docs/REMOTE.md) · [启动协议](docs/PROTOCOL.md) · [架构](docs/ARCHITECTURE.md) · [开发与贡献](CONTRIBUTING.md) · [MIT 许可](LICENSE)

遇到启动失败或话题不可见？欢迎[提交 Issue](https://github.com/AmpereJ/fast-ros2-launch/issues/new/choose)，附上主控与远端系统、ROS 2 发行版、连接模式和已脱敏的日志片段。

> 由GPT6.3与deepseek合作搭建，本人负责许愿和挑刺。
