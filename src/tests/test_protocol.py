"""core.protocol：模型/校验/读写/发现/变量求值（纯逻辑，不碰真实配置）。"""
import json
import os
import stat
from pathlib import Path

import pytest

import fast_ros2_launch.core.protocol as protocol_mod
from fast_ros2_launch.core.protocol import (
    PROTOCOL_FILENAME,
    PROTOCOL_ID,
    Protocol,
    ProtocolError,
    Step,
    discover_protocols,
    is_workspace_root,
    load_for_workspace,
    load_protocol,
    parse_protocol,
    resolve_values,
    save_protocol,
    validate_protocol,
    value_to_default_json,
)

RUN_STEP = {"id": "s1", "kind": "run", "package": "demo", "executable": "talker"}


def minimal(**overrides):
    data = {
        "protocol": PROTOCOL_ID,
        "version": "1.0",
        "name": "Demo",
        "steps": [dict(RUN_STEP)],
    }
    data.update(overrides)
    return data


def proto_path(tmp_path):
    return str(tmp_path / PROTOCOL_FILENAME)


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def parse_ok(data, tmp_path, **kw):
    return parse_protocol(data, path=proto_path(tmp_path), **kw)


def errors_of(data, tmp_path):
    with pytest.raises(ProtocolError) as ei:
        parse_ok(data, tmp_path)
    return ei.value.errors


# ---------------------------------------------------------------- 基本解析
def test_minimal_protocol_parses(tmp_path):
    proto = parse_ok(minimal(), tmp_path)
    assert proto.path == str((tmp_path / PROTOCOL_FILENAME).resolve())
    assert proto.project_root == str(tmp_path.resolve())
    assert proto.workspace_root == str(tmp_path.resolve())
    assert proto.name == "Demo"
    assert proto.workspace == "."
    assert proto.environment.setups is None
    assert proto.environment.vars == {}
    assert proto.stop.order == "reverse"
    assert proto.variables == []
    assert proto.presets == []
    assert proto.warnings == []
    assert proto.step("s1").executable == "talker"
    assert proto.step("nope") is None
    assert proto.variable("nope") is None
    assert "warnings" not in proto.to_dict()


def test_variable_and_step_lookup(tmp_path):
    data = minimal(
        variables=[{"name": "stage", "type": "int", "default": 4}],
        steps=[dict(RUN_STEP), {"id": "s2", "kind": "exec", "argv": ["echo", "x"]}],
    )
    proto = parse_ok(data, tmp_path)
    assert proto.variable("stage").default == 4
    assert proto.step("s2").argv == ["echo", "x"]
    assert proto.project_root == str(tmp_path.resolve())


def test_workspace_root_joins_workspace(tmp_path):
    proto = parse_ok(minimal(workspace="jazzy"), tmp_path)
    assert proto.workspace_root == str((tmp_path / "jazzy").resolve())


@pytest.mark.parametrize(
    ("overrides", "needle"),
    [
        ({"protocol": "bad/id"}, "protocol"),
        ({"version": "2.0"}, "不支持的协议版本"),
        ({"version": "1.1"}, "1.0"),
        ({"name": ""}, "协议名不能为空"),
        ({"name": "   "}, "协议名不能为空"),
    ],
)
def test_identity_and_version_errors(tmp_path, overrides, needle):
    errors = errors_of(minimal(**overrides), tmp_path)
    assert any(needle in e for e in errors), errors


def test_missing_required_top_level(tmp_path):
    data = minimal()
    del data["protocol"]
    assert any("protocol" in e for e in errors_of(data, tmp_path))
    data = minimal()
    del data["version"]
    assert any("version" in e for e in errors_of(data, tmp_path))
    data = minimal()
    data["steps"] = []
    assert any("至少需要一个步骤" in e for e in errors_of(data, tmp_path))


def test_error_message_has_path_and_multiple_lines(tmp_path):
    data = minimal(
        variables=[{"name": "v", "type": "int", "default": "x"}],
        stop={"order": "forward"},
    )
    data["steps"] = [{"id": "s1", "kind": "exec", "argv": []}]
    with pytest.raises(ProtocolError) as ei:
        parse_ok(data, tmp_path)
    err = ei.value
    assert str(tmp_path) in str(err)
    assert len(err.errors) >= 3
    assert "\n" in str(err)
    assert any("argv" in e for e in err.errors)


# ---------------------------------------------------------------- 文件读取
def test_load_bad_json_reports_line_col(tmp_path):
    path = tmp_path / PROTOCOL_FILENAME
    path.write_text('{\n  "protocol": "x",\n  broken\n}', encoding="utf-8")
    with pytest.raises(ProtocolError) as ei:
        load_protocol(path)
    msg = str(ei.value)
    assert "JSON 语法错误" in msg
    assert "第" in msg and "行" in msg and "列" in msg


def test_load_duplicate_keys_rejected(tmp_path):
    path = tmp_path / PROTOCOL_FILENAME
    path.write_text(
        '{"protocol": "%s", "version": "1.0", "name": "A", "name": "B", '
        '"steps": [{"id": "s", "kind": "exec", "argv": ["x"]}]}' % PROTOCOL_ID,
        encoding="utf-8",
    )
    with pytest.raises(ProtocolError) as ei:
        load_protocol(path)
    assert "重复键" in str(ei.value) and "name" in str(ei.value)


def test_load_duplicate_nested_key_rejected(tmp_path):
    path = tmp_path / PROTOCOL_FILENAME
    path.write_text(
        '{"protocol": "%s", "version": "1.0", "name": "A", '
        '"steps": [{"id": "s", "kind": "exec", "argv": ["x"], "enabled": true, "enabled": false}]}'
        % PROTOCOL_ID,
        encoding="utf-8",
    )
    with pytest.raises(ProtocolError, match="重复键"):
        load_protocol(path)


def test_load_non_object_and_missing_file(tmp_path):
    path = tmp_path / PROTOCOL_FILENAME
    path.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(ProtocolError, match="顶层必须是 JSON 对象"):
        load_protocol(path)
    with pytest.raises(ProtocolError, match="无法读取协议文件"):
        load_protocol(tmp_path / "missing.json")


def test_load_protocol_resolves_relative_path(tmp_path, monkeypatch):
    write_json(tmp_path / PROTOCOL_FILENAME, minimal())
    monkeypatch.chdir(tmp_path)
    proto = load_protocol(PROTOCOL_FILENAME)
    assert proto.path == str((tmp_path / PROTOCOL_FILENAME).resolve())
    assert proto.project_root == str(tmp_path.resolve())


def test_load_protocol_rejects_nan_constant(tmp_path):
    path = tmp_path / PROTOCOL_FILENAME
    path.write_text(
        '{"protocol": "%s", "version": "1.0", "name": "A", '
        '"variables": [{"name": "f", "type": "float", "default": NaN}], '
        '"steps": [{"id": "s", "kind": "exec", "argv": ["x"]}]}' % PROTOCOL_ID,
        encoding="utf-8",
    )
    with pytest.raises(ProtocolError, match="JSON 语法错误"):
        load_protocol(path)


# ---------------------------------------------------------------- 模板静态校验
def test_unknown_template_variables_have_paths(tmp_path):
    data = minimal(
        environment={"vars": {"E": "${nope_env}", "F": "${env:}"}},
        steps=[
            {"id": "e", "kind": "exec", "argv": ["echo", "${argv_missing}"], "cwd": "${cwd_missing}",
             "env": {"K": "${env_missing}"}},
            {"id": "r", "kind": "run", "package": "p", "executable": "x",
             "args": ["${arg_missing}"], "ros_args": {"p": "${ros_missing}"}},
            {"id": "l", "kind": "launch", "package": "p", "path": "x.launch.py",
             "args": {"k": "${launch_arg_missing}"},
             "ready": {"kind": "topic", "name": "${ready_missing}"}},
        ],
    )
    errors = errors_of(data, tmp_path)
    joined = "\n".join(errors)
    for needle in [
        "environment.vars.E: 未定义变量 ${nope_env}",
        "environment.vars.F: 环境变量占位符",
        "steps[0].argv[1]: 未定义变量 ${argv_missing}",
        "steps[0].cwd: 未定义变量 ${cwd_missing}",
        "steps[0].env.K: 未定义变量 ${env_missing}",
        "steps[1].args[0]: 未定义变量 ${arg_missing}",
        "steps[1].ros_args.p: 未定义变量 ${ros_missing}",
        "steps[2].args.k: 未定义变量 ${launch_arg_missing}",
        "steps[2].ready.name: 未定义变量 ${ready_missing}",
    ]:
        assert needle in joined, needle


def test_defined_variables_and_env_tokens_pass(tmp_path):
    data = minimal(
        variables=[{"name": "stage", "type": "int", "default": 4}],
        environment={"setups": ["${project_root}/s.bash", "${workspace_root}/x.bash",
                                "${env:HOME}/y.bash"],
                     "vars": {"S": "${stage}", "E": "${env:HOME:-/tmp}", "R": "${run_id}"}},
        steps=[{"id": "e", "kind": "exec", "argv": ["echo", "${stage}", "${pkg_share:demo}/x"]}],
    )
    proto = parse_ok(data, tmp_path)
    assert proto.warnings == []


def test_unknown_placeholder_in_content_reported(tmp_path):
    data = minimal(steps=[{"id": "w", "kind": "write", "path": "out.txt", "content": "${bogus}"}])
    errors = errors_of(data, tmp_path)
    assert any("steps[0].content: 未定义变量 ${bogus}" in e for e in errors)


# ---------------------------------------------------------------- 变量校验
def test_duplicate_and_invalid_names(tmp_path):
    data = minimal(
        variables=[
            {"name": "a", "type": "int", "default": 1},
            {"name": "a", "type": "int", "default": 2},
            {"name": "1bad", "type": "int", "default": 1},
            {"name": "project_root", "type": "string", "default": "x"},
        ],
    )
    joined = "\n".join(errors_of(data, tmp_path))
    assert "变量名重复 'a'" in joined and "variables[0]" in joined
    assert "非法变量名 '1bad'" in joined
    assert "保留名" in joined and "project_root" in joined


def test_duplicate_step_ids_and_invalid_step_id(tmp_path):
    data = minimal(steps=[dict(RUN_STEP), dict(RUN_STEP), {"id": "-bad", "kind": "exec", "argv": ["x"]}])
    joined = "\n".join(errors_of(data, tmp_path))
    assert "步骤 id 重复 's1'" in joined and "steps[0]" in joined
    assert "非法 step id" in joined


@pytest.mark.parametrize(
    ("var", "needle"),
    [
        ({"name": "v", "type": "int", "default": "1"}, "必须是整数"),
        ({"name": "v", "type": "int", "default": 1.5}, "必须是整数"),
        ({"name": "v", "type": "int", "default": True}, "必须是整数"),
        ({"name": "v", "type": "int", "default": 2 ** 31}, "超出 int32"),
        ({"name": "v", "type": "int", "default": -(2 ** 31) - 1}, "超出 int32"),
        ({"name": "v", "type": "int", "default": 5, "min": 1, "max": 3}, "大于 max"),
        ({"name": "v", "type": "int", "default": 1, "min": 1.5}, "min 必须是整数"),
        ({"name": "v", "type": "int", "default": 1, "min": 5, "max": 2}, "不能大于 max"),
        ({"name": "v", "type": "float", "default": "1.0"}, "必须是数值"),
        ({"name": "v", "type": "float", "default": True}, "必须是数值"),
        ({"name": "v", "type": "float", "default": 0.5, "max": 0.1}, "大于 max"),
        ({"name": "v", "type": "bool", "default": "true"}, "必须是 true/false"),
        ({"name": "v", "type": "bool", "default": 1}, "必须是 true/false"),
        ({"name": "v", "type": "string", "default": 4}, "必须是字符串"),
        ({"name": "v", "type": "enum", "choices": ["a"], "default": "b"}, "choices 之一"),
        ({"name": "v", "type": "enum", "choices": [], "default": "a"}, "非空 choices"),
        ({"name": "v", "type": "enum", "default": "a"}, "非空 choices"),
        ({"name": "v", "type": "enum", "choices": "abc", "default": "a"}, "必须是数组"),
        ({"name": "v", "type": "wat", "default": 1}, "不支持的变量类型"),
        ({"name": "v", "type": "int"}, "缺少默认值且未定义 auto"),
        ({"name": "v", "type": "int", "default": 1, "step": "x"}, "step: 必须是有限数值"),
        ({"name": "v", "type": "int", "default": 1, "label": 3}, "label: 必须是字符串"),
    ],
)
def test_variable_type_and_range_errors(tmp_path, var, needle):
    data = minimal(variables=[var])
    errors = errors_of(data, tmp_path)
    assert any(needle in e for e in errors), errors


def test_enum_compares_json_values_not_strings(tmp_path):
    # choices 是数字：default 1 合法；"1" 与 true 都是类型错
    parse_ok(minimal(variables=[{"name": "v", "type": "enum", "choices": [1, 2], "default": 1}]), tmp_path)
    errors = errors_of(minimal(variables=[{"name": "v", "type": "enum", "choices": [1, 2], "default": "1"}]), tmp_path)
    assert any("choices 之一" in e for e in errors)
    errors = errors_of(minimal(variables=[{"name": "v", "type": "enum", "choices": [1, 2], "default": True}]), tmp_path)
    assert any("choices 之一" in e for e in errors)


def test_valid_variable_defaults_all_types(tmp_path):
    data = minimal(variables=[
        {"name": "s", "type": "string", "default": "hi"},
        {"name": "i", "type": "int", "default": 4, "min": 1, "max": 10},
        {"name": "f", "type": "float", "default": 4, "min": 0, "max": 10},
        {"name": "b", "type": "bool", "default": False},
        {"name": "e", "type": "enum", "choices": ["a", "b"], "default": "a"},
    ])
    proto = parse_ok(data, tmp_path)
    assert [v.name for v in proto.variables] == ["s", "i", "f", "b", "e"]


# ---------------------------------------------------------------- auto 校验
@pytest.mark.parametrize(
    ("var", "needle"),
    [
        ({"name": "v", "type": "int", "default": None, "auto": {"generator": "nope"}}, "未识别的自动生成器"),
        ({"name": "v", "type": "string", "default": None,
          "auto": {"generator": "free_ros_domain_id"}}, "只能用于 int"),
        ({"name": "v", "type": "int", "default": None,
          "auto": {"generator": "run_id"}}, "只能用于 string"),
        ({"name": "v", "type": "int", "default": None,
          "auto": {"generator": "free_ros_domain_id", "min": 200, "max": 100}}, "不能大于 max"),
        ({"name": "v", "type": "int", "default": None,
          "auto": {"generator": "free_ros_domain_id", "min": 0, "max": 999}}, "0–232"),
        ({"name": "v", "type": "int", "default": None,
          "auto": {"generator": "free_ros_domain_id", "min": "x"}}, "必须是整数"),
        ({"name": "v", "type": "int", "default": None, "auto": []}, "必须是对象"),
    ],
)
def test_auto_errors(tmp_path, var, needle):
    errors = errors_of(minimal(variables=[var]), tmp_path)
    assert any(needle in e for e in errors), errors


def test_auto_is_auto_semantics(tmp_path):
    auto = {"generator": "free_ros_domain_id", "min": 130, "max": 139}
    proto = parse_ok(minimal(variables=[
        {"name": "a", "type": "int", "default": None, "auto": auto},
        {"name": "b", "type": "int", "default": 5, "auto": auto},
    ]), tmp_path)
    assert proto.variable("a").is_auto() is True
    assert proto.variable("b").is_auto() is False


# ---------------------------------------------------------------- 步骤校验
def test_step_kind_required_fields(tmp_path):
    cases = [
        ({"id": "l", "kind": "launch", "launch_file": "launch/x.py"}, "launch 步骤需要非空 package"),
        ({"id": "l", "kind": "launch", "package": "p"}, "launch_file 或 path"),
        ({"id": "l", "kind": "launch", "package": "p", "launch_file": "a.py", "path": "b.py"},
         "只能二选一"),
        ({"id": "l", "kind": "launch", "package": "p", "launch_file": "/abs/x.py"}, "不能是绝对路径"),
        ({"id": "l", "kind": "launch", "package": "p", "launch_file": "../x.py"}, "不能包含 '..'"),
        ({"id": "l", "kind": "launch", "package": "p", "launch_file": "x.py", "prefer": "both"},
         "只能是 'src' 或 'inst'"),
        ({"id": "l", "kind": "launch", "package": "p", "launch_file": "x.py", "args": ["a"]},
         "args 必须是对象"),
        ({"id": "r", "kind": "run", "package": "p"}, "需要非空 executable"),
        ({"id": "r", "kind": "run", "executable": "x"}, "需要非空 package"),
        ({"id": "r", "kind": "run", "package": "p", "executable": "x", "args": {"a": 1}},
         "args 必须是数组"),
        ({"id": "x", "kind": "exec", "argv": []}, "需要非空 argv"),
        ({"id": "w", "kind": "write", "content": "x"}, "需要非空 path"),
        ({"id": "s", "kind": "wat", "argv": ["x"]}, "未知步骤 kind"),
        ({"id": "s", "kind": "exec", "argv": ["x"], "enabled": "true"}, "必须是 true/false"),
        ({"id": "s", "kind": "exec", "argv": ["x"], "optional": 1}, "必须是 true/false"),
        ({"id": "s", "kind": "exec", "argv": ["x"], "settle_seconds": "3"}, "必须是数值"),
        ({"id": "s", "kind": "exec", "argv": ["x"], "settle_seconds": -0.1}, "0–600"),
        ({"id": "s", "kind": "exec", "argv": ["x"], "settle_seconds": 600.1}, "0–600"),
        ({"id": "s", "kind": "exec", "argv": ["x"], "args": {"a": None}}, "不能为 null"),
        ({"id": "s", "kind": "exec", "argv": ["x"], "args": {"a": [1]}}, "必须是 JSON 标量"),
        ({"id": "s", "kind": "exec", "argv": ["x"], "ros_args": {"p": {"x": 1}}}, "必须是 JSON 标量"),
        ({"id": "s", "kind": "exec", "argv": ["x"], "env": {"K": 4}}, "必须是字符串模板"),
        ({"id": "s", "kind": "exec", "argv": ["x"], "env": {"A=B": "v"}}, "不能包含 '='"),
        ({"id": "s", "kind": "exec", "argv": ["x"], "ros_args": {"": "v"}}, "参数名必须是非空字符串"),
        ({"id": "s", "kind": "exec", "argv": "echo"}, "argv: 必须是数组"),
    ]
    for step, needle in cases:
        errors = errors_of(minimal(steps=[step]), tmp_path)
        assert any(needle in e for e in errors), (step, needle, errors)


def test_step_scalar_args_allowed_and_argv_stringified(tmp_path):
    data = minimal(steps=[
        {"id": "e", "kind": "exec", "argv": ["echo", 1, 2.5, True, "x"]},
        {"id": "r", "kind": "run", "package": "p", "executable": "x",
         "args": ["a", 1, 2.5, False], "ros_args": {"use_sim_time": True, "n": 3}},
        {"id": "l", "kind": "launch", "package": "p", "launch_file": "launch/x.py",
         "args": {"stage": 4, "flag": True}},
    ])
    proto = parse_ok(data, tmp_path)
    assert proto.step("e").argv == ["echo", "1", "2.5", "true", "x"]
    assert proto.step("r").args == ["a", 1, 2.5, False]
    assert proto.step("l").args == {"stage": 4, "flag": True}


def test_step_ready_validation(tmp_path):
    cases = [
        ({"kind": "topic"}, "name 不能为空"),
        ({"kind": "wat", "name": "/x"}, "未知 ready.kind"),
        ({"kind": "topic", "name": "/x", "timeout_seconds": 0.4}, "0.5–600"),
        ({"kind": "topic", "name": "/x", "timeout_seconds": 601}, "0.5–600"),
        ({"kind": "topic", "name": "/x", "interval_seconds": 0.4}, "0.5–60"),
        ({"kind": "topic", "name": "/x", "interval_seconds": 61}, "0.5–60"),
        ({"kind": "topic", "name": "/x", "timeout_seconds": "30"}, "必须是数值"),
    ]
    for ready, needle in cases:
        step = {"id": "s", "kind": "exec", "argv": ["x"], "ready": ready}
        errors = errors_of(minimal(steps=[step]), tmp_path)
        assert any(needle in e for e in errors), (ready, needle, errors)


def test_step_ready_boundaries_ok(tmp_path):
    data = minimal(steps=[{"id": "s", "kind": "exec", "argv": ["x"],
                           "ready": {"kind": "service", "name": "/x",
                                     "timeout_seconds": 0.5, "interval_seconds": 60}}])
    proto = parse_ok(data, tmp_path)
    assert proto.step("s").ready.timeout_seconds == 0.5


def test_stop_validation(tmp_path):
    cases = [
        ({"order": "forward"}, "只支持 'reverse'"),
        ({"order": "reverse", "interrupt_wait_seconds": -1}, "0–600"),
        ({"order": "reverse", "term_wait_seconds": 601}, "0–600"),
        ({"order": "reverse", "term_wait_seconds": "2"}, "必须是数值"),
    ]
    for stop, needle in cases:
        errors = errors_of(minimal(stop=stop), tmp_path)
        assert any(needle in e for e in errors), (stop, needle, errors)


# ---------------------------------------------------------------- write 路径
def test_write_relative_escape_error_in_parse(tmp_path):
    data = minimal(steps=[{"id": "w", "kind": "write", "path": "../escape.txt", "content": "x"}])
    errors = errors_of(data, tmp_path)
    assert any("相对路径逃出 project_root" in e for e in errors), errors


def test_write_relative_paths_ok(tmp_path):
    data = minimal(
        variables=[{"name": "stage", "type": "int", "default": 4}],
        steps=[
            {"id": "w1", "kind": "write", "path": "out.txt", "content": "x"},
            {"id": "w2", "kind": "write", "path": "sub/../out.txt", "content": "x"},
            {"id": "w3", "kind": "write", "path": "${stage}/out.txt", "content": "x"},
        ],
    )
    proto = parse_ok(data, tmp_path)
    assert len(proto.steps) == 3


def test_write_absolute_outside_is_warning_not_error(tmp_path):
    data = minimal(steps=[{"id": "w", "kind": "write", "path": "/tmp/x.txt", "content": "x"}])
    proto = parse_ok(data, tmp_path)
    assert any("steps[0].path: 外部绝对路径" in w for w in proto.warnings)
    assert "/tmp/x.txt" in proto.warnings[0]


def test_write_absolute_inside_no_warning(tmp_path):
    target = str(tmp_path / "out.txt")
    proto = parse_ok(minimal(steps=[{"id": "w", "kind": "write", "path": target, "content": "x"}]), tmp_path)
    assert proto.warnings == []


def test_exec_external_absolute_path_warning(tmp_path):
    inside = str(tmp_path / "bin" / "tool")
    data = minimal(steps=[
        {"id": "e1", "kind": "exec", "argv": ["/usr/bin/env", "x"]},
        {"id": "e2", "kind": "exec", "argv": [inside]},
        {"id": "e3", "kind": "exec", "argv": ["${pkg_share:demo}/bin/tool"]},
    ])
    proto = parse_ok(data, tmp_path)
    assert len(proto.warnings) == 1
    assert "steps[0].argv[0]: 外部绝对路径" in proto.warnings[0]
    assert "/usr/bin/env" in proto.warnings[0]


# ---------------------------------------------------------------- presets
def test_presets_valid(tmp_path):
    data = minimal(
        variables=[{"name": "stage", "type": "int", "default": 4, "min": 1, "max": 10},
                   {"name": "mode", "type": "enum", "choices": ["a", "b"], "default": "a"},
                   {"name": "flag", "type": "bool", "default": False}],
        presets=[
            {"name": "p1", "description": "d", "values": {"stage": 5, "mode": "b", "flag": True},
             "steps": {"s1": False}},
        ],
    )
    proto = parse_ok(data, tmp_path)
    assert proto.presets[0].values == {"stage": 5, "mode": "b", "flag": True}
    assert proto.presets[0].steps == {"s1": False}


def test_presets_errors(tmp_path):
    base_vars = [{"name": "stage", "type": "int", "default": 4, "min": 1, "max": 10},
                 {"name": "flag", "type": "bool", "default": False}]
    cases = [
        ({"name": "p", "values": {"nope": 1}}, "未定义的变量 'nope'"),
        ({"name": "p", "values": {"stage": "4"}}, "必须是整数"),
        ({"name": "p", "values": {"stage": 99}}, "大于 max"),
        ({"name": "p", "values": {"flag": "true"}}, "必须是 true/false"),
        ({"name": "p", "values": {"stage": None}}, "不能为 null"),
        ({"name": "p", "steps": {"nope": True}}, "未知 step id"),
        ({"name": "p", "steps": {"s1": "yes"}}, "必须是 true/false"),
        ({"name": "", "values": {"stage": 1}}, "预设名不能为空"),
        ({"name": "p", "values": []}, "必须是对象"),
    ]
    for preset, needle in cases:
        errors = errors_of(minimal(variables=base_vars, presets=[preset]), tmp_path)
        assert any(needle in e for e in errors), (preset, needle, errors)
    errors = errors_of(minimal(variables=base_vars, presets=[{"name": "p"}, {"name": "p"}]), tmp_path)
    assert any("预设名重复" in e for e in errors)


# ---------------------------------------------------------------- 未知字段
def test_unknown_fields_warn_and_roundtrip(tmp_path):
    data = minimal(
        description="desc",
        environment={"setups": None, "vars": {"A": "1"}, "unknown_env": 2, "x-env": 3},
        variables=[{"name": "v", "type": "int", "default": 1, "unknown_var": 2,
                    "x-var": 3,
                    "auto": {"generator": "free_ros_domain_id", "unknown_auto": 4, "x-auto": 5}}],
        steps=[{"id": "s1", "kind": "run", "package": "p", "executable": "x",
                "unknown_step": 6, "x-step": 7,
                "ready": {"kind": "topic", "name": "/clock", "unknown_ready": 8, "x-ready": 9}}],
        stop={"order": "reverse", "unknown_stop": 10, "x-stop": 11},
        presets=[{"name": "p", "unknown_preset": 12, "x-preset": 13}],
    )
    data["unknown_top"] = 14
    data["x-top"] = 15
    proto = parse_ok(data, tmp_path)
    # x- 前缀免警；其余未知字段各 1 条 warning
    warnings = proto.warnings
    assert len(warnings) == 8, warnings
    for needle in ["unknown_top", "unknown_env", "unknown_var", "unknown_auto",
                   "unknown_step", "unknown_ready", "unknown_stop", "unknown_preset"]:
        assert any(needle in w for w in warnings), needle
    assert not any("x-top" in w or "x-env" in w or "x-var" in w for w in warnings)
    d = proto.to_dict()
    assert d["unknown_top"] == 14
    assert d["x-top"] == 15
    assert d["environment"]["unknown_env"] == 2
    assert "setups" not in d["environment"]  # None → 缺省（回退规则）
    assert d["variables"][0]["unknown_var"] == 2 and d["variables"][0]["x-var"] == 3
    assert d["variables"][0]["auto"]["unknown_auto"] == 4
    assert d["steps"][0]["unknown_step"] == 6 and d["steps"][0]["x-step"] == 7
    assert d["steps"][0]["ready"]["unknown_ready"] == 8
    assert d["stop"]["unknown_stop"] == 10
    assert d["presets"][0]["unknown_preset"] == 12
    # 往返（经 JSON 文本）不丢未知字段，字段序稳定
    again = parse_protocol(json.loads(json.dumps(d, ensure_ascii=False)), path=proto_path(tmp_path))
    assert again.to_dict() == d


def test_unknown_field_did_you_mean(tmp_path):
    data = minimal(steps=[{"id": "s", "kind": "exec", "argv": ["x"], "setl_seconds": 2}])
    proto = parse_ok(data, tmp_path)
    assert len(proto.warnings) == 1
    assert "steps[0].setl_seconds: 未知字段 setl_seconds" in proto.warnings[0]
    assert "settle_seconds" in proto.warnings[0]
    data = minimal(variablez=[{"name": "v", "type": "int", "default": 1}])
    proto = parse_ok(data, tmp_path)
    assert any("variables" in w for w in proto.warnings)


def test_x_prefix_only_no_warning(tmp_path):
    proto = parse_ok(minimal(**{"x-meta": {"any": 1}}), tmp_path)
    assert proto.warnings == []
    assert proto.to_dict()["x-meta"] == {"any": 1}


# ---------------------------------------------------------------- to_dict 字段序
def test_to_dict_field_order_and_known_defaults(tmp_path):
    data = minimal(
        description="d",
        variables=[{"name": "v", "label": "L", "type": "enum", "choices": ["a"], "default": "a",
                    "min": None, "max": None, "step": 1, "unit": "u", "description": "vd",
                    "group": "g", "auto": None}],
        steps=[{"id": "s1", "name": "N", "kind": "launch", "enabled": False, "optional": True,
                "settle_seconds": 1.5, "cwd": "sub", "env": {"A": "1"}, "package": "p",
                "launch_file": "launch/x.py", "prefer": "src",
                "args": {"a": 1}, "ros_args": {"r": 2},
                "ready": {"kind": "topic", "name": "/x", "timeout_seconds": 30,
                          "interval_seconds": 2}}],
    )
    proto = parse_ok(data, tmp_path)
    d = proto.to_dict()
    assert list(d.keys()) == ["protocol", "version", "name", "description", "workspace",
                              "environment", "variables", "steps", "stop", "presets"]
    var_keys = list(d["variables"][0].keys())
    assert var_keys == ["name", "label", "type", "default", "choices", "step", "unit",
                        "description", "group"]
    step_keys = list(d["steps"][0].keys())
    assert step_keys == ["id", "name", "kind", "enabled", "optional", "settle_seconds",
                         "ready", "cwd", "env", "package", "launch_file", "prefer",
                         "args", "ros_args"]
    assert d["steps"][0]["enabled"] is False
    assert d["steps"][0]["prefer"] == "src"
    assert d["variables"][0]["default"] == "a"
    assert "setups" not in d["environment"]  # None → 缺省（回退规则）


def test_to_dict_auto_variable_keeps_null_default_and_auto(tmp_path):
    data = minimal(variables=[
        {"name": "d", "type": "int", "default": None,
         "auto": {"generator": "free_ros_domain_id"}},
        {"name": "p", "type": "string", "default": None, "auto": {"generator": "run_id"}},
        {"name": "m", "type": "int", "default": 7},
    ])
    proto = parse_ok(data, tmp_path)
    d = proto.to_dict()
    assert d["variables"][0]["default"] is None
    assert d["variables"][0]["auto"] == {"generator": "free_ros_domain_id", "min": 130, "max": 229}
    assert d["variables"][1]["auto"] == {"generator": "run_id"}
    assert d["variables"][2]["default"] == 7
    again = parse_protocol(d, path=proto_path(tmp_path))
    assert again.to_dict() == d


def test_environment_explicit_empty_setups_preserved(tmp_path):
    proto = parse_ok(minimal(environment={"setups": [], "vars": {}}), tmp_path)
    assert proto.environment.setups == []
    d = proto.to_dict()
    assert d["environment"]["setups"] == []
    assert parse_protocol(d, path=proto_path(tmp_path)).environment.setups == []


# ---------------------------------------------------------------- resolve_values
def build_vars_proto(tmp_path, extra_vars=()):
    variables = [
        {"name": "s", "type": "string", "default": "hi"},
        {"name": "i", "type": "int", "default": 4, "min": 1, "max": 10},
        {"name": "f", "type": "float", "default": 0.0003, "min": 0, "max": 1},
        {"name": "b", "type": "bool", "default": False},
        {"name": "e", "type": "enum", "choices": ["a", "b"], "default": "a"},
    ] + list(extra_vars)
    return parse_ok(minimal(variables=variables), tmp_path)


def test_resolve_values_defaults(tmp_path):
    proto = build_vars_proto(tmp_path)
    rv = resolve_values(proto, run_id="frl-fixed")
    assert rv.errors == [] and rv.warnings == []
    assert rv.run_id == "frl-fixed"
    assert rv.values == {"s": "hi", "i": "4", "f": "0.0003", "b": "false", "e": "a"}


def test_resolve_values_loose_overrides(tmp_path):
    proto = build_vars_proto(tmp_path)
    rv = resolve_values(proto, {"s": "x", "i": " 7 ", "f": "1", "b": "YES", "e": "b"},
                        run_id="frl-fixed")
    assert rv.errors == []
    assert rv.values == {"s": "x", "i": "7", "f": "1.0", "b": "true", "e": "b"}


@pytest.mark.parametrize(
    ("override", "needle"),
    [
        ({"i": "1.5"}, "必须是整数"),
        ({"i": "x"}, "必须是整数"),
        ({"i": "11"}, "大于 max"),
        ({"i": "0"}, "小于 min"),
        ({"i": "3000000000"}, "int32"),
        ({"f": "abc"}, "必须是数值"),
        ({"f": "2"}, "大于 max"),
        ({"b": "maybe"}, "true/false/1/0/yes/no/on/off"),
        ({"e": "c"}, "choices 之一"),
        ({"s": [1]}, "覆盖值必须是字符串"),
    ],
)
def test_resolve_values_bad_overrides(tmp_path, override, needle):
    proto = build_vars_proto(tmp_path)
    rv = resolve_values(proto, override, run_id="frl-fixed")
    assert rv.errors, override
    assert any(needle in e for e in rv.errors), rv.errors
    name = next(iter(override))
    assert any(name in e for e in rv.errors), rv.errors


def test_resolve_values_unknown_override_name(tmp_path):
    proto = build_vars_proto(tmp_path)
    rv = resolve_values(proto, {"nope": "1"}, run_id="frl-fixed")
    assert any("未定义的变量" in e and "nope" in e for e in rv.errors)
    assert "i" in rv.values  # 其它变量仍解析


def test_resolve_values_override_beats_auto_and_default(tmp_path):
    proc = tmp_path / "proc"
    proc.mkdir()
    proto = parse_ok(minimal(variables=[
        {"name": "a", "type": "int", "default": None,
         "auto": {"generator": "free_ros_domain_id", "min": 130, "max": 131}},
        {"name": "d", "type": "int", "default": 7,
         "auto": {"generator": "free_ros_domain_id", "min": 130, "max": 131}},
    ]), tmp_path)
    rv = resolve_values(proto, {"a": "150"}, run_id="frl-fixed", proc_root=str(proc))
    assert rv.errors == []
    assert rv.values == {"a": "150", "d": "7"}
    # 无 override 时 auto 生成（default 非 null 的不走 auto）
    rv2 = resolve_values(proto, run_id="frl-fixed", proc_root=str(proc))
    assert rv2.values["a"] == "130" and rv2.values["d"] == "7"


def test_resolve_values_free_domain_scan_and_fallback(tmp_path):
    proc = tmp_path / "proc"
    (proc / "10").mkdir(parents=True)
    (proc / "10" / "environ").write_bytes(b"ROS_DOMAIN_ID=130\0")
    proto = parse_ok(minimal(variables=[
        {"name": "dom", "type": "int", "default": None,
         "auto": {"generator": "free_ros_domain_id", "min": 130, "max": 131}},
    ]), tmp_path)
    # 130 被占用 → 选 131
    rv = resolve_values(proto, run_id="frl-fixed", proc_root=str(proc))
    assert rv.values["dom"] == "131" and rv.warnings == []
    # 区间全占用 → 回退 min 并带 warning
    (proc / "11").mkdir()
    (proc / "11" / "environ").write_bytes(b"ROS_DOMAIN_ID=131\0")
    rv2 = resolve_values(proto, run_id="frl-fixed", proc_root=str(proc))
    assert rv2.values["dom"] == "130"
    assert rv2.warnings and "回退到 130" in rv2.warnings[0] and "dom" in rv2.warnings[0]


def test_resolve_values_run_id_auto_and_template_value(tmp_path):
    proto = parse_ok(minimal(variables=[
        {"name": "partition", "type": "string", "default": None, "auto": {"generator": "run_id"}},
    ]), tmp_path)
    rv = resolve_values(proto, run_id="frl-20261219-130501-a1b2")
    assert rv.values["partition"] == "frl-20261219-130501-a1b2"
    auto = resolve_values(proto)
    assert auto.run_id.startswith("frl-") and len(auto.run_id) == 24
    assert auto.values["partition"] == auto.run_id
    assert resolve_values(proto).values["partition"] != auto.values["partition"]


def test_resolve_values_missing_default_no_auto(tmp_path):
    proto = parse_ok(minimal(variables=[{"name": "x", "type": "int", "default": 1}]), tmp_path)
    proto.variables[0].default = None  # 模拟程序构造的非法模型
    rv = resolve_values(proto)
    assert any("缺少默认值" in e for e in rv.errors)


# ---------------------------------------------------------------- value_to_default_json
@pytest.mark.parametrize(
    ("var", "text", "expected"),
    [
        ({"name": "v", "type": "int", "default": 1, "min": 0, "max": 10}, "4", 4),
        ({"name": "v", "type": "int", "default": 1, "min": 0, "max": 10}, " 4 ", 4),
        ({"name": "v", "type": "float", "default": 0.5}, "4", 4.0),
        ({"name": "v", "type": "float", "default": 0.5}, "0.0003", 0.0003),
        ({"name": "v", "type": "bool", "default": False}, "yes", True),
        ({"name": "v", "type": "bool", "default": False}, "OFF", False),
        ({"name": "v", "type": "bool", "default": False}, "1", True),
        ({"name": "v", "type": "enum", "choices": ["a", "b"], "default": "a"}, "b", "b"),
        ({"name": "v", "type": "enum", "choices": [1, 2], "default": 1}, "2", 2),
        ({"name": "v", "type": "string", "default": "x"}, " raw ", " raw "),
    ],
)
def test_value_to_default_json(tmp_path, var, text, expected):
    proto = parse_ok(minimal(variables=[var]), tmp_path)
    value = value_to_default_json(proto.variables[0], text)
    assert value == expected
    assert type(value) is type(expected)


@pytest.mark.parametrize(
    ("var", "text"),
    [
        ({"name": "v", "type": "int", "default": 1}, "1.5"),
        ({"name": "v", "type": "int", "default": 1}, "x"),
        ({"name": "v", "type": "int", "default": 1, "min": 0, "max": 10}, "11"),
        ({"name": "v", "type": "int", "default": 1}, "3000000000"),
        ({"name": "v", "type": "float", "default": 1.0}, "abc"),
        ({"name": "v", "type": "float", "default": 1.0}, "inf"),
        ({"name": "v", "type": "bool", "default": False}, "maybe"),
        ({"name": "v", "type": "enum", "choices": ["a"], "default": "a"}, "c"),
    ],
)
def test_value_to_default_json_rejects(tmp_path, var, text):
    proto = parse_ok(minimal(variables=[var]), tmp_path)
    with pytest.raises(ProtocolError) as ei:
        value_to_default_json(proto.variables[0], text)
    assert var["name"] in str(ei.value)


def test_value_to_default_json_non_string_input(tmp_path):
    proto = parse_ok(minimal(variables=[{"name": "v", "type": "int", "default": 1}]), tmp_path)
    with pytest.raises(ProtocolError):
        value_to_default_json(proto.variables[0], 4)


# ---------------------------------------------------------------- 保存
def test_save_atomic_format_and_tmp_cleanup(tmp_path):
    proto = parse_ok(minimal(description="中文说明", **{"x-extra": {"k": "值"}}), tmp_path)
    target = tmp_path / PROTOCOL_FILENAME
    returned = save_protocol(proto, target)
    assert returned == str(target.resolve())
    assert proto.path == str(target.resolve())
    text = target.read_text(encoding="utf-8")
    assert text.endswith("\n")
    assert "中文说明" in text and "值" in text  # ensure_ascii=False
    assert '\n  "protocol": ' in text  # indent=2
    loaded = json.loads(text)
    assert loaded == proto.to_dict()
    assert list(tmp_path.glob(f".{PROTOCOL_FILENAME}.*.tmp")) == []
    assert stat.S_IMODE(target.stat().st_mode) == 0o644


def test_save_preserves_old_permissions(tmp_path):
    target = tmp_path / PROTOCOL_FILENAME
    target.write_text("old", encoding="utf-8")
    target.chmod(0o600)
    proto = parse_ok(minimal(), tmp_path)
    save_protocol(proto, target)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert json.loads(target.read_text(encoding="utf-8"))["name"] == "Demo"


def test_save_failure_keeps_old_file_and_cleans_tmp(tmp_path, monkeypatch):
    target = tmp_path / PROTOCOL_FILENAME
    write_json(target, minimal(name="Old"))
    target.chmod(0o600)
    proto = parse_ok(minimal(name="New"), tmp_path)
    original = target.read_text(encoding="utf-8")

    def boom(src, dst):
        raise RuntimeError("replace failed")

    monkeypatch.setattr(protocol_mod.os, "replace", boom)
    with pytest.raises(ProtocolError, match="无法写入"):
        save_protocol(proto, target)
    assert target.read_text(encoding="utf-8") == original
    assert list(tmp_path.glob(f".{PROTOCOL_FILENAME}.*.tmp")) == []
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_save_rejects_invalid_protocol(tmp_path):
    proto = parse_ok(minimal(), tmp_path)
    proto.name = ""
    target = tmp_path / "out.json"
    with pytest.raises(ProtocolError) as ei:
        save_protocol(proto, target)
    assert "协议名不能为空" in str(ei.value)
    assert not target.exists()


def test_save_memory_protocol_requires_path():
    proto = parse_protocol(minimal())
    assert proto.path == "<memory>"
    with pytest.raises(ProtocolError, match="保存协议需要路径"):
        save_protocol(proto)


def test_save_missing_directory(tmp_path):
    proto = parse_ok(minimal(), tmp_path)
    with pytest.raises(ProtocolError, match="保存目录不存在"):
        save_protocol(proto, tmp_path / "nope" / PROTOCOL_FILENAME)


def test_save_updates_path_and_roundtrips_unknown(tmp_path):
    data = minimal(**{"x-extra": 1})
    proto = parse_ok(data, tmp_path)
    other = tmp_path / "sub"
    other.mkdir()
    target = other / PROTOCOL_FILENAME
    save_protocol(proto, target)
    assert proto.path == str(target.resolve())
    again = load_protocol(target)
    assert again.extra == {"x-extra": 1}
    assert again.to_dict() == proto.to_dict()


# ---------------------------------------------------------------- 校验入口
def test_validate_protocol_accepts_programmatic_protocol():
    good = Protocol(path=str(__file__), name="Demo",
                    steps=[Step(id="s", kind="exec", argv=["echo"])])
    assert validate_protocol(good) == []
    bad = Protocol(path=str(__file__), name="", version="9.9", steps=[])
    errors = validate_protocol(bad)
    assert any("version" in e for e in errors)
    assert any("name" in e for e in errors)
    assert any("steps" in e for e in errors)
    assert validate_protocol("not a protocol")  # 不抛，返回错误


def test_parse_protocol_accepts_programmatic_dict_without_path(tmp_path):
    proto = parse_protocol(minimal())
    assert proto.path == "<memory>"
    assert proto.project_root == str(Path.cwd())


# ---------------------------------------------------------------- 发现
def _make_ws(root, *, src=False, install=False):
    root.mkdir(parents=True, exist_ok=True)
    if src:
        (root / "src").mkdir(exist_ok=True)
    if install:
        (root / "install").mkdir(exist_ok=True)
        (root / "install" / "setup.bash").write_text("# setup\n", encoding="utf-8")
    return root


def _proto_at(directory, workspace="."):
    data = minimal(workspace=workspace)
    return write_json(directory / PROTOCOL_FILENAME, data)


def test_is_workspace_root(tmp_path):
    assert is_workspace_root(_make_ws(tmp_path / "a", src=True)) is True
    assert is_workspace_root(_make_ws(tmp_path / "b", install=True)) is True
    assert is_workspace_root(_make_ws(tmp_path / "c")) is False
    f = tmp_path / "file_ws"
    f.mkdir()
    (f / "src").write_text("not a dir", encoding="utf-8")
    assert is_workspace_root(f) is False


def test_discover_root_protocol(tmp_path):
    ws = _make_ws(tmp_path / "ws", src=True)
    _proto_at(ws)
    result = discover_protocols(str(ws))
    assert result.path == str((ws / PROTOCOL_FILENAME).resolve())
    assert result.ws_root == str(ws.resolve())
    assert result.errors == []
    assert result.candidates[0] == str(ws / PROTOCOL_FILENAME)
    assert len(result.candidates) == len(set(result.candidates))


def test_discover_ancestor_protocol(tmp_path):
    proj = tmp_path / "proj"
    ws = _make_ws(proj / "jazzy", src=True)
    _proto_at(proj, workspace="jazzy")
    result = discover_protocols(str(ws))
    assert result.path == str((proj / PROTOCOL_FILENAME).resolve())
    assert result.errors == []
    assert result.candidates[:3] == [
        str(ws / PROTOCOL_FILENAME),
        str(proj / PROTOCOL_FILENAME),
        str(tmp_path / PROTOCOL_FILENAME),
    ]


def test_discover_child_workspace_protocol(tmp_path):
    outer = _make_ws(tmp_path / "outer", src=True)
    child = _make_ws(outer / "ws1", src=True)
    _proto_at(child, workspace=".")
    result = discover_protocols(str(outer))
    assert result.path == str((child / PROTOCOL_FILENAME).resolve())
    assert result.candidates == [
        str(outer / PROTOCOL_FILENAME),
        str(tmp_path / PROTOCOL_FILENAME),
        str(tmp_path.parent / PROTOCOL_FILENAME),
        str(child / PROTOCOL_FILENAME),
    ]
    # outer 作为子工作区祖先只出现一次
    assert result.candidates.count(str(outer / PROTOCOL_FILENAME)) == 1


def test_discover_subworkspace_ancestor_protocol(tmp_path):
    outer = _make_ws(tmp_path / "outer", src=True)
    sub = _make_ws(outer / "proj" / "jazzy", src=True)
    _proto_at(outer / "proj", workspace="jazzy")
    result = discover_protocols(str(outer))
    assert result.path == str((outer / "proj" / PROTOCOL_FILENAME).resolve())
    assert str(sub / PROTOCOL_FILENAME) in result.candidates
    assert str((outer / "proj" / PROTOCOL_FILENAME)) in result.candidates
    assert result.candidates.index(str(sub / PROTOCOL_FILENAME)) < result.candidates.index(
        str(outer / "proj" / PROTOCOL_FILENAME)
    )
    assert result.errors == []


def test_discover_rejects_unrelated_workspace(tmp_path):
    parent = tmp_path / "a"
    ws = _make_ws(parent / "b", src=True)
    _proto_at(parent, workspace=".")  # P = parent，不在 ws 内
    result = discover_protocols(str(ws))
    assert result.path is None
    assert any("不在当前工作区" in e for e in result.errors), result.errors
    assert any(str(parent / PROTOCOL_FILENAME) in e for e in result.errors)


def test_discover_bad_candidate_not_silent_and_continues(tmp_path):
    proj = tmp_path / "proj"
    ws = _make_ws(proj / "jazzy", src=True)
    (ws / PROTOCOL_FILENAME).write_text("{ bad json", encoding="utf-8")
    _proto_at(proj, workspace="jazzy")
    result = discover_protocols(str(ws))
    assert result.path == str((proj / PROTOCOL_FILENAME).resolve())
    assert any("JSON 语法错误" in e for e in result.errors)
    assert any(str(ws / PROTOCOL_FILENAME) in e for e in result.errors)


def test_discover_candidates_order_dedup(tmp_path):
    outer = _make_ws(tmp_path / "outer", src=True)
    _make_ws(outer / "a" / "jazzy", src=True)      # 第 2 层子工作区
    _make_ws(outer / "b", src=True)                # 第 1 层子工作区
    result = discover_protocols(str(outer))
    expected = [
        str(outer / PROTOCOL_FILENAME),
        str(tmp_path / PROTOCOL_FILENAME),
        str(tmp_path.parent / PROTOCOL_FILENAME),
        str(outer / "a" / "jazzy" / PROTOCOL_FILENAME),
        str(outer / "a" / PROTOCOL_FILENAME),
        str(outer / "b" / PROTOCOL_FILENAME),
    ]
    assert result.candidates == expected
    assert len(result.candidates) == len(set(result.candidates))


def test_discover_missing_workspace(tmp_path):
    result = discover_protocols(str(tmp_path / "nope"))
    assert result.path is None
    assert result.candidates == []
    assert result.errors and "不存在" in result.errors[0]


def test_load_for_workspace_no_protocol(tmp_path):
    ws = _make_ws(tmp_path / "ws", src=True)
    proto, problems = load_for_workspace(str(ws))
    assert proto is None
    assert any("未发现" in p and PROTOCOL_FILENAME in p for p in problems)


def test_load_for_workspace_bad_protocol_problems(tmp_path):
    ws = _make_ws(tmp_path / "ws", src=True)
    (ws / PROTOCOL_FILENAME).write_text("{ bad", encoding="utf-8")
    proto, problems = load_for_workspace(str(ws))
    assert proto is None
    assert any("JSON 语法错误" in p for p in problems)
    assert any("未能加载" in p for p in problems)


def test_load_for_workspace_returns_warnings(tmp_path):
    ws = _make_ws(tmp_path / "ws", src=True)
    data = minimal(steps=[{"id": "w", "kind": "write", "path": "/tmp/x.txt", "content": "x"}])
    write_json(ws / PROTOCOL_FILENAME, data)
    proto, problems = load_for_workspace(str(ws))
    assert proto is not None
    assert any("外部绝对路径" in p for p in problems)


def test_load_for_workspace_never_raises(tmp_path, monkeypatch):
    def boom(ws_root):
        raise RuntimeError("discovery exploded")

    monkeypatch.setattr(protocol_mod, "discover_protocols", boom)
    proto, problems = load_for_workspace(str(tmp_path))
    assert proto is None
    assert any("协议发现失败" in p and "discovery exploded" in p for p in problems)
    # 发现结果异常（返回 None）也不抛
    monkeypatch.setattr(protocol_mod, "discover_protocols", lambda ws_root: None)
    proto, problems = load_for_workspace(str(tmp_path))
    assert proto is None and any("协议加载失败" in p for p in problems)
    monkeypatch.undo()
    # 工作区路径不存在也不抛
    proto, problems = load_for_workspace(str(tmp_path / "nope"))
    assert proto is None and problems


def test_load_rejects_symlink_loop_and_nul_and_deep_json_as_protocol_error(tmp_path):
    """路径/JSON 极端输入必须转成 ProtocolError（不得让 RuntimeError/ValueError/RecursionError 逃出）。"""
    a = tmp_path / "a.json"
    b = tmp_path / "b.json"
    os.symlink(b, a)
    os.symlink(a, b)
    with pytest.raises(ProtocolError, match="无法解析协议路径"):
        load_protocol(a)

    with pytest.raises(ProtocolError, match="无法解析协议路径"):
        load_protocol(str(tmp_path / "fast_ros2_launch.json") + "\0bad")

    deep = tmp_path / "deep.json"
    deep.write_text("[" * 10000 + "]" * 10000, encoding="utf-8")
    with pytest.raises(ProtocolError, match="嵌套过深"):
        load_protocol(deep)
