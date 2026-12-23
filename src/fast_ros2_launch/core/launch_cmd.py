"""`ros2 launch` / `ros2 run` 命令行构造（纯函数，无 Qt、无子进程）。

**用途**：把"选中的包 + 启动对象 + 参数表单值"翻译成可直接 `subprocess` 执行的
`argv` 列表（**不经过 shell**，因此参数值里的空格、引号、`$` 都不需要转义）。

**为什么单独成模块**：以前这段逻辑内联在 `gui/main_window.py` 的 `_launch()` 里，
既不好单测，也不便移植（换 UI 框架就得抄一遍）。现在 UI 只负责取数据。

关键规则（扫描/进程约定）
---------------------
- **源码包**（`LaunchFile.source == "src"`）：包还没 `colcon build`，`ros2 launch`
  需要**绝对路径**：`ros2 launch /abs/path/sim.launch.py key:=value ...`
- **已安装包**（`source == "inst"`）：用 `pkg` + 相对 `share/<pkg>/` 的路径：
  `ros2 launch <pkg> launch/sim.launch.py key:=value ...`
- **可执行**：`ros2 run <pkg> <exe> key:=value ...`（同上参数透传）
- 参数一律 `key:=value`、**空格分隔**；值为空字符串表示"显式传空"，不传则用 launch 默认。
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable, List, Sequence

__all__ = [
    "build_launch_argv",
    "build_run_argv",
    "launch_label",
    "args_to_argv",
]


def args_to_argv(args: Iterable[tuple[str, str]]) -> List[str]:
    """把 `(name, value)` 序列转成 `["name:=value", ...]`。

    参数
    ----
    args : Iterable[tuple[str, str]]
        参数名与值（值可以是空串，表示显式传空）。

    返回
    ----
    list[str]
        ROS 2 launch 参数写法；顺序与输入一致（便于复现与日志比对）。
    """
    return [f"{name}:={value}" for name, value in args]


def launch_label(pkg: str, relpath: str) -> str:
    """运行面板里显示的名字：`<pkg>::<相对路径>`（与命令一一对应，便于排查）。"""
    return f"{pkg}::{relpath}"


def build_launch_argv(
    *,
    pkg: str,
    launch_path: str,
    relpath: str,
    source: str,
    args: Sequence[tuple[str, str]] = (),
) -> List[str]:
    """构造 `ros2 launch` 的 argv。

    参数
    ----
    pkg : str
        包名（仅用于校验/调用方上下文；命令用 launch 文件绝对路径）。
    launch_path : str
        launch 文件**绝对路径**（源码/安装包都用它）。
    relpath : str
        相对包根的路径（如 `launch/sim.launch.py`），用于调用方标签/校验；
        不再直接拼进 `ros2 launch` 命令（CLI 的 relpath 基准是 share/<pkg>/launch）。
    source : str
        `"src"` 或 `"inst"`；当前两者都走绝对路径（保留参数兼容旧调用）。
    args : Sequence[tuple[str, str]]
        参数名/值序列。

    返回
    ----
    list[str]
        形如 `["ros2", "launch", <目标>, "key:=value", ...]`。

    异常
    ----
    ValueError
        `pkg` 为空，或 `launch_path` 为空（两种都无法构造合法命令）。
    """
    if not pkg:
        raise ValueError("构造 launch 命令需要包名")
    if not launch_path:
        raise ValueError("构造 launch 命令需要 launch 文件路径")
    # 安装包也走绝对路径。ROS2 CLI 的 `ros2 launch <pkg> <relpath>` 实际以
    # `<share>/<pkg>/launch/` 为基准解析 relpath；而扫描得到的 relpath 是相对
    # `<share>/<pkg>` 的（如 launch/sim.launch.py），直接传会多拼一层 launch/ 失败。
    # 绝对路径对 isolated/merged/share 根布局都成立（exp-0011 实测）。
    target = str(Path(launch_path).resolve())
    argv = ["ros2", "launch", target]
    return argv + args_to_argv(args)


def build_run_argv(
    *,
    pkg: str,
    executable: str,
    args: Sequence[tuple[str, str]] = (),
    positional: Sequence[str] = (),
) -> List[str]:
    """构造 `ros2 run` 的 argv。

    参数
    ----
    pkg : str
        包名。
    executable : str
        可执行名（`ros2 run <pkg> <exe>`）。
    args : Sequence[tuple[str, str]]
        参数名/值序列 → 组装成 ROS 2 参数语法 `--ros-args -p key:=value`。
    positional : Sequence[str]
        位置参数（原样放在 `--ros-args` **之前**，例如 `parameter_bridge` 的
        `/world/default/set_pose@ros_srv/SetEntityPose`）；默认空序列，旧调用不变。

    返回
    ----
    list[str]
        形如 `["ros2", "run", <pkg>, <exe>, *positional, "--ros-args", "-p", "key:=value"]`。
        注意：`ros2 run` 把 argv 原样交给可执行，裸 `key:=value` **不会**成为参数
        （v1.0.0 的写法实际无效，M15）。无 ros 参数时不加 `--ros-args`；
        位置参数即使没有 ros 参数也照常输出。

    异常
    ----
    ValueError
        `pkg` 或 `executable` 为空。
    """
    if not pkg:
        raise ValueError("构造 run 命令需要包名")
    if not executable:
        raise ValueError("构造 run 命令需要可执行名")
    base = ["ros2", "run", pkg, executable, *positional]
    pairs = args_to_argv(args)
    if not pairs:
        return base
    ros_args = ["--ros-args"]
    for pair in pairs:
        ros_args += ["-p", pair]
    return base + ros_args
