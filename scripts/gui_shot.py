#!/usr/bin/env python3
"""真实 X11 截图：加载阿克曼小车真实扫描 → 选中包与 launch → 亮/暗双主题截图。

用法：.venv/bin/python scripts/gui_shot.py [输出目录]
产出：<out>/gui-light.png、<out>/gui-dark.png
"""
import os
import os as _os, tempfile as _tf
_os.environ.setdefault("FRL_CONFIG_DIR", _tf.mkdtemp(prefix="frl-test-config-"))  # 不碰用户真实配置
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))

# 与 app.py 相同的 libxcb-cursor 本地兜底
_extracted = PROJECT / ".venv" / "qt-deps" / "extracted" / "usr" / "lib" / "x86_64-linux-gnu"
if _extracted.is_dir():
    cur = os.environ.get("LD_LIBRARY_PATH", "")
    os.environ["LD_LIBRARY_PATH"] = f"{_extracted}:{cur}" if cur else str(_extracted)

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QApplication

from fast_ros2_launch.core.workspace import scan_workspace
from fast_ros2_launch.gui import themes
from fast_ros2_launch.gui.main_window import MainWindow, WS_LIST_FILE


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("browser-screenshots")
    ws = str(Path.home() / "Codes/ROS" / "阿克曼小车")
    if not Path(ws).is_dir():
        print(f"[gui-shot] 工作区不存在：{ws}，改用 fake")
        from fast_ros2_launch.core.workspace import WorkspaceScan, PackageInfo, LaunchFile
        scan = WorkspaceScan(root=ws)
        pkg = PackageInfo(name="fake_pkg", path=f"{ws}/src/fake_pkg", is_installed=False,
                          build_type="ament_python", description="demo",
                          source_root=f"{ws}/src", executables=["talker", "listener"])
        pkg.launch_files.append(LaunchFile(pkg="fake_pkg", path=f"{ws}/launch/sim.launch.py",
                                           relpath="launch/sim.launch.py", source="src"))
        scan.packages.append(pkg)
    else:
        scan = scan_workspace(ws)
        print(f"[gui-shot] 真实扫描：{len(scan.packages)} 包")

    app = QApplication(sys.argv)
    WS_LIST_FILE.unlink(missing_ok=True)   # 不动用户真实配置
    win = MainWindow()
    win._workspaces = [ws]
    win._refresh_ws_combo()
    win._scans[ws] = scan
    win._rebuild_tree()

    # 程序化选中：第一个源码包 + 第一个 launch
    src_group = win._tree.topLevelItem(0)  # 源码包组
    if src_group.childCount():
        win._on_pkg_clicked(src_group.child(0), 0)
    for i in range(win._list.count()):
        it = win._list.item(i)
        if it.data(Qt.ItemDataRole.UserRole) and it.data(Qt.ItemDataRole.UserRole)["kind"] == "launch":
            win._on_item_clicked(it)
            break

    out.mkdir(parents=True, exist_ok=True)

    def grab_rootscreen() -> "object":
        """抓整屏（含窗口外内容）——GUI 约定要求验收抓根屏，不能只看 win.grab()。"""
        from PyQt6.QtGui import QGuiApplication
        scr = QGuiApplication.primaryScreen()
        return scr.grabWindow(0) if scr is not None else None

    def shot(theme: str, name: str) -> None:
        themes.apply_theme(app, theme)
        win.resize(1200, 780)
        win.show()
        app.processEvents()
        def _save() -> None:
            win.grab().save(str(out / name))                     # 窗口渲染回归
            root = grab_rootscreen()                             # 根屏取证（GUI 约定）
            if root is not None:
                root.save(str(out / f"root-{name}"))
        QTimer.singleShot(400, _save)
        print(f"[gui-shot] {theme} → {out / name} + root-{name}")

    # 亮 → 暗 依次截图后退出（注：screenshot 异步，用 QTimer 链）
    shot("light", "gui-light.png")
    QTimer.singleShot(1200, lambda: shot("dark", "gui-dark.png"))
    QTimer.singleShot(2600, app.quit)
    app.exec()
    print("[gui-shot] done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())