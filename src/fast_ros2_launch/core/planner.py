"""启动计划构造：把协议步骤渲染/解析成可直接执行的计划（core 层，无 Qt）。

在环境快照之后运行（session Worker 内）：

- `setup_paths(protocol, values, run_id=...)`：渲染 `environment.setups`
  （`${env:}` 读 **app 环境**；`None` 回退 v1 自动规则，`[]` 显式不 source）。
- `Planner.env_overrides()`：渲染 `environment.vars`（`${env:}` 读 **setup 快照**）；
  优先级：继承环境 < setup 脚本 < 协议 vars < 步骤 env（后两者由 runner 合并）。
- `Planner.plan(step)`：渲染 + 解析一个步骤 → `StepPlan`
  （launch 查 inst/src、run 位置参数 + `--ros-args`、exec argv、write 目标与内容、
  cwd、env、ready.name）。**planner 不写文件、不起进程**。
- `Ros2PkgResolver`：用快照环境调 `ros2 pkg prefix PKG`（5 s 超时 killpg、缓存、
  失败信息含包名与 stderr 尾行），供 `${pkg_prefix:...}` / `${pkg_share:...}` 使用。

路径基准：协议里的相对路径一律相对 `project_root`（协议文件所在目录）。
"""
from __future__ import annotations

import math
import os
import signal
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from .env import detect_distro_setups, workspace_setup_path
from .launch_cmd import build_launch_argv, build_run_argv, launch_label
from .protocol import EnvironmentSpec, Protocol, ReadySpec, Step
from .template import RenderContext, TemplateError, render, stringify

__all__ = [
    "PlanError",
    "StepPlan",
    "setup_paths",
    "Planner",
    "Ros2PkgResolver",
]

#: 源码包搜索时排除的目录（与 workspace 扫描同口径；source 包目录深度见 `_iter_package_xmls`）。
_EXCLUDED_DIRS = frozenset({"build", "install", "log", "__pycache__"})


class PlanError(RuntimeError):
    """启动计划构造失败（setup 不存在 / launch 找不到 / 包解析失败 / write 目标非法等）。

    `str()` 含步骤 id 与字段路径（如 `steps[gz].argv[0]: ...`），可直接展示。
    """


@dataclass(frozen=True)
class StepPlan:
    """一个步骤的执行计划（不可变）。

    字段
    ----
    step : Step
        原步骤对象（保留以便 runner 读取 settle/optional/kind 等）。
    argv : list[str] | None
        exec / launch / run 的最终 argv；write 步骤为 `None`。
    cwd : str
        工作目录绝对路径（缺省 `project_root`；必须存在）。
    env : dict[str, str]
        步骤级 env 覆盖（已渲染，尚未与基础 env 合并）。
    label : str
        运行面板标签：launch/run = `launch_label(pkg, rel/exe)`；
        exec = `<protocol.name>::<step.id>`；write = `""`。
    write : tuple[str, str] | None
        write 步骤的 `(绝对路径, 渲染后内容)`；其余步骤为 `None`。**planner 不写盘**。
    ready : ReadySpec | None
        就绪检查（`name` 已渲染；其余字段原样拷贝）；write 步骤为 `None`。
    name : str
        显示名（`step.name`，为空则 `step.id`）。
    """

    step: Step
    argv: Optional[list[str]]
    cwd: str
    env: dict[str, str]
    label: str
    write: Optional[tuple[str, str]]
    ready: Optional[ReadySpec]
    name: str


# ---------------------------------------------------------------- 小工具
def _kind_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "布尔值"
    if isinstance(value, int):
        return "整数"
    if isinstance(value, float):
        return "浮点数"
    if isinstance(value, str):
        return "字符串"
    if isinstance(value, list):
        return "数组"
    if isinstance(value, dict):
        return "对象"
    return type(value).__name__


def _is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _arg_text(value: Any, where: str) -> str:
    """把 args / ros_args / argv 的 JSON 标量转成待渲染文本；非标量 → PlanError。"""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return stringify(value)
    if isinstance(value, int):
        return stringify(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise PlanError(f"{where}: 浮点数必须是有限值，得到 {value!r}")
        return stringify(value)
    raise PlanError(f"{where}: 必须是字符串或 JSON 标量，得到 {_kind_name(value)}")


def _tail(text: str, *, max_lines: int = 3, max_chars: int = 300) -> str:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    tail = " | ".join(lines[-max_lines:]) if lines else ""
    return tail[:max_chars]


# ---------------------------------------------------------------- setup_paths
def setup_paths(protocol: Protocol, values: Mapping[str, str], *, run_id: str) -> list[str]:
    """渲染并检查 `environment.setups`（返回要依次 source 的脚本绝对路径）。

    规则（PROTOCOL.md §5）：
    - `setups is None`：回退 v1 自动规则 = `detect_distro_setups()` +
      `workspace_setup_path(workspace_root)`；两者都找不到 → `PlanError`（不静默继承环境）。
    - `setups == []`：显式不 source，返回 `[]`（调用方继承 app 环境）。
    - 非空：逐个渲染（`${env:}` 读 **app 进程环境**；不支持 `pkg_*`，那要在快照后解析），
      相对路径按 `project_root` 解析；每个必须是存在的文件，否则 `PlanError` 带出路径。

    参数
    ----
    protocol : Protocol
        协议模型（用其 `project_root` / `workspace_root` / `environment.setups`）。
    values : Mapping[str, str]
        变量最终字符串值（`resolve_values().values`）。
    run_id : str
        本次会话 id（供 `${run_id}`）。

    返回
    ----
    list[str]
        脚本绝对路径列表（按 source 顺序）。

    异常
    ----
    PlanError
        模板渲染失败 / setup 不存在 / 回退也找不到任何脚本。
    """
    setups = protocol.environment.setups
    if setups is None:
        candidates = list(detect_distro_setups())
        ws_setup = workspace_setup_path(protocol.workspace_root)
        if ws_setup:
            candidates.append(ws_setup)
        if not candidates:
            raise PlanError(
                "未找到可用的 setup 脚本：既没有发行版 setup（/opt/ros/*/setup.bash），"
                f"也没有 {protocol.workspace_root}/install/setup.bash"
            )
        return candidates
    if not setups:
        return []
    ctx = RenderContext(
        values=values,
        project_root=protocol.project_root,
        workspace_root=protocol.workspace_root,
        run_id=run_id,
        env=os.environ,
        pkg_prefix=None,
    )
    out: list[str] = []
    for i, raw in enumerate(setups):
        where = f"environment.setups[{i}]"
        if not isinstance(raw, str):
            raise PlanError(f"{where}: 必须是字符串，得到 {_kind_name(raw)}")
        try:
            rendered = render(raw, ctx, where=where)
        except TemplateError as e:
            raise PlanError(str(e)) from e
        path = Path(rendered)
        if not path.is_absolute():
            path = Path(protocol.project_root) / path
        path = path.resolve()
        if not _is_file(path):
            raise PlanError(f"{where}: setup 脚本不存在：{path}")
        out.append(str(path))
    return out


# ---------------------------------------------------------------- 包解析
class Ros2PkgResolver:
    """用会话环境快照调 `ros2 pkg prefix <pkg>` 解析包前缀（带缓存与超时）。

    参数
    ----
    env : Mapping[str, str]
        会话环境快照（已 source 的完整环境）；子进程只继承这一份。
    timeout : float
        单次调用超时（**单位秒**，默认 5）；超时对进程组 `killpg(SIGKILL)`。
    """

    def __init__(self, env: Mapping[str, str], *, timeout: float = 5.0) -> None:
        self._env: dict[str, str] = {str(k): str(v) for k, v in env.items()}
        self._timeout = float(timeout)
        self._cache: dict[str, str] = {}

    def __call__(self, pkg: str) -> str:
        """解析包 `<pkg>` 的前缀路径；失败抛 `PlanError`（含包名与 stderr 尾行）。"""
        if not isinstance(pkg, str) or not pkg:
            raise PlanError("解析包失败：包名不能为空")
        if pkg in self._cache:
            return self._cache[pkg]
        argv = ["ros2", "pkg", "prefix", pkg]
        try:
            proc = subprocess.Popen(
                argv,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=self._env,
                start_new_session=True,
            )
        except OSError as e:
            raise PlanError(f"解析包 {pkg} 失败：无法执行 ros2（{e}）") from e
        try:
            out, err = proc.communicate(timeout=self._timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            try:
                proc.communicate(timeout=2)
            except Exception:  # noqa: BLE001 - 超时清理，进程可能已退出
                pass
            raise PlanError(
                f"解析包 {pkg} 失败：ros2 pkg prefix 超时（{self._timeout:g}s）"
            ) from None
        if proc.returncode != 0:
            detail = _tail(err or out)
            suffix = f"；{detail}" if detail else ""
            raise PlanError(f"解析包 {pkg} 失败：ros2 pkg prefix 退出码 {proc.returncode}{suffix}")
        lines = [ln.strip() for ln in (out or "").splitlines() if ln.strip()]
        if not lines:
            detail = _tail(err)
            suffix = f"；{detail}" if detail else ""
            raise PlanError(f"解析包 {pkg} 失败：ros2 pkg prefix 没有输出{suffix}")
        prefix = lines[-1]
        self._cache[pkg] = prefix
        return prefix


# ---------------------------------------------------------------- 源码包查找
def _iter_package_xmls(src_root: Path) -> list[Path]:
    """`<ws>/src` 下深度 ≤3 的 package.xml（跳过 build/install/log 与隐藏目录）。"""
    try:
        candidates = sorted(src_root.rglob("package.xml"))
    except OSError:
        return []
    out: list[Path] = []
    for path in candidates:
        try:
            rel = path.relative_to(src_root)
        except ValueError:
            continue
        if len(rel.parts) > 3:
            continue
        if any(part.startswith(".") or part in _EXCLUDED_DIRS for part in rel.parts[:-1]):
            continue
        out.append(path)
    return out


def _package_xml_name(path: Path) -> Optional[str]:
    """读 package.xml 的 `<name>`；坏文件返回 `None`（不抛）。"""
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return None
    name_el = root.find("name")
    if name_el is None or not name_el.text:
        return None
    return name_el.text.strip()


# ---------------------------------------------------------------- Planner
@dataclass(frozen=True)
class Planner:
    """把协议步骤渲染/解析成 `StepPlan`（不可变；线程内一次性使用）。

    字段
    ----
    protocol : Protocol
        协议模型（取 name 与 environment.vars）。
    values : Mapping[str, str]
        变量最终字符串值。
    run_id : str
        本次会话 id。
    snapshot_env : Mapping[str, str]
        setup 快照环境（`${env:}` 与 `${pkg_*}` 解析都用它）。
    project_root : str
        协议文件所在目录（绝对路径）。
    workspace_root : str
        工作区根（绝对路径）。
    pkg_prefix : Callable[[str], str] | None
        包前缀解析器（通常 `Ros2PkgResolver(snapshot_env)`）；`None` 时任何
        `pkg_prefix` / `pkg_share` 引用都报错。
    """

    protocol: Protocol
    values: Mapping[str, str]
    run_id: str
    snapshot_env: Mapping[str, str]
    project_root: str
    workspace_root: str
    pkg_prefix: Optional[Callable[[str], str]] = None

    # ---- 上下文与渲染
    def _context(self) -> RenderContext:
        return RenderContext(
            values=self.values,
            project_root=self.project_root,
            workspace_root=self.workspace_root,
            run_id=self.run_id,
            env=self.snapshot_env,
            pkg_prefix=self.pkg_prefix,
        )

    def _render(self, text: Any, ctx: RenderContext, where: str) -> str:
        if not isinstance(text, str):
            raise PlanError(f"{where}: 模板必须是字符串，得到 {_kind_name(text)}")
        try:
            return render(text, ctx, where=where)
        except TemplateError as e:
            raise PlanError(str(e)) from e

    # ---- 环境变量
    def env_overrides(self) -> dict[str, str]:
        """渲染 `environment.vars`（返回要叠加到快照环境上的键值）。

        `${env:...}` 读 `snapshot_env`；`${pkg_prefix:...}` / `${pkg_share:...}`
        用 `pkg_prefix` 解析器。失败抛 `PlanError`（含字段路径）。
        """
        env_spec = self.protocol.environment
        if not isinstance(env_spec, EnvironmentSpec):
            raise PlanError("environment: 必须是对象")
        ctx = self._context()
        out: dict[str, str] = {}
        if not isinstance(env_spec.vars, dict):
            raise PlanError("environment.vars: 必须是对象")
        for key, raw in env_spec.vars.items():
            if not isinstance(key, str) or not key:
                raise PlanError("environment.vars: 环境变量名必须是非空字符串")
            if "=" in key or "\0" in key:
                raise PlanError(f"environment.vars.{key}: 环境变量名不能包含 '=' 或 NUL 字符")
            if not isinstance(raw, str):
                raise PlanError(
                    f"environment.vars.{key}: 必须是字符串模板，得到 {_kind_name(raw)}"
                )
            text = self._render(raw, ctx, f"environment.vars.{key}")
            if "\0" in text:
                raise PlanError(f"environment.vars.{key}: 渲染结果包含 NUL 字符")
            out[key] = text
        return out

    # ---- 步骤计划
    def plan(self, step: Step) -> StepPlan:
        """渲染并解析一个步骤，返回 `StepPlan`。

        参数
        ----
        step : Step
            协议步骤（不检查 `enabled`；由 runner 决定是否跳过）。

        返回
        ----
        StepPlan
            argv / cwd / env / label / write / ready / name 全部就绪。

        异常
        ----
        PlanError
            模板渲染失败、缺少必填字段、launch 找不到（列出已查路径）、
            `pkg_*` 解析失败、write 父目录不存在或相对路径逃出 `project_root`、
            cwd 不存在等。
        """
        if not isinstance(step, Step):
            raise PlanError(f"plan 需要 Step 对象，得到 {type(step).__name__}")
        ctx = self._context()
        base = f"steps[{step.id}]"
        kind = step.kind
        if kind == "launch":
            argv, write, label = self._plan_launch(step, ctx, base)
        elif kind == "run":
            argv, write, label = self._plan_run(step, ctx, base)
        elif kind == "exec":
            argv, write, label = self._plan_exec(step, ctx, base)
        elif kind == "write":
            argv, write, label = self._plan_write(step, ctx, base)
        else:
            raise PlanError(f"{base}.kind: 未知步骤 kind {kind!r}")
        return StepPlan(
            step=step,
            argv=argv,
            cwd=self._plan_cwd(step, ctx, base),
            env=self._plan_env(step, ctx, base),
            label=label,
            write=write,
            ready=self._plan_ready(step, ctx, base),
            name=step.name or step.id,
        )

    def _plan_cwd(self, step: Step, ctx: RenderContext, base: str) -> str:
        raw = step.cwd
        if not isinstance(raw, str):
            raise PlanError(f"{base}.cwd: 必须是字符串")
        project_root = Path(self.project_root)
        if raw:
            rendered = self._render(raw, ctx, f"{base}.cwd")
            cwd_path = Path(rendered)
            if not cwd_path.is_absolute():
                cwd_path = project_root / cwd_path
        else:
            cwd_path = project_root
        cwd_path = cwd_path.resolve()
        if not _is_dir(cwd_path):
            raise PlanError(f"{base}.cwd: 工作目录不存在：{cwd_path}")
        return str(cwd_path)

    def _plan_env(self, step: Step, ctx: RenderContext, base: str) -> dict[str, str]:
        if not isinstance(step.env, dict):
            raise PlanError(f"{base}.env: 必须是对象")
        out: dict[str, str] = {}
        for key, raw in step.env.items():
            if not isinstance(key, str) or not key or "=" in key or "\0" in key:
                raise PlanError(f"{base}.env: 非法环境变量名 {key!r}")
            if not isinstance(raw, str):
                raise PlanError(f"{base}.env.{key}: 必须是字符串模板，得到 {_kind_name(raw)}")
            text = self._render(raw, ctx, f"{base}.env.{key}")
            if "\0" in text:
                raise PlanError(f"{base}.env.{key}: 渲染结果包含 NUL 字符")
            out[key] = text
        return out

    def _plan_ready(self, step: Step, ctx: RenderContext, base: str) -> Optional[ReadySpec]:
        ready = step.ready
        if ready is None or step.kind == "write":
            return None
        if not isinstance(ready, ReadySpec):
            raise PlanError(f"{base}.ready: 必须是对象")
        name = self._render(ready.name, ctx, f"{base}.ready.name")
        return replace(ready, name=name)

    # ---- 四种 kind
    def _plan_exec(
        self, step: Step, ctx: RenderContext, base: str
    ) -> tuple[list[str], None, str]:
        if not isinstance(step.argv, list) or not step.argv:
            raise PlanError(f"{base}.argv: exec 步骤需要非空 argv 数组")
        argv: list[str] = []
        for i, item in enumerate(step.argv):
            text = _arg_text(item, f"{base}.argv[{i}]")
            argv.append(self._render(text, ctx, f"{base}.argv[{i}]"))
        return argv, None, f"{self.protocol.name}::{step.id}"

    def _plan_write(
        self, step: Step, ctx: RenderContext, base: str
    ) -> tuple[None, tuple[str, str], str]:
        if not isinstance(step.path, str) or not step.path:
            raise PlanError(f"{base}.path: write 步骤需要非空 path")
        if not isinstance(step.content, str):
            raise PlanError(f"{base}.content: 必须是字符串")
        rendered_path = self._render(step.path, ctx, f"{base}.path")
        target = self._resolve_write_target(rendered_path, f"{base}.path")
        content = self._render(step.content, ctx, f"{base}.content")
        return None, (str(target), content), ""

    def _plan_run(
        self, step: Step, ctx: RenderContext, base: str
    ) -> tuple[list[str], None, str]:
        package = step.package
        executable = step.executable
        if not isinstance(package, str) or not package:
            raise PlanError(f"{base}.package: run 步骤需要 package")
        if not isinstance(executable, str) or not executable:
            raise PlanError(f"{base}.executable: run 步骤需要 executable")
        positional: list[str] = []
        if step.args is not None:
            if not isinstance(step.args, list):
                raise PlanError(f"{base}.args: run 的 args 必须是数组")
            for i, item in enumerate(step.args):
                text = _arg_text(item, f"{base}.args[{i}]")
                positional.append(self._render(text, ctx, f"{base}.args[{i}]"))
        ros_pairs = self._ros_args(step, ctx, base)
        try:
            argv = build_run_argv(
                pkg=package,
                executable=executable,
                args=ros_pairs,
                positional=positional,
            )
        except ValueError as e:
            raise PlanError(f"{base}: 构造 run 命令失败：{e}") from e
        return argv, None, launch_label(package, executable)

    def _ros_args(self, step: Step, ctx: RenderContext, base: str) -> list[tuple[str, str]]:
        ros_args = step.ros_args
        if not isinstance(ros_args, dict):
            raise PlanError(f"{base}.ros_args: 必须是对象")
        pairs: list[tuple[str, str]] = []
        for key, value in ros_args.items():
            if not isinstance(key, str) or not key.strip():
                raise PlanError(f"{base}.ros_args: 参数名必须是非空字符串")
            text = _arg_text(value, f"{base}.ros_args.{key}")
            pairs.append((key, self._render(text, ctx, f"{base}.ros_args.{key}")))
        return pairs

    def _plan_launch(
        self, step: Step, ctx: RenderContext, base: str
    ) -> tuple[list[str], None, str]:
        package = step.package
        if not isinstance(package, str) or not package:
            raise PlanError(f"{base}.package: launch 步骤需要 package")
        has_launch_file = isinstance(step.launch_file, str) and bool(step.launch_file)
        has_path = isinstance(step.path, str) and bool(step.path)
        if has_launch_file and has_path:
            raise PlanError(f"{base}.launch_file: launch_file 与 path 只能二选一")
        if not has_launch_file and not has_path:
            raise PlanError(f"{base}.launch_file: launch 步骤需要 launch_file 或 path")
        args_pairs = self._launch_args(step, ctx, base)
        if has_path:
            rendered_path = self._render(step.path, ctx, f"{base}.path")
            abs_path = self._resolve_file(rendered_path, f"{base}.path")
            try:
                argv = build_launch_argv(
                    pkg=package,
                    launch_path=str(abs_path),
                    relpath=rendered_path,
                    source="src",
                    args=args_pairs,
                )
            except ValueError as e:
                raise PlanError(f"{base}: 构造 launch 命令失败：{e}") from e
            return argv, None, launch_label(package, rendered_path)
        launch_file = self._render(step.launch_file, ctx, f"{base}.launch_file")
        source, launch_path = self._resolve_launch_file(package, launch_file, step.prefer, base)
        try:
            argv = build_launch_argv(
                pkg=package,
                launch_path=launch_path,
                relpath=launch_file,
                source=source,
                args=args_pairs,
            )
        except ValueError as e:
            raise PlanError(f"{base}: 构造 launch 命令失败：{e}") from e
        return argv, None, launch_label(package, launch_file)

    def _launch_args(self, step: Step, ctx: RenderContext, base: str) -> list[tuple[str, str]]:
        args = step.args
        if args is None:
            return []
        if not isinstance(args, dict):
            raise PlanError(f"{base}.args: launch 的 args 必须是对象")
        pairs: list[tuple[str, str]] = []
        for key, value in args.items():
            if not isinstance(key, str) or not key.strip():
                raise PlanError(f"{base}.args: 参数名必须是非空字符串")
            text = _arg_text(value, f"{base}.args.{key}")
            pairs.append((key, self._render(text, ctx, f"{base}.args.{key}")))
        return pairs

    # ---- 路径解析
    def _resolve_file(self, rendered: str, where: str) -> Path:
        """把渲染后的路径（相对 project_root 或绝对）解析为存在的文件。"""
        path = Path(rendered)
        if not path.is_absolute():
            path = Path(self.project_root) / path
        path = path.resolve()
        if not _is_file(path):
            raise PlanError(f"{where}: 文件不存在：{path}")
        return path

    def _resolve_write_target(self, rendered: str, where: str) -> Path:
        """解析 write 目标：相对路径不得逃出 project_root；父目录必须存在。"""
        path = Path(rendered)
        root = Path(self.project_root).resolve()
        if path.is_absolute():
            target = path.resolve()
        else:
            target = (root / path).resolve()
            if not target.is_relative_to(root):
                raise PlanError(
                    f"{where}: 相对路径逃出 project_root（{root}）：{rendered}"
                )
        if not _is_dir(target.parent):
            raise PlanError(f"{where}: 父目录不存在：{target.parent}（目标 {target}）")
        if _is_dir(target):
            raise PlanError(f"{where}: 目标路径是目录：{target}")
        return target

    def _resolve_launch_file(
        self, package: str, launch_file: str, prefer: str, base: str
    ) -> tuple[str, str]:
        """解析 launch 文件 → `(source, 绝对路径)`；source 为 `"inst"` 或 `"src"`。

        优先级按 `prefer`（缺省 `inst`）：已安装布局两处（isolated / merged）→
        源码 `<ws>/src` 深 ≤3 的 `package.xml` name==package 的包目录；只存在
        一种就用那一种；都没有 → `PlanError` 列出所有找过的路径。
        """
        if os.path.isabs(launch_file) or ".." in Path(launch_file).parts:
            raise PlanError(f"{base}.launch_file: 必须是相对包根且不含 '..' 的路径：{launch_file}")
        if prefer not in ("src", "inst"):
            raise PlanError(f"{base}.prefer: 只能是 'src' 或 'inst'，得到 {prefer!r}")
        ws = Path(self.workspace_root)
        inst_candidates = [
            ws / "install" / package / "share" / package / launch_file,
            ws / "install" / "share" / package / launch_file,
        ]
        inst_path: Optional[Path] = None
        for candidate in inst_candidates:
            if _is_file(candidate):
                inst_path = candidate
                break
        src_root = ws / "src"
        src_path: Optional[Path] = None
        src_checked: list[str] = []
        if _is_dir(src_root):
            for pkg_xml in _iter_package_xmls(src_root):
                if _package_xml_name(pkg_xml) != package:
                    continue
                candidate = pkg_xml.parent / launch_file
                src_checked.append(str(candidate))
                if src_path is None and _is_file(candidate):
                    src_path = candidate
        order = ("src", "inst") if prefer == "src" else ("inst", "src")
        for mode in order:
            if mode == "inst" and inst_path is not None:
                return "inst", str(inst_path.resolve())
            if mode == "src" and src_path is not None:
                return "src", str(src_path.resolve())
        checked = [str(p) for p in inst_candidates] + src_checked
        if not src_checked:
            checked.append(
                f"{src_root}（未找到 package.xml name == {package} 的源码包，深度 ≤3）"
            )
        raise PlanError(
            f"{base}.launch_file: 找不到 launch 文件 {launch_file}（包 {package}）；"
            "已检查：\n  - " + "\n  - ".join(checked)
        )
