"""core.discovery 单测：父目录下自动发现多个 colcon 工作区根。"""
from pathlib import Path

from fast_ros2_launch.core.discovery import discover_workspaces, is_workspace_root


def _mk_ws(parent: Path, name: str, *, built: bool = True, nested: str = "") -> Path:
    ws = parent / nested / name if nested else parent / name
    (ws / "src" / "pkg").mkdir(parents=True, exist_ok=True)
    (ws / "src" / "pkg" / "package.xml").write_text("<package><name>pkg</name></package>")
    if built:
        (ws / "install").mkdir(parents=True, exist_ok=True)
        (ws / "install" / "setup.bash").touch()
    return ws


def test_discovers_multiple_under_parent(tmp_path: Path):
    a = _mk_ws(tmp_path, "ws_a")
    b = _mk_ws(tmp_path, "ws_b", nested="group")
    c = _mk_ws(tmp_path, "ws_c", built=False)   # 未构建也算
    found = discover_workspaces(tmp_path)
    assert set(found) == {str(a), str(b), str(c)}


def test_parent_itself_is_ws(tmp_path: Path):
    _mk_ws(tmp_path, "root_ws")
    # 把 tmp_path 直接当 ws：在其下建 src/install
    (tmp_path / "src" / "p").mkdir(parents=True, exist_ok=True)
    (tmp_path / "src" / "p" / "package.xml").write_text("<package><name>p</name></package>")
    (tmp_path / "install").mkdir(exist_ok=True)
    (tmp_path / "install" / "setup.bash").touch()
    found = discover_workspaces(tmp_path)
    assert str(tmp_path) in found


def test_does_not_descend_into_ws(tmp_path: Path):
    ws = _mk_ws(tmp_path, "ws")
    # ws 内部再放一个伪 ws，不应被单独发现
    inner = ws / "src" / "pkg" / "fake_inner"
    (inner / "install").mkdir(parents=True, exist_ok=True)
    (inner / "install" / "setup.bash").touch()
    found = discover_workspaces(tmp_path)
    assert found == [str(ws)]


def test_is_workspace_root_markers(tmp_path: Path):
    assert not is_workspace_root(tmp_path)
    (tmp_path / "install").mkdir()
    (tmp_path / "install" / "setup.bash").touch()
    assert is_workspace_root(tmp_path)


def test_empty_dir_returns_empty(tmp_path: Path):
    assert discover_workspaces(tmp_path) == []
    assert discover_workspaces(tmp_path / "nope") == []