# Fast ROS 2 Launch

[中文首页](README.md) · [Windows x64 ZIP](https://github.com/AmpereJ/fast-ros2-launch/releases/download/v2.4.0/fast-ros2-launch-v2.4.0-windows-x64.zip) · [Linux source with web assets](https://github.com/AmpereJ/fast-ros2-launch/releases/download/v2.4.0/fast-ros2-launch-v2.4.0-linux.tar.gz) · [Releases and checksums](https://github.com/AmpereJ/fast-ros2-launch/releases)

Run your ROS 2 workspace on Linux and debug it from a Windows or Linux PC over SSH. The PC needs OpenSSH and a browser. ROS 2, the build tools and your project dependencies stay on the Linux host.

![Remote Gazebo launch, live LaserScan data, topic endpoints and an SSH terminal](assets/remote-demo.gif)

The recording shows a Windows client connected to a ROS 2 Jazzy simulation on Linux. The app uses Chinese labels. The steps below include the labels you will see.

## Connect to a Linux workspace

1. **Check SSH first.** Run `ssh robot@linux-host` with your own target. Verify the host fingerprint and set up non-interactive login with a key or agent. Use an SSH config alias for a custom port or jump host. On Windows, the client prefers Git for Windows OpenSSH when available.
2. **Start the client.** On Windows, extract the ZIP and run `Fast-ROS2-Launch.exe`. On Linux, run the commands below from the extracted project root with Python 3.10 or newer.
3. **Choose lightweight SSH** (轻量 SSH). Enter the SSH target and a trusted workspace such as `~/ros2_ws`. Enable automatic monitoring (自动连接 ROS 监控) and click 连接或恢复会话. The host needs Python 3.10+, a writable temporary directory and the ROS dependencies for the tasks you run.
4. **Inspect a topic.** Under 信息流, select a topic to see publishers, subscribers, QoS and incoming data. Choose `/scan` for a live plot when your simulator or sensor publishes `sensor_msgs/msg/LaserScan`.

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[remote]'
.venv/bin/python scripts/prepare-remote.py
.venv/bin/fast-ros2-remote
```

The preparation script checks the bundled web assets and downloads any missing or outdated files. Windows supports remote workspaces only.

### Try it without a robot

On a host with ROS 2 Jazzy and `demo_nodes_cpp`, open the built-in terminal (终端) and run the following commands.

```bash
source /opt/ros/jazzy/setup.bash
ROS_DOMAIN_ID=0 ros2 run demo_nodes_cpp talker
```

Hide the terminal, set the monitor domain to `0` while no launch task is running, click 连接 and select `/chatter`. You should see a counter in the incoming messages. Return to the terminal and press `Ctrl+C` to stop the publisher.

## Choose a mode

| Mode | When to use it | What happens on disconnect |
| --- | --- | --- |
| Lightweight SSH · 轻量 SSH | A headless Linux host. The client sends a temporary Python helper per session. | The helper requests shutdown of tasks started by this workspace session. |
| Managed SSH · 托管 SSH | A frequent target with a systemd user manager. Install the on-demand helper under 远端服务. | Same task behavior as lightweight mode. Reconnection can restore monitoring without replaying commands. |
| Full desktop · 完整桌面 | Native rqt, RViz2 or Gazebo windows. Install the Linux launcher and [display dependencies](docs/REMOTE.md#完整桌面主机) on the target. | The desktop stays available for reconnection. Stop tasks and close the remote window to release it. |

Only open trusted workspaces. Launch descriptions, environment setup and builds can execute code with your account permissions. Always stop tasks and verify the robot state before disconnecting.

## Develop locally on Linux

For the native PyQt6 GUI, use a Linux host with ROS 2. The tested setup is Ubuntu 24.04 with Jazzy. From the project root run the following commands.

```bash
sudo apt install python3-venv libxcb-cursor0
python3 -m venv .venv
.venv/bin/pip install -e '.[gui]'
.venv/bin/python scripts/prepare-remote.py
.venv/bin/fast-ros2-launch
```

Click ＋ 添加 to open a workspace. Select a package and a launch file, review the arguments and click 启动. Use `Ctrl+M` for topic monitoring and `Ctrl+B` for the editor and colcon builds. Multiple steps can be saved in a [launch protocol](docs/PROTOCOL.md) with readiness checks and reverse-order shutdown.

[Local GUI guide](docs/LOCAL.md) · [Remote setup](docs/REMOTE.md) · [Report a problem](https://github.com/AmpereJ/fast-ros2-launch/issues/new/choose) · [MIT license](LICENSE)
