"""话题列表、端点方向、实时采样。关闭窗口释放探针。"""

from __future__ import annotations

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from fast_ros2_launch.core.monitor import Monitor

from .workers import Worker


class MonitorWindow(QDialog):
    """独立监控窗口，context 回调返回当前工作区和可选协议快照。"""

    def __init__(self, parent, context, track):
        super().__init__(parent)
        self.context = context
        self.track = track
        self.probe = self.frame = None
        self.graph = {}
        self.setWindowTitle("话题采样与端点")
        self.resize(1040, 600)
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.view = QComboBox()
        self.view.addItems(["话题", "服务"])
        self.view.currentIndexChanged.connect(self._switch_view)
        bar.addWidget(self.view)
        self.search = QLineEdit()
        self.search.setPlaceholderText("筛选名称、类型或节点…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        bar.addWidget(self.search, 1)
        self.state = QLabel()
        bar.addWidget(self.state)
        reconnect = QPushButton("重新连接")
        reconnect.clicked.connect(self.connect_graph)
        bar.addWidget(reconnect)
        layout.addLayout(bar)
        split = QSplitter()
        layout.addWidget(split, 1)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["话题", "类型", "发布", "订阅"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.resizeSection(1, 220)
        self.table.verticalHeader().hide()
        self.table.currentCellChanged.connect(self._select)
        split.addWidget(self.table)
        detail = QWidget()
        side = QVBoxLayout(detail)
        side.setContentsMargins(8, 0, 0, 0)
        self.direction = QLabel("发布节点   →   话题   →   订阅节点")
        side.addWidget(self.direction)
        self.flow = QPlainTextEdit()
        self.flow.setReadOnly(True)
        side.addWidget(self.flow)
        self.listen = QPushButton("开始采样")
        self.listen.setAutoDefault(False)
        reconnect.setAutoDefault(False)
        self.listen.setProperty("variant", "tinted")
        self.listen.setCheckable(True)
        self.listen.toggled.connect(self._sample)
        side.addWidget(self.listen)
        self.rate = QLabel()
        self.rate.setWordWrap(True)
        side.addWidget(self.rate)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setProperty("mono", True)
        side.addWidget(self.preview)
        split.addWidget(detail)
        split.setSizes([570, 450])
        self.timer = QTimer(self, interval=200)
        self.timer.timeout.connect(self._tick)
        # 桌面切换、最小化和 X11 重映射也会发 hideEvent，不能据此判断用户已关闭。
        self.finished.connect(self.disconnect_graph)

    def connect_graph(self):
        """连接当前上下文，旧探针的迟到消息会被忽略。"""
        self.disconnect_graph()
        self.state.setText("正在发现 ROS 图…")
        self.table.setRowCount(0)
        self.graph = {}
        self.frame = None
        self._select()
        self.probe = Monitor(*self.context())
        worker = Worker(self.probe.run)
        worker.tag = self.probe
        worker.failed.connect(self._failure)
        self.track(worker)
        self.timer.start()

    def disconnect_graph(self):
        """停止轮询并通知后台取消。"""
        self.timer.stop()
        if self.probe:
            self.probe.cancel.set()
            self.probe = None

    def _failure(self, kind, msg):
        if self.probe and getattr(self.sender(), "tag", None) is self.probe:
            self.disconnect_graph()
            self.state.setText("连接失败，请重连")
            self.listen.setChecked(False)
            self.listen.setEnabled(False)
            self.preview.setPlainText(msg)

    def _switch_view(self):
        services = bool(self.view.currentIndex())
        self.listen.setChecked(False)
        self.search.clear()
        self.table.setRowCount(0)
        self.graph = {}
        self.frame = None
        self.direction.setText(
            "客户端   →   服务   →   服务端" if services else "发布节点   →   话题   →   订阅节点"
        )
        self.table.setHorizontalHeaderLabels(
            ["服务", "类型", "客户端", "服务端"] if services else ["话题", "类型", "发布", "订阅"]
        )
        self.listen.setVisible(not services)
        self.preview.setVisible(not services)
        self._select()
        self._tick()

    def _topic(self):
        item = self.table.item(self.table.currentRow(), 0)
        return item.text() if item else ""

    def _filter(self):
        query = self.search.text().casefold()
        for row in range(self.table.rowCount()):
            name = self.table.item(row, 0).text()
            self.table.setRowHidden(row, query not in (name + str(self.graph[name])).casefold())

    def _select(self):
        self.listen.setChecked(False)
        self._sample(False)
        self._flow()

    def _flow(self):
        name = self._topic()
        data = self.graph.get(name)
        if self.view.currentIndex():
            self.listen.setEnabled(False)
            self.rate.setText("发现的服务端点 · 不调用服务，不统计请求次数")
            if not data:
                self.flow.setPlainText("选择左侧服务查看客户端与服务端")
                return
            clients = "\n".join(data["client"]) or "未发现客户端"
            servers = "\n".join(data["server"]) or "未发现服务端"
            self.flow.setPlainText(
                f"{clients}\n\n    ↓  {name}\n    ↓  {', '.join(data['types'])}\n\n{servers}"
            )
            return
        self.listen.setEnabled(bool(data and self.probe))
        if not data:
            self.flow.setPlainText("选择左侧话题查看发布者与订阅者")
            return
        pubs = "\n".join(data["pub"]) or "暂无发布者"
        subs = "\n".join(data["sub"]) or "暂无订阅者"
        self.flow.setPlainText(f"{pubs}\n\n    ↓  {name}\n    ↓  {', '.join(data['types'])}\n\n{subs}")

    def _sample(self, active):
        if self.probe:
            self.probe.topic = self._topic() if active else ""
        self.listen.setText("停止采样" if active else "开始采样")
        self.rate.setText("等待消息…" if active else "按需订阅 · Best Effort · 仅统计本机收到的消息")
        self.preview.clear()

    def _tick(self):
        frame = self.probe.latest if self.probe else None
        if frame is None or self.frame is frame:
            return
        self.frame = frame
        services = bool(self.view.currentIndex())
        graph = frame.get("services", {}) if services else frame["graph"]
        left, right = ("client", "server") if services else ("pub", "sub")
        self.state.setText(
            f"域 {frame['domain']}   ·   {len(graph)} 个{self.view.currentText()}   ·   每秒刷新"
        )
        if self.graph != graph:
            selected = self._topic()
            self.graph = graph
            self.table.blockSignals(True)
            self.table.setRowCount(0)
            for row, (name, info) in enumerate(graph.items()):
                self.table.insertRow(row)
                for col, value in enumerate(
                    (name, ", ".join(info["types"]), len(info[left]), len(info[right]))
                ):
                    cell = QTableWidgetItem(str(value))
                    cell.setToolTip(str(value))
                    self.table.setItem(row, col, cell)
                if name == selected:
                    self.table.setCurrentCell(row, 0)
            self.table.blockSignals(False)
            self._filter()
            if selected not in graph:
                self._select()
            else:
                self._flow()
        if self.listen.isChecked() and frame["target"] == self._topic():
            s = frame["sample"]
            speed = f"{s['kb']:.1f} KiB/s" if s["kb"] >= 1 else f"{s['kb'] * 1024:.0f} B/s"
            self.rate.setText(s["error"] or f"{s['hz']:.1f} Hz   ·   {speed}   ·   已收 {s['count']} 条")
            if self.preview.toPlainText() != s["preview"]:
                self.preview.setPlainText(s["preview"])
