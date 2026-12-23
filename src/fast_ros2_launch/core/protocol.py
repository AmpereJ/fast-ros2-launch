"""启动协议（`fast_ros2_launch.json`）的数据模型、校验、读写与发现（core 层）。

协议语义唯一来源：`docs/PROTOCOL.md`（v1.0）。

本模块职责：

- 模型（可变 dataclass）：`Protocol` / `Variable` / `Step` / `ReadySpec` / `AutoSpec` /
  `EnvironmentSpec` / `StopSpec` / `Preset`；**未知字段逐层进 `extra`，保存不丢**。
- 加载：`load_protocol`（重复 JSON 键拦截）→ `parse_protocol` → `validate_protocol`。
- 保存：`save_protocol`（校验 → 同目录 tmp + fsync + `os.replace`；沿用旧权限；失败清理 tmp）。
- 发现：`discover_protocols` / `load_for_workspace`（候选顺序与归属匹配见 PROTOCOL.md §2）。
- 变量求值：`resolve_values`（auto 生成 / override 宽松解析 / 严格校验）、
  `value_to_default_json`（GUI「保存当前参数为默认值」用）。

本模块不 import Qt、不启动子进程、不在 import 期改环境。
"""
from __future__ import annotations

import difflib
import json
import math
import os
import posixpath
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from .atomic import atomic_text
from .template import (
    RESERVED_TEMPLATE_NAMES,
    free_ros_domain_id,
    generate_run_id,
    stringify,
    validate_template,
)

__all__ = [
    "PROTOCOL_FILENAME",
    "PROTOCOL_ID",
    "PROTOCOL_VERSION",
    "SUPPORTED_VERSIONS",
    "ProtocolError",
    "AutoSpec",
    "Variable",
    "ReadySpec",
    "Step",
    "EnvironmentSpec",
    "StopSpec",
    "Preset",
    "Protocol",
    "load_protocol",
    "parse_protocol",
    "validate_protocol",
    "save_protocol",
    "DiscoveryResult",
    "discover_protocols",
    "load_for_workspace",
    "is_workspace_root",
    "ResolvedValues",
    "resolve_values",
    "value_to_default_json",
]

# ---------------------------------------------------------------- 常量
PROTOCOL_FILENAME = "fast_ros2_launch.json"
PROTOCOL_ID = "fast-ros2-launch/protocol"
PROTOCOL_VERSION = "1.0"
SUPPORTED_VERSIONS = ("1.0",)

#: `parse_protocol` 未给文件路径时的占位值（`project_root` 退回当前目录）。
_MEMORY_PATH = "<memory>"

INT32_MIN = -(2 ** 31)
INT32_MAX = 2 ** 31 - 1

VAR_TYPES = ("string", "int", "float", "bool", "enum")
STEP_KINDS = ("launch", "run", "exec", "write")
READY_KINDS = ("topic", "service", "node")
AUTO_GENERATORS = ("free_ros_domain_id", "run_id")

#: 变量名保留集合（`template.RESERVED_TEMPLATE_NAMES` 的 frozenset 形式）。
_RESERVED_NAMES = frozenset(RESERVED_TEMPLATE_NAMES)

_VAR_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_STEP_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_INT_RE = re.compile(r"[+-]?\d+")
_FLOAT_RE = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")

_TRUE_WORDS = frozenset({"true", "1", "yes", "on"})
_FALSE_WORDS = frozenset({"false", "0", "no", "off"})

#: 各层已知字段（未知字段 → extra + warning；`x-` 前缀免警告）。
_TOP_KEYS = ("protocol", "version", "name", "description", "workspace", "environment",
             "variables", "steps", "stop", "presets")
_ENVIRONMENT_KEYS = ("setups", "vars")
_VARIABLE_KEYS = ("name", "label", "type", "default", "choices", "min", "max", "step",
                  "unit", "description", "group", "auto")
_AUTO_KEYS = ("generator", "min", "max")
_READY_KEYS = ("kind", "name", "timeout_seconds", "interval_seconds")
_STEP_KEYS = ("id", "name", "kind", "enabled", "optional", "settle_seconds", "ready",
              "cwd", "env", "package", "executable", "launch_file", "path", "prefer",
              "args", "ros_args", "argv", "content")
_STOP_KEYS = ("order", "interrupt_wait_seconds", "term_wait_seconds")
_PRESET_KEYS = ("name", "description", "values", "steps")

#: 数值范围（秒；含端点）。stop 等待范围文档未写，取 0–600 与 settle 对齐。
_SETTLE_RANGE = (0.0, 600.0)
_READY_TIMEOUT_RANGE = (0.5, 600.0)
_READY_INTERVAL_RANGE = (0.5, 60.0)
_STOP_WAIT_RANGE = (0.0, 600.0)

#: ROS_DOMAIN_ID 合法上限（Linux DDS 端口上限，见 RESEARCH_ddpg_drlnav.md）。
_DOMAIN_ID_MAX = 232


# ---------------------------------------------------------------- 异常
class ProtocolError(ValueError):
    """协议加载/校验/保存错误。

    `str()` 含协议路径与多条错误（每条一行）；`errors` 属性保留未格式化的
    错误列表，便于界面逐条展示。
    """

    def __init__(self, message: str, errors: Optional[Sequence[str]] = None) -> None:
        self.errors: list[str] = list(errors) if errors else ([message] if message else [])
        super().__init__(message)


# ---------------------------------------------------------------- 模型
@dataclass
class AutoSpec:
    """`variables[].auto`：自动取值生成器。

    `generator` 为 `free_ros_domain_id`（扫描 `/proc` 取最小空闲 ROS_DOMAIN_ID，
    区间 `min`..`max`）或 `run_id`（`frl-YYYYMMDD-HHMMSS-xxxx`）。
    """

    generator: str
    min: int = 130
    max: int = 229
    extra: dict = field(default_factory=dict)


@dataclass
class Variable:
    """一个可调参数（`variables[]`）。"""

    name: str
    type: str
    default: Any = None
    label: str = ""
    description: str = ""
    unit: str = ""
    group: str = ""
    choices: list[Any] = field(default_factory=list)
    min: Optional[float] = None
    max: Optional[float] = None
    step: Optional[float] = None
    auto: Optional[AutoSpec] = None
    extra: dict = field(default_factory=dict)

    def is_auto(self) -> bool:
        """是否处于“自动”状态：有 `auto` 生成器且 `default` 为 null。"""
        return self.auto is not None and self.default is None


@dataclass
class ReadySpec:
    """步骤就绪检查（`steps[].ready`）；时间单位均为秒。"""

    kind: str
    name: str
    timeout_seconds: float = 30.0
    interval_seconds: float = 1.0
    extra: dict = field(default_factory=dict)


@dataclass
class Step:
    """一个启动步骤（`steps[]`）；字段按 PROTOCOL.md §7 顺序。

    `executable` 为 `run` 步骤必需（PROTOCOL.md §7.2）；API_FREEZE §3 的字段
    清单漏列，按协议补上。`argv` 在边界统一转字符串（JSON 标量会被 `stringify`）。
    """

    id: str
    kind: str
    name: str = ""
    enabled: bool = True
    optional: bool = False
    settle_seconds: float = 0.0
    ready: Optional[ReadySpec] = None
    cwd: str = ""
    env: dict[str, str] = field(default_factory=dict)
    package: str = ""
    executable: str = ""
    launch_file: str = ""
    path: str = ""
    prefer: str = "inst"
    args: Any = None
    ros_args: dict[str, Any] = field(default_factory=dict)
    argv: list[str] = field(default_factory=list)
    content: str = ""
    extra: dict = field(default_factory=dict)


@dataclass
class EnvironmentSpec:
    """`environment`：`setups` 为 `None` 表示“缺省 → 回退 v1 自动规则”，`[]` 表示“显式不 source”。"""

    setups: Optional[list[str]] = None
    vars: dict[str, str] = field(default_factory=dict)
    extra: dict = field(default_factory=dict)


@dataclass
class StopSpec:
    """`stop`：停止顺序与分级等待时间（单位秒）。"""

    order: str = "reverse"
    interrupt_wait_seconds: float = 3.0
    term_wait_seconds: float = 2.0
    extra: dict = field(default_factory=dict)


@dataclass
class Preset:
    """`presets[]`：一组变量值 + 可选的步骤启用开关。"""

    name: str
    description: str = ""
    values: dict[str, Any] = field(default_factory=dict)
    steps: dict[str, bool] = field(default_factory=dict)
    extra: dict = field(default_factory=dict)


@dataclass
class Protocol:
    """一份已解析的启动协议。

    `warnings` 为加载期警告（未知字段 / 外部绝对路径），**不写入文件**。
    `path` 为协议文件绝对路径（`parse_protocol` 内存协议为 `"<memory>"`）。
    """

    path: str
    version: str = "1.0"
    name: str = ""
    description: str = ""
    workspace: str = "."
    environment: EnvironmentSpec = field(default_factory=EnvironmentSpec)
    variables: list[Variable] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)
    stop: StopSpec = field(default_factory=StopSpec)
    presets: list[Preset] = field(default_factory=list)
    extra: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def project_root(self) -> str:
        """协议文件所在目录（绝对路径）；内存协议的占位路径 → 当前目录。"""
        return os.path.dirname(os.path.abspath(self.path))

    @property
    def workspace_root(self) -> str:
        """`project_root / workspace` 的绝对路径（`workspace` 缺省 `.`）。"""
        return os.path.abspath(os.path.join(self.project_root, self.workspace or "."))

    def variable(self, name: str) -> Optional[Variable]:
        """按名查找变量；找不到返回 `None`（重名返回第一个）。"""
        for var in self.variables:
            if isinstance(var, Variable) and var.name == name:
                return var
        return None

    def step(self, step_id: str) -> Optional[Step]:
        """按 id 查找步骤；找不到返回 `None`。"""
        for step in self.steps:
            if isinstance(step, Step) and step.id == step_id:
                return step
        return None

    def to_dict(self) -> dict:
        """序列化为 JSON 友好 dict（`warnings` 不写盘）。

        字段顺序按 PROTOCOL.md（顶层 → environment → variable → step → stop →
        preset），未知字段按原顺序附在各自层级末尾；`to_dict` → `parse_protocol`
        往返不丢未知字段。
        """
        data: dict[str, Any] = {
            "protocol": PROTOCOL_ID,
            "version": self.version,
            "name": self.name,
        }
        if self.description:
            data["description"] = self.description
        data["workspace"] = self.workspace
        data["environment"] = _environment_to_dict(self.environment)
        data["variables"] = [_variable_to_dict(v) for v in self.variables]
        data["steps"] = [_step_to_dict(s) for s in self.steps]
        data["stop"] = _stop_to_dict(self.stop)
        data["presets"] = [_preset_to_dict(p) for p in self.presets]
        _append_extra(data, self.extra)
        return data


# ---------------------------------------------------------------- 序列化辅助
def _append_extra(data: dict, extra: Mapping[str, Any]) -> None:
    """把未知字段按原顺序附到已知字段之后（不覆盖已知键）。"""
    for key, value in extra.items():
        if key not in data:
            data[key] = value


def _environment_to_dict(env: EnvironmentSpec) -> dict:
    data: dict[str, Any] = {}
    if env.setups is not None:
        data["setups"] = list(env.setups)
    data["vars"] = dict(env.vars)
    _append_extra(data, env.extra)
    return data


def _auto_to_dict(auto: AutoSpec) -> dict:
    data: dict[str, Any] = {"generator": auto.generator}
    # free_ros_domain_id 的区间总是写出；run_id 只在偏离默认值时保留（不丢用户显式值）。
    if auto.generator == "free_ros_domain_id" or auto.min != 130:
        data["min"] = auto.min
    if auto.generator == "free_ros_domain_id" or auto.max != 229:
        data["max"] = auto.max
    _append_extra(data, auto.extra)
    return data


def _variable_to_dict(var: Variable) -> dict:
    data: dict[str, Any] = {"name": var.name}
    if var.label:
        data["label"] = var.label
    data["type"] = var.type
    data["default"] = var.default
    if var.choices:
        data["choices"] = list(var.choices)
    if var.min is not None:
        data["min"] = var.min
    if var.max is not None:
        data["max"] = var.max
    if var.step is not None:
        data["step"] = var.step
    if var.unit:
        data["unit"] = var.unit
    if var.description:
        data["description"] = var.description
    if var.group:
        data["group"] = var.group
    if var.auto is not None:
        data["auto"] = _auto_to_dict(var.auto)
    _append_extra(data, var.extra)
    return data


def _ready_to_dict(ready: ReadySpec) -> dict:
    data: dict[str, Any] = {"kind": ready.kind, "name": ready.name}
    if ready.timeout_seconds != 30.0:
        data["timeout_seconds"] = ready.timeout_seconds
    if ready.interval_seconds != 1.0:
        data["interval_seconds"] = ready.interval_seconds
    _append_extra(data, ready.extra)
    return data


def _step_to_dict(step: Step) -> dict:
    data: dict[str, Any] = {"id": step.id}
    if step.name:
        data["name"] = step.name
    data["kind"] = step.kind
    if step.enabled is not True:
        data["enabled"] = step.enabled
    if step.optional:
        data["optional"] = True
    if step.settle_seconds != 0:
        data["settle_seconds"] = step.settle_seconds
    if step.ready is not None:
        data["ready"] = _ready_to_dict(step.ready)
    if step.cwd:
        data["cwd"] = step.cwd
    if step.env:
        data["env"] = dict(step.env)
    if step.package:
        data["package"] = step.package
    if step.executable:
        data["executable"] = step.executable
    if step.launch_file:
        data["launch_file"] = step.launch_file
    if step.path:
        data["path"] = step.path
    if step.prefer != "inst":
        data["prefer"] = step.prefer
    if step.args is not None:
        data["args"] = step.args
    if step.ros_args:
        data["ros_args"] = dict(step.ros_args)
    if step.argv:
        data["argv"] = list(step.argv)
    if step.content:
        data["content"] = step.content
    _append_extra(data, step.extra)
    return data


def _stop_to_dict(stop: StopSpec) -> dict:
    data: dict[str, Any] = {"order": stop.order}
    if stop.interrupt_wait_seconds != 3.0:
        data["interrupt_wait_seconds"] = stop.interrupt_wait_seconds
    if stop.term_wait_seconds != 2.0:
        data["term_wait_seconds"] = stop.term_wait_seconds
    _append_extra(data, stop.extra)
    return data


def _preset_to_dict(preset: Preset) -> dict:
    data: dict[str, Any] = {"name": preset.name}
    if preset.description:
        data["description"] = preset.description
    if preset.values:
        data["values"] = dict(preset.values)
    if preset.steps:
        data["steps"] = dict(preset.steps)
    _append_extra(data, preset.extra)
    return data


# ---------------------------------------------------------------- 通用判断/格式化
def _json_kind(value: Any) -> str:
    """给错误消息用的 JSON 类型名（中文）。"""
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


def _fmt(value: Any) -> str:
    """给错误消息用的值展示（JSON 风格）。"""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return f'"{value}"'
    return repr(value)


def _is_int(value: Any) -> bool:
    """严格的 JSON 整数（bool 不算）。"""
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    """严格的 JSON 数值（int/float，bool 不算）。"""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_scalar(value: Any) -> bool:
    """JSON 标量（字符串 / 数字 / 布尔；不含 null / 数组 / 对象）。"""
    return isinstance(value, (str, int, float, bool))


def _json_equal(a: Any, b: Any) -> bool:
    """按 JSON 值比较（bool 与数字不相等；数字之间按数值比较）。"""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    return type(a) is type(b) and a == b


# ---------------------------------------------------------------- 校验
def _check_template_text(text: str, variables: set[str], where: str, errors: list[str]) -> None:
    for problem in validate_template(text, variables):
        errors.append(f"{where}: {problem}")


def _check_seconds(value: Any, low: float, high: float, where: str, errors: list[str]) -> None:
    if not _is_number(value):
        errors.append(f"{where}: 必须是数值（单位秒），得到 {_json_kind(value)} {_fmt(value)}")
        return
    if not math.isfinite(float(value)):
        errors.append(f"{where}: 必须是有限数值，得到 {value!r}")
        return
    if value < low or value > high:
        errors.append(f"{where}: 必须在 {low:g}–{high:g} 秒之间，得到 {_fmt(value)}")


def _range_errors(var: Variable, value: Any, where: str, errors: list[str]) -> None:
    if _is_number(var.min) and math.isfinite(float(var.min)) and value < var.min:
        errors.append(f"{where}: {value} 小于 min={var.min}")
    if _is_number(var.max) and math.isfinite(float(var.max)) and value > var.max:
        errors.append(f"{where}: {value} 大于 max={var.max}")


def _check_typed_value(var: Variable, value: Any, where: str, errors: list[str]) -> None:
    """校验一个原生值是否满足变量声明（严格 JSON 类型 + int32 + min/max + choices）。"""
    if value is None:
        errors.append(f"{where}: 不能为 null")
        return
    kind = var.type
    if kind == "int":
        if not _is_int(value):
            errors.append(f"{where}: 必须是整数（type=int），得到 {_json_kind(value)} {_fmt(value)}")
            return
        if not (INT32_MIN <= value <= INT32_MAX):
            errors.append(f"{where}: 整数超出 int32 范围（{INT32_MIN}..{INT32_MAX}）：{value}")
            return
        _range_errors(var, value, where, errors)
    elif kind == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            errors.append(f"{where}: 必须是数值（type=float），得到 {_json_kind(value)} {_fmt(value)}")
            return
        if not math.isfinite(float(value)):
            errors.append(f"{where}: 必须是有限数值，得到 {value!r}")
            return
        _range_errors(var, value, where, errors)
    elif kind == "bool":
        if not isinstance(value, bool):
            errors.append(f"{where}: 必须是 true/false（JSON 布尔），得到 {_json_kind(value)} {_fmt(value)}")
    elif kind == "string":
        if not isinstance(value, str):
            errors.append(f"{where}: 必须是字符串，得到 {_json_kind(value)} {_fmt(value)}")
    elif kind == "enum":
        if not _is_scalar(value):
            errors.append(f"{where}: 必须是 choices 之一（JSON 标量），得到 {_json_kind(value)}")
            return
        choices = var.choices if isinstance(var.choices, list) else []
        if choices and not any(_json_equal(value, choice) for choice in choices):
            allowed = " / ".join(_fmt(choice) for choice in choices)
            errors.append(f"{where}: 必须是 choices 之一（{allowed}），得到 {_fmt(value)}")
    else:
        if not _is_scalar(value):
            errors.append(f"{where}: 必须是 JSON 标量，得到 {_json_kind(value)}")


def _validate_auto(var: Variable, auto: Any, where: str, errors: list[str]) -> None:
    if not isinstance(auto, AutoSpec):
        errors.append(f"{where}: 必须是对象")
        return
    generator = auto.generator
    if generator not in AUTO_GENERATORS:
        errors.append(
            f"{where}.generator: 未识别的自动生成器 {_fmt(generator)}"
            "（可用：free_ros_domain_id / run_id）"
        )
        return
    if generator == "free_ros_domain_id":
        if var.type != "int":
            errors.append(f"{where}: free_ros_domain_id 只能用于 int 变量（当前 type={_fmt(var.type)}）")
        for attr in ("min", "max"):
            value = getattr(auto, attr)
            if not _is_int(value):
                errors.append(f"{where}.{attr}: 必须是整数，得到 {_json_kind(value)} {_fmt(value)}")
            elif not (0 <= value <= _DOMAIN_ID_MAX):
                errors.append(f"{where}.{attr}: ROS_DOMAIN_ID 必须在 0–{_DOMAIN_ID_MAX} 之间，得到 {value}")
        if _is_int(auto.min) and _is_int(auto.max) and auto.min > auto.max:
            errors.append(f"{where}.min: min（{auto.min}）不能大于 max（{auto.max}）")
    else:  # run_id
        if var.type != "string":
            errors.append(f"{where}: run_id 只能用于 string 变量（当前 type={_fmt(var.type)}）")
        for attr in ("min", "max"):
            value = getattr(auto, attr)
            if not _is_int(value):
                errors.append(f"{where}.{attr}: 必须是整数，得到 {_json_kind(value)} {_fmt(value)}")


def _validate_variable(var: Any, index: int, errors: list[str], seen: dict[str, int]) -> None:
    base = f"variables[{index}]"
    if not isinstance(var, Variable):
        errors.append(f"{base}: 必须是对象")
        return
    name = var.name
    if not isinstance(name, str) or not name:
        errors.append(f"{base}.name: 变量名不能为空")
    elif not _VAR_NAME_RE.fullmatch(name):
        errors.append(f"{base}.name: 非法变量名 {name!r}（需匹配 ^[A-Za-z_][A-Za-z0-9_]*$）")
    elif name in _RESERVED_NAMES:
        errors.append(
            f"{base}.name: {name!r} 是保留名（不能用 project_root / workspace_root / "
            "run_id / env / pkg_prefix / pkg_share）"
        )
    elif name in seen:
        errors.append(f"{base}.name: 变量名重复 {name!r}（首次定义在 variables[{seen[name]}]）")
    else:
        seen[name] = index
    for attr in ("label", "description", "unit", "group"):
        if not isinstance(getattr(var, attr), str):
            errors.append(f"{base}.{attr}: 必须是字符串")
    kind = var.type
    if kind not in VAR_TYPES:
        errors.append(
            f"{base}.type: 不支持的变量类型 {_fmt(kind)}（可选：string / int / float / bool / enum）"
        )
    choices = var.choices
    if not isinstance(choices, list):
        errors.append(f"{base}.choices: 必须是数组，得到 {_json_kind(choices)}")
    else:
        for j, choice in enumerate(choices):
            if not _is_scalar(choice):
                errors.append(
                    f"{base}.choices[{j}]: 必须是 JSON 标量（字符串/数字/布尔），得到 {_json_kind(choice)}"
                )
    if kind == "enum" and (not isinstance(choices, list) or not choices):
        errors.append(f"{base}.choices: enum 变量必须提供非空 choices")
    if kind in ("int", "float"):
        for attr in ("min", "max"):
            value = getattr(var, attr)
            if value is None:
                continue
            if kind == "int":
                if not _is_int(value):
                    errors.append(
                        f"{base}.{attr}: int 变量的 {attr} 必须是整数，得到 {_json_kind(value)} {_fmt(value)}"
                    )
                elif not (INT32_MIN <= value <= INT32_MAX):
                    errors.append(f"{base}.{attr}: 超出 int32 范围：{value}")
            else:
                if not _is_number(value) or not math.isfinite(float(value)):
                    errors.append(f"{base}.{attr}: 必须是有限数值，得到 {_json_kind(value)} {_fmt(value)}")
        if _is_number(var.min) and _is_number(var.max) and float(var.min) > float(var.max):
            errors.append(f"{base}.min: min（{var.min}）不能大于 max（{var.max}）")
    elif kind in ("bool", "string", "enum"):
        for attr in ("min", "max"):
            if getattr(var, attr) is not None:
                errors.append(f"{base}.{attr}: 仅 int / float 变量支持 {attr}")
    if var.step is not None and (not _is_number(var.step) or not math.isfinite(float(var.step))):
        errors.append(f"{base}.step: 必须是有限数值（UI 步进提示），得到 {_json_kind(var.step)} {_fmt(var.step)}")
    if var.default is None:
        if var.auto is None:
            errors.append(f"{base}.default: 缺少默认值且未定义 auto（default 为 null 时必须提供 auto）")
    else:
        _check_typed_value(var, var.default, f"{base}.default", errors)
    if var.auto is not None:
        _validate_auto(var, var.auto, f"{base}.auto", errors)


def _validate_environment(env: Any, errors: list[str], template_vars: set[str]) -> None:
    if not isinstance(env, EnvironmentSpec):
        errors.append("environment: 必须是对象")
        return
    setups = env.setups
    if setups is not None:
        if not isinstance(setups, list):
            errors.append(f"environment.setups: 必须是字符串数组（或省略以回退默认），得到 {_json_kind(setups)}")
        else:
            for i, item in enumerate(setups):
                if not isinstance(item, str):
                    errors.append(f"environment.setups[{i}]: 必须是字符串，得到 {_json_kind(item)}")
                    continue
                _check_template_text(item, template_vars, f"environment.setups[{i}]", errors)
    vars_map = env.vars
    if not isinstance(vars_map, dict):
        errors.append(f"environment.vars: 必须是对象，得到 {_json_kind(vars_map)}")
        return
    for key, value in vars_map.items():
        if not isinstance(key, str) or not key:
            errors.append("environment.vars: 环境变量名必须是非空字符串")
            continue
        if "=" in key or "\0" in key:
            errors.append(f"environment.vars.{key}: 环境变量名不能包含 '=' 或 NUL 字符")
        if not isinstance(value, str):
            errors.append(f"environment.vars.{key}: 必须是字符串模板，得到 {_json_kind(value)}")
            continue
        _check_template_text(value, template_vars, f"environment.vars.{key}", errors)


def _validate_ready(ready: Any, where: str, errors: list[str], template_vars: set[str]) -> None:
    if not isinstance(ready, ReadySpec):
        errors.append(f"{where}: 必须是对象")
        return
    if ready.kind not in READY_KINDS:
        errors.append(f"{where}.kind: 未知 ready.kind {_fmt(ready.kind)}（可选：topic / service / node）")
    if not isinstance(ready.name, str) or not ready.name.strip():
        errors.append(f"{where}.name: 就绪检查的 name 不能为空")
    else:
        _check_template_text(ready.name, template_vars, f"{where}.name", errors)
    _check_seconds(ready.timeout_seconds, *_READY_TIMEOUT_RANGE, f"{where}.timeout_seconds", errors)
    _check_seconds(ready.interval_seconds, *_READY_INTERVAL_RANGE, f"{where}.interval_seconds", errors)


def _scalar_text(value: Any, where: str, errors: list[str]) -> Optional[str]:
    """校验 args / ros_args / argv 的标量项并返回其字符串形式；失败记 error 返回 None。"""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return stringify(value)
    if isinstance(value, int):
        return stringify(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            errors.append(f"{where}: 浮点数必须是有限值，得到 {value!r}")
            return None
        return stringify(value)
    if value is None:
        errors.append(f"{where}: 必须是 JSON 标量（字符串/数字/布尔），不能为 null")
        return None
    errors.append(f"{where}: 必须是 JSON 标量（字符串/数字/布尔），得到 {_json_kind(value)}")
    return None


def _validate_step_args(step: Step, base: str, errors: list[str], template_vars: set[str]) -> None:
    """校验 argv / ros_args / args 的标量性与模板引用（形状另由 kind 分支检查）。"""
    argv = step.argv
    if not isinstance(argv, list):
        errors.append(f"{base}.argv: 必须是数组，得到 {_json_kind(argv)}")
    else:
        for j, item in enumerate(argv):
            where = f"{base}.argv[{j}]"
            text = _scalar_text(item, where, errors)
            if text is not None:
                _check_template_text(text, template_vars, where, errors)
    ros_args = step.ros_args
    if not isinstance(ros_args, dict):
        errors.append(f"{base}.ros_args: 必须是对象，得到 {_json_kind(ros_args)}")
    else:
        for key, value in ros_args.items():
            if not isinstance(key, str) or not key.strip():
                errors.append(f"{base}.ros_args: 参数名必须是非空字符串")
                continue
            where = f"{base}.ros_args.{key}"
            text = _scalar_text(value, where, errors)
            if text is not None:
                _check_template_text(text, template_vars, where, errors)
    args = step.args
    if isinstance(args, dict):
        for key, value in args.items():
            if not isinstance(key, str) or not key.strip():
                errors.append(f"{base}.args: 参数名必须是非空字符串")
                continue
            where = f"{base}.args.{key}"
            text = _scalar_text(value, where, errors)
            if text is not None:
                _check_template_text(text, template_vars, where, errors)
    elif isinstance(args, list):
        for j, value in enumerate(args):
            where = f"{base}.args[{j}]"
            text = _scalar_text(value, where, errors)
            if text is not None:
                _check_template_text(text, template_vars, where, errors)
    # 其它形状由 kind 分支报错（launch 需对象 / run 需数组）。


def _write_relative_escapes(path_text: str, project_root: str) -> bool:
    """静态判断相对 write 路径是否逃出 `project_root`（`..` 越界）。

    以模板开头的路径无法静态判定起点（可能是 `${env:HOME}` 绝对路径），
    返回 `False`，由运行期 `Planner.plan` 渲染后再检查。
    """
    if not path_text or path_text.startswith("/") or path_text.startswith("${"):
        return False
    normalized = posixpath.normpath(path_text)
    return normalized == ".." or normalized.startswith("../") or normalized.startswith("/")


def _validate_step(
    step: Any,
    index: int,
    errors: list[str],
    template_vars: set[str],
    step_ids: dict[str, int],
    project_root: str,
) -> None:
    base = f"steps[{index}]"
    if not isinstance(step, Step):
        errors.append(f"{base}: 必须是对象")
        return
    step_id = step.id
    if not isinstance(step_id, str) or not step_id:
        errors.append(f"{base}.id: 步骤 id 不能为空")
    elif not _STEP_ID_RE.fullmatch(step_id):
        errors.append(f"{base}.id: 非法 step id {step_id!r}（需匹配 ^[A-Za-z0-9][A-Za-z0-9_.-]*$）")
    elif step_id in step_ids:
        errors.append(f"{base}.id: 步骤 id 重复 {step_id!r}（首次定义在 steps[{step_ids[step_id]}]）")
    else:
        step_ids[step_id] = index
    for attr in ("name", "cwd", "package", "executable", "launch_file", "prefer", "path", "content"):
        value = getattr(step, attr)
        if not isinstance(value, str):
            errors.append(f"{base}.{attr}: 必须是字符串，得到 {_json_kind(value)}")
    if step.kind not in STEP_KINDS:
        errors.append(f"{base}.kind: 未知步骤 kind {_fmt(step.kind)}（可选：launch / run / exec / write）")
    if not isinstance(step.enabled, bool):
        errors.append(
            f"{base}.enabled: 必须是 true/false（JSON 布尔），得到 {_json_kind(step.enabled)} {_fmt(step.enabled)}"
        )
    if not isinstance(step.optional, bool):
        errors.append(
            f"{base}.optional: 必须是 true/false（JSON 布尔），得到 {_json_kind(step.optional)} {_fmt(step.optional)}"
        )
    _check_seconds(step.settle_seconds, *_SETTLE_RANGE, f"{base}.settle_seconds", errors)
    if step.ready is not None:
        _validate_ready(step.ready, f"{base}.ready", errors, template_vars)
    if isinstance(step.cwd, str) and step.cwd:
        _check_template_text(step.cwd, template_vars, f"{base}.cwd", errors)
    if isinstance(step.env, dict):
        for key, value in step.env.items():
            if not isinstance(key, str) or not key:
                errors.append(f"{base}.env: 环境变量名必须是非空字符串")
                continue
            if "=" in key or "\0" in key:
                errors.append(f"{base}.env.{key}: 环境变量名不能包含 '=' 或 NUL 字符")
            if not isinstance(value, str):
                errors.append(f"{base}.env.{key}: 必须是字符串模板，得到 {_json_kind(value)}")
                continue
            _check_template_text(value, template_vars, f"{base}.env.{key}", errors)
    else:
        errors.append(f"{base}.env: 必须是对象，得到 {_json_kind(step.env)}")
    if isinstance(step.launch_file, str) and step.launch_file:
        _check_template_text(step.launch_file, template_vars, f"{base}.launch_file", errors)
    if isinstance(step.path, str) and step.path:
        _check_template_text(step.path, template_vars, f"{base}.path", errors)
    if isinstance(step.content, str) and step.content:
        _check_template_text(step.content, template_vars, f"{base}.content", errors)
    _validate_step_args(step, base, errors, template_vars)
    kind = step.kind
    if kind == "launch":
        if not isinstance(step.package, str) or not step.package.strip():
            errors.append(f"{base}.package: launch 步骤需要非空 package")
        has_launch_file = isinstance(step.launch_file, str) and bool(step.launch_file)
        has_path = isinstance(step.path, str) and bool(step.path)
        if has_launch_file and has_path:
            errors.append(f"{base}.launch_file: launch_file 与 path 只能二选一")
        elif not has_launch_file and not has_path:
            errors.append(f"{base}.launch_file: launch 步骤需要 launch_file 或 path")
        if has_launch_file and isinstance(step.launch_file, str):
            if os.path.isabs(step.launch_file):
                errors.append(f"{base}.launch_file: 必须是相对包根的路径，不能是绝对路径：{step.launch_file}")
            elif ".." in Path(step.launch_file).parts:
                errors.append(f"{base}.launch_file: 不能包含 '..'（必须位于包根内）：{step.launch_file}")
        if step.prefer not in ("src", "inst"):
            errors.append(f"{base}.prefer: 只能是 'src' 或 'inst'，得到 {_fmt(step.prefer)}")
        if step.args is not None and not isinstance(step.args, dict):
            errors.append(f"{base}.args: launch 的 args 必须是对象，得到 {_json_kind(step.args)}")
    elif kind == "run":
        if not isinstance(step.package, str) or not step.package.strip():
            errors.append(f"{base}.package: run 步骤需要非空 package")
        if not isinstance(step.executable, str) or not step.executable.strip():
            errors.append(f"{base}.executable: run 步骤需要非空 executable")
        if step.args is not None and not isinstance(step.args, list):
            errors.append(f"{base}.args: run 的 args 必须是数组，得到 {_json_kind(step.args)}")
    elif kind == "exec":
        if not isinstance(step.argv, list) or not step.argv:
            errors.append(f"{base}.argv: exec 步骤需要非空 argv 数组")
    elif kind == "write":
        if not isinstance(step.path, str) or not step.path.strip():
            errors.append(f"{base}.path: write 步骤需要非空 path")
        elif _write_relative_escapes(step.path, project_root):
            errors.append(f"{base}.path: 相对路径逃出 project_root（{project_root}）：{step.path}")


def _validate_stop(stop: Any, errors: list[str]) -> None:
    if not isinstance(stop, StopSpec):
        errors.append("stop: 必须是对象")
        return
    if stop.order != "reverse":
        errors.append(f"stop.order: 只支持 'reverse'（后启动先停），得到 {_fmt(stop.order)}")
    _check_seconds(stop.interrupt_wait_seconds, *_STOP_WAIT_RANGE, "stop.interrupt_wait_seconds", errors)
    _check_seconds(stop.term_wait_seconds, *_STOP_WAIT_RANGE, "stop.term_wait_seconds", errors)


def _validate_presets(
    presets: Any,
    errors: list[str],
    var_by_name: dict[str, Variable],
    step_ids: set[str],
) -> None:
    if not isinstance(presets, list):
        errors.append(f"presets: 必须是数组，得到 {_json_kind(presets)}")
        return
    seen: dict[str, int] = {}
    for i, preset in enumerate(presets):
        base = f"presets[{i}]"
        if not isinstance(preset, Preset):
            errors.append(f"{base}: 必须是对象")
            continue
        if not isinstance(preset.name, str) or not preset.name.strip():
            errors.append(f"{base}.name: 预设名不能为空")
        elif preset.name in seen:
            errors.append(f"{base}.name: 预设名重复 {preset.name!r}（首次定义在 presets[{seen[preset.name]}]）")
        else:
            seen[preset.name] = i
        if not isinstance(preset.description, str):
            errors.append(f"{base}.description: 必须是字符串")
        if not isinstance(preset.values, dict):
            errors.append(f"{base}.values: 必须是对象，得到 {_json_kind(preset.values)}")
        else:
            for key, value in preset.values.items():
                if not isinstance(key, str):
                    errors.append(f"{base}.values: 变量名必须是字符串")
                    continue
                var = var_by_name.get(key)
                if var is None:
                    errors.append(f"{base}.values.{key}: 未定义的变量 {key!r}")
                    continue
                _check_typed_value(var, value, f"{base}.values.{key}", errors)
        if not isinstance(preset.steps, dict):
            errors.append(f"{base}.steps: 必须是对象（step_id → bool），得到 {_json_kind(preset.steps)}")
        else:
            for key, value in preset.steps.items():
                if not isinstance(key, str) or key not in step_ids:
                    errors.append(f"{base}.steps.{key}: 未知 step id {key!r}")
                    continue
                if not isinstance(value, bool):
                    errors.append(
                        f"{base}.steps.{key}: 必须是 true/false（JSON 布尔），"
                        f"得到 {_json_kind(value)} {_fmt(value)}"
                    )


def validate_protocol(protocol: Protocol) -> list[str]:
    """校验协议模型（纯函数，不抛异常，不做 I/O）。

    参数
    ----
    protocol : Protocol
        已解析或程序构造的协议模型。

    返回
    ----
    list[str]
        错误列表（空 = 合法）。每条以 JSON 字段路径开头（如
        `steps[2].argv[3]: 未定义变量 ${foo}`）。检查项：版本 / 必填字段 / 类型严格性 /
        int32 上限 / min-max / choices / 重复 id 与变量名 / 数值范围 / ready 与 stop /
        presets / 模板静态引用 / write 相对路径越界。
    """
    errors: list[str] = []
    if not isinstance(protocol, Protocol):
        return [f"协议对象类型错误：{type(protocol).__name__}"]
    if not isinstance(protocol.version, str) or protocol.version not in SUPPORTED_VERSIONS:
        supported = " / ".join(SUPPORTED_VERSIONS)
        errors.append(f"version: 不支持的协议版本 {_fmt(protocol.version)}（当前仅支持 {supported}）")
    if not isinstance(protocol.name, str) or not protocol.name.strip():
        errors.append("name: 协议名不能为空")
    if not isinstance(protocol.description, str):
        errors.append("description: 必须是字符串")
    if not isinstance(protocol.workspace, str):
        errors.append("workspace: 必须是字符串（相对协议文件目录的工作区路径）")
    path_text = protocol.path if isinstance(protocol.path, str) else _MEMORY_PATH
    project_root = os.path.dirname(os.path.abspath(path_text))

    variables = protocol.variables
    template_vars = (
        {v.name for v in variables if isinstance(v, Variable) and isinstance(v.name, str) and v.name}
        if isinstance(variables, list) else set()
    )
    _validate_environment(protocol.environment, errors, template_vars)
    seen_vars: dict[str, int] = {}
    if isinstance(variables, list):
        for i, var in enumerate(variables):
            _validate_variable(var, i, errors, seen_vars)
    else:
        errors.append(f"variables: 必须是数组，得到 {_json_kind(variables)}")
    step_ids: dict[str, int] = {}
    steps = protocol.steps
    if isinstance(steps, list):
        if not steps:
            errors.append("steps: 至少需要一个步骤")
        for i, step in enumerate(steps):
            _validate_step(step, i, errors, template_vars, step_ids, project_root)
    else:
        errors.append(f"steps: 必须是数组，得到 {_json_kind(steps)}")
    _validate_stop(protocol.stop, errors)
    var_by_name: dict[str, Variable] = {}
    if isinstance(variables, list):
        for var in variables:
            if isinstance(var, Variable) and isinstance(var.name, str):
                var_by_name.setdefault(var.name, var)
    known_step_ids = (
        {s.id for s in steps if isinstance(s, Step) and isinstance(s.id, str)}
        if isinstance(steps, list) else set()
    )
    agents = [s for s in steps if isinstance(s, Step) and "x-agent-mode" in s.extra] if isinstance(steps, list) else []
    roles = [s.extra["x-agent-mode"] for s in agents]
    if agents and (any(r not in ("train", "test") for r in roles) or len(set(roles)) != len(roles)):
        errors.append("x-agent-mode 只支持 train / test，每种入口最多一个")
    if sum(bool(s.enabled) for s in agents) > 1:
        errors.append("训练和测试不能同时启用，请选择一种运行模式")
    if "test" in roles and "test_session" not in var_by_name:
        errors.append("测试入口需要 test_session 变量")
    _validate_presets(protocol.presets, errors, var_by_name, known_step_ids)
    return errors


# ---------------------------------------------------------------- 解析
def _field(where: str, key: str) -> str:
    return f"{where}.{key}" if where else key


def _take_extra(raw: Mapping[str, Any], known: tuple[str, ...], path: str, warnings: list[str]) -> dict:
    """收集未知字段（保持原顺序）并生成 warning（带 did-you-mean；`x-` 前缀免警）。"""
    extra: dict[str, Any] = {}
    known_list = list(known)
    for key, value in raw.items():
        if key in known:
            continue
        extra[key] = value
        if isinstance(key, str) and key.startswith("x-"):
            continue
        where = f"{path}.{key}" if path else str(key)
        hint = ""
        if isinstance(key, str):
            matches = difflib.get_close_matches(key, known_list, n=1, cutoff=0.6)
            if matches:
                hint = f"（是否想写 {matches[0]}？）"
        warnings.append(f"{where}: 未知字段 {key}{hint}")
    return extra


class _Parser:
    """把 JSON dict 解析为模型；结构/类型问题进 `errors`，未知字段进 `warnings`。"""

    def __init__(self, path: str) -> None:
        self.path = path
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def error(self, where: str, message: str) -> None:
        self.errors.append(f"{where}: {message}" if where else message)

    def _str(self, raw: Mapping[str, Any], key: str, where: str, default: str = "") -> str:
        if key not in raw:
            return default
        value = raw[key]
        if not isinstance(value, str):
            self.error(_field(where, key), f"必须是字符串，得到 {_json_kind(value)} {_fmt(value)}")
            return default
        return value

    def _bool(self, raw: Mapping[str, Any], key: str, where: str, default: bool) -> bool:
        if key not in raw:
            return default
        value = raw[key]
        if not isinstance(value, bool):
            self.error(
                _field(where, key),
                f"必须是 true/false（JSON 布尔），得到 {_json_kind(value)} {_fmt(value)}",
            )
            return default
        return value

    def _string_map(self, raw: Any, where: str) -> dict[str, str]:
        out: dict[str, str] = {}
        if raw is None:
            return out
        if not isinstance(raw, dict):
            self.error(where, f"必须是对象，得到 {_json_kind(raw)}")
            return out
        for key, value in raw.items():
            if not isinstance(key, str):
                self.error(where, f"键必须是字符串，得到 {_json_kind(key)}")
                continue
            if not isinstance(value, str):
                self.error(f"{where}.{key}", f"必须是字符串模板，得到 {_json_kind(value)} {_fmt(value)}")
                continue
            out[key] = value
        return out

    def parse(self, data: dict) -> Protocol:
        if not isinstance(data, dict):
            self.error("", f"顶层必须是 JSON 对象，得到 {_json_kind(data)}")
            return Protocol(path=self.path)
        if "protocol" not in data:
            self.error("protocol", f"缺少必填字段（固定为 {PROTOCOL_ID!r}）")
        elif data.get("protocol") != PROTOCOL_ID:
            self.error("protocol", f"必须是 {PROTOCOL_ID!r}，得到 {_fmt(data.get('protocol'))}")
        version = "1.0"
        if "version" not in data:
            self.error("version", f"缺少必填字段（当前仅支持 {' / '.join(SUPPORTED_VERSIONS)}）")
        else:
            raw_version = data["version"]
            if not isinstance(raw_version, str):
                self.error("version", f"必须是字符串，得到 {_json_kind(raw_version)} {_fmt(raw_version)}")
            else:
                version = raw_version
        name = self._str(data, "name", "")
        description = self._str(data, "description", "")
        workspace = self._str(data, "workspace", "", ".")
        raw_env = data.get("environment")
        environment = (
            self._parse_environment(raw_env) if raw_env is not None else EnvironmentSpec()
        )
        variables = self._parse_variables(data.get("variables"))
        steps = self._parse_steps(data.get("steps"))
        raw_stop = data.get("stop")
        stop = self._parse_stop(raw_stop) if raw_stop is not None else StopSpec()
        presets = self._parse_presets(data.get("presets"))
        extra = _take_extra(data, _TOP_KEYS, "", self.warnings)
        return Protocol(
            path=self.path,
            version=version,
            name=name,
            description=description,
            workspace=workspace,
            environment=environment,
            variables=variables,
            steps=steps,
            stop=stop,
            presets=presets,
            extra=extra,
        )

    def _parse_environment(self, raw: Any) -> EnvironmentSpec:
        if raw is None:
            return EnvironmentSpec()
        if not isinstance(raw, dict):
            self.error("environment", f"必须是对象，得到 {_json_kind(raw)}")
            return EnvironmentSpec()
        setups: Optional[list[str]] = None
        raw_setups = raw.get("setups")
        if raw_setups is not None:
            if not isinstance(raw_setups, list):
                self.error("environment.setups", f"必须是字符串数组，得到 {_json_kind(raw_setups)}")
            else:
                setups = []
                for i, item in enumerate(raw_setups):
                    if not isinstance(item, str):
                        self.error(f"environment.setups[{i}]", f"必须是字符串，得到 {_json_kind(item)}")
                        continue
                    setups.append(item)
        vars_out = self._string_map(raw.get("vars"), "environment.vars")
        extra = _take_extra(raw, _ENVIRONMENT_KEYS, "environment", self.warnings)
        return EnvironmentSpec(setups=setups, vars=vars_out, extra=extra)

    def _parse_variables(self, raw: Any) -> list[Variable]:
        out: list[Variable] = []
        if raw is None:
            return out
        if not isinstance(raw, list):
            self.error("variables", f"必须是数组，得到 {_json_kind(raw)}")
            return out
        for i, item in enumerate(raw):
            where = f"variables[{i}]"
            if not isinstance(item, dict):
                self.error(where, f"必须是对象，得到 {_json_kind(item)}")
                continue
            choices = item.get("choices")
            if choices is None:
                choices_list: list[Any] = []
            elif not isinstance(choices, list):
                self.error(f"{where}.choices", f"必须是数组，得到 {_json_kind(choices)}")
                choices_list = []
            else:
                choices_list = list(choices)
            raw_auto = item.get("auto")
            auto = self._parse_auto(raw_auto, f"{where}.auto") if raw_auto is not None else None
            extra = _take_extra(item, _VARIABLE_KEYS, where, self.warnings)
            out.append(Variable(
                name=self._str(item, "name", where),
                type=self._str(item, "type", where),
                default=item.get("default"),
                label=self._str(item, "label", where),
                description=self._str(item, "description", where),
                unit=self._str(item, "unit", where),
                group=self._str(item, "group", where),
                choices=choices_list,
                min=item.get("min"),
                max=item.get("max"),
                step=item.get("step"),
                auto=auto,
                extra=extra,
            ))
        return out

    def _parse_auto(self, raw: Any, where: str) -> Optional[AutoSpec]:
        if raw is None:
            return None
        if not isinstance(raw, dict):
            self.error(where, f"必须是对象，得到 {_json_kind(raw)}")
            return None
        generator = self._str(raw, "generator", where)
        auto_min = raw.get("min", 130)
        auto_max = raw.get("max", 229)
        if auto_min is None:
            auto_min = 130
        if auto_max is None:
            auto_max = 229
        extra = _take_extra(raw, _AUTO_KEYS, where, self.warnings)
        return AutoSpec(generator=generator, min=auto_min, max=auto_max, extra=extra)

    def _parse_ready(self, raw: Any, where: str) -> Optional[ReadySpec]:
        if raw is None:
            return None
        if not isinstance(raw, dict):
            self.error(where, f"必须是对象，得到 {_json_kind(raw)}")
            return None
        extra = _take_extra(raw, _READY_KEYS, where, self.warnings)
        return ReadySpec(
            kind=self._str(raw, "kind", where),
            name=self._str(raw, "name", where),
            timeout_seconds=raw.get("timeout_seconds", 30.0),
            interval_seconds=raw.get("interval_seconds", 1.0),
            extra=extra,
        )

    def _parse_argv(self, raw: Any, where: str) -> list[str]:
        out: list[str] = []
        if raw is None:
            return out
        if not isinstance(raw, list):
            self.error(where, f"必须是数组，得到 {_json_kind(raw)}")
            return out
        for j, item in enumerate(raw):
            if isinstance(item, str):
                out.append(item)
            elif isinstance(item, (bool, int)):
                out.append(stringify(item))
            elif isinstance(item, float):
                if not math.isfinite(item):
                    self.error(f"{where}[{j}]", f"浮点数必须是有限值，得到 {item!r}")
                    continue
                out.append(stringify(item))
            else:
                self.error(f"{where}[{j}]", f"必须是字符串或 JSON 标量，得到 {_json_kind(item)}")
        return out

    def _parse_steps(self, raw: Any) -> list[Step]:
        out: list[Step] = []
        if raw is None:
            return out
        if not isinstance(raw, list):
            self.error("steps", f"必须是数组，得到 {_json_kind(raw)}")
            return out
        for i, item in enumerate(raw):
            where = f"steps[{i}]"
            if not isinstance(item, dict):
                self.error(where, f"必须是对象，得到 {_json_kind(item)}")
                continue
            raw_ready = item.get("ready")
            ready = self._parse_ready(raw_ready, f"{where}.ready") if raw_ready is not None else None
            raw_ros_args = item.get("ros_args")
            if raw_ros_args is None:
                ros_args: dict[str, Any] = {}
            elif not isinstance(raw_ros_args, dict):
                self.error(f"{where}.ros_args", f"必须是对象，得到 {_json_kind(raw_ros_args)}")
                ros_args = {}
            else:
                ros_args = dict(raw_ros_args)
            extra = _take_extra(item, _STEP_KEYS, where, self.warnings)
            out.append(Step(
                id=self._str(item, "id", where),
                kind=self._str(item, "kind", where),
                name=self._str(item, "name", where),
                enabled=self._bool(item, "enabled", where, True),
                optional=self._bool(item, "optional", where, False),
                settle_seconds=item.get("settle_seconds", 0.0),
                ready=ready,
                cwd=self._str(item, "cwd", where),
                env=self._string_map(item.get("env"), f"{where}.env"),
                package=self._str(item, "package", where),
                executable=self._str(item, "executable", where),
                launch_file=self._str(item, "launch_file", where),
                path=self._str(item, "path", where),
                prefer=self._str(item, "prefer", where, "inst"),
                args=item.get("args"),
                ros_args=ros_args,
                argv=self._parse_argv(item.get("argv"), f"{where}.argv"),
                content=self._str(item, "content", where),
                extra=extra,
            ))
        return out

    def _parse_stop(self, raw: Any) -> StopSpec:
        if raw is None:
            return StopSpec()
        if not isinstance(raw, dict):
            self.error("stop", f"必须是对象，得到 {_json_kind(raw)}")
            return StopSpec()
        extra = _take_extra(raw, _STOP_KEYS, "stop", self.warnings)
        return StopSpec(
            order=self._str(raw, "order", "stop", "reverse"),
            interrupt_wait_seconds=raw.get("interrupt_wait_seconds", 3.0),
            term_wait_seconds=raw.get("term_wait_seconds", 2.0),
            extra=extra,
        )

    def _parse_presets(self, raw: Any) -> list[Preset]:
        out: list[Preset] = []
        if raw is None:
            return out
        if not isinstance(raw, list):
            self.error("presets", f"必须是数组，得到 {_json_kind(raw)}")
            return out
        for i, item in enumerate(raw):
            where = f"presets[{i}]"
            if not isinstance(item, dict):
                self.error(where, f"必须是对象，得到 {_json_kind(item)}")
                continue
            raw_values = item.get("values")
            if raw_values is None:
                values: dict[str, Any] = {}
            elif not isinstance(raw_values, dict):
                self.error(f"{where}.values", f"必须是对象，得到 {_json_kind(raw_values)}")
                values = {}
            else:
                values = dict(raw_values)
            raw_steps = item.get("steps")
            if raw_steps is None:
                steps_map: dict[str, bool] = {}
            elif not isinstance(raw_steps, dict):
                self.error(f"{where}.steps", f"必须是对象，得到 {_json_kind(raw_steps)}")
                steps_map = {}
            else:
                steps_map = dict(raw_steps)
            extra = _take_extra(item, _PRESET_KEYS, where, self.warnings)
            out.append(Preset(
                name=self._str(item, "name", where),
                description=self._str(item, "description", where),
                values=values,
                steps=steps_map,
                extra=extra,
            ))
        return out


def _path_warnings(protocol: Protocol) -> list[str]:
    """加载期 warning：exec / write 的外部绝对路径（在 project_root 之外）。"""
    warnings: list[str] = []
    root = Path(os.path.dirname(os.path.abspath(protocol.path)))
    for i, step in enumerate(protocol.steps):
        if not isinstance(step, Step):
            continue
        base = f"steps[{i}]"
        if step.kind == "exec" and isinstance(step.argv, list):
            for j, item in enumerate(step.argv):
                if isinstance(item, str) and item.startswith("/") and not _is_under(item, root):
                    warnings.append(f"{base}.argv[{j}]: 外部绝对路径（不在工程目录 {root} 内）：{item}")
        if step.kind == "write" and isinstance(step.path, str) and step.path.startswith("/"):
            if not _is_under(step.path, root):
                warnings.append(f"{base}.path: 外部绝对路径（不在工程目录 {root} 内）：{step.path}")
    return warnings


def _is_under(path_text: str, root: Path) -> bool:
    """词法判断绝对路径是否位于 root 内（不解析符号链接）。"""
    try:
        return Path(os.path.normpath(path_text)).is_relative_to(root)
    except ValueError:
        return False


def _format_errors(path: str, errors: Sequence[str]) -> str:
    lines = [f"{path}: 协议校验失败（{len(errors)} 项）："]
    lines.extend(f"  - {err}" for err in errors)
    return "\n".join(lines)


def parse_protocol(data: dict, *, path: str = _MEMORY_PATH) -> Protocol:
    """从已解析的 JSON dict 构造并校验协议。

    参数
    ----
    data : dict
        `json.loads` 的结果（重复键已由 `load_protocol` 拦截；本函数也接受
        程序构造的 dict）。
    path : str
        协议文件路径；用于 `project_root` / `workspace_root` 与 write 路径检查。
        默认 `"<memory>"`（`project_root` 退回当前目录，且不能直接保存）。

    返回
    ----
    Protocol
        校验通过的模型；`warnings` 含未知字段与外部绝对路径警告。

    异常
    ----
    ProtocolError
        JSON 结构/字段/模板/范围等任何错误；`str()` 含路径与全部错误（换行分隔），
        `.errors` 为未格式化列表。
    """
    display_path = path
    stored_path = path if path == _MEMORY_PATH else str(Path(path).resolve())
    parser = _Parser(stored_path)
    protocol = parser.parse(data)
    warnings = list(parser.warnings)
    warnings.extend(_path_warnings(protocol))
    protocol.warnings = warnings
    errors = list(parser.errors)
    errors.extend(validate_protocol(protocol))
    errors = list(dict.fromkeys(errors))
    if errors:
        raise ProtocolError(_format_errors(display_path, errors), errors=errors)
    return protocol


class _DuplicateKeyError(Exception):
    """JSON 同一对象内出现重复键。"""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise _DuplicateKeyError(key)
        out[key] = value
    return out


def _reject_json_constant(name: str) -> Any:
    raise ValueError(f"非法 JSON 常量：{name}")


def load_protocol(path: str | Path) -> Protocol:
    """读取并校验协议文件。

    参数
    ----
    path : str | Path
        协议文件路径（会被 `Path(path).resolve()` 成绝对路径）。

    返回
    ----
    Protocol
        校验通过的模型。

    异常
    ----
    ProtocolError
        文件不可读 / 非 UTF-8 / JSON 语法错误（含行列号）/ 重复键 / 字段与语义错误。
    """
    try:
        file_path = Path(path).resolve()
    except (OSError, RuntimeError, ValueError) as e:
        raise ProtocolError(f"{path}: 无法解析协议路径：{e}") from e
    try:
        text = file_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        raise ProtocolError(f"{file_path}: 协议文件不是合法 UTF-8：{e}") from e
    except (OSError, RuntimeError, ValueError) as e:
        raise ProtocolError(f"{file_path}: 无法读取协议文件：{e}") from e
    try:
        data = json.loads(
            text,
            object_pairs_hook=_no_duplicate_keys,
            parse_constant=_reject_json_constant,
        )
    except _DuplicateKeyError as e:
        raise ProtocolError(f"{file_path}: JSON 重复键：{e.key!r}（同一对象内键必须唯一）") from e
    except json.JSONDecodeError as e:
        raise ProtocolError(
            f"{file_path}: JSON 语法错误：{e.msg}（第 {e.lineno} 行，第 {e.colno} 列）"
        ) from e
    except RecursionError as e:
        raise ProtocolError(f"{file_path}: JSON 嵌套过深（解析栈溢出）") from e
    except ValueError as e:
        raise ProtocolError(f"{file_path}: JSON 语法错误：{e}") from e
    if not isinstance(data, dict):
        raise ProtocolError(f"{file_path}: 顶层必须是 JSON 对象，得到 {_json_kind(data)}")
    return parse_protocol(data, path=str(file_path))


# ---------------------------------------------------------------- 保存
def save_protocol(protocol: Protocol, path: str | Path | None = None) -> str:
    """校验并以原子方式保存协议文件。

    先 `validate_protocol`（失败拒绝写盘并抛 `ProtocolError`，`.errors` 为错误列表）；
    再写同目录临时文件 → `flush` + `fsync` → `os.replace` 原子替换；权限沿用旧文件
    （新文件 0644）；任何失败都清理临时文件、保留旧文件。

    参数
    ----
    protocol : Protocol
        要保存的模型。
    path : str | Path | None
        目标路径；`None` 用 `protocol.path`（内存协议必须显式给 path）。

    返回
    ----
    str
        实际保存的绝对路径（同时更新 `protocol.path`）。

    异常
    ----
    ProtocolError
        校验失败 / 缺保存路径 / 目录不存在 / 写盘失败。
    """
    if path is None:
        if not isinstance(protocol.path, str) or protocol.path == _MEMORY_PATH:
            raise ProtocolError("保存协议需要路径：内存协议请显式传入 path")
        target_raw: str | Path = protocol.path
    else:
        target_raw = path
    try:
        target = Path(target_raw).resolve()
    except (OSError, RuntimeError, ValueError) as e:
        raise ProtocolError(f"{target_raw}: 无法解析保存路径：{e}") from e
    # 保存后协议就住在新路径下；write 相对路径逃界等检查按“目标目录”做。
    errors = validate_protocol(replace(protocol, path=str(target)))
    if errors:
        raise ProtocolError(_format_errors(str(target), errors), errors=errors)
    parent = target.parent
    if not parent.is_dir():
        raise ProtocolError(f"{target}: 保存目录不存在：{parent}")
    text = json.dumps(protocol.to_dict(), ensure_ascii=False, indent=2) + "\n"
    try:
        atomic_text(target, text, mode=0o644)
    except Exception as e:
        reason = getattr(e, "strerror", None) or str(e) or type(e).__name__
        raise ProtocolError(f"{target}: 无法写入（{reason}）") from e
    protocol.path = str(target)
    return str(target)


# ---------------------------------------------------------------- 发现
@dataclass
class DiscoveryResult:
    """一次协议发现的结果。

    `path`：第一个“加载通过且 workspace 归属匹配”的协议文件（无则 `None`）；
    `candidates`：按发现顺序尝试过的全部候选路径（含不存在的，去重）；
    `errors`：坏候选 / 归属不匹配的说明（不阻止继续找）；`ws_root`：规范化后的工作区根。
    """

    path: Optional[str]
    ws_root: str
    candidates: list[str]
    errors: list[str]


def _safe_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def _safe_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _skip_dir_name(name: str) -> bool:
    return name.startswith(".") or name in {"build", "install", "log", "__pycache__"}


def is_workspace_root(path: str | Path) -> bool:
    """判断目录是否是 colcon 工作区根。

    判定（PROTOCOL.md §2）：`<dir>/src/` 目录存在，或 `<dir>/install/setup.bash`
    文件存在；权限错误按“否”处理（不抛）。
    """
    root = Path(path)
    try:
        if (root / "src").is_dir():
            return True
        if (root / "install" / "setup.bash").is_file():
            return True
    except OSError:
        return False
    return False


def _find_sub_workspace_roots(ws: Path) -> list[Path]:
    """在 ws 下 ≤2 层找子工作区根（跳过隐藏/build/install/log；命中即不再下探）。"""
    found: list[Path] = []
    try:
        level1 = sorted(p for p in ws.iterdir() if _safe_dir(p) and not _skip_dir_name(p.name))
    except OSError:
        return found
    for first in level1:
        if is_workspace_root(first):
            found.append(first)
            continue
        try:
            level2 = sorted(p for p in first.iterdir() if _safe_dir(p) and not _skip_dir_name(p.name))
        except OSError:
            continue
        for second in level2:
            if is_workspace_root(second):
                found.append(second)
    return found


def _within(path: Path, root: Path) -> bool:
    try:
        return path.is_relative_to(root)
    except ValueError:
        return False


def discover_protocols(ws_root: str) -> DiscoveryResult:
    """按 PROTOCOL.md §2 规则发现并加载属于该工作区的协议。

    候选顺序（去重）：
    1. `W/fast_ros2_launch.json`；
    2. `W` 的祖先目录（≤2 层）；
    3. `W` 下 ≤2 层的子工作区根 `S`（`src/` 或 `install/setup.bash` 存在）；
    4. 每个 `S` 的 ≤2 层祖先（不越出 `W`）；
    5. 各候选目录的 `fast_ros2_launch.json`。

    对每个存在的候选：加载校验 → 计算 `P = 协议目录 / workspace` → 仅当 `P == W`
    或 `P` 在 `W` 内才采用；坏候选与归属不匹配记入 `errors` 并继续。取第一个
    有效匹配。本函数不做 I/O 之外的任何事、不执行协议内容。

    参数
    ----
    ws_root : str
        当前工作区根目录。

    返回
    ----
    DiscoveryResult
        `path` 为命中的协议文件（或 `None`）；`candidates` 为尝试顺序；
        `errors` 为坏候选/归属拒绝原因。
    """
    ws = Path(ws_root).resolve()
    result = DiscoveryResult(path=None, ws_root=str(ws), candidates=[], errors=[])
    if not _safe_dir(ws):
        result.errors.append(f"工作区不存在或不是目录：{ws}")
        return result
    dirs: list[Path] = [ws, ws.parent, ws.parent.parent]
    for sub in _find_sub_workspace_roots(ws):
        dirs.append(sub)
        for ancestor in (sub.parent, sub.parent.parent):
            if _within(ancestor, ws):
                dirs.append(ancestor)
    for directory in dirs:
        candidate = str(directory / PROTOCOL_FILENAME)
        if candidate not in result.candidates:
            result.candidates.append(candidate)
    for candidate in result.candidates:
        candidate_path = Path(candidate)
        if not _safe_file(candidate_path):
            continue
        try:
            protocol = load_protocol(candidate)
        except ProtocolError as e:
            result.errors.append(str(e))
            continue
        except Exception as e:  # noqa: BLE001 - 单个候选失败不阻断发现
            result.errors.append(f"{candidate}: 加载协议失败：{e}")
            continue
        declared = Path(protocol.workspace_root).resolve()
        if declared == ws or _within(declared, ws):
            result.path = candidate
            break
        result.errors.append(
            f"{candidate}: 协议声明的 workspace 解析为 {declared}，不在当前工作区 {ws} 内，已跳过"
        )
    return result


def load_for_workspace(ws_root: str) -> tuple[Optional[Protocol], list[str]]:
    """发现并加载工作区协议；**绝不抛异常**（供 GUI Worker 直接调用）。

    参数
    ----
    ws_root : str
        当前工作区根目录。

    返回
    ----
    tuple[Protocol | None, list[str]]
        `(协议, problems)`。加载成功时 `problems` = 坏候选错误 + 协议 warnings
        （未知字段 / 外部绝对路径），可按需展示；失败时协议为 `None`，
        `problems` 含发现/加载错误与「未发现 / 未能加载」说明。
    """
    try:
        result = discover_protocols(ws_root)
    except Exception as e:  # noqa: BLE001 - 对调用方保证绝不抛
        return None, [f"协议发现失败：{e}"]
    try:
        problems = list(result.errors)
        if result.path is None:
            if result.errors:
                problems.append(f"未能加载任何候选 {PROTOCOL_FILENAME}（工作区：{result.ws_root}）")
            else:
                problems.append(f"未发现 {PROTOCOL_FILENAME}（工作区：{result.ws_root}）")
            return None, problems
        try:
            protocol = load_protocol(result.path)
        except Exception as e:  # noqa: BLE001 - 发现到加载之间文件可能被改
            problems.append(f"{result.path}: 加载失败：{e}")
            return None, problems
        problems.extend(protocol.warnings)
        return protocol, problems
    except Exception as e:  # noqa: BLE001 - 任何意外都不许从 Worker 逃出去
        return None, [f"协议加载失败：{e}"]


# ---------------------------------------------------------------- 变量求值
@dataclass
class ResolvedValues:
    """`resolve_values` 的结果。

    `values` 为「变量名 → 最终字符串值」（只含解析成功的变量）；`errors` 为
    变量级错误（未知 override / 类型 / 范围 / 缺默认值等）；`warnings` 为
    auto 回退等提示。
    """

    values: dict[str, str]
    run_id: str
    errors: list[str]
    warnings: list[str]


class _VarValueError(ValueError):
    """内部：单个变量取值失败（带原因，由 resolve_values 加变量名前缀）。"""


def _raise_range(var: Variable, value: Any) -> None:
    if _is_number(var.min) and math.isfinite(float(var.min)) and value < var.min:
        raise _VarValueError(f"{value} 小于 min={var.min}")
    if _is_number(var.max) and math.isfinite(float(var.max)) and value > var.max:
        raise _VarValueError(f"{value} 大于 max={var.max}")


def _validate_native(var: Variable, value: Any) -> None:
    """校验原生值（严格类型 + int32 + min/max + choices）；失败抛 `_VarValueError`。"""
    kind = var.type
    if kind == "int":
        if not _is_int(value):
            raise _VarValueError(f"必须是整数，得到 {_json_kind(value)} {_fmt(value)}")
        if not (INT32_MIN <= value <= INT32_MAX):
            raise _VarValueError(f"整数超出 int32 范围（{INT32_MIN}..{INT32_MAX}）：{value}")
        _raise_range(var, value)
    elif kind == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise _VarValueError(f"必须是数值，得到 {_json_kind(value)} {_fmt(value)}")
        if not math.isfinite(float(value)):
            raise _VarValueError(f"必须是有限数值，得到 {value!r}")
        _raise_range(var, value)
    elif kind == "bool":
        if not isinstance(value, bool):
            raise _VarValueError(f"必须是 true/false，得到 {_json_kind(value)} {_fmt(value)}")
    elif kind == "string":
        if not isinstance(value, str):
            raise _VarValueError(f"必须是字符串，得到 {_json_kind(value)} {_fmt(value)}")
    elif kind == "enum":
        choices = var.choices if isinstance(var.choices, list) else []
        if not any(_json_equal(value, choice) for choice in choices):
            allowed = " / ".join(_fmt(choice) for choice in choices)
            raise _VarValueError(f"必须是 choices 之一（{allowed}），得到 {_fmt(value)}")
    else:
        raise _VarValueError(f"未知变量类型 {kind!r}")


def _native_to_string(var: Variable, value: Any) -> str:
    """原生值 → 最终字符串（按声明类型；float 走最短可往返十进制）。"""
    _validate_native(var, value)
    if var.type == "float":
        return stringify(float(value))
    if var.type == "enum":
        for choice in var.choices:
            if _json_equal(value, choice):
                return stringify(choice)
        raise _VarValueError("值不是 choices 之一")
    return stringify(value)


def _loose_value(var: Variable, text: str) -> Any:
    """宽松字符串 → 原生值（界面输入 / override 的唯一宽松入口）；失败抛 `_VarValueError`。"""
    kind = var.type
    value: Any
    if kind == "string":
        value = text
    elif kind == "int":
        stripped = text.strip()
        if not _INT_RE.fullmatch(stripped):
            raise _VarValueError(f"必须是整数，得到 {text!r}")
        value = int(stripped)
    elif kind == "float":
        stripped = text.strip()
        if not _FLOAT_RE.fullmatch(stripped):
            raise _VarValueError(f"必须是数值，得到 {text!r}")
        value = float(stripped)
        if not math.isfinite(value):
            raise _VarValueError(f"必须是有限数值，得到 {text!r}")
    elif kind == "bool":
        low = text.strip().lower()
        if low in _TRUE_WORDS:
            value = True
        elif low in _FALSE_WORDS:
            value = False
        else:
            raise _VarValueError(f"必须是 true/false/1/0/yes/no/on/off，得到 {text!r}")
    elif kind == "enum":
        stripped = text.strip()
        choices = var.choices if isinstance(var.choices, list) else []
        matched: Any = None
        found = False
        for choice in choices:
            if stringify(choice) == stripped:
                matched = choice
                found = True
                break
        if not found:
            allowed = " / ".join(stringify(choice) for choice in choices)
            raise _VarValueError(f"必须是 choices 之一（{allowed}），得到 {text!r}")
        value = matched
    else:
        raise _VarValueError(f"未知变量类型 {kind!r}")
    _validate_native(var, value)
    return value


def _override_text(raw: Any) -> str:
    """override 值转字符串（字符串原样；JSON 标量 stringify；其它类型报错）。"""
    if isinstance(raw, str):
        return raw
    if isinstance(raw, (bool, int, float)):
        return stringify(raw)
    raise _VarValueError(f"覆盖值必须是字符串或 JSON 标量，得到 {_json_kind(raw)}")


def _auto_value(var: Variable, run_id: str, proc_root: str, warnings: list[str]) -> str:
    """按 `auto` 生成器取值（返回最终字符串）；失败抛 `_VarValueError`。"""
    auto = var.auto
    if auto is None:
        raise _VarValueError("缺少默认值且没有 auto")
    generator = auto.generator
    if generator == "free_ros_domain_id":
        low = auto.min if _is_int(auto.min) else 130
        high = auto.max if _is_int(auto.max) else 229
        if low > high:
            raise _VarValueError(f"auto 区间非法：min={low} > max={high}")
        chosen, fell_back = free_ros_domain_id(min_id=low, max_id=high, proc_root=proc_root)
        if fell_back:
            warnings.append(
                f"变量 {var.name}：ROS_DOMAIN_ID 区间 [{low}, {high}] 已全部占用，回退到 {chosen}"
            )
        return _native_to_string(var, chosen)
    if generator == "run_id":
        return _native_to_string(var, run_id)
    raise _VarValueError(f"未识别的自动生成器 {generator!r}")


def resolve_values(
    protocol: Protocol,
    overrides: Optional[Mapping[str, Any]] = None,
    *,
    run_id: Optional[str] = None,
    proc_root: str = "/proc",
) -> ResolvedValues:
    """求一次会话的变量最终值（字符串），**不抛异常**。

    取值优先级：override（界面/会话覆盖，宽松字符串解析）> 文件 `default`
    （严格原生类型校验）> `auto` 生成器（仅当 `default` 为 null）。int32 上限、
    min/max、choices 全部在最终值上复查。

    参数
    ----
    protocol : Protocol
        已加载的协议。
    overrides : Mapping[str, Any] | None
        变量名 → 覆盖值（通常是 GUI 字符串；也接受 JSON 标量）。未知变量名记 error。
    run_id : str | None
        本次会话 id；`None` 时用 `generate_run_id()` 生成（供 `run_id` 生成器与
        `${run_id}` 共用同一个值）。
    proc_root : str
        `/proc` 根，测试可替换（free_ros_domain_id 扫描用）。

    返回
    ----
    ResolvedValues
        `values`（字符串值字典）、`run_id`、`errors`、`warnings`（auto 回退等）。
    """
    rid = run_id if run_id is not None else generate_run_id()
    values: dict[str, str] = {}
    errors: list[str] = []
    warnings: list[str] = []
    overrides_map: dict[Any, Any] = dict(overrides or {})
    known_names = {v.name for v in protocol.variables if isinstance(v, Variable) and isinstance(v.name, str)}
    for key in overrides_map:
        if key not in known_names:
            errors.append(f"覆盖值引用了未定义的变量：{key}")
    for var in protocol.variables:
        if not isinstance(var, Variable):
            continue
        name = var.name
        override = overrides_map.get(name)
        try:
            if override is not None:
                text = _override_text(override)
                final = _native_to_string(var, _loose_value(var, text))
            elif var.default is not None:
                final = _native_to_string(var, var.default)
            elif var.auto is not None:
                final = _auto_value(var, rid, proc_root, warnings)
            else:
                raise _VarValueError("缺少默认值且没有 auto")
        except _VarValueError as e:
            errors.append(f"变量 {name}：{e}")
            continue
        values[name] = final
    for step in protocol.steps:
        if not step.enabled or step.extra.get("x-agent-mode") != "test":
            continue
        session = values.get("test_session", "").strip()
        if not session:
            errors.append("测试前请填写已有模型的测试会话")
        elif values.get("algorithm") and values["algorithm"] not in session:
            errors.append("测试会话名称与所选算法不匹配")
    return ResolvedValues(values=values, run_id=rid, errors=errors, warnings=warnings)


def value_to_default_json(var: Variable, string_value: str) -> Any:
    """把界面字符串按声明类型转成可写回 `variables[].default` 的原生 JSON 标量。

    宽松解析（与 override 同口径：int 拒小数、float 收整数、bool 收
    true/false/1/0/yes/no/on/off 大小写不敏感、enum 按字符串匹配 choices），
    并复查 int32 / min-max / choices。

    参数
    ----
    var : Variable
        变量声明（提供类型、范围与 choices）。
    string_value : str
        界面当前值字符串。

    返回
    ----
    Any
        JSON 原生标量（bool / int / float / str；enum 返回 choices 里的原生值）。

    异常
    ----
    ProtocolError
        解析失败或值非法（`ValueError` 子类；含变量名与原因）。
    """
    if not isinstance(var, Variable):
        raise ProtocolError("value_to_default_json 需要 Variable 对象")
    if not isinstance(string_value, str):
        raise ProtocolError(f"变量 {var.name}：输入必须是字符串，得到 {_json_kind(string_value)}")
    try:
        return _loose_value(var, string_value)
    except _VarValueError as e:
        raise ProtocolError(f"变量 {var.name}：{e}") from e
