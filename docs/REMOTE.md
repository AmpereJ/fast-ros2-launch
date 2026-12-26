# Windows / Linux SSH 调试

主控端用本机 OpenSSH 登录 Linux。桌面、工作区和主机工具均使用 SSH，各通道独立建立连接，主控机无需安装 ROS 2，不需要在两台机器之间开放 DDS 端口。软件沿用当前用户的 SSH 权限。只连接可信设备，只运行可信工作区、构建脚本、启动协议和模型。

## 选择模式

轻量 SSH 和托管 SSH 共用下表左列。偶尔使用或没有 systemd 时选择轻量。频繁连接时可选托管，安装后只需传送短转发脚本。两者连接后都显示目标机的一分钟平均负载、可用内存和主目录所在磁盘的剩余容量。

| 能力 | 轻量 SSH | 完整桌面 |
|---|---|---|
| 建议目标 | 无桌面设备、树莓派 | 安装启动器的 Linux 工作站 |
| 目标端资源 | 临时 Python 进程，监控按需另起 rclpy 探针 | 独立 X11、窗口管理器、Qt 和打开的工具 |
| 包、launch、节点 | 扫描，传 JSON 参数运行 | 原生浏览与参数表单 |
| 协议 | 勾选步骤、预设、变量、训练或测试、逆序停止，单任务 | 完整协议编排、保存、多工作区及进程面板 |
| 编辑、构建 | 编辑已有文件，保存或保存并构建，按包构建，手动重扫 | 完整编辑与构建工具 |
| 信息流 | 话题、服务、端点、QoS、采样速率、消息预览、激光平面图 | 原生信息流图、监控、rqt 插件与 RViz2 |
| 断开页面 | 收到 SSH EOF 后请求停止本会话任务 | 保留会话，可恢复 |
| 实际计算位置 | 设备执行编译和节点，主控绘制界面 | Linux 工作站执行和渲染 |

SSH 传命令不会使另一台机器上的 rqt 或 RViz2 自动加入设备的 ROS 图。在没有图形环境的设备上运行轻量模式时，可直接看话题、服务和 LaserScan。如要使用另一台工作站的原生可视化，需要另行打通那台机器和设备的 ROS 数据传输，并配置域、消息包和 TF。这里没有自动部署跨主机 DDS 桥。

## 主控端

1. 在终端用相同的 SSH 客户端登录目标，单独核对主机指纹，配置公钥、代理或已有网络身份。页面不收集密码。自定义端口、跳板机、密钥或 IPv6 地址通过 SSH config 别名指定。
2. Windows 双击 `Fast-ROS2-Launch.exe`。可选的同目录 `connection.json` 只预填连接框，格式为 `{"target":"robot@linux-host","root":"~/Codes/ROS/fast-ros2-launch"}`。优先使用 Program Files 下 Git for Windows 自带的 OpenSSH，再尝试系统 OpenSSH。部分系统 OpenSSH 9.5 在双向管道中会卡住，建议安装 Git for Windows。Windows 版只提供远程功能。
3. Linux 从本地应用工具栏点击 SSH 或按 Ctrl+Shift+R。仅作客户端也可执行以下命令。安装资源只需做一次。

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[remote]'
.venv/bin/python scripts/prepare-remote.py
.venv/bin/fast-ros2-remote --target robot@linux-host
```

也支持 `fast-ros2-launch --remote`。本机浏览器访问随机回环端口，链接含临时授权口令，请勿转发。需要手动打开时用 `--no-browser`。链接在页面初始化时清除，口令仅在当前标签页的 sessionStorage 中复用，刷新会重新建立连接。关闭最后一个页面后，空闲约两分钟退出。Windows 从源码打包时使用 Python 3.10+，在项目根目录运行以下命令。

```bat
python -m pip install "aiohttp>=3.12,<4" "pyinstaller>=6"
scripts\build-windows.cmd
```

客户端运行时只读本地资源。构建使用未修改的 [noVNC 1.7.0](https://registry.npmjs.org/@novnc/novnc/-/novnc-1.7.0.tgz)，原包含源码、MPL 2.0 和第三方许可，下载由 `scripts/prepare-remote.py` 校验。终端使用同样校验的 @xterm/xterm 5.5.0 和 @xterm/addon-fit 0.10.0，归档内附 MIT 许可。旧版本升级后请重新运行准备脚本。

## 主机工具和连接记忆

首次请先在本机验证 SSH 登录。主机工具只需填 SSH 目标，可在连接前或会话顶栏打开。要求 Linux 端有 /usr/bin/python3 和标准库。未安装 ROS 也可以管理文件、使用终端和检查服务。

- **远端服务**。确认目标后点击「安装并启用」，安装与此客户端配套的代理。之后选择「托管 SSH」。更新客户端后可点击「更新并启用」，再重新连接。面板显示包校验、自动启动和入口状态。停用会阻止新连接。卸载前请结束所有托管会话。服务异常时可以选择轻量 SSH。
- **文件浏览器**。按登录用户权限访问工作区以外的目录，可筛选文件、显示隐藏项、创建目录或选择当前工作区。每页 150 项。上传下载普通文件上限 8 MiB，同名上传拒绝覆盖。已有 UTF-8 文本上限 1 MiB。只允许保存本人拥有、可写、单硬链接且无特殊权限位的普通文件，拒绝文件符号链接和混合换行。保存前检查外部修改，保留 BOM、换行和普通权限位。原子替换可能改变组、ACL 及扩展属性，特殊文件请用终端处理。
- **SSH 终端**。通过远端 PTY 打开交互登录 shell，支持切换目录、Ctrl+C 和窗口尺寸变化。收起面板保留会话。退出用 exit 或「结束终端」。终端与 ROS 会话独立，按远端 shell 的历史策略处理命令，不会自动重放。
- **连接记忆**。每个主机保留一组配置，最多 20 个。设置主机、模式和可信工作区，可勾选「自动连接 ROS 监控」「断线重连」「启动时连接」后保存。最多一个启动目标。取消自动启动后点「保存当前」，或点「忘记」。显式 --target 跳过自动连接。Windows 的 connections.json 在 exe 旁，优先于旧 connection.json。Linux 默认为 ~/.config/fast_ros2_launch/connections.json，支持 XDG_CONFIG_HOME 或 FRL_CONFIG_DIR。请保护配置文件，只使用可信来源。连接记忆不写密码、私钥、终端内容或监控数据。
- **重连**。网络中断按 2、4、8、16 秒最多重试四次，稳定 15 秒后重置。修改连接表单可取消。手动断开、检测到主机验证或认证失败时不自动重试。轻量与托管连接重新扫描已保存的工作区并按配置恢复图监控，具体采样话题需重选。工作区编辑器有草稿时保留页面，请复制内容再退出。自动连接不会启动协议、训练或构建。扫描和监控可能加载工作区环境，请仅配置可信工程。

### 托管模式的生命周期

远端用户需要 systemd 用户管理器。确认安装后，代理写入 ~/.local/share/fast-ros2-launch/ssh，两个用户单元 frl-agent.socket 和 frl-agent@.service 位于 ~/.config/systemd/user。无需 sudo。用户管理器启动时监听私有 Unix 套接字 /run/user/UID/frl-agent/session（0600），每次连接独立启动代理，空闲时无常驻代理或额外 TCP 监听。用户管理器是否在系统开机、首次登录或登出后运行取决于系统的 linger 策略，本程序不会修改此策略。可用以下命令检查。

```bash
systemctl --user is-enabled frl-agent.socket
systemctl --user is-active frl-agent.socket
loginctl show-user "$USER" -p Linger
```

托管服务继承用户管理器的环境，可能与登录 shell 不同。工程依赖应写入协议的环境设置。主控每 15 秒发送心跳，代理循环超过 90 秒无请求时尝试退出。回传仅在已连接时进行，没有离线日志同步或反向连接。

## 无桌面设备

需 SSH 登录、Python 3.10+ 标准库和可写临时目录。轻量模式每次连接发送压缩 Python 源码，在临时目录展开，正常退出时删除。没有常驻服务。构建、运行或监控按需使用目标端已有的 colcon、ROS 2、消息包和工作区依赖。图探针调用 /usr/bin/python3。编译和训练仍消耗设备内存，建议选择具体包并关闭不需要的协议步骤。

- 先填远端工作区，如 `~/ros2_ws`。按 Enter 扫描。确认已勾选的步骤，特别是训练、硬件控制及外部文件写入。无显示环境时请取消 Gazebo GUI 等图形步骤。可切换预设，打开变量面板调整传参。运行修改只对本次生效。直接启动对象时 JSON 传 launch 参数或节点 ROS 参数，如 `{"use_sim_time":true}`。
- 编辑区只打开工作区内已有的普通 UTF-8 文件，限制 1 MiB，跳过隐藏目录、符号链接与构建产物。修改协议后重扫。保存时检查外部修改。构建采用协议对应的工作区或当前根目录。若目录包含多个工程，建议直接选择 colcon 根目录。
- 启动后在信息流面板点击连接。自动跟随当前协议环境；独立监控时可指定域。每秒更新图数据，每次仅采样一个话题。大于 16 KiB 的消息只统计速率。LaserScan 最多显示 720 个采样点，每圈一米，按传感器自身坐标绘制。已开启监控时，重新扫描会恢复监控，启动协议会跟随实际运行环境。
- 先点停止，确认日志和设备状态再断开。网络异常可能延迟 SSH EOF，断线清理不提供急停保证。真实执行器应独立设置看门狗、限位及安全停机。长期无人值守训练请用完整桌面并确保登录会话持久化。

## 完整桌面主机

在 Linux 目标机上按 README 安装本地 GUI 和所需 ROS 工具，保留根目录 .venv。Ubuntu 24.04 可按下列方式补全显示组件。

```bash
sudo apt install tigervnc-standalone-server tigervnc-common openbox xauth x11-utils dbus-daemon
```

无 sudo 的 Ubuntu 24.04 amd64 桌面环境也可以把下列软件包解包到项目内，系统需已有 X11 基础库、dbus-run-session、xauth、xdpyinfo 与 xkbcomp。

```bash
mkdir -p .venv/remote/packages
(
  cd .venv/remote/packages
  apt-get download tigervnc-standalone-server tigervnc-common openbox libobt2v5 libobrender32v5 libimlib2t64 libid3tag0
  for pkg in ./*.deb; do dpkg-deb -x "$pkg" ..; done
)
```

连接框填启动器目录，工作区在远端 GUI 中选择。启动时调用 `scripts/frl-session.py`。同账户共享一个独立的 1600 × 960 会话，与物理桌面分开。可用顶栏切换窗口、传递文本、全屏或按原始比例显示。使用专用 Xauthority，VNC 只在私有目录使用 0600 的 Unix 套接字，禁用 TCP 监听。默认日志在 `~/.cache/fast_ros2_launch/ssh/session.log` 和上级的 `launch.log`。若出现空白窗口请检查 OpenGL、ROS 插件和图形依赖。虚拟显示可能采用软件渲染。

断开只结束 SSH 通道。退出时应在远端停止任务并关闭主窗口，显示进程随之回收。系统重启或注销时终止用户进程的策略可能使会话消失。本地和远端界面共用目标账户的工作区列表及工程文件，避免同时编辑。
