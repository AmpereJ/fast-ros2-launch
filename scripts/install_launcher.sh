#!/usr/bin/env bash
# 安装/卸载 fast-ros2-launch 的 .desktop 启动器。
#
# 用法:
#   bash scripts/install_launcher.sh             # 安装（应用菜单 + 桌面）
#   bash scripts/install_launcher.sh --uninstall  # 卸载
#
# 设计要点（配置目录约定）:
# - Exec 指向 shell 包装器 scripts/fast-ros2-launch.sh（先 export LD_LIBRARY_PATH
#   再 exec python，修复 xcb-cursor 加载；app.py 另有 re-exec 自愈兜底）。
# - 同时装到 ~/.local/share/applications（应用菜单）与 ~/Desktop（桌面双击）。
# - 桌面副本 chmod +x 并 gio set metadata::trusted true，否则 GNOME 拒绝双击启动。
# - 不指向任何实验目录；入口唯一。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT="$(cd "$SCRIPT_DIR/.." && pwd)"
WRAPPER="$PROJECT/scripts/fast-ros2-launch.sh"

APP_DIRS="$HOME/.local/share/applications"
ICON_DIR="$HOME/.local/share/icons/hicolor/scalable/apps"
DESKTOP_NAME="fast-ros2-launch.desktop"
APP_DESKTOP="$APP_DIRS/$DESKTOP_NAME"
# 真实桌面目录按 XDG 解析（本机为 ~/桌面，非 ~/Desktop）
if command -v xdg-user-dir >/dev/null; then
  DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"
else
  DESKTOP_DIR="$HOME/Desktop"
fi
DESKTOP_COPY="$DESKTOP_DIR/$DESKTOP_NAME"
ICON_SRC="$PROJECT/assets/icons/fast-ros2-launch.svg"
ICON_DST="$ICON_DIR/fast-ros2-launch.svg"

if [[ "${1:-}" == "--uninstall" ]]; then
  rm -f "$APP_DESKTOP" "$DESKTOP_COPY" "$ICON_DST"
  command -v update-desktop-database >/dev/null && update-desktop-database "$APP_DIRS" 2>/dev/null || true
  echo "已卸载：应用菜单 + 桌面 + 图标"
  exit 0
fi

# 1) 确保包装器可执行、venv 入口存在
chmod +x "$WRAPPER"
if [[ ! -x "$PROJECT/.venv/bin/python" ]]; then
  echo "错误：虚拟环境不存在，先 python3 -m venv .venv && .venv/bin/pip install -e '.[gui]'" >&2
  exit 1
fi
if [[ ! -f "$PROJECT/.venv/bin/fast-ros2-launch" ]]; then
  echo "console script 缺失，执行 pip install -e '.[gui]' …"
  "$PROJECT/.venv/bin/pip" install -q -e "$PROJECT[gui]"
fi

# 2) 图标
mkdir -p "$ICON_DIR" "$APP_DIRS"
cp "$ICON_SRC" "$ICON_DST"

# 3) 生成 .desktop（Exec=包装器绝对路径；单一主类别避免菜单重复）
write_desktop() {
  cat > "$1" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=fast-ros2-launch
GenericName=ROS 2 Launch Center
Comment=ROS 2 工作区启动控制中心：扫描包 · 参数表单 · 一键启动 · 进程管理
Exec=$WRAPPER
Icon=$ICON_DST
Terminal=false
Categories=Development;
Keywords=ROS2;launch;robot;utility;monitor;qt;
StartupNotify=true
StartupWMClass=fast-ros2-launch
EOF
  chmod +x "$1"
}

write_desktop "$APP_DESKTOP"

# 4) 桌面副本 + 信任（GNOME 双击启动的前提）
if [[ -d "$DESKTOP_DIR" ]]; then
  write_desktop "$DESKTOP_COPY"
  if command -v gio >/dev/null; then
    gio set "$DESKTOP_COPY" metadata::trusted true 2>/dev/null || true
  fi
  echo "桌面图标：$DESKTOP_COPY（已 chmod +x + trusted）"
else
  echo "提示：无 ~/Desktop 目录，跳过桌面副本"
fi

command -v update-desktop-database >/dev/null && update-desktop-database "$APP_DIRS" 2>/dev/null || true

echo "应用菜单：$APP_DESKTOP"
echo "入口包装器：$WRAPPER"
echo "完成。桌面双击或应用菜单搜索 fast-ros2-launch 即可启动。"