"""core.launch_cmd：ros2 launch/run 命令构造（纯函数，不启子进程）。"""
import pytest

from fast_ros2_launch.core.launch_cmd import (
    args_to_argv, build_launch_argv, build_run_argv, launch_label,
)


def test_args_to_argv_order_and_empty_value():
    assert args_to_argv([("a", "1"), ("b", "")]) == ["a:=1", "b:="]


def test_launch_src_uses_absolute_path(tmp_path):
    f = tmp_path / "sim.launch.py"
    f.write_text("# x")
    argv = build_launch_argv(
        pkg="demo", launch_path=str(f), relpath="launch/sim.launch.py",
        source="src", args=[("gui", "false")],
    )
    assert argv[0:2] == ["ros2", "launch"]
    assert argv[2] == str(f.resolve())
    assert argv[3] == "gui:=false"


def test_launch_installed_uses_absolute_path():
    """回归（exp-0011）：installed 也用绝对路径；ROS2 CLI 的 relpath 基准是
    share/<pkg>/launch，扫描得到的 launch/sim.launch.py 直接传会多拼一层。"""
    argv = build_launch_argv(
        pkg="demo", launch_path="/x/sim.launch.py",
        relpath="launch/sim.launch.py", source="inst", args=[],
    )
    assert argv == ["ros2", "launch", "/x/sim.launch.py"]


def test_run_argv():
    assert build_run_argv(pkg="demo", executable="talker") == ["ros2", "run", "demo", "talker"]
    assert build_run_argv(pkg="demo", executable="talker", args=[("rate", "5")])[-1] == "rate:=5"


def test_label():
    assert launch_label("demo", "launch/sim.launch.py") == "demo::launch/sim.launch.py"


@pytest.mark.parametrize("kwargs", [
    dict(pkg="", launch_path="/x", relpath="r", source="src"),
    dict(pkg="d", launch_path="", relpath="r", source="src"),
])
def test_launch_argv_rejects_incomplete(kwargs):
    with pytest.raises(ValueError):
        build_launch_argv(**kwargs)


def test_run_argv_rejects_incomplete():
    with pytest.raises(ValueError):
        build_run_argv(pkg="", executable="x")
    with pytest.raises(ValueError):
        build_run_argv(pkg="d", executable="")


def test_run_argv_uses_ros_args():
    """回归（M15）：ros2 run 的节点参数必须写成 --ros-args -p key:=value。"""
    from fast_ros2_launch.core.launch_cmd import build_run_argv
    argv = build_run_argv(pkg="demo", executable="talker", args=[("use_sim_time", "true")])
    assert argv == ["ros2", "run", "demo", "talker", "--ros-args", "-p", "use_sim_time:=true"]
    assert build_run_argv(pkg="demo", executable="talker") == ["ros2", "run", "demo", "talker"]
