"""单文件编辑与本地 colcon 构建。每个窗口固定一个工作区。"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QKeySequence, QShortcut, QTextCursor
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
)

from fast_ros2_launch.core.development import Build, Document

from .run_panel import _strip_ansi
from .workers import Worker


class Editor(QDialog):
    """绑定一个工作区根。保存成功才构建，成功退出后通知宿主重扫。"""

    built = pyqtSignal()

    def __init__(self, parent, root: Path, packages, track):
        super().__init__(parent)
        self.root = root
        self.track = track
        self.file = self.job = None
        self.last_output = ""
        self.resize(950, 640)
        layout = QVBoxLayout(self)
        folder = QLabel(f"构建目录   {root}")
        folder.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        folder.setWordWrap(True)
        layout.addWidget(folder)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        self.open_btn = QPushButton("打开文件")
        self.open_btn.setShortcut("Ctrl+O")
        self.open_btn.clicked.connect(self._choose)
        bar.addWidget(self.open_btn)
        self.save_btn = QPushButton("保存")
        self.save_btn.setShortcut("Ctrl+S")
        self.save_btn.clicked.connect(self._save)
        bar.addWidget(self.save_btn)
        self.search = QLineEdit()
        self.search.setPlaceholderText("查找 · 回车跳至下一处")
        self.search.setClearButtonEnabled(True)
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self.search.setFocus)
        self.search.returnPressed.connect(self._find)
        bar.addWidget(self.search, 1)
        self.scope = QComboBox()
        self.scope.addItem("整个工作区", "")
        for name in sorted(set(packages)):
            self.scope.addItem(f"至 {name}（含依赖）", name)
        bar.addWidget(self.scope)
        self.build_btn = QPushButton("保存并构建")
        self.build_btn.setProperty("variant", "filled")
        self.build_btn.setShortcut("Ctrl+Return")
        self.build_btn.setToolTip("Ctrl + Enter · 在上方目录运行 colcon build")
        self.build_btn.clicked.connect(self._build)
        bar.addWidget(self.build_btn)
        self.stop_btn = QPushButton("取消构建")
        self.stop_btn.clicked.connect(self.cancel)
        bar.addWidget(self.stop_btn)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        info = QHBoxLayout()
        self.filename = QLabel()
        self.position = QLabel()
        info.addWidget(self.filename, 1)
        info.addWidget(self.position)
        layout.addLayout(info)
        split = QSplitter(Qt.Orientation.Vertical)
        layout.addWidget(split, 1)
        self.edit = QPlainTextEdit()
        self.edit.setProperty("mono", True)
        self.edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.edit.setTabStopDistance(self.edit.fontMetrics().horizontalAdvance(" ") * 4)
        self.edit.setPlaceholderText("Ctrl+O 打开源文件或参数文件，Ctrl+S 保存，Ctrl+Enter 构建")
        self.edit.document().modificationChanged.connect(self._title)
        self.edit.cursorPositionChanged.connect(self._position)
        self._position()
        split.addWidget(self.edit)
        self.log = QPlainTextEdit()
        self.log.setObjectName("logView")
        self.log.setReadOnly(True)
        self.log.setPlaceholderText("构建日志 · 保留最近 128 KiB")
        split.addWidget(self.log)
        split.setSizes([400, 160])
        self.state = QLabel("就绪   ·   仅在可信工程中构建")
        self.state.setWordWrap(True)
        layout.addWidget(self.state)
        self.timer = QTimer(self, interval=200)
        self.timer.timeout.connect(self._render)
        self._title()
        self._controls()

    def _title(self):
        name = str(self.file.path.relative_to(self.root)) if self.file else "编辑与构建"
        star = " *" if self.edit.document().isModified() else ""
        self.setWindowTitle(f"{name}{star}  ·  {self.root.name}")
        self.filename.setWordWrap(True)
        self.filename.setText(f"{name}{star}")

    def _position(self):
        cursor = self.edit.textCursor()
        self.position.setText(f"第 {cursor.blockNumber() + 1} 行   第 {cursor.positionInBlock() + 1} 列")

    def _controls(self):
        busy = self.job is not None
        for widget in (self.open_btn, self.build_btn, self.scope):
            widget.setEnabled(not busy)
        self.stop_btn.setEnabled(busy)
        self.save_btn.setEnabled(not busy and self.file is not None)
        self.edit.setReadOnly(busy or self.file is None)

    def _choose(self):
        start = self.file.path.parent if self.file else self.root / "src"
        path, _ = QFileDialog.getOpenFileName(self, "打开 UTF-8 源文件", str(start))
        if path:
            self.open_file(Path(path))

    def open_file(self, path: Path):
        """打开工作区内的小文本文件；取消或读取失败保留当前内容。"""
        if self.job or not self._can_leave():
            return
        try:
            doc = Document.load(self.root, path)
        except (OSError, ValueError, RuntimeError) as exc:
            self.state.setText(f"打开失败：{exc}")
            return
        self.file = doc
        self.edit.setPlainText(doc.text)
        self._title()
        self._controls()
        self.state.setText(str(doc.path))
        self.edit.setFocus()

    def _find(self):
        query = self.search.text()
        if query and not self.edit.find(query):
            self.edit.moveCursor(QTextCursor.MoveOperation.Start)
            if not self.edit.find(query):
                self.state.setText("未找到匹配文本")

    def _save(self):
        if not self.file or not self.edit.document().isModified():
            return True
        try:
            self.file.save(self.edit.toPlainText())
        except (OSError, ValueError, RuntimeError) as exc:
            self.state.setText(f"未保存：{exc}")
            return False
        self.edit.document().setModified(False)
        self.state.setText(f"已保存 {self.file.path.name}")
        return True

    def _build(self):
        if self.job or not self._save():
            return
        self.job = Build(self.root, self.scope.currentData())
        self._controls()
        self.last_output = ""
        self.log.clear()
        self.state.setText("正在准备环境并构建…")
        worker = Worker(self.job.run)
        worker.done.connect(self._done)
        worker.failed.connect(self._failed)
        self.track(worker)
        self.timer.start()

    def _render(self):
        if self.job and self.last_output != self.job.output:
            self.last_output = self.job.output
            self.log.setPlainText(_strip_ansi(self.last_output))
            self.log.moveCursor(QTextCursor.MoveOperation.End)

    def _finish(self, message):
        self.timer.stop()
        self._render()
        self.job = None
        self._controls()
        self.state.setText(message)

    def _failed(self, kind, message):
        self._finish(f"构建失败：{message}")

    def _done(self, code):
        if self.job.cancel.is_set():
            self._finish("构建已取消")
        elif code:
            self._finish(f"构建失败，退出码 {code}，请检查日志")
        else:
            self._finish("构建成功，已请求刷新工作区")
            self.built.emit()

    def cancel(self):
        """请求异步停止构建，保留日志和编辑内容。"""
        if self.job:
            self.job.cancel.set()
            self.stop_btn.setEnabled(False)
            self.state.setText("正在停止构建…")

    def _can_leave(self):
        if self.job:
            self.state.setText("请先取消或等待构建完成")
            return False
        if not self.edit.document().isModified():
            return True
        buttons = QMessageBox.StandardButton
        choice = QMessageBox.question(
            self,
            "未保存的修改",
            f"保存 {self.file.path.name} 的修改？",
            buttons.Save | buttons.Discard | buttons.Cancel,
            buttons.Cancel,
        )
        return choice == buttons.Discard or (choice == buttons.Save and self._save())

    def reject(self):
        """拦截 Esc 和关闭按钮，避免丢失未保存的编辑或后台任务。"""
        if self._can_leave():
            self.file = None
            self.edit.clear()
            self._controls()
            self._title()
            super().reject()
