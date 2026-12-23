"""环境快照：为子进程构建「已 source」的完整环境（core 层）。

运行环境约定：
- 用 `bash --norc --noprofile -lc 'source <setup> && python3 dump json'` 一次性建好
  "伪 sourced" 环境，GUI 无需手动 source（社区共识：Redis 三项目同款）。
- --norc --noprofile 避免用户 .bashrc 污染与交互卡住（rosman 做法升级）。
- 所有启动子进程共用同一快照 env=，保证命令都能找到 ROS 工具链。
"""
from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

__all__ = [
    "detect_distro_setups",
    "workspace_setup_path",
    "snapshot_env",
    "EnvSnapshotError",
]

_OPT_ROS = "/opt/ros"        # ROS 安装根（测试可 monkeypatch）

_JSON_DUMP = (
    "import os,json;print(json.dumps({k: v for k, v in os.environ.items()}))"
)


class EnvSnapshotError(RuntimeError):
    """环境快照失败（source 报错 / 输出非 JSON / 超时 / 被取消）。"""


class _SnapshotCancelled(Exception):
    """内部信号：快照等待期间 `cancel_event` 被置位（不对外暴露）。"""


def _kill_snapshot(proc: subprocess.Popen) -> None:
    """杀掉快照子进程组（含后代）并尽量收尸；仅供超时/取消两条退出路径用。"""
    try:
        # 独立进程组：killpg 才带得走 bash 的孙进程（sleep/ros 工具）
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass
    try:
        proc.communicate(timeout=2)
    except Exception:
        pass


def _wait_snapshot(proc: subprocess.Popen, *, timeout: float,
                   cancel_event: threading.Event) -> Tuple[str, str]:
    """带取消的 communicate：0.1 s 切片轮询，直到拿到输出 / 超时 / 被取消。

    取消时抛 `_SnapshotCancelled`，超时抛 `subprocess.TimeoutExpired`（由调用方
    统一 killpg 并转成 `EnvSnapshotError`）。只用 `communicate(timeout=...)` 重试
    而不手工读管道：Python 保证重试不丢已读输出，且不被大输出塞满管道卡死。
    """
    deadline = time.monotonic() + timeout
    while True:
        if cancel_event.is_set():
            raise _SnapshotCancelled()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(proc.args, timeout)
        try:
            out, err = proc.communicate(timeout=min(0.1, remaining))
            return out or "", err or ""
        except subprocess.TimeoutExpired:
            continue


def detect_distro_setups() -> List[str]:
    """按约定选**一个**要 source 的发行版 setup.bash（运行环境约定）。

    优先级：
    1. 环境变量 `ROS_DISTRO` 指定的那个（用户明确在用哪个）；
    2. 否则 `/opt/ros` 下**字典序最新**的一个（如 jazzy > humble）；
    3. 都没有 → 空列表。

    为什么只返回一个：多个发行版互相覆盖环境变量（先 source 的被后 source 的
    覆盖），全 source 会让"用户声明在用的 distro"失效。
    """
    opt_ros = Path(_OPT_ROS)
    if not opt_ros.is_dir():
        return []
    distro = os.environ.get("ROS_DISTRO", "").strip()
    if distro:
        setup = opt_ros / distro / "setup.bash"
        if setup.is_file():
            return [str(setup)]
    candidates: List[Path] = []
    try:
        for d in sorted(opt_ros.iterdir()):
            if d.is_dir() and (d / "setup.bash").is_file():
                candidates.append(d / "setup.bash")
    except OSError:
        return []
    return [str(candidates[-1])] if candidates else []


def workspace_setup_path(ws_root: str | Path, ws_rel: str = "") -> Optional[str]:
    """工作区 install/setup.bash 的路径；不存在返回 None。

    `ws_rel` 是扫描时确定的子工作区相对路径（扫描约定）：用户选外层目录、
    包在内层子工作区时，要 source `<ws>/<ws_rel>/install/setup.bash`；
    找不到再退回 `<ws>/install/setup.bash`。
    """
    base = Path(ws_root)
    if ws_rel:
        cand = base / ws_rel / "install" / "setup.bash"
        if cand.is_file():
            return str(cand)
    p = base / "install" / "setup.bash"
    return str(p) if p.is_file() else None


def snapshot_env(setup_scripts: List[str], timeout: float = 20.0,
                 base_env: Optional[Dict[str, str]] = None,
                 cancel_event: Optional[threading.Event] = None) -> Dict[str, str]:
    """source 一串 setup 脚本后 dump 环境（JSON）。

    - setup_scripts: 依次 source（如 [/opt/ros/jazzy/setup.bash, <ws>/install/setup.bash]）
    - timeout: **单位秒**；超时抛 EnvSnapshotError（20s 覆盖 ROS 全量 source 的冷启动）
    - base_env: 子进程使用的完整基础环境；None = 当前进程环境。
    - cancel_event: 可选 `threading.Event`；置位后 0.1 s 内 killpg 整个快照进程组并
      抛 `EnvSnapshotError("环境快照已取消")`（超时/失败语义不变）。不传时行为与旧版一致。
    - 返回完整环境 dict，与当前进程环境合并（保留原环境 + source 后的增量）。
    - 任一 source 失败（非零退出）或输出非 JSON → EnvSnapshotError。
    """
    if not setup_scripts:
        raise EnvSnapshotError("没有可用的 setup 脚本")
    if cancel_event is not None and cancel_event.is_set():
        raise EnvSnapshotError("环境快照已取消")
    source_lines = "\n".join(
        # shlex.quote：路径含单引号/空格时不会把 bash 语法拼坏
        f"if ! source {shlex.quote(s)} >/dev/null; then echo {shlex.quote('SOURCE_FAIL: ' + str(s))} >&2; exit 9; fi"
        for s in setup_scripts
    )
    # bash --norc --noprofile：不受用户 shell 配置干扰；--noprofile 防 login 卡交互
    cmd = ["bash", "--norc", "--noprofile", "-lc", f"{source_lines}\npython3 -c {json.dumps(_JSON_DUMP)}"]

    env = dict(os.environ if base_env is None else base_env)
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
            # 独立进程组：超时时能 killpg 把 bash 的**后代**（如 sleep/ros 工具）一起杀掉。
            # 否则只 kill bash，孙进程变孤儿继续占资源（reliability 实测 P1-4）。
            start_new_session=True,
        )
    except OSError as e:
        raise EnvSnapshotError(f"无法启动 bash：{e}") from e
    try:
        if cancel_event is None:
            out, err = proc.communicate(timeout=timeout)
        else:
            out, err = _wait_snapshot(proc, timeout=timeout, cancel_event=cancel_event)
    except _SnapshotCancelled:
        _kill_snapshot(proc)
        raise EnvSnapshotError("环境快照已取消") from None
    except subprocess.TimeoutExpired:
        _kill_snapshot(proc)
        raise EnvSnapshotError(f"环境快照超时（{timeout}s）：{' '.join(setup_scripts)}") from None

    if proc.returncode != 0:
        # 保留 stderr：source 失败的真实原因（未绑定变量、路径错）都在这里
        lines = [ln for ln in (err or "").strip().splitlines() if ln.strip()]
        detail = lines[-1] if lines else (out or "").strip().splitlines()[-1:] or ["exit=" + str(proc.returncode)]
        raise EnvSnapshotError(f"source 失败：{detail if isinstance(detail, str) else detail[0]}")

    try:
        # 只取最后一个 python3 输出行（stderr 可能有 warning 混入 stdout 前部）
        line = out.strip().splitlines()[-1]
        snap = json.loads(line)
    except (json.JSONDecodeError, IndexError) as e:
        raise EnvSnapshotError(f"环境快照输出非 JSON：{out[:200]!r}") from e

    if not isinstance(snap, dict):
        raise EnvSnapshotError("环境快照不是对象")
    # 合并：先保留 caller 环境，再覆盖 source 后的值（含路径增量）
    env.update(snap)
    return env


def source_env_for_ws(ws_root: str | Path, *, distro_first: bool = True,
                      timeout: float = 20.0, ws_rel: str = "",
                      cancel_event: Optional[threading.Event] = None) -> Dict[str, str]:
    """便捷封装：工作区 + 发行版组合环境。

    顺序：发行版 setup.bash 先（链式 source 的依赖基础），再工作区 install/setup.bash
    （工作区 setup.bash 内已链式 source 发行版，但显式先 source 更稳）。

    参数
    ----
    ws_root : 工作区根目录（无 install/setup.bash 时只 source 发行版）。
    distro_first : False 则不自动 source 发行版（只 source 工作区）。
    timeout : **单位秒**，透传给 snapshot_env。
    ws_rel : 扫描时确定的子工作区相对路径，透传给 workspace_setup_path。
    cancel_event : 可选 `threading.Event`，透传给 snapshot_env（取消即 killpg + 抛错）。
    """
    setups: List[str] = []
    if distro_first:
        setups.extend(detect_distro_setups())
    ws_setup = workspace_setup_path(ws_root, ws_rel)
    if ws_setup:
        setups.append(ws_setup)
    return snapshot_env(setups, timeout=timeout, cancel_event=cancel_event)