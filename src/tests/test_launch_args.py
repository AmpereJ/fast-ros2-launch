"""core.launch_args 单测：格式化、类型推断、argv 构建、LaunchArg 序列化。

关键语义（参数格式化约定）：
- build_launch_argv：argv 列表模式（shell=False），值原样拼接，不引号。
- format_launch_value：仅供导出 shell 命令字符串，统一 shlex.quote。
- inferred_type：choices 优先 → enum；否则按默认值推断。
"""
import shlex

from fast_ros2_launch.core.launch_args import (
    build_launch_argv,
    format_launch_value,
    infer_type_from_default,
    LaunchArg,
)


class TestInferType:
    def test_bool(self):
        assert infer_type_from_default("true") == "bool"
        assert infer_type_from_default("FALSE") == "bool"
        assert infer_type_from_default("True") == "bool"

    def test_int(self):
        assert infer_type_from_default("42") == "int"
        assert infer_type_from_default("-17") == "int"
        assert infer_type_from_default("+8") == "int"
        assert infer_type_from_default("0") == "int"

    def test_float(self):
        assert infer_type_from_default("3.14") == "float"
        assert infer_type_from_default("-2.5e3") == "float"
        assert infer_type_from_default(".5") == "float"
        assert infer_type_from_default("inf") == "float"

    def test_yaml_composite(self):
        assert infer_type_from_default("[1,2,3]") == "yaml"
        assert infer_type_from_default("{a: 1}") == "yaml"

    def test_str(self):
        assert infer_type_from_default("hello") == "str"
        assert infer_type_from_default("12 34") == "str"  # 带空格不是数字
        assert infer_type_from_default("world_0") == "str"


class TestBuildArgv:
    """argv 模式：值原样进 launch，无 shell，不引号。"""

    def test_normal(self):
        argv = build_launch_argv({"use_sim_time": "true", "model": "waffle"})
        assert argv == ["use_sim_time:=true", "model:=waffle"]

    def test_yaml_list_stays_bare(self):
        # [1,2,3] 原样传给 launch，由其解释成列表（P0 验收 #3 语义）
        argv = build_launch_argv({"marker_list": "[1,2,3]"})
        assert argv == ["marker_list:=[1,2,3]"]

    def test_space_value_bare(self):
        # 含空格的字符串也原样（argv 无 shell 分割问题）
        argv = build_launch_argv({"name": "hello world"})
        assert argv == ["name:=hello world"]

    def test_empty_key_skipped(self):
        argv = build_launch_argv({"": "x", "good": "1"})
        assert argv == ["good:=1"]

    def test_blank_key_skipped(self):
        argv = build_launch_argv({"  ": "1"})
        assert argv == []


class TestFormatLaunchValue:
    """shell 导出场景：统一 shlex.quote。"""

    def test_safe_chars_unquoted(self):
        assert format_launch_value("hello") == "hello"
        assert format_launch_value("true") == "true"
        assert format_launch_value("42") == "42"

    def test_space_quoted(self):
        assert format_launch_value("hello world") == "'hello world'"

    def test_glob_bracket_protected(self):
        # '[' 是 glob 字符，必须引（防误展开当前目录文件）
        assert format_launch_value("[1,2,3]") == "'[1,2,3]'"

    def test_shell_injection_protected(self):
        evil = "x; rm -rf /"
        quoted = format_launch_value(evil)
        assert shlex.split(quoted) == [evil]  # shell 展开后仍是单 token
        assert quoted != evil

    def test_roundtrip_via_shlex(self):
        for v in ("hello world", "a;b", "x|y", "$(pwd)", "1 2", "[1,2,3]"):
            assert shlex.split(format_launch_value(v)) == [v]


class TestLaunchArgSerialize:
    def test_roundtrip(self):
        a = LaunchArg(name="foo", default_raw="1", description="d", required=False)
        b = LaunchArg.from_dict(a.to_dict())
        assert b.name == "foo"
        assert b.default_raw == "1"
        assert b.inferred_type == "int"

    def test_choices_win_for_enum(self):
        a = LaunchArg(name="mode", default_raw="1", choices=["a", "b"])
        assert a.inferred_type == "enum"

    def test_required_flag(self):
        a = LaunchArg(name="req", default_raw=None, required=True)
        assert a.required is True
        assert a.inferred_type == "any"

    def test_default_none_not_required_if_dynamic(self):
        # 无默认值但动态 → 不标必填（launch 会运行时求值）
        a = LaunchArg(name="x", default_raw=None, default_is_dynamic=True)
        assert a.required is False
        assert a.inferred_type == "any"