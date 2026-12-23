"""开发工作区中的小文件编辑、构建计划与可取消的 colcon 任务。"""

from __future__ import annotations

import os
import re
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path

from .atomic import atomic_text
from .env import detect_distro_setups, snapshot_env
from .proc import ProcessManager
from .workspace import SCAN_EXCLUDE_DIRS

_LIMIT = 1024 * 1024


def _source(root: Path, path: Path) -> Path:
    root = root.resolve(strict=True)
    path = Path(os.path.abspath(path))
    if not path.is_relative_to(root) or path.resolve(strict=True) != path:
        raise ValueError("请选择工作区内的普通文件，不支持符号链接")
    if any(p in SCAN_EXCLUDE_DIRS or p.startswith(".") for p in path.relative_to(root).parts):
        raise ValueError("请编辑源码，跳过隐藏路径与 build、install、log 目录")
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("仅支持单一链接的普通文件")
    return path


@dataclass
class Document:
    """一个 UTF-8 源文件的打开快照，保留原始换行和 BOM。"""

    root: Path
    path: Path
    original: bytes
    text: str
    newline: str

    @classmethod
    def load(cls, root: Path, path: Path) -> Document:
        """读取 root 中的文件，超出 1 MiB、混合换行或二进制内容抛 ValueError。"""
        path = _source(root, path)
        with path.open("rb") as stream:
            raw = stream.read(_LIMIT + 1)
        if len(raw) > _LIMIT or b"\0" in raw:
            raise ValueError("仅支持不超过 1 MiB 的 UTF-8 文本")
        text = raw.decode("utf-8-sig")
        newline = "\r\n" if "\r\n" in text else "\n"
        text = text.replace(newline, "\n")
        if any(c in text for c in ("\r", "\u2028", "\u2029", "\u00a0")):
            raise ValueError("文本含编辑器会转换的特殊空白或混合换行")
        if newline == "\r\n" and text.count("\n") != raw.count(b"\r\n"):
            raise ValueError("不支持混合换行")
        return cls(root, path, raw, text, newline)

    def save(self, text: str) -> None:
        """校验并原子保存编辑后的 LF 文本；外部改动、越界或写失败保留旧文件。"""
        path = _source(self.root, self.path)
        if not os.access(path, os.W_OK):
            raise PermissionError("文件只读")
        data = text.replace("\n", self.newline)
        if self.original.startswith(b"\xef\xbb\xbf"):
            data = "\ufeff" + data
        raw = data.encode()
        if len(raw) > _LIMIT or b"\0" in raw:
            raise ValueError("仅支持 1 MiB 以内文本")
        atomic_text(path, data, expected=self.original)
        self.text, self.original = text, raw


def build_command(root: Path, package: str = "") -> list[str]:
    """构造给定 colcon 根的 argv，可选构建至 package（含依赖）。无 src 时拒绝。"""
    if not (root / "src").is_dir():
        raise ValueError("未找到 src，请选择 colcon 工作区根目录")
    cmd = ["colcon", "build", "--event-handlers", "console_direct+"]
    layout = root / "install/.colcon_install_layout"
    if layout.is_file() and layout.read_text().strip() == "merged":
        cmd.append("--merge-install")
    if package:
        if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]*", package):
            raise ValueError("无效的 ROS 包名")
        cmd.extend(["--packages-up-to", package])
    return cmd


class Build:
    """一次构建，cancel 触发进程树停止，output 提供最近 128 KiB 输出。"""

    def __init__(self, root: Path, package: str):
        self.root = root
        self.package = package
        self.cancel = threading.Event()
        self.output = ""

    def run(self) -> int:
        """在 Worker 中准备发行版、启动 colcon 并抽取日志，返回退出码，取消返回 -1。"""
        cmd = build_command(self.root, self.package)
        setups = detect_distro_setups()
        try:
            env = snapshot_env(setups, cancel_event=self.cancel) if setups else os.environ.copy()
        except Exception:
            if self.cancel.is_set():
                return -1
            raise
        if self.cancel.is_set():
            return -1
        # 开发者从应用虚拟环境启动时，避免 CMake 拾取仅装有 GUI 依赖的 Python。
        import sys

        if sys.prefix != sys.base_prefix:
            venv_bin = Path(sys.prefix) / "bin"
            env["PATH"] = os.pathsep.join(
                part for part in env.get("PATH", "").split(os.pathsep) if Path(part) != venv_bin
            )
            if env.get("VIRTUAL_ENV") == sys.prefix:
                env.pop("VIRTUAL_ENV")
        env["PYTHONUNBUFFERED"] = "1"
        manager = ProcessManager()
        handle = manager.start(cmd, env=env, cwd=str(self.root), stderr=subprocess.STDOUT)
        try:
            while handle.running:
                self.output = manager.read_output(handle, max_bytes=131072)
                if self.cancel.wait(0.06):
                    manager.stop(handle)
                    return -1
            self.output = manager.read_output(handle, max_bytes=131072)
            return handle.proc.returncode
        finally:
            if handle.running:
                manager.stop(handle)
