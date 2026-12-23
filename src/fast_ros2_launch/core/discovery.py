"""工作区自动发现（第 6 轮）：指定一个父目录/大盘，递归找出所有 ROS 2 colcon 工作区根。

用户不必逐个添加工作区：给 ~/Codes/ROS 这类上级目录，自动发现其下每个工程
（colcon ws 根）并批量加入。判定一个目录是 ws 根的标志（满足其一）：
  - install/setup.bash（已构建）
  - src/ 下深度≤2 存在 package.xml（源码工程，未构建也算）
  - build/ 与 src/ 同时存在（colcon 痕迹）
排除 build/install/log 内部再嵌套的伪根（ ws 根判定只看顶层标志）。
"""
from __future__ import annotations

from pathlib import Path
from typing import List, Set

__all__ = ["discover_workspaces", "is_workspace_root"]

_SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", ".cache", "build", "install", "log"}


def is_workspace_root(d: Path) -> bool:
    """目录是否为 colcon 工作区根。"""
    if (d / "install" / "setup.bash").is_file():
        return True
    src = d / "src"
    if src.is_dir():
        if (d / "build").is_dir():
            return True
        # src 下深度≤2 有 package.xml。
        # 注意：不用 `src.rglob` —— 它会遍历整棵子树（GUI 线程调用时会卡界面）。
        # 这里只做「两层显式目录扫描」。
        return _src_has_package_xml(src, depth=2)
    return False


def _src_has_package_xml(src: Path, *, depth: int = 2) -> bool:
    """在 src 下按**限定深度**找 package.xml（不递归整棵树）。"""
    if (src / "package.xml").is_file():
        return True
    if depth < 1:
        return False
    try:
        level1 = [e for e in src.iterdir() if e.is_dir()]
    except OSError:
        return False
    for d1 in level1:
        if (d1 / "package.xml").is_file():
            return True
        if depth >= 2:
            try:
                for d2 in d1.iterdir():
                    if d2.is_dir() and (d2 / "package.xml").is_file():
                        return True
            except OSError:
                continue
    return False


def discover_workspaces(root: str | Path, *, max_depth: int = 4) -> List[str]:
    """递归发现 root 下所有 ws 根（含 root 自身），深度有界、跳过无关目录。

    参数
    ----
    max_depth : int
        **目录层数**（不是文件）；0 表示只看 root 自身。

    返回
    ----
    list[str]
        排序去重的绝对路径列表。一旦某目录被判定为 ws 根，不再深入其内部
        （避免把 ws 内嵌套子目录误判为独立 ws）。
    """
    root_p = Path(root).expanduser().resolve()
    found: Set[str] = set()
    if not root_p.is_dir():
        return []

    def walk(d: Path, depth: int) -> None:
        if is_workspace_root(d):
            found.add(str(d))
            return                      # ws 根内部不再深入
        if depth >= max_depth:
            return
        try:
            entries = sorted(d.iterdir())
        except (PermissionError, OSError):
            return
        for child in entries:
            if not child.is_dir() or child.is_symlink():
                continue
            if child.name in _SKIP_DIRS or child.name.startswith("."):
                continue
            walk(child, depth + 1)

    walk(root_p, 0)
    return sorted(found)