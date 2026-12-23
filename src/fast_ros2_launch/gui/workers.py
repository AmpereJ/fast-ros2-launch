"""GUI 后台任务封装：core 阻塞调用放进 QThread，完成/失败通过信号回 UI 线程。

保证 P0 非功能需求「UI 永不因扫描/命令卡死」：扫描、环境快照、launch 解析
都在 Worker 线程执行，结果经信号投递。
"""
from __future__ import annotations

import traceback
from typing import Any, Callable

from PyQt6.QtCore import QThread, pyqtSignal


class Worker(QThread):
    """把 fn(*args, **kwargs) 放进线程执行，结果/失败发信号。

    用法：w = Worker(fn, arg1, kw=2); w.done.connect(cb); w.failed.connect(eb); w.start()
    """

    done = pyqtSignal(object)          # fn 返回值
    failed = pyqtSignal(str, str)      # (异常类型名, 异常消息)
    finished_any = pyqtSignal()        # 无论成败都发（清理用）

    def __init__(self, fn: Callable, *args: Any, **kwargs: Any) -> None:
        super().__init__()
        self._fn = fn
        self._args = args
        self._kwargs = kwargs
        #: 调用方附加的上下文（任意对象）。槽里用 `self.sender().tag` 取回，
        #: 这样信号接收者就能用 **QObject 的绑定方法**（生命周期随窗口对象断开），
        #: 而不必用闭包/默认参数——窗口被 GC 后迟到的 `done` 会调到"克隆函数"，
        #: 缺参数抛 TypeError → PyQt6 qFatal → abort（v1.0.0 实测崩溃）。
        self.tag: Any = None

    def retire(self) -> None:
        """安全退场：线程真正结束后再让调用方丢弃引用。

        **只在 `isRunning() == False` 时调用**（调用方负责过滤）。带超时的 wait
        不够用：分级停止的线程最长 ~6s，超时后仍被移除会让 Python GC 回收
        仍在收尾的 QThread → 段错误（v0.9.0 实测）。这里无超时等待，代价仅是
        已结束线程的立即返回。
        """
        try:
            if self.isRunning():
                self.wait()
        except RuntimeError:
            pass

    def run(self) -> None:
        """线程体：执行 fn(*args, **kwargs)；异常转 `failed(type, msg)` 并打印 traceback。"""
        try:
            result = self._fn(*self._args, **self._kwargs)
            self.done.emit(result)
        except BaseException as e:  # noqa: BLE001 —— 见下：SystemExit 也必须拦住
            # `SystemExit`/`KeyboardInterrupt` 不是 Exception 子类；它们逃出 QThread.run
            # 会让线程状态残留、进程退出时 SIGSEGV（reliability 实测 4/4）。
            # 统一转成 failed 信号，把"线程意外结束"变成可读错误。
            self.failed.emit(type(e).__name__, str(e))
            traceback.print_exc()
        finally:
            self.finished_any.emit()