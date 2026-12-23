#!/usr/bin/env bash
# fast-ros2-launch GUI 启动包装器（发布版唯一 GUI 入口的 shell 层）。
#
# 职责（运行环境/配置目录约定）：exec Python 之前备齐环境——
#   1) export LD_LIBRARY_PATH 含本地解包 libxcb-cursor0（运行时改 os.environ 无效）；
#   2) source ROS setup.bash，使 GUI 进程内可 import launch/launch_ros/rclpy。
# 第 4 轮：全程落盘 ~/.cache/fast_ros2_launch/launch.log，任何双击都留证据；
#   不用 set -e（ROS setup.bash 在 set -e 下易因非零返回静默退出）。
# .desktop 的 Exec 指向本脚本。

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJ="$(cd "$SCRIPT_DIR/.." && pwd)"

LOG_DIR="${XDG_CACHE_HOME:-$HOME/.cache}/fast_ros2_launch"
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/launch.log"
# 全程追加落盘（含 stderr），便于排查桌面双击
exec >>"$LOG" 2>&1
echo "==== $(date '+%F %T') wrapper 启动 pid=$$ DISPLAY=${DISPLAY:-<unset>} ===="

VENV_PY="$PROJ/.venv/bin/python"
if [[ ! -x "$VENV_PY" ]]; then
  echo "错误：虚拟环境不存在：$VENV_PY"
  exit 1
fi

# 1) Qt 系统库
QT_DEPS="$PROJ/.venv/qt-deps/extracted/usr/lib/x86_64-linux-gnu"
if [[ -d "$QT_DEPS" ]]; then
  export LD_LIBRARY_PATH="$QT_DEPS${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
  echo "qt-deps 已前置：$QT_DEPS"
fi

# 2) ROS 环境（set -u 兼容 setup.bash 未绑定变量；不用 set -e）
ros_setup=""
if [[ -n "${ROS_DISTRO:-}" && -f "/opt/ros/$ROS_DISTRO/setup.bash" ]]; then
  ros_setup="/opt/ros/$ROS_DISTRO/setup.bash"
elif [[ -d /opt/ros ]]; then
  for d in $(ls -1 /opt/ros 2>/dev/null | sort -r); do
    if [[ -f "/opt/ros/$d/setup.bash" ]]; then ros_setup="/opt/ros/$d/setup.bash"; break; fi
  done
fi
if [[ -n "$ros_setup" ]]; then
  echo "source ROS：$ros_setup"
  set +u
  # shellcheck disable=SC1090
  source "$ros_setup"
  set -u
else
  echo "警告：未找到 ROS setup.bash（参数解析可能受限）"
fi

echo "exec：$VENV_PY -m fast_ros2_launch.app"
exec "$VENV_PY" -m fast_ros2_launch.app "$@"