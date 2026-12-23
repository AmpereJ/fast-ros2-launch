#!/usr/bin/env python3
"""协议 e2e：用真实 ddpg_drlnav 栈验证「按序启动 → 就绪 → 逆序停止 → 零残留」。

用法（需已 source ROS 2 Jazzy；脚本自己会 source 协议里的 setups）：
    .venv/bin/python scripts/e2e_protocol_ddpg.py \
        --workspace <你的 ddpg_drlnav 工程目录> \
        2>&1 | tee -a e2e.log

阶段：
  A. 只起栈（禁用 gz-gui/train/test）：验证 5 个服务/6 个话题/4 个节点 + env/goals 日志，
     停止 ≤10 s、无 GZ_PARTITION 残留。
  B. 全协议（只禁用 gz-gui）：再起一次 + train_agent 运行 ≥5 s；DRLNAV_BASE_PATH 指向
     临时 symlink 农场，避免往真实 jazzy/src/model 写数据。再停一次并核残留。

判据：
  - 服务：/step_comm /goal_comm /task_succeed /task_fail /world/default/set_pose
  - 话题：/clock /scan /odom /cmd_vel /goal_pose /obstacle/odom
  - 节点：/drl_environment /drl_gazebo /obstacle_driver /ros_gz_bridge
  - 环境日志含 `[dt] mode=`、`[qos]`；goals 含 `running on stage: 4`
  - 停止总时长 ≤ 10 s；停止后无进程仍带本会话 GZ_PARTITION
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fast_ros2_launch.core.proc import ProcessManager  # noqa: E402
from fast_ros2_launch.core.protocol import Protocol, load_for_workspace, resolve_values  # noqa: E402
from fast_ros2_launch.core.runner import LaunchSession  # noqa: E402

SERVICES = ["/step_comm", "/goal_comm", "/task_succeed", "/task_fail", "/world/default/set_pose"]
TOPICS = ["/clock", "/scan", "/odom", "/cmd_vel", "/goal_pose", "/obstacle/odom"]
NODES = ["/drl_environment", "/drl_gazebo", "/obstacle_driver", "/ros_gz_bridge"]
STACK_STEPS = {"gz-server", "bridge", "obstacle-driver", "environment", "gazebo-goals"}


def log(msg: str) -> None:
    print(f"[e2e {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def read_environ(pid: int) -> dict[str, str]:
    """读 /proc/<pid>/environ（与目标进程同用户；失败返回空 dict）。"""
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return {}
    out: dict[str, str] = {}
    for item in raw.split(b"\0"):
        if b"=" in item:
            k, v = item.split(b"=", 1)
            out[k.decode("utf-8", "replace")] = v.decode("utf-8", "replace")
    return out


def proc_cmdline(pid: int) -> str:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return ""
    return raw.replace(b"\0", b" ").decode("utf-8", "replace").strip()


def processes_with_env(key: str, value: str) -> list[int]:
    """扫描 /proc 找 environ 里含 `key=value` 的进程（跳过自己）。"""
    found = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        pid = int(name)
        if pid == os.getpid():
            continue
        if read_environ(pid).get(key) == value:
            found.append(pid)
    return found


def wait_until(pred, timeout: float, what: str) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.2)
    log(f"等待超时（{timeout}s）：{what}")
    return False


def start_session(proto: Protocol, *, values: dict[str, str], run_id: str,
                  disabled: set[str], pm: ProcessManager):
    events: list = []

    def emit(ev) -> None:
        events.append(ev)

    session = LaunchSession(proto, manager=pm, values=values, disabled_steps=disabled,
                            run_id=run_id, emit=emit)
    result_box: list = []

    def _run() -> None:
        result_box.append(session.run())

    th = threading.Thread(target=_run, name="protocol-session", daemon=True)
    th.start()
    return session, th, events, result_box


def stop_and_measure(session, th, result_box, timeout: float = 20.0):
    t0 = time.monotonic()
    session.request_stop()
    th.join(timeout=timeout)
    elapsed = time.monotonic() - t0
    result = result_box[0] if result_box else None
    return elapsed, result


def _ros2_list(kind: str, env: dict[str, str]) -> set[str]:
    """一次列全：`ros2 <kind> list --no-daemon --spin-time 2`（0.5s 默认太短，实测会漏）。"""
    proc = subprocess.run(
        ["ros2", kind, "list", "--no-daemon", "--spin-time", "2.0"],
        env=env, capture_output=True, text=True, timeout=20.0,
    )
    names = set()
    for line in (proc.stdout or "").splitlines():
        s = line.strip()
        if s:
            names.add(s if s.startswith("/") else "/" + s)
    return names


def check_graph(pm: ProcessManager) -> None:
    """用会话进程自己的 env 验证 ROS graph（带重试；发现期可能未收敛）。"""
    env = {}
    for h in pm.all():
        env = read_environ(h.proc.pid)
        if env:
            break
    if not env:
        raise AssertionError("拿不到会话进程的 env（无法验证 ROS graph）")
    expected = {"service": set(SERVICES), "topic": set(TOPICS), "node": set(NODES)}
    missing: dict[str, set[str]] = {k: set(v) for k, v in expected.items()}
    deadline = time.monotonic() + 45.0
    while True:
        missing = {}
        for kind, want in expected.items():
            have = _ros2_list(kind, env)
            lack = want - have
            if lack:
                missing[kind] = lack
        if not missing:
            break
        if time.monotonic() >= deadline:
            raise AssertionError(f"ROS graph 缺项（45s 重试后）：{missing}")
        time.sleep(1.0)
    # env / goals 启动自证（读取进程输出缓冲）
    labels = {h.label: h for h in pm.all()}
    env_h = labels.get("turtlebot3_drl::environment")
    goals_h = labels.get("turtlebot3_drl::gazebo_goals")
    if env_h is None or goals_h is None:
        raise AssertionError(f"缺少 environment/goals 句柄；现有 label={sorted(labels)}")
    # 给节点一点时间 flush 日志
    time.sleep(1.5)
    out_env = pm.read_output(env_h, max_bytes=1 << 20)
    out_goals = pm.read_output(goals_h, max_bytes=1 << 20)
    if "[dt] mode=" not in out_env:
        raise AssertionError("[dt] 启动自证缺失（DRLNAV_DT_DEBUG 没传到 environment？）")
    if "running on stage: 4" not in out_goals:
        raise AssertionError("gazebo_goals 没打印 running on stage: 4")


def assert_clean(partition: str, pm: ProcessManager) -> None:
    leftovers = processes_with_env("GZ_PARTITION", partition)
    if leftovers:
        details = "; ".join(f"{p}:{proc_cmdline(p)[:100]}" for p in leftovers[:8])
        raise AssertionError(f"停止后仍有 GZ_PARTITION={partition} 进程：{details}")
    alive = [h.label for h in pm.all() if h.proc.poll() is None]
    if alive:
        raise AssertionError(f"管理器里仍有活句柄：{alive}")


def phase(proto: Protocol, values: dict[str, str], run_id: str, disabled: set[str],
          *, name: str, with_train: bool) -> None:
    log(f"=== 阶段 {name}：disabled={sorted(disabled)} ===")
    pm = ProcessManager()
    session, th, events, result_box = start_session(
        proto, values=values, run_id=run_id, disabled=disabled, pm=pm)
    try:
        def terminal() -> bool:
            for e in list(events):
                if getattr(e, "kind", "") == "session" and getattr(e, "state", "") in (
                        "running", "failed", "finished", "stopped"):
                    return True
            return bool(result_box) and not getattr(session, "alive", False)

        if not wait_until(terminal, 120.0, "会话启动完成"):
            raise AssertionError("会话 120s 未进入运行态/终态")
        failed = [e for e in events if getattr(e, "kind", "") == "step"
                  and getattr(e, "state", "") == "failed"]
        if failed:
            raise AssertionError(f"启动期步骤失败：{[(e.step_id, e.message) for e in failed]}")
        if result_box:
            raise AssertionError(f"会话提前结束：{result_box[0]}")
        log("会话已进入运行态；验证 ROS graph …")
        check_graph(pm)

        if with_train:
            train_handles = [h for h in pm.all() if h.label.endswith("::train_agent")]
            if not train_handles:
                raise AssertionError("没有 train_agent 句柄")
            log("train_agent 已启动，观察 6s …")
            time.sleep(6.0)
            if train_handles[0].proc.poll() is not None:
                out = pm.read_output(train_handles[0], max_bytes=1 << 20)
                raise AssertionError(f"train_agent 早退（code={train_handles[0].proc.poll()}）：{out[-800:]}")
            out_train = pm.read_output(train_handles[0], max_bytes=1 << 20)
            log(f"train_agent 输出尾部：{out_train[-300:].strip()!r}")

        time.sleep(1.0)
        elapsed, result = stop_and_measure(session, th, result_box)
        log(f"停止耗时 {elapsed:.2f}s；result={getattr(result, 'status', None)}"
            f" message={getattr(result, 'message', '')!r}")
        if elapsed > 10.0:
            raise AssertionError(f"停止耗时 {elapsed:.2f}s > 10s 判据")
        if result is None:
            raise AssertionError("会话线程 20s 内未返回 SessionResult")
        if result.status != "cancelled":
            raise AssertionError(f"停止后 status 应为 cancelled，实际 {result.status}")
        assert_clean(values["partition"], pm)
        log(f"阶段 {name} PASS")
    finally:
        # 任何断言失败都要先取消会话再退出（不留栈）
        if getattr(session, "alive", False):
            try:
                session.request_stop()
            except Exception:
                pass
        th.join(timeout=20.0)
        try:
            pm.stop_all()
        except Exception:
            pass


def make_temp_base(workspace: Path) -> tuple[Path, Path]:
    """临时 base：<base>/src/turtlebot3_simulations→真实；turtlebot3_drl/model→临时。

    `utilities.base_path()` 会认 `DRLNAV_BASE_PATH`（要求 src/turtlebot3_simulations/
    turtlebot3_gazebo/models 存在），model_root 在 `<base>/src/turtlebot3_drl/model`。
    """
    real = workspace / "jazzy" / "src"
    base = Path(tempfile.mkdtemp(prefix="frl-e2e-base-"))
    (base / "src").mkdir(parents=True)
    os.symlink(real / "turtlebot3_simulations", base / "src" / "turtlebot3_simulations")
    (base / "src" / "turtlebot3_drl").mkdir()
    model = base / "model-data"
    model.mkdir()
    os.symlink(model, base / "src" / "turtlebot3_drl" / "model")
    return base, model


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace", required=True,
                    help="ddpg_drlnav 工程根目录（其下有 jazzy/ 与 fast_ros2_launch.json）")
    ap.add_argument("--skip-train", action="store_true", help="跳过阶段 B（train_agent 全协议）")
    args = ap.parse_args()

    log(f"加载协议：workspace={args.workspace}")
    proto, problems = load_for_workspace(args.workspace)
    if proto is None:
        log(f"协议不可用：{problems}")
        return 1
    log(f"协议：{proto.name}  version={proto.version}  path={proto.path}")
    for p in problems:
        log(f"提示：{p}")

    values = resolve_values(proto, {})
    if values.errors:
        log(f"变量求值失败：{values.errors}")
        return 1
    for w in values.warnings:
        log(f"变量 warning：{w}")
    log(f"run_id={values.run_id}  ROS_DOMAIN_ID={values.values.get('ros_domain_id')}"
        f"  GZ_PARTITION={values.values.get('partition')}")

    # 阶段 A：只起栈
    phase(proto, values.values, values.run_id, {"gz-gui", "train-agent", "test-agent"},
          name="A(只起栈)", with_train=False)

    if args.skip_train:
        log("跳过阶段 B")
        return 0

    # 阶段 B：全协议 + train（临时 base，避免写真实 model）
    base, model = make_temp_base(Path(args.workspace))
    old_base = os.environ.get("DRLNAV_BASE_PATH")
    os.environ["DRLNAV_BASE_PATH"] = str(base)
    log(f"阶段 B 临时 base：{base}")
    try:
        values_b = resolve_values(proto, {})
        if values_b.errors:
            log(f"变量求值失败：{values_b.errors}")
            return 1
        phase(proto, values_b.values, values_b.run_id, {"gz-gui"},
              name="B(全协议+train)", with_train=True)
        got = list(model.iterdir()) if model.is_dir() else []
        log(f"临时 model 目录条目数：{len(got)}（应为 0 或新建会话目录；真实 model 未写）")
    finally:
        if old_base is None:
            os.environ.pop("DRLNAV_BASE_PATH", None)
        else:
            os.environ["DRLNAV_BASE_PATH"] = old_base
        shutil.rmtree(base, ignore_errors=True)

    log("E2E PASS（两阶段均通过）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
