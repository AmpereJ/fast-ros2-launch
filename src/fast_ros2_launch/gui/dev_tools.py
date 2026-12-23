"""主窗与非模态开发工具之间的工作区、会话及关闭协调。"""

from pathlib import Path

from PyQt6.QtCore import QObject

from .editor import Editor
from .monitor import MonitorWindow
from .native_tools import NativeTabs


class DevTools(QObject):
    """按需创建窗口。切换工作区时先处理编辑状态，再释放旧域的连接。"""

    def __init__(self, window):
        super().__init__(window)
        self.host = window
        self.monitor = self.editor = None
        self.tabs = NativeTabs(window, self._context)

    def _root(self):
        w = self.host
        ws = w._current_ws
        if not ws:
            return None
        rel = w._current_pkg.ws_rel if w._current_pkg else w._infer_workspace_rel(ws)
        return Path(ws) / (rel or ".")

    def _context(self):
        session = self.host._session
        root = self._root()
        return str(root) if root else None, session.monitor_env() if session else None

    def show_monitor(self):
        """显示监控窗口，默认连接当前协议或所选工作区。"""
        if self.monitor is None:
            self.monitor = MonitorWindow(self.host, self._context, self.host._track_worker)
        if not self.monitor.isVisible():
            self.monitor.connect_graph()
        self.monitor.show()
        self.monitor.raise_()
        self.monitor.activateWindow()

    def follow_session(self):
        """协议确定了实际域 ID 后，自动切到该域。"""
        self.tabs.follow_session()
        if self.monitor and self.monitor.isVisible():
            self.monitor.connect_graph()

    def show_editor(self):
        """按当前包定位 colcon 根，优先打开选中的源码 launch。"""
        w = self.host
        root = self._root()
        if root is None:
            w._status("请先添加工作区")
            return
        if self.editor and self.editor.root != root and not self.leave_editor():
            return
        if self.editor and not self.editor.isVisible():
            self.leave_editor()
        if self.editor is None:
            scan = w._scans.get(w._current_ws)
            names = [
                p.name
                for p in getattr(scan, "packages", ())
                if not p.is_installed and Path(w._current_ws) / p.ws_rel == root
            ]
            self.editor = Editor(w, root, names, w._track_worker)
            self.editor.built.connect(w._on_rescan_clicked)
        editor = self.editor
        editor.show()
        editor.raise_()
        editor.activateWindow()
        lf = w._current_launch
        if lf and lf.source == "src" and (not editor.file or editor.file.path != Path(lf.path)):
            editor.open_file(Path(lf.path))

    def leave_editor(self):
        """取消关闭或正在构建时返回 False，允许离开时释放窗口。"""
        if self.editor:
            if self.editor.isVisible() and not self.editor.close():
                self.editor.raise_()
                return False
            self.editor.deleteLater()
            self.editor = None
        return True

    def shutdown(self):
        """停止后台探针和构建，线程由主窗口统一回收。"""
        self.tabs.shutdown()
        if self.monitor:
            self.monitor.disconnect_graph()
            self.monitor.close()
        if self.editor:
            self.editor.cancel()
