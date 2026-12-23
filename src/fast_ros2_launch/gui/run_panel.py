"""底部运行面板（P0 F6）：进程列表、状态高亮、停止按钮、退出检测。

底层用 core.ProcessManager；GUI 层 QTimer 周期 poll（prune + read_output），
表按 uid 稳定映射行（不用行号匹配）。行配色按 design-spec 语义色：
运行中=绿点，退出非 0=红，正常退出=灰。
"""
from __future__ import annotations

import time
import re
from typing import Dict, Optional

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-_]")


def _strip_ansi(text: str) -> str:
    """剥离 ANSI 转义（ros2 launch / gz 输出必带色码，不剥则日志像乱码）。"""
    return _ANSI_RE.sub("", text) if "\x1b" in text else text

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from fast_ros2_launch.core.proc import ProcessHandle, ProcessManager


class RunPanel(QWidget):
    """运行进程面板。暴露 signal：log_ready(uid, text) 供日志视图订阅。"""

    log_ready = pyqtSignal(str, str)   # (uid, 累计文本)

    def __init__(self, manager: ProcessManager, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("run_panel")   # 供 QSS 容器样式（border-top 分隔）
        self._manager = manager
        self._rows: Dict[str, int] = {}   # uid → 行号
        self._last_log: Dict[str, str] = {}
        self._workers: list = []          # 停止用 Worker，防 GC
        self._pending_stop: set[str] = set()   # 已请求停止、尚未确认退出的 uid
        self._final_normal: set[str] = set()   # 已被判定为正常停止的 uid（跨多次轮询保持）
        self._stop_hook = None            # 协议会话活跃时接管「全部停止」（fn() -> bool）
        self._stop_sigint_wait: float = 3.0   # 秒；协议会话活跃时由 MainWindow 下发协议 stop 块
        self._stop_sigterm_wait: float = 2.0

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 6, 8, 6)
        root.setSpacing(6)

        head = QHBoxLayout()
        title = QLabel("运行进程")
        title.setObjectName("panelTitle")
        title.setStyleSheet("font-weight: 600;")
        self._count = QLabel("0")
        self._count.setObjectName("hint")
        stop_all = QPushButton("全部停止")
        stop_all.setObjectName("plain")
        stop_all.setProperty("variant", "plain")
        stop_all.clicked.connect(self._on_stop_all)
        head.addWidget(title)
        head.addWidget(self._count)
        clear_rows = QPushButton("清除已结束")
        clear_rows.setProperty("variant", "plain")
        clear_rows.clicked.connect(self._clear_finished)
        head.addStretch(1)
        head.addWidget(clear_rows)
        head.addWidget(stop_all)
        root.addLayout(head)

        self._table = QTableWidget(0, 5)
        self._table.setHorizontalHeaderLabels(["状态", "名称", "命令", "时长", "操作"])
        self._table.verticalHeader().setVisible(False)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setShowGrid(False)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        header.resizeSection(4, 92)     # 固定宽度：否则「停止/清除」按钮被裁切
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.resizeSection(0, 104)    # 状态列固定，容纳「● 停止中」
        self._table.setMinimumHeight(74)
        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self._table)
        self._log_view = QPlainTextEdit()
        self._log_view.setObjectName("logView")   # 样式由 themes 统一给（暗色必须可读）
        self._log_view.setReadOnly(True)
        self._log_view.setPlaceholderText("选中上面一行，查看该进程的 stdout / stderr")
        self._log_view.setMaximumBlockCount(3000)
        self._log_view.setProperty("mono", True)
        self._log_view.setMinimumHeight(74)
        clear_log = QPushButton("清空输出")
        clear_log.setObjectName("plain")
        clear_log.setProperty("variant", "plain")
        clear_log.clicked.connect(self._clear_log_view)
        head.addWidget(clear_log)
        split.addWidget(self._log_view)
        split.setSizes([710, 470])
        root.addWidget(split)
        self._selected_uid: str | None = None
        self._table.itemSelectionChanged.connect(self._on_selection_changed)

        # 轮询：1s 检测退出 + 读日志缓冲
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._poll)
        self._timer.start()

    def shutdown(self) -> None:
        """销毁前收口：停轮询、等后台线程结束（防信号投递到已析构控件）。

        与线程约定一致：等不到（>10s）的 QThread **不丢引用**（留在 `_workers`），
        否则仍在跑的 QThread 被 GC 会 abort；`_sweep_workers` 会在其真正结束后回收。
        """
        self.stop_polling()
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None:
            app.processEvents()   # 先让 queued 信号落地，避免 GUI 阻塞在 wait 上互锁
        stuck = []
        for w in list(self._workers):
            try:
                if w.isRunning() and not w.wait(10000):
                    stuck.append(w)
                    continue
                w.retire()
            except Exception:
                stuck.append(w)
        self._workers = stuck

    def stop_polling(self) -> None:
        """停止轮询（窗口销毁前必须调，否则定时器会访问已析构控件 → 段错误）。"""
        self._timer.stop()

    # ------------------------------------------------------------ 增删行
    def register(self, handle: ProcessHandle) -> None:
        """新进程入表。"""
        if handle.uid in self._rows:
            return
        row = self._table.rowCount()
        self._table.insertRow(row)
        self._rows[handle.uid] = row
        # 状态点（第一列）
        dot = QTableWidgetItem("● 运行中")
        dot.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        dot.setForeground(Qt.GlobalColor.transparent)  # 颜色由样式覆盖
        self._table.setItem(row, 0, dot)
        self._table.setItem(row, 1, QTableWidgetItem(handle.label))
        self._table.setItem(row, 2, QTableWidgetItem(" ".join(handle.cmd)[:120]))
        self._table.setItem(row, 3, QTableWidgetItem("0s"))
        self._style_row(row, "running")
        self._set_action(row, handle, "stop")
        self._update_count()

    def select_row(self, uid: str) -> None:
        """选中指定进程行（启动后自动展开其输出）。"""
        row = self._rows.get(uid)
        if row is None:
            return
        self._table.selectRow(row)
        self._on_selection_changed()

    def uid_at_row(self, row: int) -> str | None:
        """取某行对应的进程 uid（操作列按钮都带 `uid` 属性）。行越界/无按钮返回 None。"""
        if row < 0 or row >= self._table.rowCount():
            return None
        btn = self._table.cellWidget(row, 4)
        return btn.property("uid") if btn is not None else None

    def _on_selection_changed(self) -> None:
        rows = self._table.selectionModel().selectedRows()
        if not rows:
            self._selected_uid = None
            self._log_view.setPlainText("")
            return
        uid = self.uid_at_row(rows[0].row())
        self._selected_uid = uid
        self._log_view.setPlainText(self._last_log.get(uid, "") if uid else "")
        self._scroll_log_end()

    def _scroll_log_end(self) -> None:
        sb = self._log_view.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _clear_log_view(self) -> None:
        """清空输出并停止跟踪当前行（否则下一次轮询立刻把内容填回来）。"""
        self._log_view.setPlainText("")
        self._selected_uid = None
        self._table.clearSelection()

    def set_stop_waits(self, sigint_wait: float = 3.0, sigterm_wait: float = 2.0) -> None:
        """设置单行/批量停止的协议级等待秒数（协议会话开始时由 MainWindow 下发）。

        参数
        ----
        sigint_wait, sigterm_wait : float
            单位秒；仅影响后续 `stop_many` 调用，不改已开始的停止。
        """
        self._stop_sigint_wait = max(0.0, float(sigint_wait))
        self._stop_sigterm_wait = max(0.0, float(sigterm_wait))

    def set_stop_hook(self, hook) -> None:
        """安装「全部停止」接管钩子（协议会话活跃时由会话统一逆序停止）。

        参数
        ----
        hook : Callable[[], bool] | None
            返回 True 表示已接管（面板不再自己 stop）；返回 False/抛异常走原路径。
            **单行「停止」不走钩子**：协议会话里它是单进程停止，runner 按 F2 规则反应。
        """
        self._stop_hook = hook

    def mark_stopping(self, handles) -> None:
        """把一批 handle 的行标成「停止中」（由会话的 request_stop 触发；不直接发信号）。"""
        for h in handles:
            row = self._rows.get(h.uid)
            if row is None:
                continue
            self._pending_stop.add(h.uid)
            self._style_row(row, "stopping")
            self._set_action(row, h, "stop", enabled=False)

    def stop_one(self, uid: str) -> None:
        """停止单个进程：标记「停止中」+ 禁按钮 + 后台分级停止。

        未知/已清除的 uid 静默忽略（不得抛异常——槽内异常会让 Qt abort）。
        """
        h = self._manager.get(uid)
        row = self._rows.get(uid)
        if h is None or row is None:
            return                     # 未知/已清除的 uid：静默忽略（不得 KeyError）
        # 注意：绝不能改 h.state——manager.stop() 以 state=="running" 为前置条件，
        # 改了会导致「点了停止但进程没被杀」。用面板侧集合表达"停止中"。
        self._pending_stop.add(uid)
        self._style_row(row, "stopping")
        self._set_action(row, h, "stop", enabled=False)
        self._stop_async([h])

    def _on_stop_all(self) -> None:
        """停止全部：协议会话活跃时先交给会话；否则逐行标记「停止中」并逆序批量停止。"""
        hook = self._stop_hook
        if hook is not None:
            try:
                if hook():
                    return
            except Exception:
                pass
        handles = self._manager.running()
        for h in handles:
            row = self._rows.get(h.uid)
            if row is None:
                continue
            self._pending_stop.add(h.uid)
            self._style_row(row, "stopping")
            self._set_action(row, h, "stop", enabled=False)
        self._stop_async(handles)

    def _stop_async(self, handles) -> None:
        """分级停止放 Worker 线程（批量 stop_many 整批分阶段；无它时退回逐个 stop）。

        `stop_many(..., reverse=True)` 按启动逆序整批发信号，各阶段全局只等一次，
        总耗时 ≤ sigint_wait + sigterm_wait + 1 s（进程管理约定）。
        """
        from .workers import Worker
        if not handles:
            return
        handles = list(handles)

        def _do():
            stop_many = getattr(self._manager, "stop_many", None)
            if stop_many is not None:
                stop_many(handles, reverse=True, sigint_wait=self._stop_sigint_wait,
                          sigterm_wait=self._stop_sigterm_wait)
            else:
                for h in reversed(handles):
                    self._manager.stop(h)

        w = Worker(_do)
        # 停止完成后**不在回调里碰 GUI**：常驻 1s 轮询自然会刷新状态，
        # 回调里访问 widget 在窗口销毁竞态下会段错误（v0.9.0 实测）。
        self._workers.append(w)
        # 接收者必须是 QObject 的绑定方法（闭包会被当 direct 连接，在 worker 线程执行，
        # 里面再 wait() 自己 → 段错误）。绑定方法 → Qt 自动 queued 回 GUI 线程。
        w.finished_any.connect(self._sweep_workers)
        w.start()

    def _sweep_workers(self) -> None:
        """回收已结束的后台线程（**只能在 GUI 线程调用**）。"""
        from PyQt6 import sip
        if sip.isdeleted(self):
            return
        alive = []
        for w in self._workers:
            if w.isRunning():
                alive.append(w)
                continue
            w.retire()            # 线程已结束，wait 立即返回
        self._workers = alive

    # ------------------------------------------------------------ 轮询
    def _poll(self) -> None:
        """每秒同步：退出码登记、行状态/按钮、时长、输出。

        【第 9 轮根因修复】不能只靠 prune() 的返回值换按钮：manager.stop() 内部
        已把 state 置为 "exited"，而 prune() 只回收 state=="running" 的进程，
        于是「手动停止」的行永远走不到「清除」分支（自然退出的反而能走）。
        现在改为对每个 handle 按「进程是否还活着」统一同步，幂等且不依赖状态机。
        """
        self._manager.prune()          # 仅登记退出码/状态，不再依赖其返回值
        now = time.time()
        for h in self._manager.all():
            row = self._rows.get(h.uid)
            if row is None or row >= self._table.rowCount():
                continue           # 行映射过期（行已被清除）：跳过，等 _remap_rows 校正
            alive = h.proc.poll() is None
            if alive and h.uid in self._pending_stop:
                self._style_row(row, "stopping")
                self._set_action(row, h, "stop", enabled=False)
            elif alive:
                self._style_row(row, "running")
                self._set_action(row, h, "stop", enabled=True)
                self._table.item(row, 3).setText(f"{int(now - h.started_at)}s")
            else:
                was_stopping = h.uid in self._pending_stop
                self._pending_stop.discard(h.uid)
                code = h.exit_code if h.exit_code is not None else h.proc.poll()
                h.exit_code = code
                # 主动停止（或收到 SIGINT/SIGTERM/SIGKILL）属正常停止，不算异常。
                # `_final_normal` 让「正常停止」跨多次轮询稳定：第一次 poll 后 pending 被清掉，
                # 后续 poll 仍按正常展示（否则 ros2 run 被 SIGINT 后的退出码 1/254 会翻成「异常」）。
                normal = (code == 0 or was_stopping or h.uid in self._final_normal
                          or code in (-2, -15, -9))
                if normal:
                    self._final_normal.add(h.uid)
                stat = "exited-0" if normal else "exited-n"
                self._style_row(row, stat)
                self._set_action(row, h, "clear")
                if not normal and code is not None:      # 非正常退出才标注码
                    item = self._table.item(row, 1)
                    if item and "(退出码" not in item.text():
                        item.setText(f"{item.text()} (退出码 {code})")
            text = _strip_ansi(self._manager.read_output(h, max_bytes=1 << 18))
            if text and text != self._last_log.get(h.uid, ""):
                self._last_log[h.uid] = text
                if h.uid == self._selected_uid:
                    self._log_view.setPlainText(text)
                    self._scroll_log_end()
                self.log_ready.emit(h.uid, text)
        self._update_count()

    def _set_action(self, row: int, handle, kind: str, *, enabled: bool = True) -> None:
        """幂等设置操作列按钮：kind = stop（停止）/ clear（清除）。"""
        cur = self._table.cellWidget(row, 4)
        if cur is not None and cur.property("action_kind") == kind:
            cur.setEnabled(enabled)
            return
        btn = QPushButton("停止" if kind == "stop" else "清除")
        btn.setObjectName("plain")
        btn.setProperty("variant", "plain")
        btn.setProperty("uid", handle.uid)
        btn.setProperty("action_kind", kind)
        # 绑定方法（不用 lambda：闭包在窗口/面板销毁后是隐患，见 Worker.tag 注释）
        btn.clicked.connect(self._on_action_clicked)
        btn.setEnabled(enabled)
        self._table.setCellWidget(row, 4, btn)

    def _on_action_clicked(self) -> None:
        """操作列按钮点击（绑定方法）：按按钮上的 uid/action_kind 分发。"""
        btn = self.sender()
        if btn is None:
            return
        uid = btn.property("uid")
        if not uid:
            return
        if btn.property("action_kind") == "stop":
            self.stop_one(uid)
        else:
            self.clear_row(uid)

    def _style_row(self, row: int, stat: str) -> None:
        from PyQt6.QtGui import QBrush, QColor
        from .themes import current_tokens
        tk = current_tokens()
        color = {"running": tk["success_green"], "exited-0": tk["text_secondary"],
                 "exited-n": tk["danger_red"], "stopping": tk["warning_orange"]}[stat]
        dot = self._table.item(row, 0)
        if dot is not None:
            dot.setForeground(QBrush(QColor(color)))
            dot.setText({
                "running": "● 运行中", "stopping": "● 停止中",
                "exited-0": "● 已停", "exited-n": "● 异常",
            }.get(stat, "●"))
        # 行底色：运行中淡绿、停止淡橙（语义色 6% 透明）
        base = QColor(0, 0, 0, 0)
        if stat == "running":
            base = QColor(tk["success_green"]); base.setAlpha(16)
        elif stat == "stopping":
            base = QColor(tk["warning_orange"]); base.setAlpha(16)
        for col in range(5):
            it = self._table.item(row, col)
            if it is not None:
                it.setBackground(QBrush(base))

    def _update_count(self) -> None:
        run = len(self._manager.running())
        total = len(self._manager.all())
        self._count.setText(f"运行中 {run} / 共 {total}")

    def _clear_finished(self):
        for uid in list(self._rows):
            self.clear_row(uid)

    def clear_row(self, uid: str) -> None:
        """移除已结束进程的行（仅当已退出，运行中拒绝）。"""
        h = self._manager.get(uid)
        # 停止中的进程也不能清除（否则行消失、注册表丢引用、进程还活着）
        if h is None or h.running or uid in self._pending_stop or h.proc.poll() is None:
            return
        row = self._rows.pop(uid, None)
        self._last_log.pop(uid, None)
        self._final_normal.discard(uid)
        self._pending_stop.discard(uid)
        if self._selected_uid == uid:
            self._selected_uid = None
            self._log_view.setPlainText("")
        if row is not None and 0 <= row < self._table.rowCount():
            self._table.removeRow(row)
        self._manager.forget(uid)
        self._remap_rows()
        self._update_count()

    def _remap_rows(self) -> None:
        """按当前表顺序重建 uid→行号（操作列按钮都带 uid 属性）。"""
        self._rows = {}
        for i in range(self._table.rowCount()):
            uid = self.uid_at_row(i)
            if uid:
                self._rows[uid] = i

    # 供测试/日志视图：最近日志
    def log_tail(self, uid: str) -> str:
        """返回该 uid 已累计的输出（供日志窗/测试）；无则空串。"""
        return self._last_log.get(uid, "")