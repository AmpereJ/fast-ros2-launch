"""在独立子进程中加载受信任的 launch 描述。Python 模块与工厂函数会执行。"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import List

from .launch_args import LaunchArg, launch_arg_from_declare

__all__ = ["parse_launch_file_args", "LaunchArgsResult", "load_launch_description"]


@dataclass
class LaunchArgsResult:
    """一次静态参数提取的结果。"""

    args: List[LaunchArg] = field(default_factory=list)
    partial: bool = False  # True=静态加载部分失败（含 include 未解析）
    errors: List[str] = field(default_factory=list)


def load_launch_description(launch_file: str | Path):
    """加载 launch 描述，不启动描述中的节点。

    返回 LaunchDescription；失败抛回底层异常（由 parse_launch_file_args 捕获包装）。
    需要 ROS launch 库在 PATH 上（由调用方确保 launch env / PYTHONPATH）。
    """
    from launch.launch_description_sources import AnyLaunchDescriptionSource  # noqa: F401

    p = Path(launch_file)
    if not p.is_file():
        raise FileNotFoundError(f"launch 文件不存在：{p}")
    source = AnyLaunchDescriptionSource(str(p))
    ld = source.try_get_launch_description_without_context()
    if ld is None:
        # try_get_launch_description_without_context 对"加载失败"返回 None（不抛）。
        # v1.0.0 直接把它传下去 → 报 `'NoneType' object has no attribute ...`，把真实
        # 原因（语法错/缺 generate_launch_description/import 失败）全掩盖了。
        raise RuntimeError(
            f"无法静态加载 launch 描述（语法错误、缺少 generate_launch_description 或 import 失败）：{p}"
        )
    return ld


def _describe(launch_file: str | Path) -> LaunchArgsResult:
    """提取 launch 文件声明的全部参数（名称/默认值/说明/choices）。

    - 静态加载成功 → 用 get_launch_arguments() 拿 DeclareLaunchArgument
    - include 嵌套的 launch 参数也会被收集（get_launch_arguments 内置递归，
      遇无法静态 resolve 的 include 会忽略并继续——见 Jazzy 源码注释）
    """
    result = LaunchArgsResult()
    try:
        ld = load_launch_description(launch_file)
    except BaseException as e:  # noqa: BLE001 —— SystemExit 也要转可读错误（不能逃出 Worker）
        result.partial = True
        result.errors.append(f"静态加载失败：{e}")
        return result

    try:
        # get_launch_arguments() 返回 List[DeclareLaunchArgument]（含 include 递归收集）
        declares = ld.get_launch_arguments(conditional_inclusion=True)
    except BaseException as e:  # noqa: BLE001
        result.partial = True
        result.errors.append(f"参数收集失败：{e}")
        return result

    seen: set = set()
    for decl in declares:
        arg = launch_arg_from_declare(decl)
        if arg.name in seen:
            continue
        seen.add(arg.name)
        result.args.append(arg)
    return result


def parse_launch_file_args(launch_file: str | Path, timeout: float = 8.0) -> LaunchArgsResult:
    """隔离解析指定文件，超时（秒）或子进程异常返回带错误的 partial 结果。"""
    env = os.environ.copy()
    src = str(Path(__file__).resolve().parents[2])
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [src, env.get("PYTHONPATH")]))
    try:
        with subprocess.Popen(
            [sys.executable, "-m", "fast_ros2_launch.core.launch_parser", str(launch_file)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        ) as proc:
            try:
                data, _ = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                return LaunchArgsResult(partial=True, errors=[f"解析超时（{timeout:g} 秒）"])
            if proc.returncode:
                raise ValueError(f"解析进程退出码 {proc.returncode}")
        obj = json.loads(data)
        return LaunchArgsResult([LaunchArg.from_dict(v) for v in obj["args"]], obj["partial"], obj["errors"])
    except (ValueError, OSError, KeyError, TypeError) as exc:
        return LaunchArgsResult(partial=True, errors=[f"解析失败：{exc}"])


if __name__ == "__main__":
    # 将 launch 自身的打印与 JSON 分离，避免插件输出污染结果或填满管道。
    output = os.dup(1)
    os.dup2(2, 1)
    with os.fdopen(output, "w", encoding="utf-8") as result:
        json.dump(asdict(_describe(sys.argv[1])), result)
