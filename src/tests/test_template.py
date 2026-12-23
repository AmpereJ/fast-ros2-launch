"""core.template：协议模板渲染、静态校验、标量字符串化与自动值生成器。"""
import re
import time

import pytest

from fast_ros2_launch.core.template import (
    RenderContext,
    TemplateError,
    find_tokens,
    free_ros_domain_id,
    generate_run_id,
    render,
    stringify,
    validate_template,
)


def make_ctx(**overrides):
    base = dict(
        values={"stage": "4", "model": "burger"},
        project_root="/proj",
        workspace_root="/proj/jazzy",
        run_id="frl-20261219-130501-a1b2",
        env={"HOME": "/home/u", "EMPTY": "", "TOPIC": "/clock"},
        pkg_prefix=lambda pkg: f"/ws/install/{pkg}",
    )
    base.update(overrides)
    return RenderContext(**base)


# ---------------------------------------------------------------- render
def test_render_all_tokens():
    ctx = make_ctx()
    text = (
        "${stage}/${model}/${project_root}/${workspace_root}/${run_id}/"
        "${env:HOME}/${env:EMPTY}/${env:MISSING:-/tmp}/${pkg_prefix:demo}/${pkg_share:demo}"
    )
    assert render(text, ctx) == (
        "4/burger//proj//proj/jazzy/frl-20261219-130501-a1b2//home/u///tmp"
        "//ws/install/demo//ws/install/demo/share/demo"
    )


def test_render_env_defaults_and_empty():
    ctx = make_ctx()
    assert render("${env:MISSING:-fallback}", ctx) == "fallback"
    assert render("${env:MISSING:-}", ctx) == ""
    # 已设置但值为空串仍算“已设置”，不用默认值
    assert render("${env:EMPTY:-fallback}", ctx) == ""
    assert render("${env:TOPIC:-/fallback}", ctx) == "/clock"


def test_render_dollar_escape():
    ctx = make_ctx()
    assert render("$$", ctx) == "$"
    assert render("$${stage}", ctx) == "${stage}"
    assert render("$$${stage}", ctx) == "$4"
    assert render("cost: $5 / $${x} / $", ctx) == "cost: $5 / ${x} / $"


def test_render_is_single_pass():
    ctx = make_ctx(values={"stage": "${env:HOME}", "other": "$$"})
    assert render("${stage}", ctx) == "${env:HOME}"
    assert render("${other}", ctx) == "$$"


def test_render_unknown_variable_includes_where():
    with pytest.raises(TemplateError) as ei:
        render("x ${foo} y", make_ctx(), where="steps[2].argv[3]")
    msg = str(ei.value)
    assert msg.startswith("steps[2].argv[3]: ")
    assert "未定义变量 ${foo}" in msg


def test_render_env_not_set_errors_with_where():
    with pytest.raises(TemplateError) as ei:
        render("${env:NOPE}", make_ctx(), where="environment.vars.X")
    msg = str(ei.value)
    assert "environment.vars.X" in msg
    assert "环境变量未设置" in msg
    assert "NOPE" in msg
    assert ":-" in msg  # 提示可写默认值


def test_render_unknown_placeholder_and_malformed():
    ctx = make_ctx()
    with pytest.raises(TemplateError, match="未识别占位符"):
        render("${foo:bar}", ctx)
    with pytest.raises(TemplateError, match="环境变量占位符"):
        render("${env:}", ctx)
    with pytest.raises(TemplateError, match="包占位符"):
        render("${pkg_share:}", ctx)
    with pytest.raises(TemplateError, match="未闭合"):
        render("${stage", ctx)
    with pytest.raises(TemplateError, match="缺少参数"):
        render("${env}", ctx)
    with pytest.raises(TemplateError, match="空模板占位符"):
        render("${}", ctx)


def test_render_pkg_without_resolver_or_failing():
    with pytest.raises(TemplateError, match="未提供包解析器") as ei:
        render("${pkg_share:demo}", make_ctx(pkg_prefix=None), where="steps[0].argv[1]")
    assert "steps[0].argv[1]" in str(ei.value)

    def boom(pkg: str) -> str:
        raise RuntimeError(f"cannot resolve {pkg}")

    with pytest.raises(TemplateError) as ei2:
        render("${pkg_prefix:demo}", make_ctx(pkg_prefix=boom))
    msg = str(ei2.value)
    assert "demo" in msg and "cannot resolve demo" in msg

    with pytest.raises(TemplateError, match="空路径"):
        render("${pkg_prefix:demo}", make_ctx(pkg_prefix=lambda _pkg: ""))


# ---------------------------------------------------------------- find_tokens / validate_template
def test_find_tokens_skips_escaped_dollar():
    text = "a ${stage} $$ ${env:HOME:-/tmp} $$x ${pkg_share:demo} ${env:}"
    assert find_tokens(text) == ["stage", "env:HOME:-/tmp", "pkg_share:demo", "env:"]
    assert find_tokens("$${stage}") == []
    assert find_tokens("no tokens $ here") == []
    assert find_tokens("${unclosed") == []


def test_validate_template_ok_and_problems():
    assert validate_template("${stage} ${project_root} ${workspace_root} ${run_id}", ["stage"]) == []
    assert validate_template("${env:HOME} ${env:NOPE:-x} ${pkg_prefix:demo} ${pkg_share:d}", []) == []
    problems = validate_template("${missing}", ["stage"])
    assert problems == ["未定义变量 ${missing}"]
    assert validate_template("${env:}", []) == ["环境变量占位符缺少变量名：${env:}"]
    assert any("未识别占位符" in p for p in validate_template("${x:y}", []))
    assert any("未闭合" in p for p in validate_template("${stage", []))
    assert any("包占位符缺少包名" in p for p in validate_template("${pkg_share:}", []))
    assert any("缺少参数" in p for p in validate_template("${env}", []))


# ---------------------------------------------------------------- stringify
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (True, "true"),
        (False, "false"),
        (0, "0"),
        (-7, "-7"),
        (3, "3"),
        (0.0003, "0.0003"),
        (1.5, "1.5"),
        (1.0, "1.0"),
        ("hello", "hello"),
        ("", ""),
        (None, ""),
    ],
)
def test_stringify_scalars(value, expected):
    assert stringify(value) == expected


def test_stringify_rejects_non_scalars():
    with pytest.raises(TypeError):
        stringify([1, 2])
    with pytest.raises(TypeError):
        stringify({"a": 1})


# ---------------------------------------------------------------- auto generators
def test_generate_run_id_format_and_timestamp():
    now = 1766115901.0  # 任意固定时间戳（秒）
    rid = generate_run_id(now=now)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    assert rid == f"frl-{stamp}-{rid.rsplit('-', 1)[1]}"
    assert re.fullmatch(r"frl-\d{8}-\d{6}-[0-9a-f]{4}", rid)
    assert generate_run_id() != generate_run_id()  # 随机后缀


def _fake_proc(root, pids):
    """在 root 下造 `<pid>/environ` 假文件；pids: {pid: {K: V}}。"""
    for pid, env in pids.items():
        d = root / str(pid)
        d.mkdir(parents=True, exist_ok=True)
        payload = b"".join(f"{k}={v}".encode() + b"\0" for k, v in env.items())
        (d / "environ").write_bytes(payload)
    return root


def test_free_ros_domain_id_empty_proc(tmp_path):
    assert free_ros_domain_id(proc_root=str(tmp_path)) == (130, False)
    assert free_ros_domain_id(min_id=10, max_id=12, proc_root=str(tmp_path)) == (10, False)


def test_free_ros_domain_id_picks_lowest_free(tmp_path):
    proc = _fake_proc(tmp_path / "proc", {
        100: {"PATH": "/bin", "ROS_DOMAIN_ID": "130"},
        200: {"ROS_DOMAIN_ID": "131"},
        300: {"PATH": "/bin"},                       # 无 ROS_DOMAIN_ID
        400: {"ROS_DOMAIN_ID": "not-an-int"},        # 非法值忽略
        "notapid": {"ROS_DOMAIN_ID": "132"},         # 非数字目录忽略
    })
    assert free_ros_domain_id(proc_root=str(proc)) == (132, False)
    assert free_ros_domain_id(min_id=130, max_id=131, proc_root=str(proc)) == (130, True)


def test_free_ros_domain_id_fallback_when_full(tmp_path):
    proc = _fake_proc(tmp_path / "proc", {
        pid: {"ROS_DOMAIN_ID": str(pid)} for pid in range(10, 13)
    })
    assert free_ros_domain_id(min_id=10, max_id=12, proc_root=str(proc)) == (10, True)


def test_free_ros_domain_id_missing_proc_root_and_bad_range(tmp_path):
    assert free_ros_domain_id(proc_root=str(tmp_path / "nope")) == (130, False)
    with pytest.raises(ValueError):
        free_ros_domain_id(min_id=20, max_id=10, proc_root=str(tmp_path))
