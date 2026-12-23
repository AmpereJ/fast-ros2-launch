"""launch 参数解析与格式化（core 层核心差异化能力）。

数据源为 launch 描述 API，加载 Python 描述时会执行模块与工厂函数。

LaunchArg 字段：
- name: str 参数名
- default_raw: str | None 原始默认值字符串化结果；None=必填
- default_is_dynamic: bool 默认值含 substitution（$(...) / 命令替换），无法静态给确定值
- description: str 说明（含 choices 提示）
- choices: list[str] | None
- required: bool = (default_raw is None 且非动态)
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from typing import Any, List, Optional

__all__ = [
    "LaunchArg",
    "launch_arg_from_declare",
    "substitution_list_to_text",
    "format_launch_value",
    "build_launch_argv",
    "infer_type_from_default",
]


# ---------------------------------------------------------------- 正则（仅定义一次）
_FLOAT_RE = re.compile(r"^[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?$|^[+-]?(?:inf|nan)$", re.I)
_INT_RE = re.compile(r"^[+-]?\d+$")


# ---------------------------------------------------------------- 数据类
@dataclass
class LaunchArg:
    """一个 launch 参数的数据契约（表单/预设/序列化的公共结构）。

    字段
    ----
    name : str
        参数名（launch 里 `key` 的部分）。
    default_raw : str | None
        默认值字符串化结果；`None` 表示声明时没给默认值。
    description : str
        说明文本（给用户看的提示 / tooltip）。
    choices : list[str] | None
        候选值；非空时 UI 用下拉框（可编辑）。
    default_is_dynamic : bool
        默认值含 substitution（`$(var x)` / 命令替换），静态求不出来。
    required : bool
        必填：声明时无默认值且非动态默认。
    """

    name: str
    default_raw: Optional[str] = None
    description: str = ""
    choices: Optional[List[str]] = None
    default_is_dynamic: bool = False
    required: bool = False

    @property
    def inferred_type(self) -> str:
        """依默认值推断类型（控件映射基于此）：bool/int/float/yaml/str/enum/any。

        动态默认（含 `$(env …)` 等 substitution）**优先返回 any**：它的 default_raw
        只是 describe() 占位，若当 enum 预填会被原样传给 launch（M7）。
        """
        if self.default_is_dynamic:
            return "any"
        if self.choices:
            return "enum"
        if self.default_raw is None:
            return "any"
        return infer_type_from_default(self.default_raw)

    def to_dict(self) -> dict:
        """序列化为 JSON 友好 dict（供预设/缓存持久化）。"""
        return {
            "name": self.name,
            "default_raw": self.default_raw,
            "description": self.description,
            "choices": self.choices,
            "default_is_dynamic": self.default_is_dynamic,
            "required": self.required,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "LaunchArg":
        """从 dict 还原；缺省字段用默认值（`name` 必须存在）。"""
        return cls(
            name=d["name"],
            default_raw=d.get("default_raw"),
            description=d.get("description", ""),
            choices=d.get("choices"),
            default_is_dynamic=d.get("default_is_dynamic", False),
            required=d.get("required", False),
        )


# ---------------------------------------------------------------- 类型推断
def infer_type_from_default(value: str) -> str:
    """依默认值字符串推断标量类型（YAML 规则）。

    返回 bool/int/float/yaml/str 之一。
    - 'true'/'false'（大小写不敏感）→ bool
    - 纯十进制整数（可负）→ int
    - 合法浮点（含 . 或 e 或 inf/nan）→ float
    - 以 [/{ 开头且含 ]/} → yaml（复合，整体字符串交给 launch 解析）
    - 其余 → str
    """
    v = value.strip()
    low = v.lower()
    if low in ("true", "false"):
        return "bool"
    if _INT_RE.match(v):
        return "int"
    if _FLOAT_RE.match(v):
        return "float"
    if v[:1] in ("[", "{") and ("]" in v or "}" in v):
        return "yaml"
    return "str"


# ---------------------------------------------------------------- 字符串化
def substitution_list_to_text(substs) -> tuple[str, bool]:
    """把 launch 的 substitution 列表（可含 Text/Command/EnvVar 等）拼成可读文本。

    返回 (text, is_dynamic)：
    - 纯 TextSubstitution / str → 直接合并，is_dynamic=False
    - 含 Command/EnvVar/MatchOperation 等无法静态求值的 substitution →
      is_dynamic=True，用其 describe() 占位（如 '$(var x)'）
    """
    if substs is None:
        return "", False
    if isinstance(substs, (str, bytes)):
        return str(substs), False
    if not isinstance(substs, (list, tuple)):
        substs = [substs]

    text_parts: list[str] = []
    is_dynamic = False
    for sub in substs:
        if isinstance(sub, str):
            text_parts.append(sub)
            continue
        cls_name = type(sub).__name__
        # TextSubstitution：直接取 .text（describe() 返回带引号 repr，不能用于取值）
        if cls_name == "TextSubstitution":
            text_parts.append(getattr(sub, "text", ""))
            continue
        # 其余 substitution（Command/EnvVar/...）：动态，describe 占位
        is_dynamic = True
        describe = getattr(sub, "describe", None)
        text_parts.append(describe() if describe is not None else f"${{{cls_name}}}")
    return "".join(text_parts), is_dynamic


# ---------------------------------------------------------------- 解析封装
def launch_arg_from_declare(decl: Any) -> LaunchArg:
    """把一个 DeclareLaunchArgument 实体转成 LaunchArg。

    decl 需具备 .name / .default_value / .description / .choices 属性
    （launch.actions.DeclareLaunchArgument 提供，见 exp-0001 实测）。
    .default_value 已 normalize 成 substitution 列表，字符串化求默认值。
    """
    name = decl.name
    description = getattr(decl, "description", "") or ""
    choices = getattr(decl, "choices", None)

    default_value = getattr(decl, "default_value", None)
    if default_value is None:
        text, is_dynamic = "", False
    else:
        text, is_dynamic = substitution_list_to_text(default_value)

    required = (default_value is None) and not is_dynamic
    return LaunchArg(
        name=name,
        default_raw=(text if text else None),
        description=description,
        choices=list(choices) if choices else None,
        default_is_dynamic=is_dynamic,
        required=required,
    )


# ---------------------------------------------------------------- 格式化
def format_launch_value(value: str) -> str:
    """把参数值格式化为**可写进 shell 命令字符串**的安全 token。

    仅供「导出/复制 shell 命令」场景（日志、文档、复制按钮）使用：
    `foo:='hello world'` 在 shell 中执行后 argv 恢复 `foo:=hello world`，
    launch 端语义与 argv 模式完全一致。

    统一交给 shlex.quote：无特殊字符（true / 42 / hello）原样输出；
    含空格/glob 字符（[ ] * ?）/重定向/命令替换等一律加单引号保护。
    注意：[1,2,3] 中 '[' 是 glob 字符，shlex.quote 会加引号（正确，防误展开）。

    argv 模式（build_launch_argv）不需要本函数——argv list 无 shell 参与。
    """
    return shlex.quote(value)


def build_launch_argv(args: dict[str, str]) -> list[str]:
    """把 {name: value} 拼成 ros2 launch 的 `key:=value' argv 片段列表。

    - 以 Popen(argv_list)（shell=False）直传，**不做引号处理**：
      值原样进入 launch，YAML 标量（[1,2,3]/true/42）由 launch 端解释成对应类型。
    - 空 key / 纯空白 key 跳过（launch 用默认值）。
    """
    argv: list[str] = []
    for k, v in args.items():
        if not k or not k.strip():
            continue
        argv.append(f"{k}:={v}")
    return argv