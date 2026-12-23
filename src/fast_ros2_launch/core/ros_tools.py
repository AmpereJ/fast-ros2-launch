"""原生 ROS 工具启动器。进程环境、输出与取消完全独立于启动协议的进程注册表。"""

from __future__ import annotations

import re
import subprocess
import threading
import time

from .env import detect_distro_setups, snapshot_env, source_env_for_ws
from .proc import ProcessManager


def tool_env(workspace: str | None, env: dict | None, cancel: threading.Event) -> dict:
    """取当前协议、工作区或发行版的环境副本。取消时由快照层中止。"""
    if env is not None:
        return dict(env)
    if workspace:
        return source_env_for_ws(workspace, cancel_event=cancel)
    return snapshot_env(detect_distro_setups(), cancel_event=cancel)


class RosTool:
    """单个受管原生窗口。host 为可选 rqt 宿主脚本路径，空值表示独立窗口。"""

    def __init__(self, plugin: str, workspace: str | None, env: dict | None, host: str | None):
        self.plugin = plugin
        self.workspace = workspace
        self.env = env
        self.host = host
        self.cancel = threading.Event()
        self.xid = None
        self.pid = None
        self.domain = ""
        self.output = ""

    def command(self) -> list[str]:
        """按运行模式生成原生工具 argv，插件名仅作为参数传递。"""
        if self.plugin == "rviz2":
            return ["rviz2"]
        if self.host:
            return ["/usr/bin/python3", "-u", self.host, self.plugin]
        return ["rqt", "--standalone", self.plugin]

    def run(self) -> int:
        """后台启动并等待工具退出，取消时分级停止。返回退出码或抛出启动错误。"""
        try:
            env = tool_env(self.workspace, self.env, self.cancel)
        except Exception:
            if self.cancel.is_set():
                return 0
            raise
        if self.cancel.is_set():
            return 0
        self.domain = env.get("ROS_DOMAIN_ID", "0")
        if self.host:
            env["QT_QPA_PLATFORM"] = "xcb"
        manager = ProcessManager()
        handle = manager.start(self.command(), env=env, stderr=subprocess.STDOUT)
        self.pid = handle.proc.pid
        deadline = time.monotonic() + 20
        try:
            while handle.running and not self.cancel.is_set():
                self.output = manager.read_output(handle, max_bytes=16384)
                if self.host and self.xid is None:
                    match = re.search(r"^FRL_XID=(\d+)\n", self.output, re.M)
                    if match:
                        self.xid = int(match.group(1))
                    elif time.monotonic() > deadline:
                        raise RuntimeError("窗口就绪超时，请尝试独立窗口")
                self.cancel.wait(0.1)
            self.output = manager.read_output(handle, max_bytes=16384)
            return handle.proc.poll() or 0
        finally:
            if handle.running:
                manager.stop(handle, sigint_wait=2, sigterm_wait=1)
