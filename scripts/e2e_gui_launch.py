"""GUI 全链路端到端：真实 ros2 launch 启动 → 验证 ROS 节点 → 面板停止 → 无残留。

触发与真实 GUI 相同的代码路径：MainWindow 状态注入 → core 启动构造（argv/环境快照）
→ ProcessManager.start（Popen）→ RunPanel.register → RunPanel.stop_one（进程树分级停止）。
（GUI 事件循环与 QThread 的渲染侧不在本脚本验证范围——offscreen 交互冒烟由
scripts/gui_smoke.py 覆盖；本脚本验证的是启动/停止的完整业务链路。）

用法（需在 source 后的 ROS 环境里跑）:
  source /opt/ros/jazzy/setup.bash
  QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/e2e_gui_launch.py
"""
import os
import subprocess
import os as _os, tempfile as _tf
_os.environ.setdefault("FRL_CONFIG_DIR", _tf.mkdtemp(prefix="frl-test-config-"))  # 不碰用户真实配置
import sys
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from fast_ros2_launch.core.env import detect_distro_setups, snapshot_env
from fast_ros2_launch.core.launch_args import build_launch_argv
from fast_ros2_launch.core.workspace import LaunchFile, PackageInfo, WorkspaceScan
from fast_ros2_launch.gui import themes
from fast_ros2_launch.gui.main_window import MainWindow, WS_LIST_FILE

NEEDLE = "demo_nodes_cpp/talker"

TALKER_LAUNCH = '''"""talker 最小 launch（e2e 夹具）：真实 ros2 节点 + 参数声明。"""
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, ExecuteProcess


def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument("rate", default_value="1.0", description="话题发布频率 Hz"),
        DeclareLaunchArgument("node_name", default_value="talker", description="节点名"),
        ExecuteProcess(cmd=["ros2", "run", "demo_nodes_cpp", "talker"], output="screen"),
    ])
'''


def make_talker_launch() -> Path:
    """把最小 talker launch 写进临时目录（不依赖仓库里的其他目录）。"""
    path = Path(_tf.mkdtemp(prefix="frl-e2e-launch-")) / "talker.launch.py"
    path.write_text(TALKER_LAUNCH, encoding="utf-8")
    return path


def talker_pids() -> set:
    out = subprocess.run(["ps", "-eo", "pid,args"], capture_output=True, text=True).stdout
    return {int(l.split()[0]) for l in out.splitlines()
            if NEEDLE in l and "ps" not in l and "grep" not in l}


def main() -> int:
    if not Path("/opt/ros/jazzy/setup.bash").exists():
        print("无 ROS 环境，跳过（需 source 后运行）")
        return 0

    launch_file = make_talker_launch()
    app = QApplication(sys.argv)
    themes.apply_theme(app, "light")
    WS_LIST_FILE.unlink(missing_ok=True)
    win = MainWindow()
    win._workspaces = ["/e2e"]
    win._refresh_ws_combo()

    scan = WorkspaceScan(root="/e2e")
    pkg = PackageInfo(name="e2e_pkg", path=str(launch_file.parent), is_installed=False,
                      build_type="ament_python", source_root="/e2e/src", executables=[])
    pkg.launch_files.append(LaunchFile(pkg="e2e_pkg", path=str(launch_file),
                                       relpath="talker.launch.py", source="src"))
    scan.packages.append(pkg)
    win._scans["/e2e"] = scan
    win._current_pkg = pkg
    win._current_launch = pkg.launch_files[0]

    # 启动构造（与 _launch() 相同：argv + 环境快照）
    argv = ["ros2", "launch", str(launch_file.resolve())] + build_launch_argv({})
    env = snapshot_env(detect_distro_setups())
    h = win._pm.start(argv, env=env, label="e2e_pkg::talker.launch.py")
    win._run_panel.register(h)
    time.sleep(3)

    before = talker_pids()
    if not before:
        print("[e2e] ① 失败：talker 未启动")
        print(f"[e2e]    panel rows={win._run_panel._table.rowCount()}")
        print(f"[e2e]    log={win._run_panel.log_tail(h.uid)[:400]}")
        return 1
    print(f"[e2e] ① GUI 启动成功：运行面板 1 行，talker pid={sorted(before)} ✓")

    t0 = time.time()
    win._run_panel.stop_one(h.uid)
    print(f"[e2e] ② stop_one 返回 {time.time() - t0:.1f}s")
    time.sleep(1)

    after = talker_pids()
    gone = not (before & after)
    print(f"[e2e] ② 停止后 talker：{sorted(after)} → {'全部消失 ✓' if gone else '残留 ✗'}")
    print(f"[e2e] {'PASS' if gone else 'FAIL'}")
    return 0 if gone else 1


if __name__ == "__main__":
    raise SystemExit(main())