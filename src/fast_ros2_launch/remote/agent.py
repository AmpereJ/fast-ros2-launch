"""轻量端仅依赖 Python 标准库和按需加载的 ROS。每条 SSH 连接一个实例。"""

import copy
import json
import os
from pathlib import Path
import queue
import signal
import sys
import threading
import time
import shutil

from fast_ros2_launch.core.development import Build, Document
from fast_ros2_launch.core.monitor import Monitor
from fast_ros2_launch.core.proc import ProcessManager
from fast_ros2_launch.core.protocol import load_for_workspace, Protocol, Step, validate_protocol
from fast_ros2_launch.core.runner import LaunchSession
from fast_ros2_launch.core.workspace import scan_workspace


def _send(**data):
    print(json.dumps(data, ensure_ascii=False), flush=True)


def _read(inbox):
    try:
        for line in sys.stdin:
            inbox.put(json.loads(line))
    finally:
        inbox.put(None)


def _health():
    mem = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            name, val, *_ = line.split()
            if name in ("MemTotal:", "MemAvailable:"):
                mem[name[:-1]] = int(val) // 1024
        free = shutil.disk_usage(Path.home()).free // 1048576
    except (OSError, ValueError):
        return {}
    return dict(load=round(os.getloadavg()[0], 2), free=free, **mem)


class Agent:
    """单工作区、单任务。SSH 结束时按原停止策略回收本连接启动的任务。"""

    def __init__(self):
        self.root = self.protocol = self.doc = None
        self.job = self.thread = self.probe = self.reader = None
        self.follow = None
        self.events = queue.SimpleQueue()
        self.recent = []
        self.logs = {}
        self.targets = []
        self.manager = ProcessManager()
        self.initial_domain = os.environ.get("ROS_DOMAIN_ID")

    def _scan(self, path):
        base = Path(path).expanduser().resolve(strict=True)
        if not base.is_dir() or not path:
            raise ValueError("请选择工作区目录")
        scan = scan_workspace(base)
        protocol, warnings = load_for_workspace(str(base))
        self._unwatch()
        self.job = self.thread = None
        self.recent.clear()
        self.logs.clear()
        self.manager = ProcessManager()
        self.root, self.protocol, self.doc = base, protocol, None
        self.targets = []
        for pkg in scan.packages:
            for launch in pkg.launch_files:
                self.targets.append(
                    (
                        pkg.ws_rel,
                        Step("launch", "launch", package=pkg.name, path=launch.path, args={}),
                        f"{pkg.kind} · {pkg.name} / {launch.relpath}",
                    )
                )
            for exe in pkg.executables:
                self.targets.append(
                    (
                        pkg.ws_rel,
                        Step("run", "run", package=pkg.name, executable=exe, args=[]),
                        f"{pkg.kind} · {pkg.name} / {exe}",
                    )
                )
        _send(
            root=str(base),
            packages=[p.name for p in scan.packages],
            targets=[t[2] for t in self.targets],
            warnings=scan.errors + warnings,
            protocol=protocol.to_dict() if protocol else None,
        )
        self._files(".")

    def _files(self, path):
        folder = (self.root / path).resolve(strict=True)
        if not folder.is_relative_to(self.root):
            raise ValueError("目录越界")
        rows = []
        for item in sorted(folder.iterdir(), key=lambda f: f.name):
            if item.name.startswith(".") or item.name in ("build", "log", "install") or item.is_symlink():
                continue
            if item.is_dir() or item.is_file():
                rows.append([str(item.relative_to(self.root)), item.is_dir()])
            if len(rows) >= 1000:
                break
        _send(folder=str(folder.relative_to(self.root)), files=rows)

    def _start(self, data):
        manager = ProcessManager()
        if data["op"] == "build":
            ws = Path(self.protocol.workspace_root).resolve() if self.protocol else self.root
            if not ws.is_relative_to(self.root):
                raise ValueError("请直接选择构建工作区")
            self.job = Build(ws, data["package"])
        else:
            if data["op"] == "run":
                sub, step, label = copy.deepcopy(self.targets[int(data["index"])])
                args = data["args"]
                if not isinstance(args, dict):
                    raise ValueError("参数应为 JSON 对象")
                if step.kind == "launch":
                    step.args = args
                else:
                    step.ros_args = args
                proto = Protocol(
                    str(self.root / "fast_ros2_launch.json"), name=label, workspace=sub or ".", steps=[step]
                )
            else:
                proto = copy.deepcopy(self.protocol)
                if not proto:
                    raise ValueError("工作区没有启动协议")
                for step in proto.steps:
                    step.enabled = step.id in data["steps"]
                if sum(s.enabled and bool(s.extra.get("x-agent-mode")) for s in proto.steps) > 1:
                    raise ValueError("训练与测试不可同时运行")
            errors = validate_protocol(proto)
            if errors:
                raise ValueError("\n".join(errors))
            previous = self.probe.topic if self.probe else None
            self._unwatch()
            self.follow = previous
            self.job = LaunchSession(
                proto,
                manager=manager,
                values=data.get("values"),
                emit=lambda e: self.events.put(f"{e.step_id or '协议'} · {e.state} {e.message}"),
            )
        self.manager = manager
        self.logs.clear()
        self.recent.clear()
        self.thread = threading.Thread(target=self._work)
        self.thread.start()

    def _work(self):
        try:
            result = self.job.run()
            self.events.put(
                f"退出码 {result}" if isinstance(result, int) else f"{result.status} {result.message}"
            )
        except Exception as exc:
            self.events.put(str(exc))

    def _restore_domain(self):
        if self.initial_domain is None:
            os.environ.pop("ROS_DOMAIN_ID", None)
        else:
            os.environ["ROS_DOMAIN_ID"] = self.initial_domain

    def _unwatch(self):
        self.follow = None
        if self.probe:
            self.probe.cancel.set()
            self.reader.join()
            self.probe = None
        self._restore_domain()

    def _watch(self, topic, domain):
        self._unwatch()
        env = self.job.monitor_env() if isinstance(self.job, LaunchSession) and self.busy else None
        if self.busy and isinstance(self.job, LaunchSession) and not env:
            self.follow = topic
            return
        if not env and domain:
            if not domain.isdecimal() or not 0 <= int(domain) <= 232:
                raise ValueError("域 ID 应在 0 到 232 之间")
            os.environ["ROS_DOMAIN_ID"] = domain
        elif not env:
            self._restore_domain()
        ws = self.protocol.workspace_root if self.protocol else str(self.root)
        self.probe = Monitor(ws if (Path(ws) / "install/setup.bash").exists() else None, env)
        self.probe.topic = topic
        self.reader = threading.Thread(target=self._monitor)
        self.reader.start()

    def _monitor(self):
        try:
            self.probe.run()
        except Exception as exc:
            self.events.put(f"监控异常 {exc}")

    @property
    def busy(self):
        """当前任务线程是否存活。"""
        return bool(self.thread and self.thread.is_alive())

    def tick(self):
        """持续排空进程管道，限长保留尾部。"""
        if self.follow is not None:
            if not self.busy:
                self.follow = None
            elif self.job.monitor_env() is not None:
                self._watch(self.follow, "")
        for handle in self.manager.all():
            self.logs[handle.label] = self.manager.read_output(handle, max_bytes=16384)
        if isinstance(self.job, Build):
            self.logs["colcon"] = self.job.output[-16384:]
        while not self.events.empty():
            self.recent.append(self.events.get())
        self.recent = self.recent[-32:]

    def stop(self):
        """仅取消本连接当前任务，实际停止由任务线程负责。"""
        if self.busy:
            if isinstance(self.job, Build):
                self.job.cancel.set()
            else:
                self.job.request_stop()

    def dispatch(self, data):
        """执行固定动作，任何远端文件内容均作为数据返回。"""
        op = data["op"]
        if op == "poll":
            _send(
                busy=self.busy,
                health=_health(),
                events=self.recent,
                logs=list(self.logs),
                output=self.logs.get(data["log"], ""),
                monitor=self.probe.latest if self.probe else None,
            )
        elif op == "stop":
            self.stop()
        elif op == "scan":
            if self.busy:
                raise ValueError("请先停止当前任务")
            self._scan(data["path"])
        elif not self.root:
            raise ValueError("请先扫描工作区")
        elif op == "files":
            self._files(data["path"])
        elif op == "open":
            self.doc = Document.load(self.root, self.root / data["path"])
            _send(file=data["path"], text=self.doc.text)
        elif op == "save":
            if self.busy or not self.doc or self.doc.path != self.root / data["path"]:
                raise ValueError("请先停止任务并核对文件")
            self.doc.save(data["text"])
            if self.doc.path.name == "fast_ros2_launch.json":
                self.protocol = None
                _send(saved="启动协议已修改，请重新扫描工作区")
                return
            _send(saved=True)
            if data.get("build"):
                self._start(dict(op="build", package=data["package"]))
        elif op in ("build", "run", "launch"):
            if self.busy:
                raise ValueError("已有任务在运行")
            self._start(data)
        elif op == "watch":
            if isinstance(self.job, Build) and self.busy:
                raise ValueError("请等待构建结束后连接监控")
            self._watch(data["topic"], data["domain"])
        elif op == "unwatch":
            self._unwatch()
        elif op == "sample" and self.probe:
            self.probe.topic = data["topic"]


def main():
    """启动 JSON 行循环。断线与 SIGHUP 均触发清理。"""
    os.environ["FRL_LITE_SCAN"] = "1"
    agent = Agent()
    inbox = queue.Queue(maxsize=32)
    exiting = False

    def shutdown(*_):
        nonlocal exiting
        exiting = True

    for sig in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, shutdown)
    threading.Thread(target=_read, args=(inbox,), daemon=True).start()
    print("FRL-AGENT-1", flush=True)
    try:
        last = time.monotonic()
        while not exiting and time.monotonic() - last < 90:
            agent.tick()
            try:
                data = inbox.get(timeout=0.15)
            except queue.Empty:
                continue
            last = time.monotonic()
            if data is None:
                break
            try:
                agent.dispatch(data)
            except Exception as exc:
                _send(error=str(exc))
    finally:
        agent.stop()
        agent._unwatch()
        if agent.thread:
            agent.thread.join()
