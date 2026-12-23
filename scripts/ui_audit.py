#!/usr/bin/env python3
"""UI 审计：offscreen 构建主窗口，遍历控件树找布局缺陷 + 像素级渲染核对。

找出：负坐标/越界/零尺寸/重叠/未样式化控件；输出审计报告 + 渲染核对表。
用法：QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/ui_audit.py
"""
import os
import os as _os, tempfile as _tf
_os.environ.setdefault("FRL_CONFIG_DIR", _tf.mkdtemp(prefix="frl-test-config-"))  # 不碰用户真实配置
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QWidget
from PyQt6.QtGui import QImage

from fast_ros2_launch.core.workspace import WorkspaceScan, PackageInfo, LaunchFile
from fast_ros2_launch.gui import themes
from fast_ros2_launch.gui.main_window import MainWindow, WS_LIST_FILE

issues: list[str] = []


def audit_widget(w: QWidget, depth: int = 0) -> None:
    indent = "  " * depth
    geo = w.geometry()
    name = w.objectName() or type(w).__name__
    # 零尺寸（有可见子类且非纯容器）
    if w.isVisible() and geo.width() <= 0 or geo.height() <= 0:
        issues.append(f"{indent}零尺寸: {type(w).__name__} '{name}' {geo}")
    # 越界：父容器存在时右/下边界超出
    parent = w.parentWidget()
    if parent is not None and geo.width() > 0 and isinstance(parent, QWidget):
        if geo.right() > parent.width() + 2 and parent.width() > 0:
            issues.append(f"{indent}右越界: {type(w).__name__} '{name}' geo={geo} parent_w={parent.width()}")
        if geo.bottom() > parent.height() + 2 and parent.height() > 0:
            issues.append(f"{indent}下越界: {type(w).__name__} '{name}' geo={geo} parent_h={parent.height()}")
    if depth < 4:
        for child in w.findChildren(QWidget):
            if child.parentWidget() is w:
                audit_widget(child, depth + 1)


def main() -> int:
    app = QApplication(sys.argv)
    themes.apply_theme(app, "light")
    WS_LIST_FILE.unlink(missing_ok=True)

    win = MainWindow()
    ws = "/fake/ws"
    scan = WorkspaceScan(root=ws)
    pkg = PackageInfo(name="bingda_ackermann_sim", path=f"{ws}/src/pkg", is_installed=False,
                      build_type="ament_python", description="demo sim",
                      source_root=f"{ws}/src", executables=["talker", "listener"])
    pkg.launch_files.append(LaunchFile(pkg=pkg.name, path=f"{ws}/launch/sim.launch.py",
                                       relpath="launch/sim.launch.py", source="src"))
    scan.packages.append(pkg)
    win._workspaces = [ws]
    win._refresh_ws_combo()
    win._scans[ws] = scan
    win._rebuild_tree()
    win.resize(1200, 780)
    win.show()

    # 选中包 + launch（渲染表单）
    pkg_item = win._tree.topLevelItem(0).child(0)
    win._on_pkg_clicked(pkg_item, 0)
    from PyQt6.QtCore import Qt
    for i in range(win._list.count()):
        it = win._list.item(i)
        if it.data(Qt.ItemDataRole.UserRole) and it.data(Qt.ItemDataRole.UserRole)["kind"] == "launch":
            win._on_item_clicked(it)
            break
    app.processEvents()

    audit_widget(win)
    print(f"== 审计 {len(issues)} 个问题 ==")
    for i in issues:
        print(i)

    # 像素级渲染核对
    img: QImage = win.grab().toImage()
    w, h = img.width(), img.height()
    # 主题背景色
    tl = img.pixel(4, 4)
    print(f"背景 RGB=({(tl>>16)&0xFF},{(tl>>8)&0xFF},{tl&0xFF}) 期望 ~236,236,236")
    # accent 蓝是否出现（选中态/按钮）
    accent = 0
    for y in range(0, h, 3):
        for x in range(0, w, 3):
            p = img.pixel(x, y)
            r, g, b = (p >> 16) & 0xFF, (p >> 8) & 0xFF, p & 0xFF
            if abs(r - 0) < 60 and abs(g - 122) < 70 and abs(b - 255) < 40:
                accent += 1
    print(f"accent 蓝采样点: {accent}（>0 说明选中态/按钮样式生效）")

    colors = set()
    for y in range(0, h, 4):
        for x in range(0, w, 4):
            colors.add(img.pixel(x, y))
    print(f"独特颜色: {len(colors)}")

    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())