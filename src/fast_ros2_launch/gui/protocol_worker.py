"""协议会话后台线程封装（V2）：`LaunchSession.run()` 放进 QThread，事件经信号回 GUI 线程。

为什么单独一个 Worker 子类：
- `LaunchSession.run()` 会阻塞到整段协议结束（含 settle/ready 等待与逆序停止，秒~分钟级），
  必须离开 GUI 线程；但事件（`RunnerEvent`）要在启动过程中实时显示到协议面板 / 运行面板。
- `Worker` 已统一捕获 `BaseException`（`SystemExit` 逃出 QThread.run 会 SIGSEGV），
  这里只负责把 `session.emit` 接到 `event` 信号上。

线程规则（线程约定）：
- `event` 的接收者必须是 **QObject 的绑定方法**（由 MainWindow 连接），不许用 lambda/闭包：
  跨线程信号用 QEvent 队列投递到接收者所在线程；闭包在窗口被 GC 后会留下缺参的克隆
  函数，迟到的信号触发 TypeError → PyQt6 qFatal → abort（v1.0.0 实测）。
- `cancel()` 只调用 `session.request_stop()`（置 threading.Event，幂等、线程安全），
  不在 GUI 线程做任何等待。
"""
from __future__ import annotations

from typing import Any

from PyQt6.QtCore import pyqtSignal

from fast_ros2_launch.gui.workers import Worker

__all__ = ["ProtocolWorker"]


class ProtocolWorker(Worker):
    """在后台线程运行协议会话，并把每一步/会话事件转发到 GUI 线程。

    参数
    ----
    session : LaunchSession
        已构造好的会话对象（需提供 `run()`、`emit` 属性与线程安全的 `request_stop()`）。
        构造时会把 `session.emit` 指向本 Worker 的 `event` 信号（`run()` 内部优先用
        `session.emit`，因此事件从 worker 线程发出 → 绑定方法接收者在 GUI 线程执行）。

    信号
    ----
    event(object) :
        `RunnerEvent`（用 `object` 以免 GUI 依赖 runner 的具体类型）；跨线程 queued 投递。
    """

    event = pyqtSignal(object)          # RunnerEvent

    def __init__(self, session: Any) -> None:
        super().__init__(session.run)
        self.session = session
        # 会话把每条 RunnerEvent 交给这个 emit → 通过 QThread 信号排队回 GUI 线程
        session.emit = self.event.emit

    def cancel(self) -> None:
        """请求停止会话（只置停止标志，立即返回，不阻塞 GUI 线程）。"""
        self.session.request_stop()
