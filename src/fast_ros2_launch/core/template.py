"""启动协议模板渲染（core 层，无 Qt、无子进程）。

协议里的“值字符串”支持模板（`docs/PROTOCOL.md` §4）：

- `${name}`：变量最终字符串值（`variables` 里声明的名字）
- `${project_root}`：协议文件所在目录（绝对路径）
- `${workspace_root}`：`project_root / workspace`（绝对路径）
- `${run_id}`：本次会话生成的短 id（`frl-YYYYMMDD-HHMMSS-xxxx`）
- `${env:NAME}`：环境变量；`${env:NAME:-fallback}` 可带默认值（`fallback` 可为空）
- `${pkg_prefix:PKG}`：`ros2 pkg prefix PKG` 的结果
- `${pkg_share:PKG}`：`<pkg_prefix>/share/PKG`
- `$$`：字面量 `$`（`$${x}` → `${x}`，不再展开）

**单遍渲染**：插入的值不会被再次扫描（变量值里出现 `${...}` 保持字面量）。
未定义变量、未设置且无默认值的 env、未知占位符、无解析器的 `pkg_*` 一律抛
`TemplateError`（带 `where` 字段路径）。加载期的静态校验用 `validate_template`。
"""
from __future__ import annotations

import os
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Iterator, Mapping, Optional, Tuple

__all__ = [
    "TemplateError",
    "RenderContext",
    "RESERVED_TEMPLATE_NAMES",
    "find_tokens",
    "validate_template",
    "render",
    "stringify",
    "generate_run_id",
    "free_ros_domain_id",
]

#: 不能用作协议变量名的保留名（模板里有特殊含义）。
RESERVED_TEMPLATE_NAMES = (
    "project_root",
    "workspace_root",
    "run_id",
    "env",
    "pkg_prefix",
    "pkg_share",
)

_VAR_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
#: 包名只要求“非空、不含冒号/空白/花括号”（ROS 包名规范更严，但不在模板层一刀切）。
_PKG_NAME_RE = re.compile(r"[^:\s{}]+")

#: 会话短 id 前缀 / 随机后缀长度（4 位 hex）。
_RUN_ID_PREFIX = "frl"
_RUN_ID_RANDOM_HEX = 4


class TemplateError(ValueError):
    """模板渲染/解析错误。

    消息里包含 `where`（字段路径，如 `steps[2].argv[3]`）与具体原因；`where`
    为空时只有原因本身。
    """


@dataclass(frozen=True)
class RenderContext:
    """一次渲染所需的全部上下文（不可变）。

    字段
    ----
    values : Mapping[str, str]
        协议变量名 → 最终字符串值。
    project_root : str
        协议文件所在目录（绝对路径）。
    workspace_root : str
        工作区根（绝对路径，`project_root / workspace`）。
    run_id : str
        本次会话短 id。
    env : Mapping[str, str]
        `${env:...}` 的来源：`setups` 阶段是 app 进程环境；变量/步骤阶段是
        setup 快照环境（已 source、尚未叠加协议 vars）。
    pkg_prefix : Callable[[str], str] | None
        包名 → 包前缀的解析器；`None` 时任何 `pkg_prefix` / `pkg_share`
        令牌都会抛 `TemplateError`（而不是静默空串）。
    """

    values: Mapping[str, str]
    project_root: str
    workspace_root: str
    run_id: str
    env: Mapping[str, str] = field(default_factory=dict)
    pkg_prefix: Optional[Callable[[str], str]] = None


# ---------------------------------------------------------------- 扫描
def _scan(text: str) -> Iterator[Tuple[str, str]]:
    """扫描模板文本，产出 `("token", 内容)` 或 `("unclosed", 残余文本)`。

    只识别 `$$` 与 `${...}`；单个 `$` 后跟其它字符保持字面量。
    """
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch != "$":
            i += 1
            continue
        nxt = text[i + 1] if i + 1 < n else ""
        if nxt == "$":
            i += 2
            continue
        if nxt == "{":
            end = text.find("}", i + 2)
            if end == -1:
                yield ("unclosed", text[i + 2:])
                return
            yield ("token", text[i + 2:end])
            i = end + 1
            continue
        i += 1


def find_tokens(text: str) -> list[str]:
    """返回文本里的 `${...}` 令牌内容（去掉 `${}`），`$$` 不算。

    参数
    ----
    text : str
        可能包含模板的任意文本。

    返回
    ----
    list[str]
        按出现顺序的令牌内容，如 `["stage", "env:HOME:-/tmp", "pkg_share:demo"]`。
        未闭合的 `${` 不出现在结果里（由 `validate_template` / `render` 报错）。
    """
    return [content for kind, content in _scan(text) if kind == "token"]


# ---------------------------------------------------------------- 静态校验
def _token_problems(token: str, variables: set[str]) -> list[str]:
    """校验单个令牌内容，返回问题描述列表（不含字段路径）。"""
    if token == "":
        return ["空模板占位符 ${}"]
    if token.startswith("env:"):
        rest = token[4:]
        name = rest.split(":-", 1)[0]
        if not name:
            return [f"环境变量占位符缺少变量名：${{{token}}}"]
        if not _ENV_NAME_RE.fullmatch(name):
            return [f"环境变量占位符格式错误：${{{token}}}（变量名需匹配 [A-Za-z_][A-Za-z0-9_]*）"]
        return []
    if token.startswith("pkg_prefix:") or token.startswith("pkg_share:"):
        _, _, pkg = token.partition(":")
        if not pkg:
            return [f"包占位符缺少包名：${{{token}}}"]
        if not _PKG_NAME_RE.fullmatch(pkg):
            return [f"包占位符格式错误：${{{token}}}"]
        return []
    if ":" in token:
        return [f"未识别占位符 ${{{token}}}"]
    if token in ("project_root", "workspace_root", "run_id"):
        return []
    if token in ("env", "pkg_prefix", "pkg_share"):
        return [f"占位符 ${{{token}}} 缺少参数（应写作 ${{{token}:...}}）"]
    if not _VAR_NAME_RE.fullmatch(token):
        return [f"未识别占位符 ${{{token}}}"]
    if token in variables:
        return []
    return [f"未定义变量 ${{{token}}}"]


def validate_template(text: str, variables: Iterable[str] = ()) -> list[str]:
    """静态校验模板字符串（加载期用），不解析 env / 包。

    参数
    ----
    text : str
        要检查的模板字符串。
    variables : Iterable[str]
        协议里声明的变量名集合（`${name}` 只能引用这些名字或保留名）。

    返回
    ----
    list[str]
        问题描述列表（空 = 合法），不含字段路径；调用方按字段路径拼前缀。
        检查项：未定义变量、未识别占位符、`${env:}` / `${pkg_*:}` 缺少参数、
        未闭合的 `${`、`${env:NAME}` 变量名格式。
    """
    names = set(variables)
    problems: list[str] = []
    for kind, content in _scan(text):
        if kind == "unclosed":
            problems.append("模板占位符未闭合（缺少 }）")
            continue
        problems.extend(_token_problems(content, names))
    return problems


# ---------------------------------------------------------------- 渲染
def _with_where(message: str, where: str) -> str:
    return f"{where}: {message}" if where else message


def _resolve_token(token: str, ctx: RenderContext, where: str) -> str:
    """解析单个令牌的最终字符串值；失败抛 `TemplateError`（含 where）。"""
    if token == "":
        raise TemplateError(_with_where("空模板占位符 ${}", where))
    if token.startswith("env:"):
        rest = token[4:]
        if ":-" in rest:
            name, fallback = rest.split(":-", 1)
        else:
            name, fallback = rest, None
        if not name or not _ENV_NAME_RE.fullmatch(name):
            raise TemplateError(_with_where(f"环境变量占位符格式错误：${{{token}}}", where))
        if name in ctx.env:
            return str(ctx.env[name])
        if fallback is not None:
            return fallback
        raise TemplateError(_with_where(
            f"环境变量未设置：${{env:{name}}}（可写 ${{env:{name}:-默认值}}）", where
        ))
    if token.startswith("pkg_prefix:") or token.startswith("pkg_share:"):
        kind, _, pkg = token.partition(":")
        if not pkg or not _PKG_NAME_RE.fullmatch(pkg):
            raise TemplateError(_with_where(f"包占位符格式错误：${{{token}}}", where))
        if ctx.pkg_prefix is None:
            raise TemplateError(_with_where(
                f"无法解析 ${{{token}}}：当前阶段未提供包解析器（pkg_* 需在环境快照后解析）", where
            ))
        try:
            prefix = ctx.pkg_prefix(pkg)
        except Exception as e:  # noqa: BLE001 - 解析器异常统一转成带 where 的模板错误
            raise TemplateError(_with_where(f"解析包 {pkg} 失败：{e}", where)) from e
        if not isinstance(prefix, str) or not prefix:
            raise TemplateError(_with_where(f"解析包 {pkg} 失败：解析器返回空路径", where))
        if kind == "pkg_share":
            return os.path.join(prefix, "share", pkg)
        return prefix
    if ":" in token:
        raise TemplateError(_with_where(f"未识别占位符 ${{{token}}}", where))
    if token in ("project_root", "workspace_root", "run_id"):
        return str(getattr(ctx, token))
    if token in ("env", "pkg_prefix", "pkg_share"):
        raise TemplateError(_with_where(f"占位符 ${{{token}}} 缺少参数", where))
    if not _VAR_NAME_RE.fullmatch(token):
        raise TemplateError(_with_where(f"未识别占位符 ${{{token}}}", where))
    if token in ctx.values:
        return str(ctx.values[token])
    raise TemplateError(_with_where(f"未定义变量 ${{{token}}}", where))


def render(text: str, ctx: RenderContext, *, where: str = "") -> str:
    """单遍渲染模板字符串。

    参数
    ----
    text : str
        模板文本。
    ctx : RenderContext
        变量值、根路径、run_id、env 来源与包解析器。
    where : str
        字段路径（如 `steps[2].argv[3]`），出现在错误消息里。

    返回
    ----
    str
        渲染结果；插入的值不会被再次扫描（单遍）。

    异常
    ----
    TemplateError
        未知变量 / 未识别占位符 / 未闭合的 `${` / `${env:NAME}` 未设置且无
        `:-` 默认 / 无解析器或解析失败的 `pkg_prefix`、`pkg_share`。
    """
    if not isinstance(text, str):
        raise TemplateError(_with_where(f"模板必须是字符串，得到 {type(text).__name__}", where))
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch != "$":
            out.append(ch)
            i += 1
            continue
        nxt = text[i + 1] if i + 1 < n else ""
        if nxt == "$":
            out.append("$")
            i += 2
            continue
        if nxt == "{":
            end = text.find("}", i + 2)
            if end == -1:
                raise TemplateError(_with_where("模板占位符未闭合（缺少 }）", where))
            token = text[i + 2:end]
            out.append(_resolve_token(token, ctx, where))
            i = end + 1
            continue
        out.append("$")
        i += 1
    return "".join(out)


# ---------------------------------------------------------------- 标量字符串化
def stringify(value: Any) -> str:
    """把 JSON 标量转成给 argv / env 用的字符串（见 `docs/PROTOCOL.md` §4）。

    规则：`bool` → `"true"` / `"false"`（**先于 int 判断**，因 bool 是 int 子类）；
    `int` → 十进制；`float` → 最短可往返十进制（`repr`）；`str` → 原样；
    `None` → `""`（调用方应先拦 None）。

    参数
    ----
    value : Any
        JSON 标量（bool / int / float / str / None）。

    返回
    ----
    str
        边界字符串。

    异常
    ----
    TypeError
        数组 / 对象等非标量类型（协议里不允许，不能静默 `str()` 成 Python repr）。
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, str):
        return value
    raise TypeError(f"不支持的标量类型：{type(value).__name__}")


# ---------------------------------------------------------------- 自动值生成器
def generate_run_id(now: Optional[float] = None) -> str:
    """生成会话短 id：`frl-YYYYMMDD-HHMMSS-xxxx`（本地时间 + 4 位随机 hex）。

    参数
    ----
    now : float | None
        Unix 时间戳（**单位秒**）；`None` 用当前时间。仅测试注入用。

    返回
    ----
    str
        形如 `frl-20261219-130501-a1b2` 的短 id。
    """
    ts = time.time() if now is None else float(now)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(ts))
    suffix = secrets.token_hex(_RUN_ID_RANDOM_HEX // 2)
    return f"{_RUN_ID_PREFIX}-{stamp}-{suffix}"


def free_ros_domain_id(
    *,
    min_id: int = 130,
    max_id: int = 229,
    proc_root: str = "/proc",
) -> tuple[int, bool]:
    """扫描 `/proc/*/environ` 里已占用的 `ROS_DOMAIN_ID`，返回区间内最小空闲值。

    参数
    ----
    min_id : int
        区间下界（含），默认 130。
    max_id : int
        区间上界（含），默认 229。
    proc_root : str
        procfs 根（测试可传临时目录，里面放 `<pid>/environ` 假文件）。

    返回
    ----
    tuple[int, bool]
        `(选中的 domain id, 是否发生回退)`；只有区间内全部被占用时回退到
        `min_id` 并返回 `True`（调用方负责记 warning）。读不到的进程目录
        （权限 / 已退出）与非法值静默跳过；`proc_root` 不可读时视为无占用。

    异常
    ----
    ValueError
        `min_id > max_id`。
    """
    if min_id > max_id:
        raise ValueError(f"min_id（{min_id}）不能大于 max_id（{max_id}）")
    used: set[int] = set()
    try:
        entries = os.listdir(proc_root)
    except OSError:
        entries = []
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            with open(os.path.join(proc_root, entry, "environ"), "rb") as f:
                raw = f.read()
        except OSError:
            continue
        for item in raw.split(b"\0"):
            if not item.startswith(b"ROS_DOMAIN_ID="):
                continue
            try:
                used.add(int(item.split(b"=", 1)[1].strip()))
            except ValueError:
                continue
    for cand in range(min_id, max_id + 1):
        if cand not in used:
            return cand, False
    return min_id, True
