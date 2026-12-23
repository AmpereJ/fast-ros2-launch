"""core.planner：setup_paths / Planner / Ros2PkgResolver（纯逻辑 + 假 ros2 脚本）。"""
import os
import time

import pytest

import fast_ros2_launch.core.planner as planner_mod
from fast_ros2_launch.core.planner import (
    PlanError,
    Planner,
    Ros2PkgResolver,
    StepPlan,
    setup_paths,
)
from fast_ros2_launch.core.protocol import (
    PROTOCOL_FILENAME,
    PROTOCOL_ID,
    Protocol,
    ReadySpec,
    Step,
    parse_protocol,
)

RUN_STEP = {"id": "s1", "kind": "run", "package": "demo", "executable": "talker"}
STAGE_VAR = [{"name": "stage", "type": "int", "default": 4}]


def make_proto(tmp_path, *, environment=None, variables=None, steps=None, name="Demo",
               workspace="."):
    data = {
        "protocol": PROTOCOL_ID,
        "version": "1.0",
        "name": name,
        "workspace": workspace,
        "steps": steps if steps is not None else [dict(RUN_STEP)],
    }
    if environment is not None:
        data["environment"] = environment
    if variables is not None:
        data["variables"] = variables
    return parse_protocol(data, path=str(tmp_path / PROTOCOL_FILENAME))


def direct_proto(tmp_path, steps, *, name="Demo", workspace="."):
    return Protocol(
        path=str(tmp_path / PROTOCOL_FILENAME),
        name=name,
        workspace=workspace,
        steps=list(steps),
    )


def make_planner(proto, *, values=None, snapshot_env=None, pkg_prefix=None,
                 run_id="frl-test"):
    return Planner(
        protocol=proto,
        values=values or {},
        run_id=run_id,
        snapshot_env=snapshot_env or {},
        project_root=proto.project_root,
        workspace_root=proto.workspace_root,
        pkg_prefix=pkg_prefix,
    )


# ---------------------------------------------------------------- setup_paths
def test_setup_paths_explicit_empty(tmp_path):
    proto = make_proto(tmp_path, environment={"setups": [], "vars": {}})
    assert setup_paths(proto, {}, run_id="frl-test") == []


def test_setup_paths_renders_env_and_relative(tmp_path, monkeypatch):
    distro = tmp_path / "distro.sh"
    distro.write_text("# distro\n", encoding="utf-8")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "setup_x.bash").write_text("# ws\n", encoding="utf-8")
    (tmp_path / "local.sh").write_text("# local\n", encoding="utf-8")
    monkeypatch.setenv("FRL_TEST_SETUP", str(distro))
    proto = make_proto(
        tmp_path,
        environment={"setups": [
            "${env:FRL_TEST_SETUP}",
            "scripts/setup_${suffix}.bash",
            "${project_root}/local.sh",
        ]},
        variables=[{"name": "suffix", "type": "string", "default": "x"}],
    )
    got = setup_paths(proto, {"suffix": "x"}, run_id="frl-test")
    assert got == [
        str(distro.resolve()),
        str((scripts / "setup_x.bash").resolve()),
        str((tmp_path / "local.sh").resolve()),
    ]


def test_setup_paths_missing_file_raises(tmp_path):
    proto = make_proto(tmp_path, environment={"setups": ["scripts/nope.bash"]})
    with pytest.raises(PlanError) as ei:
        setup_paths(proto, {}, run_id="frl-test")
    msg = str(ei.value)
    assert "environment.setups[0]" in msg
    assert "setup 脚本不存在" in msg
    assert "nope.bash" in msg


def test_setup_paths_missing_env_raises(tmp_path, monkeypatch):
    monkeypatch.delenv("FRL_TEST_UNSET", raising=False)
    proto = make_proto(tmp_path, environment={"setups": ["${env:FRL_TEST_UNSET}/setup.bash"]})
    with pytest.raises(PlanError) as ei:
        setup_paths(proto, {}, run_id="frl-test")
    assert "环境变量未设置" in str(ei.value)
    assert "environment.setups[0]" in str(ei.value)


def test_setup_paths_fallback_none_uses_distro_and_workspace(tmp_path, monkeypatch):
    proto = make_proto(tmp_path)  # environment 缺省 → setups None
    assert proto.environment.setups is None
    seen = []

    monkeypatch.setattr(planner_mod, "detect_distro_setups", lambda: ["/opt/ros/jazzy/setup.bash"])

    def fake_ws_setup(ws_root):
        seen.append(ws_root)
        return "/ws/install/setup.bash"

    monkeypatch.setattr(planner_mod, "workspace_setup_path", fake_ws_setup)
    got = setup_paths(proto, {}, run_id="frl-test")
    assert got == ["/opt/ros/jazzy/setup.bash", "/ws/install/setup.bash"]
    assert seen == [proto.workspace_root]


def test_setup_paths_fallback_nothing_raises(tmp_path, monkeypatch):
    proto = make_proto(tmp_path)
    monkeypatch.setattr(planner_mod, "detect_distro_setups", lambda: [])
    monkeypatch.setattr(planner_mod, "workspace_setup_path", lambda ws_root: None)
    with pytest.raises(PlanError) as ei:
        setup_paths(proto, {}, run_id="frl-test")
    assert "未找到可用的 setup 脚本" in str(ei.value)


def test_setup_paths_rejects_pkg_tokens(tmp_path):
    proto = make_proto(tmp_path, environment={"setups": ["${pkg_share:demo}/setup.bash"]})
    with pytest.raises(PlanError, match="未提供包解析器"):
        setup_paths(proto, {}, run_id="frl-test")


# ---------------------------------------------------------------- env_overrides
def test_env_overrides_uses_snapshot_env_and_pkg_resolver(tmp_path, monkeypatch):
    monkeypatch.setenv("SNAP", "from-app")
    proto = make_proto(
        tmp_path,
        environment={"setups": [], "vars": {
            "A": "${stage}", "B": "${env:SNAP}", "C": "${pkg_share:demo}/cfg.yaml",
            "D": "${run_id}", "E": "${pkg_prefix:demo}",
        }},
        variables=[{"name": "stage", "type": "int", "default": 4}],
    )
    planner = make_planner(proto, values={"stage": "4"}, snapshot_env={"SNAP": "from-snapshot"},
                           pkg_prefix=lambda pkg: f"/ws/install/{pkg}")
    assert planner.env_overrides() == {
        "A": "4",
        "B": "from-snapshot",
        "C": "/ws/install/demo/share/demo/cfg.yaml",
        "D": "frl-test",
        "E": "/ws/install/demo",
    }


def test_env_overrides_env_only_from_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("ONLY_APP", "app")
    proto = make_proto(tmp_path, environment={"vars": {"X": "${env:ONLY_APP}"}})
    planner = make_planner(proto, snapshot_env={})
    with pytest.raises(PlanError) as ei:
        planner.env_overrides()
    msg = str(ei.value)
    assert "环境变量未设置" in msg
    assert "environment.vars.X" in msg


def test_env_overrides_pkg_without_resolver(tmp_path):
    proto = make_proto(tmp_path, environment={"vars": {"X": "${pkg_share:demo}"}})
    with pytest.raises(PlanError, match="未提供包解析器"):
        make_planner(proto).env_overrides()


# ---------------------------------------------------------------- exec
def test_plan_exec_renders_argv_and_label(tmp_path):
    proto = make_proto(
        tmp_path,
        variables=[{"name": "stage", "type": "int", "default": 4}],
        steps=[{"id": "gz", "name": "Gazebo", "kind": "exec",
                "argv": ["gz", "sim", "-s", "stage${stage}", 3], "settle_seconds": 6}],
    )
    plan = make_planner(proto, values={"stage": "4"}).plan(proto.step("gz"))
    assert isinstance(plan, StepPlan)
    assert plan.argv == ["gz", "sim", "-s", "stage4", "3"]
    assert plan.cwd == str(tmp_path.resolve())
    assert plan.env == {}
    assert plan.label == "Demo::gz"
    assert plan.write is None and plan.ready is None
    assert plan.name == "Gazebo"
    assert plan.step is proto.step("gz")


def test_plan_exec_programmatic_scalars_stringified(tmp_path):
    proto = direct_proto(tmp_path, [Step(id="e", kind="exec", argv=["echo", 3, True, 2.5])])
    plan = make_planner(proto).plan(proto.steps[0])
    assert plan.argv == ["echo", "3", "true", "2.5"]


def test_plan_exec_missing_argv(tmp_path):
    proto = direct_proto(tmp_path, [Step(id="e", kind="exec")])
    with pytest.raises(PlanError, match="需要非空 argv"):
        make_planner(proto).plan(proto.steps[0])


# ---------------------------------------------------------------- run
def test_plan_run_positional_before_ros_args(tmp_path):
    proto = make_proto(
        tmp_path,
        environment={"vars": {}},
        variables=[{"name": "stage", "type": "int", "default": 4}],
        steps=[{"id": "bridge", "kind": "run", "package": "ros_gz_bridge",
                "executable": "parameter_bridge",
                "args": ["/world/default/set_pose@ros_gz_interfaces/srv/SetEntityPose", "${stage}"],
                "ros_args": {"use_sim_time": True,
                             "config_file": "${pkg_share:demo}/config/bridge.yaml"}}],
    )
    planner = make_planner(proto, values={"stage": "4"},
                           pkg_prefix=lambda pkg: f"/ws/install/{pkg}")
    plan = planner.plan(proto.step("bridge"))
    assert plan.argv == [
        "ros2", "run", "ros_gz_bridge", "parameter_bridge",
        "/world/default/set_pose@ros_gz_interfaces/srv/SetEntityPose", "4",
        "--ros-args", "-p", "use_sim_time:=true",
        "-p", "config_file:=/ws/install/demo/share/demo/config/bridge.yaml",
    ]
    assert plan.label == "ros_gz_bridge::parameter_bridge"


def test_plan_run_without_ros_args(tmp_path):
    proto = make_proto(tmp_path, steps=[{"id": "train", "kind": "run", "package": "p",
                                         "executable": "train_agent", "args": ["ddpg"]}])
    plan = make_planner(proto).plan(proto.step("train"))
    assert plan.argv == ["ros2", "run", "p", "train_agent", "ddpg"]
    assert "--ros-args" not in plan.argv


def test_plan_run_positional_only_no_ros_args(tmp_path):
    proto = make_proto(tmp_path, steps=[{"id": "r", "kind": "run", "package": "p",
                                         "executable": "x", "args": ["a", "b"]}])
    assert make_planner(proto).plan(proto.step("r")).argv == ["ros2", "run", "p", "x", "a", "b"]


def test_plan_run_json_scalars_stringified(tmp_path):
    proto = direct_proto(tmp_path, [Step(id="r", kind="run", package="p", executable="x",
                                         args=["ddpg", 1, 2.5, False],
                                         ros_args={"n": 3, "flag": True})])
    plan = make_planner(proto).plan(proto.steps[0])
    assert plan.argv == ["ros2", "run", "p", "x", "ddpg", "1", "2.5", "false",
                         "--ros-args", "-p", "n:=3", "-p", "flag:=true"]


def test_plan_run_missing_required_fields(tmp_path):
    proto = direct_proto(tmp_path, [Step(id="r", kind="run")])
    with pytest.raises(PlanError, match="需要 package"):
        make_planner(proto).plan(proto.steps[0])
    proto = direct_proto(tmp_path, [Step(id="r", kind="run", package="p")])
    with pytest.raises(PlanError, match="需要 executable"):
        make_planner(proto).plan(proto.steps[0])


# ---------------------------------------------------------------- launch
def make_launch_tree(tmp_path, *, workspace="ws", pkg="demo", rel="launch/sim.launch.py",
                     installed=True, src=True, merged=False):
    ws = tmp_path / workspace
    inst = ws / "install" / pkg / "share" / pkg / rel
    inst_merged = ws / "install" / "share" / pkg / rel
    src_file = ws / "src" / pkg / rel
    pkg_dir = ws / "src" / pkg
    if installed:
        inst.parent.mkdir(parents=True, exist_ok=True)
        inst.write_text("# inst\n", encoding="utf-8")
    if merged:
        inst_merged.parent.mkdir(parents=True, exist_ok=True)
        inst_merged.write_text("# merged\n", encoding="utf-8")
    if src:
        (pkg_dir / "launch").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "package.xml").write_text(
            f'<?xml version="1.0"?><package><name>{pkg}</name></package>', encoding="utf-8"
        )
        src_file.parent.mkdir(parents=True, exist_ok=True)
        src_file.write_text("# src\n", encoding="utf-8")
    return ws, inst, inst_merged, src_file


def launch_step(**over):
    base = {"id": "l", "kind": "launch", "package": "demo",
            "launch_file": "launch/sim.launch.py",
            "args": {"stage": "${stage}", "use_sim_time": True}}
    base.update(over)
    return base


def test_plan_launch_prefer_inst(tmp_path):
    ws, inst, _merged, _src = make_launch_tree(tmp_path)
    proto = make_proto(
        tmp_path,
        workspace="ws",
        variables=[{"name": "stage", "type": "int", "default": 4}],
        steps=[launch_step(prefer="inst")],
    )
    plan = make_planner(proto, values={"stage": "4"}).plan(proto.step("l"))
    assert plan.argv == ["ros2", "launch", str(inst.resolve()),
                         "stage:=4", "use_sim_time:=true"]
    assert plan.label == "demo::launch/sim.launch.py"


def test_plan_launch_prefer_src(tmp_path):
    ws, inst, _merged, src = make_launch_tree(tmp_path)
    proto = make_proto(
        tmp_path,
        workspace="ws",
        variables=[{"name": "stage", "type": "int", "default": 4}],
        steps=[launch_step(prefer="src")],
    )
    plan = make_planner(proto, values={"stage": "4"}).plan(proto.step("l"))
    assert plan.argv == ["ros2", "launch", str(src.resolve()), "stage:=4", "use_sim_time:=true"]
    assert plan.label == "demo::launch/sim.launch.py"


def test_plan_launch_prefer_falls_back_to_existing(tmp_path):
    ws, inst, _merged, src = make_launch_tree(tmp_path, src=False)
    proto = make_proto(tmp_path, workspace="ws", variables=STAGE_VAR,
                       steps=[launch_step(prefer="src")])
    plan = make_planner(proto, values={"stage": "4"}).plan(proto.step("l"))
    assert plan.argv[:3] == ["ros2", "launch", str(inst.resolve())]

    tmp2 = tmp_path / "case2"
    ws2, _inst2, _merged2, src2 = make_launch_tree(tmp2, installed=False)
    proto2 = make_proto(tmp2, workspace="ws", variables=STAGE_VAR,
                        steps=[launch_step(prefer="inst")])
    plan2 = make_planner(proto2, values={"stage": "4"}).plan(proto2.step("l"))
    assert plan2.argv[:3] == ["ros2", "launch", str(src2.resolve())]


def test_plan_launch_merged_install_layout(tmp_path):
    _ws, _inst, _merged, _src = make_launch_tree(
        tmp_path, installed=False, src=False, merged=True
    )
    proto = make_proto(tmp_path, workspace="ws", variables=STAGE_VAR, steps=[launch_step()])
    plan = make_planner(proto, values={"stage": "4"}).plan(proto.step("l"))
    assert plan.argv[:3] == ["ros2", "launch", str(_merged.resolve())]


def test_plan_launch_src_package_search_depth_and_name(tmp_path):
    ws = tmp_path / "ws"
    # 深度 3（group/demo/package.xml）可找到
    pkg = ws / "src" / "group" / "demo"
    (pkg / "launch").mkdir(parents=True)
    (pkg / "package.xml").write_text("<package><name>demo</name></package>", encoding="utf-8")
    (pkg / "launch" / "sim.launch.py").write_text("# x", encoding="utf-8")
    proto = make_proto(tmp_path, workspace="ws", variables=STAGE_VAR,
                       steps=[launch_step(prefer="src")])
    plan = make_planner(proto, values={"stage": "4"}).plan(proto.step("l"))
    assert plan.argv[2] == str((pkg / "launch" / "sim.launch.py").resolve())

    # 深度 4 不找；package.xml 名字不匹配也不找
    tmp2 = tmp_path / "deep"
    ws2 = tmp2 / "ws"
    deep = ws2 / "src" / "a" / "b" / "demo"
    (deep / "launch").mkdir(parents=True)
    (deep / "package.xml").write_text("<package><name>demo</name></package>", encoding="utf-8")
    (deep / "launch" / "sim.launch.py").write_text("# x", encoding="utf-8")
    wrong = ws2 / "src" / "demo"
    (wrong / "launch").mkdir(parents=True)
    (wrong / "package.xml").write_text("<package><name>other</name></package>", encoding="utf-8")
    (wrong / "launch" / "sim.launch.py").write_text("# x", encoding="utf-8")
    proto2 = make_proto(tmp2, workspace="ws", variables=STAGE_VAR,
                        steps=[launch_step(prefer="src")])
    with pytest.raises(PlanError) as ei:
        make_planner(proto2, values={"stage": "4"}).plan(proto2.step("l"))
    assert "找不到 launch 文件" in str(ei.value)


def test_plan_launch_missing_lists_checked_paths(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir(parents=True)
    proto = make_proto(tmp_path, workspace="ws", variables=STAGE_VAR,
                       steps=[launch_step(launch_file="launch/x.launch.py")])
    with pytest.raises(PlanError) as ei:
        make_planner(proto, values={"stage": "4"}).plan(proto.step("l"))
    msg = str(ei.value)
    assert "找不到 launch 文件 launch/x.launch.py（包 demo）" in msg
    assert str(ws / "install" / "demo" / "share" / "demo" / "launch" / "x.launch.py") in msg
    assert str(ws / "install" / "share" / "demo" / "launch" / "x.launch.py") in msg
    assert str(ws / "src") in msg and "package.xml name == demo" in msg


def test_plan_launch_path_mode(tmp_path):
    launch = tmp_path / "launches" / "sim.launch.py"
    launch.parent.mkdir()
    launch.write_text("# x", encoding="utf-8")
    proto = make_proto(
        tmp_path,
        environment={"vars": {}},
        variables=[{"name": "name", "type": "string", "default": "sim"}],
        steps=[{"id": "l", "kind": "launch", "package": "demo",
                "path": "launches/${name}.launch.py", "args": {"a": 1, "b": True}}],
    )
    plan = make_planner(proto, values={"name": "sim"}).plan(proto.step("l"))
    assert plan.argv == ["ros2", "launch", str(launch.resolve()), "a:=1", "b:=true"]
    assert plan.label == "demo::launches/sim.launch.py"


def test_plan_launch_path_mode_missing_file(tmp_path):
    proto = make_proto(tmp_path, steps=[{"id": "l", "kind": "launch", "package": "demo",
                                         "path": "nope.launch.py"}])
    with pytest.raises(PlanError, match="文件不存在"):
        make_planner(proto).plan(proto.step("l"))


def test_plan_launch_requires_package_and_one_target(tmp_path):
    proto = direct_proto(tmp_path, [Step(id="l", kind="launch", launch_file="launch/x.py")])
    with pytest.raises(PlanError, match="需要 package"):
        make_planner(proto).plan(proto.steps[0])
    proto = direct_proto(tmp_path, [Step(id="l", kind="launch", package="demo")])
    with pytest.raises(PlanError, match="launch_file 或 path"):
        make_planner(proto).plan(proto.steps[0])


# ---------------------------------------------------------------- write
def test_plan_write_relative_and_content(tmp_path):
    (tmp_path / "artifacts").mkdir()
    proto = make_proto(
        tmp_path,
        environment={"vars": {}},
        variables=[{"name": "stage", "type": "int", "default": 4}],
        steps=[{"id": "w", "name": "写 stage", "kind": "write",
                "path": "artifacts/stage.txt", "content": "${stage}\n"}],
    )
    plan = make_planner(proto, values={"stage": "4"}).plan(proto.step("w"))
    assert plan.argv is None
    assert plan.write == (str((tmp_path / "artifacts" / "stage.txt").resolve()), "4\n")
    assert plan.label == ""
    assert plan.ready is None
    assert plan.name == "写 stage"
    assert plan.cwd == str(tmp_path.resolve())
    # planner 不写盘
    assert not (tmp_path / "artifacts" / "stage.txt").exists()


def test_plan_write_missing_parent(tmp_path):
    proto = make_proto(tmp_path, steps=[{"id": "w", "kind": "write",
                                         "path": "nope/out.txt", "content": "x"}])
    with pytest.raises(PlanError) as ei:
        make_planner(proto).plan(proto.step("w"))
    assert "父目录不存在" in str(ei.value)
    assert "steps[w].path" in str(ei.value)


def test_plan_write_relative_escape_rejected_at_plan_time(tmp_path):
    proto = direct_proto(tmp_path, [Step(id="w", kind="write", path="../out.txt", content="x")])
    with pytest.raises(PlanError) as ei:
        make_planner(proto).plan(proto.steps[0])
    assert "逃出 project_root" in str(ei.value)


def test_plan_write_absolute_outside_allowed(tmp_path):
    proto = make_proto(tmp_path, steps=[{"id": "w", "kind": "write",
                                         "path": "/tmp/frl_planner_test_out.txt", "content": "x"}])
    plan = make_planner(proto).plan(proto.step("w"))
    assert plan.write == ("/tmp/frl_planner_test_out.txt", "x")


def test_plan_write_absolute_via_workspace_root(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    proto = make_proto(tmp_path, workspace="ws",
                       steps=[{"id": "w", "kind": "write", "path": "${workspace_root}/out.txt",
                               "content": "${env:X:-d}"}])
    plan = make_planner(proto, snapshot_env={}).plan(proto.step("w"))
    assert plan.write == (str((ws / "out.txt").resolve()), "d")


def test_plan_write_target_is_directory(tmp_path):
    (tmp_path / "dir").mkdir()
    proto = make_proto(tmp_path, steps=[{"id": "w", "kind": "write",
                                         "path": "dir", "content": "x"}])
    with pytest.raises(PlanError, match="目标路径是目录"):
        make_planner(proto).plan(proto.step("w"))


# ---------------------------------------------------------------- cwd / env / ready
def test_plan_cwd_default_relative_absolute_and_missing(tmp_path):
    sub = tmp_path / "sub"
    sub.mkdir()
    proto = make_proto(tmp_path, steps=[{"id": "e", "kind": "exec", "argv": ["x"]}])
    planner = make_planner(proto)
    assert planner.plan(proto.step("e")).cwd == str(tmp_path.resolve())

    step = Step(id="e", kind="exec", argv=["x"], cwd="sub")
    assert planner.plan(step).cwd == str(sub.resolve())

    step = Step(id="e", kind="exec", argv=["x"], cwd=str(sub))
    assert planner.plan(step).cwd == str(sub.resolve())

    step = Step(id="e", kind="exec", argv=["x"], cwd="missing")
    with pytest.raises(PlanError, match="工作目录不存在"):
        planner.plan(step)


def test_plan_cwd_template_uses_snapshot_env(tmp_path):
    sub = tmp_path / "snap-dir"
    sub.mkdir()
    proto = make_proto(tmp_path)
    step = Step(id="e", kind="exec", argv=["x"], cwd="${env:CWD_DIR}")
    plan = make_planner(proto, snapshot_env={"CWD_DIR": str(sub)}).plan(step)
    assert plan.cwd == str(sub.resolve())


def test_plan_env_step_renders_with_snapshot_and_pkg(tmp_path, monkeypatch):
    monkeypatch.setenv("VAR", "app")
    proto = make_proto(
        tmp_path,
        variables=[{"name": "stage", "type": "int", "default": 4}],
        steps=[{"id": "e", "kind": "exec", "argv": ["x"],
                "env": {"A": "${stage}", "B": "${env:VAR}",
                        "C": "${pkg_share:demo}/cfg"}}],
    )
    planner = make_planner(proto, values={"stage": "4"}, snapshot_env={"VAR": "snapshot"},
                           pkg_prefix=lambda pkg: f"/ws/install/{pkg}")
    plan = planner.plan(proto.step("e"))
    assert plan.env == {
        "A": "4",
        "B": "snapshot",
        "C": "/ws/install/demo/share/demo/cfg",
    }


def test_plan_ready_name_rendered_and_preserved(tmp_path):
    ready = ReadySpec(kind="topic", name="${env:TOPIC}", timeout_seconds=12.5,
                      interval_seconds=2.0, extra={"x-r": 1})
    proto = make_proto(tmp_path)
    step = Step(id="e", kind="exec", argv=["x"], ready=ready)
    plan = make_planner(proto, snapshot_env={"TOPIC": "/clock"}).plan(step)
    assert plan.ready is not None
    assert plan.ready.name == "/clock"
    assert plan.ready.kind == "topic"
    assert plan.ready.timeout_seconds == 12.5
    assert plan.ready.interval_seconds == 2.0
    assert plan.ready.extra == {"x-r": 1}
    assert ready.name == "${env:TOPIC}"  # 原对象不被修改
    assert plan.ready is not ready


def test_plan_ready_none_for_write(tmp_path):
    proto = make_proto(tmp_path, steps=[{"id": "w", "kind": "write", "path": "out.txt",
                                         "content": "x",
                                         "ready": {"kind": "topic", "name": "/x"}}])
    assert make_planner(proto).plan(proto.step("w")).ready is None


# ---------------------------------------------------------------- pkg_share / pkg_prefix
def test_plan_pkg_share_success(tmp_path):
    proto = make_proto(tmp_path, steps=[{"id": "e", "kind": "exec",
                                         "argv": ["${pkg_share:demo}/worlds/w.sdf", "${pkg_prefix:demo}"]}])
    planner = make_planner(proto, pkg_prefix=lambda pkg: f"/ws/install/{pkg}")
    plan = planner.plan(proto.step("e"))
    assert plan.argv == ["/ws/install/demo/share/demo/worlds/w.sdf", "/ws/install/demo"]


def test_plan_pkg_share_failure_is_plan_error(tmp_path):
    def boom(pkg):
        raise PlanError(f"解析包 {pkg} 失败：No such package")

    proto = make_proto(tmp_path, steps=[{"id": "e", "kind": "exec",
                                         "argv": ["${pkg_share:demo}/x"]}])
    with pytest.raises(PlanError) as ei:
        make_planner(proto, pkg_prefix=boom).plan(proto.step("e"))
    msg = str(ei.value)
    assert "steps[e].argv[0]" in msg
    assert "demo" in msg and "No such package" in msg


def test_plan_pkg_share_without_resolver(tmp_path):
    proto = make_proto(tmp_path, steps=[{"id": "e", "kind": "exec",
                                         "argv": ["${pkg_prefix:demo}"]}])
    with pytest.raises(PlanError, match="未提供包解析器"):
        make_planner(proto).plan(proto.step("e"))


def test_plan_unknown_kind(tmp_path):
    proto = direct_proto(tmp_path, [Step(id="x", kind="wat")])
    with pytest.raises(PlanError, match="未知步骤 kind"):
        make_planner(proto).plan(proto.steps[0])


# ---------------------------------------------------------------- Ros2PkgResolver
def install_fake_ros2(tmp_path, body):
    bindir = tmp_path / "fakebin"
    bindir.mkdir(exist_ok=True)
    exe = bindir / "ros2"
    exe.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    exe.chmod(0o755)
    return bindir


FAKE_ROS2_BODY = """
if [ "$1" = "pkg" ] && [ "$2" = "prefix" ]; then
  echo x >> "$COUNT_FILE"
  case "$3" in
    demo) printf '%s\\n' "${SNAP_MARK}/install/demo"; exit 0 ;;
    slow) sleep 5; exit 0 ;;
    *) echo "Package not found: $3" >&2; exit 1 ;;
  esac
fi
echo "unexpected args" >&2
exit 2
"""


def fake_env(tmp_path):
    bindir = install_fake_ros2(tmp_path, FAKE_ROS2_BODY)
    counter = tmp_path / "count.txt"
    env = {
        "PATH": f"{bindir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "SNAP_MARK": "snap",
        "COUNT_FILE": str(counter),
    }
    return env, counter


def test_pkg_resolver_uses_snapshot_env_and_caches(tmp_path, monkeypatch):
    monkeypatch.setenv("SNAP_MARK", "app")
    env, counter = fake_env(tmp_path)
    resolver = Ros2PkgResolver(env)
    assert resolver("demo") == "snap/install/demo"
    assert resolver("demo") == "snap/install/demo"
    assert counter.read_text(encoding="utf-8").count("x") == 1  # 第二次命中缓存


def test_pkg_resolver_failure_names_package_and_stderr(tmp_path):
    env, _counter = fake_env(tmp_path)
    resolver = Ros2PkgResolver(env)
    with pytest.raises(PlanError) as ei:
        resolver("nope")
    msg = str(ei.value)
    assert "nope" in msg
    assert "Package not found: nope" in msg
    assert "退出码 1" in msg


def test_pkg_resolver_timeout_kills_group(tmp_path):
    env, _counter = fake_env(tmp_path)
    resolver = Ros2PkgResolver(env, timeout=0.3)
    started = time.monotonic()
    with pytest.raises(PlanError) as ei:
        resolver("slow")
    elapsed = time.monotonic() - started
    assert "slow" in str(ei.value) and "超时" in str(ei.value)
    assert elapsed < 3.0


def test_pkg_resolver_missing_ros2_binary(tmp_path):
    empty = tmp_path / "emptybin"
    empty.mkdir()
    resolver = Ros2PkgResolver({"PATH": str(empty)})
    with pytest.raises(PlanError) as ei:
        resolver("demo")
    assert "demo" in str(ei.value)
    assert "无法执行 ros2" in str(ei.value)


def test_pkg_resolver_rejects_empty_package(tmp_path):
    env, _counter = fake_env(tmp_path)
    with pytest.raises(PlanError, match="包名不能为空"):
        Ros2PkgResolver(env)("")
