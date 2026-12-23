"""core.workspace_registry：工作区列表持久化 + 显示名去重（纯逻辑）。"""
import json
from pathlib import Path

from fast_ros2_launch.core.workspace_registry import (
    display_labels, load_workspaces, save_workspaces,
)


def test_save_then_load_roundtrip(tmp_path: Path):
    f = tmp_path / "cfg" / "workspaces.json"
    ws = ["/a/b", "/c/d"]
    save_workspaces(f, ws)
    assert load_workspaces(f) == ws


def test_load_missing_or_corrupt_returns_empty(tmp_path: Path):
    assert load_workspaces(tmp_path / "nope.json") == []
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert load_workspaces(bad) == []
    bad.write_text(json.dumps({"workspaces": [1, None, "/ok", ""]}), encoding="utf-8")
    assert load_workspaces(bad) == ["/ok"], "只保留非空字符串"


def test_labels_unique_short_name():
    labels = display_labels(["/home/u/阿克曼小车"])
    assert labels["/home/u/阿克曼小车"] == "阿克曼小车"


def test_labels_dedupe_same_basename():
    labels = display_labels(["/r/ddpg_drlnav/jazzy", "/r/dqn_drlnav/jazzy"])
    assert labels["/r/ddpg_drlnav/jazzy"] == "ddpg_drlnav/jazzy"
    assert labels["/r/dqn_drlnav/jazzy"] == "dqn_drlnav/jazzy"
    assert len(set(labels.values())) == 2


def test_labels_triple_conflict_falls_back_to_tilde():
    paths = ["/r/a/x/jazzy", "/r/b/x/jazzy", "/r/c/y/jazzy"]
    labels = display_labels(paths)
    assert len(set(labels.values())) == 3, f"显示名必须互不相同，实际={labels}"
