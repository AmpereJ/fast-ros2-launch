#!/usr/bin/env python3
"""GUI 冒烟：无显示器环境（offscreen）下构建主窗口并模拟关键交互。

用法：QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/gui_smoke.py
验证点：
1. MainWindow 构建无异常（含工具栏/侧栏/列表/表单/运行面板）
2. 注入假工作区 → 扫描结果 → 树重建 → 包点击 → 列表填充
3. ArgForm 控件生成（bool/enum/int/float 等类型映射）
4. 运行面板 register + stop（用 sleep 假进程）
"""
import os
import os as _os, tempfile as _tf
_os.environ.setdefault("FRL_CONFIG_DIR", _tf.mkdtemp(prefix="frl-test-config-"))  # 不碰用户真实配置
import sys
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QApplication

from fast_ros2_launch.core.launch_args import LaunchArg
from fast_ros2_launch.core.workspace import LaunchFile, PackageInfo, WorkspaceScan


def make_fake_scan(root: str) -> WorkspaceScan:
    scan = WorkspaceScan(root=root)
    pkg = PackageInfo(
        name="fake_pkg", path=f"{root}/src/fake_pkg", is_installed=False,
        build_type="ament_python", description="demo package",
        source_root=f"{root}/src", executables=["talker", "listener"],
    )
    pkg.launch_files.append(LaunchFile(
        pkg="fake_pkg", path=f"{root}/src/fake_pkg/launch/sim.launch.py",
        relpath="launch/sim.launch.py", source="src"))
    scan.packages.append(pkg)
    return scan


def main() -> int:
    app = QApplication(sys.argv)

    from fast_ros2_launch.gui.main_window import MainWindow, WS_LIST_FILE
    import tempfile
    tmp = tempfile.TemporaryDirectory()
    WS_LIST_FILE.unlink(missing_ok=True)   # 不用真实用户配置

    win = MainWindow()
    ws = "/fake/ws"
    win._workspaces = [ws]
    win._refresh_ws_combo()
    win._scans[ws] = make_fake_scan(ws)
    win._rebuild_tree()

    # 1) 树里有 1 包
    assert win._tree.topLevelItemCount() >= 2, "树应有 源码包/已安装包 两组（有 launch 时多一组汇总）"
    assert win._tree.topLevelItem(0).childCount() == 1, "源码包组应有 1 包"

    # 2) 点包 → 列表 2 可执行 + 1 launch
    pkg_item = win._tree.topLevelItem(0).child(0)
    win._on_pkg_clicked(pkg_item, 0)
    assert win._list.count() == 3, f"列表应有 3 项，实际 {win._list.count()}"

    # 3) 点 launch → 参数表单生成
    UserRole = Qt.ItemDataRole.UserRole
    launch_item = None
    for i in range(win._list.count()):
        it = win._list.item(i)
        if it.data(UserRole) and it.data(UserRole)["kind"] == "launch":
            launch_item = it
            break
    assert launch_item is not None
    win._current_pkg = win._scans[ws].packages[0]

    from fast_ros2_launch.gui.arg_form import ArgForm
    form = ArgForm()
    demo_args = [
        LaunchArg(name="sim", default_raw="true", description="sim time", required=False),
        LaunchArg(name="model", default_raw=None, description="model", required=True),
        LaunchArg(name="mode", default_raw="sim", choices=["sim", "real"], description="mode"),
        LaunchArg(name="rate", default_raw="10", description="hz"),
        LaunchArg(name="scale", default_raw="1.5", description="scale"),
    ]
    form.set_args(demo_args, title="demo")
    # bool→QCheckBox、enum→QComboBox、int→QSpinBox 映射抽查
    from PyQt6.QtWidgets import QCheckBox, QComboBox, QSpinBox
    assert isinstance(form._widgets["sim"], QCheckBox)
    assert isinstance(form._widgets["mode"], QComboBox)
    assert isinstance(form._widgets["rate"], QSpinBox)
    # collect：值与默认相同 → 跳过
    collected = form.collect()
    assert "sim" not in collected, "与默认相同应跳过"
    assert "model" not in collected, "必填但未填应跳过"
    # 修改后再 collect
    form._widgets["sim"].setChecked(False)
    form._widgets["model"].setText("waffle")
    collected2 = form.collect()
    assert collected2 == {"sim": "false", "model": "waffle"}, collected2

    # 4) 运行面板：register + stop（sleep 假进程）——必须用 RunPanel 持有的 manager
    pm = win._run_panel._manager
    h = pm.start(["python3", "-c", "import time; time.sleep(10)"], label="smoke-proc")
    win._run_panel.register(h)
    assert win._run_panel._table.rowCount() == 1
    win._run_panel.stop_one(h.uid)
    time.sleep(0.3)
    reaped = pm.prune()
    assert h.state == "exited"

    print("[gui-smoke] PASS: 树/列表/表单控件映射/collect/运行面板 全部通过")
    tmp.cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())