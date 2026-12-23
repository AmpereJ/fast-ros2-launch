"""core.env 单测：环境快照合并、source 失败、超时、发行版探测。"""
import json
import os
import subprocess
from pathlib import Path

import pytest

from fast_ros2_launch.core.env import (
    detect_distro_setups,
    EnvSnapshotError,
    snapshot_env,
    workspace_setup_path,
)


def _write_setup(p: Path, body: str) -> Path:
    p.write_text(body + "\n", encoding="utf-8")
    return p


def test_snapshot_merges_increment(tmp_path: Path):
    setup = _write_setup(tmp_path / "setup.bash",
                         'export ROS_DISTRO=jazzy\nexport PATH="/tmp/extra:$PATH"\n')
    env = snapshot_env([str(setup)], base_env={**os.environ, "ROS_DISTRO": "humble"})
    # source 后值覆盖
    assert env["ROS_DISTRO"] == "jazzy"
    # PATH 有增量
    assert "/tmp/extra" in env["PATH"]
    # 原有环境保留
    if "HOME" in os.environ:
        assert env["HOME"] == os.environ["HOME"]


def test_snapshot_bad_source_raises(tmp_path: Path):
    setup = _write_setup(tmp_path / "setup.bash", "exit 1\n")
    with pytest.raises(EnvSnapshotError, match="source 失败|exit="):
        snapshot_env([str(setup)])


def test_snapshot_corrupt_output_raises(tmp_path: Path):
    # 用 fake python3（输出非 JSON）注入 PATH，dump 就会产生坏数据
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    (fake_bin / "python3").write_text('#!/bin/sh\necho "not a json at all"\n', encoding="utf-8")
    (fake_bin / "python3").chmod(0o755)
    # fake python3 追加到 PATH 前：dump python 执行到 fake，输出非 JSON
    setup = _write_setup(tmp_path / "setup.bash", f'export PATH="{fake_bin}:$PATH"\n')
    with pytest.raises(EnvSnapshotError, match="非 JSON"):
        snapshot_env([str(setup)])


def test_snapshot_empty_setup_raises():
    with pytest.raises(EnvSnapshotError, match="没有可用"):
        snapshot_env([])


def test_snapshot_timeout(tmp_path: Path):
    setup = _write_setup(tmp_path / "setup.bash", "sleep 60\n")
    with pytest.raises(EnvSnapshotError, match="超时"):
        snapshot_env([str(setup)], timeout=0.5)


def test_workspace_setup_path(tmp_path: Path):
    assert workspace_setup_path(tmp_path) is None
    install = tmp_path / "install"
    install.mkdir()
    (install / "setup.bash").touch()
    assert workspace_setup_path(tmp_path) == str(install / "setup.bash")


def test_detect_distro_setups_returns_strings():
    setups = detect_distro_setups()
    assert isinstance(setups, list)
    for s in setups:
        assert s.endswith("setup.bash") and s.startswith("/opt/ros/")

def test_detect_distro_prefers_env(monkeypatch, tmp_path):
    """约定：优先 ROS_DISTRO 指定的发行版（不能把多个 distro 全叠加 source）。"""
    import fast_ros2_launch.core.env as envmod
    fake = tmp_path / "optros" / "jazzy"
    fake.mkdir(parents=True)
    (fake / "setup.bash").write_text("export ROS_DISTRO=jazzy\n", encoding="utf-8")
    old = tmp_path / "optros" / "humble"
    old.mkdir(parents=True)
    (old / "setup.bash").write_text("export ROS_DISTRO=humble\n", encoding="utf-8")
    monkeypatch.setattr(envmod, "_OPT_ROS", str(tmp_path / "optros"))
    monkeypatch.setenv("ROS_DISTRO", "humble")
    assert envmod.detect_distro_setups() == [str(old / "setup.bash")]
    monkeypatch.delenv("ROS_DISTRO")
    assert envmod.detect_distro_setups() == [str(fake / "setup.bash")]  # 字典序最新
