"""应用入口：Qt 系统库自愈 + 主题 + 主窗口 + 启动可观测性。

第 4 轮打底：
- 任何启动（含桌面双击）落盘日志 ~/.cache/fast_ros2_launch/app.log；
- 启动期异常不再静默 abort：记日志 + 弹 QMessageBox，让用户「看得见」错误；
- 窗口 show 后 raise/activate，避免起了但藏在别的窗口后（用户误以为没起）。

libxcb-cursor 自愈原理见运行环境约定：运行时改 os.environ 对 dlopen 无效，
故缺库时 os.execv 重启自身（_FRL_LD_BOOTSTRAPPED 防循环）。
"""
from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path

from fast_ros2_launch.log import get_logger

__all__ = ["main"]

_BOOTSTRAP_FLAG = "_FRL_LD_BOOTSTRAPPED"
_log = get_logger("fast_ros2_launch.app")


def _qt_deps_libdir() -> Path | None:
    proj = Path(__file__).resolve().parents[2]
    d = proj / ".venv" / "qt-deps" / "extracted" / "usr" / "lib" / "x86_64-linux-gnu"
    return d if d.is_dir() else None


def _ensure_qt_libs() -> None:
    if os.environ.get(_BOOTSTRAP_FLAG):
        return
    libdir = _qt_deps_libdir()
    if libdir is None:
        return
    cur = os.environ.get("LD_LIBRARY_PATH", "")
    if str(libdir) in cur.split(":"):
        return
    os.environ["LD_LIBRARY_PATH"] = f"{libdir}:{cur}" if cur else str(libdir)
    os.environ[_BOOTSTRAP_FLAG] = "1"
    _log.info("re-exec 自愈：前置 qt-deps 到 LD_LIBRARY_PATH 后重启")
    os.execv(sys.executable, [sys.executable, "-m", "fast_ros2_launch.app", *sys.argv[1:]])


def _fatal_dialog(title: str, text: str) -> None:
    """启动失败时尽量弹框（Qt 可用则弹，否则仅日志）。"""
    try:
        from PyQt6.QtWidgets import QApplication, QMessageBox
        # 必须保留 QApplication 引用：弹框期间若被 GC，窗口会立刻消失/崩溃
        _app = QApplication.instance() or QApplication(sys.argv)
        QMessageBox.critical(None, title, text)
        del _app
    except Exception:  # noqa: BLE001
        pass


def _present_window(win) -> None:
    """让窗口真正「被看见」：居中 + 合理尺寸 + 强制 Active + 延迟二次置顶。

    第 4 轮实测：本机 xcb 平台 raise() 无效（日志 does not support raise()），
    且 tiling-assistant 扩展会把新窗口贴边/缩到屏幕外，导致「起了但看不见」。
    显式 move 到可用屏幕中心可覆盖贴边；WindowActive + 延迟 raise 争取置顶。
    """
    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtGui import QGuiApplication

    _log.info("Qt platform=%s", QGuiApplication.platformName())
    win.resize(1200, 800)
    screen = QGuiApplication.primaryScreen()
    if screen is not None:
        avail = screen.availableGeometry()
        win.move(avail.center() - win.rect().center())
    # 部分平台（Wayland 类）raise/activate 无效：用短暂 StaysOnTop 强制到最前，再撤销
    win.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
    win.show()
    win.setWindowState(
        (win.windowState() & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive
    )
    win.raise_()
    win.activateWindow()

    def _drop_top():
        win.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, False)
        win.show()
        if os.environ.get("FRL_REMOTE_SESSION"):
            win.showMaximized()
        win.raise_()
        win.activateWindow()

    QTimer.singleShot(400, _drop_top)


def main() -> None:
    """进程入口：库自愈 → QApplication → 主题 → 主窗 → 事件循环。

    启动期任何异常：写日志 + 弹 QMessageBox + `sys.exit(1)`（不静默 abort）。
    """
    if os.name == "nt" or "--remote" in sys.argv:
        from fast_ros2_launch.remote.client import main as remote_main
        if "--remote" in sys.argv:
            sys.argv.remove("--remote")
        return remote_main()
    _log.info("==== 启动 main() argv=%s ====", sys.argv)
    _ensure_qt_libs()
    try:
        from PyQt6.QtWidgets import QApplication
        from fast_ros2_launch.gui import themes
        from fast_ros2_launch.gui.main_window import MainWindow

        app = QApplication(sys.argv)
        app.setApplicationName("fast-ros2-launch")
        app.setOrganizationName("fast-ros2-launch")
        themes.apply_theme(app, os.environ.get("FAST_ROS2_THEME", "light"))

        win = MainWindow()
        _present_window(win)
        _log.info("主窗口已 show/居中/activate，进入事件循环")
        sys.exit(app.exec())
    except SystemExit:
        raise
    except BaseException as e:  # noqa: BLE001 —— 启动期任何异常都要可见
        tb = traceback.format_exc()
        _log.error("启动失败：%s\n%s", e, tb)
        _fatal_dialog("fast-ros2-launch 启动失败",
                      f"{type(e).__name__}: {e}\n\n详情见日志：\n~/.cache/fast_ros2_launch/app.log")
        sys.exit(1)


if __name__ == "__main__":
    main()