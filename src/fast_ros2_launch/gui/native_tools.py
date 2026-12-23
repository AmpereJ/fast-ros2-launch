"""原生 ROS 工具页。X11 下让系统 rqt 自己绘制插件，其他环境提供独立窗口。"""

from functools import partial
from pathlib import Path

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QWindow
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QTabBar,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from fast_ros2_launch.core.ros_tools import RosTool

from .workers import Worker

TOOLS = {
    "rqt_graph": "信息流图",
    "rqt_plot": "实时曲线",
    "rqt_console": "日志筛选",
    "rqt_reconfigure": "节点参数",
    "rqt_topic": "话题浏览",
    "rqt_image_view": "图像预览",
    "rviz2": "RViz2 三维视图",
}


class NativeTabs(QTabWidget):
    """启动管理与工具共用标签页，每种工具只开一个实例。"""

    def __init__(self, window, context):
        super().__init__()
        self.host = window
        self.context = context
        self.pages = {}
        self.setTabBarAutoHide(True)
        self.setTabsClosable(True)
        self.tabCloseRequested.connect(self._close)

    def install_home(self, home):
        """放入常驻启动页，隐藏其关闭按钮。"""
        self.addTab(home, "启动管理")
        for side in QTabBar.ButtonPosition:
            self.tabBar().setTabButton(0, side, None)

    def menu(self):
        """生成按用途分类的原生工具菜单。"""
        menu = QMenu(self)
        for plugin, label in TOOLS.items():
            action = menu.addAction(f"{label}    {plugin}" if plugin != "rviz2" else f"{label} ↗")
            action.triggered.connect(partial(self.open_tool, plugin))
        return menu

    def show_graph(self):
        """一键打开或聚焦 rqt_graph。"""
        self.open_tool("rqt_graph")

    def open_tool(self, plugin):
        """已有工具直接切换，缺失插件时在页面上显示启动错误。"""
        if plugin not in self.pages:
            page = _ToolPage(self, plugin)
            self.pages[plugin] = page
            self.addTab(page, TOOLS[plugin])
            page.launch()
        self.setCurrentWidget(self.pages[plugin])

    def follow_session(self):
        """已打开的图跟随本次协议环境。其他工具保留原始上下文以免丢失操作。"""
        graph = self.pages.get("rqt_graph")
        if graph:
            graph.launch()

    def _close(self, index):
        if not 0 < index < self.count():
            return
        page = self.widget(index)
        del self.pages[page.plugin]
        self.removeTab(index)
        page.stop()
        page.deleteLater()

    def shutdown(self):
        """关闭所有工具，后台任务由主窗统一等待。"""
        for index in reversed(range(1, self.count())):
            self._close(index)


class _ToolPage(QWidget):
    def __init__(self, tabs, plugin):
        super().__init__()
        self.tabs = tabs
        self.plugin = plugin
        self.job = self.container = None
        self.external = plugin == "rviz2" or QApplication.platformName() != "xcb"
        self.layout_box = QVBoxLayout(self)
        self.layout_box.setContentsMargins(8, 4, 8, 4)
        bar = QHBoxLayout()
        self.state = QLabel()
        bar.addWidget(self.state, 1)
        self.notice = QLabel()
        bar.addWidget(self.notice)
        restart = QPushButton("重连当前域")
        restart.clicked.connect(self.launch)
        bar.addWidget(restart)
        if plugin != "rviz2" and QApplication.platformName() == "xcb":
            self.toggle = QPushButton("独立窗口")
            self.toggle.setToolTip("以另一种窗口模式重启此工具")
            self.toggle.clicked.connect(self._toggle)
            bar.addWidget(self.toggle)
        self.layout_box.addLayout(bar)
        self.message = QLabel()
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setWordWrap(True)
        self.message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.layout_box.addWidget(self.message, 1)
        self.timer = QTimer(self, interval=100)
        self.timer.timeout.connect(self._tick)

    def _toggle(self):
        self.external = not self.external
        self.toggle.setText("嵌入平台" if self.external else "独立窗口")
        self.launch()

    def launch(self):
        """启动或重连，先停止旧实例并脱离其窗口。"""
        self.stop()
        self.notice.setText("嵌入图每 3 秒刷新" if self.plugin == "rqt_graph" and not self.external else "")
        script = None if self.external else str(Path(__file__).with_name("rqt_host.py"))
        self.job = RosTool(self.plugin, *self.tabs.context(), script)
        self.state.setText(f"{self.plugin}   ·   正在加载环境…")
        self.message.setText("正在打开 " + TOOLS[self.plugin] + "…")
        self.message.show()
        worker = Worker(self.job.run)
        worker.tag = self.job
        worker.done.connect(self._done)
        worker.failed.connect(self._failed)
        self.tabs.host._track_worker(worker)
        self.timer.start()

    def _tick(self):
        job = self.job
        if not job or not job.pid:
            return
        self.state.setText(f"{job.plugin}   ·   ROS 域 {job.domain}   ·   PID {job.pid}")
        if self.external:
            self.message.setText("工具在独立窗口中运行，关闭此页也会停止它。")
            self.timer.stop()
        elif job.xid:
            self.timer.stop()
            window = QWindow.fromWinId(job.xid)
            if window is None:
                self._toggle()
                return
            self.container = QWidget.createWindowContainer(window, self)
            self.container.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.message.hide()
            self.layout_box.addWidget(self.container, 1)

    def _done(self, code):
        if self.job and getattr(self.sender(), "tag", None) is self.job:
            self._finish("工具已退出" if not code else f"工具启动失败或异常退出（{code}）")

    def _failed(self, kind, message):
        if self.job and getattr(self.sender(), "tag", None) is self.job:
            self._finish(message)

    def _finish(self, reason):
        details = self.job.output[-1000:]
        self.stop()
        self.state.setText(self.plugin + "   ·   已停止")
        self.message.setText(reason + "\n" + details)
        self.message.show()

    def stop(self):
        """释放嵌入控件并异步取消当前进程。"""
        self.timer.stop()
        if self.job:
            self.job.cancel.set()
            self.job = None
        if self.container:
            self.container.hide()
            self.layout_box.removeWidget(self.container)
            self.container.deleteLater()
            self.container = None
