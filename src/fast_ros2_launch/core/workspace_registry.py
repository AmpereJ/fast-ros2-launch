"""工作区列表的持久化与显示名规则（纯逻辑，无 Qt 依赖，便于移植与单测）。

**为什么单独成模块**：这两件事以前埋在 `gui/main_window.py` 里，既不好测、也不便
在别的 UI 框架里复用。抽出来以后，任何前端（Qt / Web / TUI）都能直接用。

数据模型
--------
工作区 = 用户选定的**目录路径**（绝对路径字符串），原样保存，不做替换/改名。
列表以 JSON 落盘：`{"workspaces": ["/abs/path/a", "/abs/path/b"]}`。

显示名规则（扫描约定）
--------------------
1. 目录名唯一 → 用目录名（短名，如 `阿克曼小车`）。
2. 目录名重复 → 用 `父目录/目录名`（`ddpg_drlnav/jazzy`、`dqn_drlnav/jazzy`）。
3. 仍重复（父目录也同名）→ 退化为 `~` 相对路径。
4. 任何情况下 tooltip 显示完整路径（由 UI 层负责）。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, Iterable, List

from .atomic import atomic_text

__all__ = ["load_workspaces", "save_workspaces", "display_labels"]


def load_workspaces(path: str | Path) -> List[str]:
    """从 JSON 读取工作区列表。

    参数
    ----
    path : str | Path
        列表文件路径（通常是 `~/.config/fast_ros2_launch/workspaces.json`）。

    返回
    ----
    list[str]
        绝对路径列表；文件不存在、JSON 损坏、条目不是字符串时**跳过坏条目**，
        不抛异常（列表是可有可无的状态，不应阻塞启动）。
    """
    p = Path(path)
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    raw = data.get("workspaces") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return []
    return [w for w in raw if isinstance(w, str) and w]


def save_workspaces(path: str | Path, workspaces: Iterable[str]) -> None:
    """把工作区列表写回 JSON（目录不存在会自动创建；**原子写**）。

    进程在写盘中途被杀时，旧文件必须仍可读：先写同目录临时文件 + fsync，
    再 `os.replace` 覆盖（配置目录约定）。权限沿用旧文件（若存在）。

    异常
    ----
    OSError
        写盘失败时抛出，由调用方决定如何提示（UI 层只提示、不中断）。
    """
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {"workspaces": list(workspaces)}
    data = json.dumps(payload, ensure_ascii=False, indent=2)
    atomic_text(p, data)


def display_labels(workspaces: Iterable[str]) -> Dict[str, str]:
    """计算每个工作区的显示名（规则见模块 docstring）。

    参数
    ----
    workspaces : Iterable[str]
        绝对路径列表（顺序即展示顺序）。

    返回
    ----
    dict[str, str]
        `{绝对路径: 显示名}`。**保证互不相同**（同名冲突会逐级加前缀）。
    """
    ws_list = list(workspaces)
    base = {ws: Path(ws).name or ws for ws in ws_list}

    counts: Dict[str, int] = {}
    for name in base.values():
        counts[name] = counts.get(name, 0) + 1

    labels: Dict[str, str] = {}
    for ws, name in base.items():
        if counts[name] == 1:
            labels[ws] = name
        else:
            parent = Path(ws).parent.name
            labels[ws] = f"{parent}/{name}" if parent else ws

    # 二次去重：父目录也同名时退化为 ~ 相对路径
    seen: Dict[str, int] = {}
    for ws, lab in list(labels.items()):
        if seen.get(lab):
            labels[ws] = str(Path(ws)).replace(str(Path.home()), "~")
        seen[lab] = seen.get(lab, 0) + 1
    return labels
