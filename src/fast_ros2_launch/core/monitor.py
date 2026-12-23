"""独立 ROS 进程的生命周期与有界快照交换。"""

from __future__ import annotations

import json
import os
import select
import subprocess
import threading
import time
from contextlib import suppress
from pathlib import Path

from .ros_tools import tool_env


class Monitor:
    """单次监控连接。优先协议环境，否则加载工作区或发行版。latest 只保留最近一帧。"""

    def __init__(self, workspace: str | None, env: dict | None = None):
        self.workspace = workspace
        self.env = env
        self.cancel = threading.Event()
        self.topic = ""
        self.latest = None

    def run(self) -> None:
        """供 Worker 调用。取消时释放订阅，异常或 12 秒无响应抛 RuntimeError。"""
        try:
            env = tool_env(self.workspace, self.env, self.cancel)
        except Exception:
            if self.cancel.is_set():
                return
            raise
        if self.cancel.is_set():
            return
        cmd = ["/usr/bin/python3", "-u", str(Path(__file__).with_name("graph_probe.py"))]
        with subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, start_new_session=True
        ) as proc:
            try:
                self._exchange(proc)
            finally:
                with suppress(BrokenPipeError):
                    proc.stdin.close()
                try:
                    proc.wait(timeout=0.6)
                except subprocess.TimeoutExpired:
                    proc.kill()

    def _exchange(self, proc):
        pending = bytearray()
        sent = ""
        last = time.monotonic()
        while not self.cancel.is_set():
            if time.monotonic() - last > 12:
                raise RuntimeError("ROS 图探针超时，请重连")
            topic = self.topic
            if sent != topic:
                proc.stdin.write((json.dumps(topic) + "\n").encode())
                proc.stdin.flush()
                sent = topic
            if not select.select([proc.stdout], [], [], 0.1)[0]:
                continue
            chunk = os.read(proc.stdout.fileno(), 65536)
            if not chunk:
                raise RuntimeError("ROS 图探针已退出，请检查 ROS 环境和域 ID")
            pending.extend(chunk)
            if len(pending) > 16 * 1024 * 1024:
                raise RuntimeError("ROS 图快照超过 16 MiB")
            while b"\n" in pending:
                line, _, pending = pending.partition(b"\n")
                if not line.startswith(b"{"):
                    continue
                data = json.loads(line)
                if "error" in data:
                    raise RuntimeError(data["error"])
                self.latest = data
                last = time.monotonic()
