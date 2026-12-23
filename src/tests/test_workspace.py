"""core.workspace 单测：扫描、排除、launch/可执行发现（用 tmp_path 构造 fake 工作区）。"""
import os
from pathlib import Path

from fast_ros2_launch.core.workspace import (
    LAUNCH_FILE_RE,
    PackageInfo,
    scan_workspace,
    WorkspaceScan,
)


def _make_pkg(ws: Path, name: str, *, build: str = "ament_python",
              launch: list[str] | None = None, exe: list[str] | None = None,
              ignore: bool = False) -> Path:
    """在 ws/src/<name> 下造一个包。"""
    if ignore:
        ignored = ws / "src" / "_ignored"
        ignored.mkdir(parents=True, exist_ok=True)
        (ignored / "COLCON_IGNORE").touch()
        pkg_dir = ignored / name
    else:
        pkg_dir = ws / "src" / name
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / "package.xml").write_text(
        f'<?xml version="1.0"?>\n<package format="3">\n  <name>{name}</name>\n'
        f'  <description>test {name}</description>\n'
        f'  <build_type>{build}</build_type>\n</package>\n', encoding="utf-8")
    if launch:
        (pkg_dir / "launch").mkdir(exist_ok=True)
        for f in launch:
            (pkg_dir / "launch" / f).write_text("# test\n", encoding="utf-8")
    if build == "ament_python":
        (pkg_dir / "setup.py").write_text(
            "from setuptools import setup\nsetup(entry_points={'console_scripts': [\n"
            + "".join(f"    '{name}={e} = {name}.{e}:main',\n" for e in (exe or []))
            + "]}})\n", encoding="utf-8")
    elif build == "ament_cmake":
        (pkg_dir / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.8)\n"
            + "".join(f"add_executable({e} src/{e}.cpp)\n" for e in (exe or []))
            + "\n", encoding="utf-8")
    return pkg_dir


def _make_installed_pkg(ws: Path, name: str, *, launch: list[str] | None = None,
                        exe: list[str] | None = None) -> Path:
    """在 ws/install/share/<name> 下造一个已安装包。"""
    pkg_dir = ws / "install" / "share" / name
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / "package.xml").write_text(
        f'<package format="3"><name>{name}</name><description>installed {name}</description>'
        f'<build_type>ament_cmake</build_type></package>\n', encoding="utf-8")
    if launch:
        (pkg_dir / "launch").mkdir(exist_ok=True)
        for f in launch:
            (pkg_dir / "launch" / f).write_text("# test\n", encoding="utf-8")
    if exe:
        lib = pkg_dir / "lib"
        lib.mkdir(exist_ok=True)
        for e in exe:
            p = lib / e
            p.write_text("#!/bin/sh\n", encoding="utf-8")
            p.chmod(0o755)
    return pkg_dir


def test_basic_scan_src_and_inst(tmp_path: Path):
    ws = tmp_path / "ws"
    _make_pkg(ws, "py_pkg", build="ament_python", launch=["sim.launch.py", "teleop.launch.py"],
              exe=["talker", "listener"])
    _make_pkg(ws, "cpp_pkg", build="ament_cmake", launch=["display.launch.xml"], exe=["driver"])
    _make_installed_pkg(ws, "inst_pkg", launch=["robot.launch.yaml"], exe=["node1"])

    scan = scan_workspace(ws)
    names = sorted(p.name for p in scan.packages)
    assert names == ["cpp_pkg", "inst_pkg", "py_pkg"]

    py = scan.by_name()["py_pkg"]
    assert not py.is_installed
    assert py.build_type == "ament_python"
    assert py.description == "test py_pkg"
    assert [lf.relpath for lf in py.launch_files] == ["launch/sim.launch.py", "launch/teleop.launch.py"]
    assert py.executables == ["talker", "listener"]
    assert py.kind == "src"

    cpp = scan.by_name()["cpp_pkg"]
    assert cpp.executables == ["driver"]

    inst = scan.by_name()["inst_pkg"]
    assert inst.is_installed
    assert inst.kind == "inst"
    assert inst.executables == ["node1"]
    assert inst.launch_files[0].source == "inst"


def test_exclude_build_install_log(tmp_path: Path):
    ws = tmp_path / "ws"
    _make_pkg(ws, "real_pkg")
    # build/install/log 下的 package.xml 必须被排除（扫描约定）
    for sub in ("build", "install", "log"):
        d = ws / sub / "fake" / sub
        d.mkdir(parents=True, exist_ok=True)
        (d / "package.xml").write_text('<package><name>fake</name></package>', encoding="utf-8")

    scan = scan_workspace(ws)
    assert [p.name for p in scan.packages] == ["real_pkg"]


def test_colcon_ignore_skipped(tmp_path: Path):
    ws = tmp_path / "ws"
    _make_pkg(ws, "visible")
    _make_pkg(ws, "hidden_pkg", ignore=True)
    scan = scan_workspace(ws)
    assert [p.name for p in scan.packages] == ["visible"]


def test_bad_package_xml_recorded(tmp_path: Path):
    ws = tmp_path / "ws"
    bad = ws / "src" / "broken"
    bad.mkdir(parents=True)
    (bad / "package.xml").write_text("<package><name></name>", encoding="utf-8")
    _make_pkg(ws, "good")

    scan = scan_workspace(ws)
    assert [p.name for p in scan.packages] == ["good"]
    assert len(scan.errors) == 1
    assert "broken" in scan.errors[0]


def test_launch_regex_matches_only_launch_files(tmp_path: Path):
    names = [
        "sim.launch.py", "x_launch.yaml", "a.launch.xml", "b.launch",
        "README.md", "setup.py", "sim.launch.py.bak", "x.launch.pyc", "notes.launch.txt",
    ]
    matched = [n for n in names if LAUNCH_FILE_RE.search(n)]
    assert matched == ["sim.launch.py", "x_launch.yaml", "a.launch.xml", "b.launch"]


def test_serialization_roundtrip(tmp_path: Path):
    ws = tmp_path / "ws"
    _make_pkg(ws, "pkg", launch=["a.launch.py"], exe=["x"])
    _make_installed_pkg(ws, "ipkg", exe=["y"])
    scan = scan_workspace(ws)

    restored = WorkspaceScan.from_dict(scan.to_dict())
    assert restored.root == scan.root
    assert {p.name for p in restored.packages} == {"pkg", "ipkg"}
    p = restored.by_name()["pkg"]
    assert p.launch_files[0].source == "src"
    assert restored.by_name()["ipkg"].executables == ["y"]


def test_fingerprint_changes_on_pkg_xml_edit(tmp_path: Path):
    ws = tmp_path / "ws"
    pkg = _make_pkg(ws, "pkg")
    scan1 = scan_workspace(ws)
    fp1 = scan1.by_name()["pkg"].fingerprint
    # 改 package.xml 内容
    (pkg / "package.xml").write_text(
        (pkg / "package.xml").read_text(encoding="utf-8") + "<!-- touch -->\n", encoding="utf-8")
    scan2 = scan_workspace(ws)
    fp2 = scan2.by_name()["pkg"].fingerprint
    assert fp1 != fp2
    assert fp1 and fp2

def _mk_pkg(root, name, *, build_type=None, files=()):
    from pathlib import Path
    d = Path(root) / "src" / name
    d.mkdir(parents=True, exist_ok=True)
    export = f"<export><build_type>{build_type}</build_type></export>" if build_type else ""
    (d / "package.xml").write_text(
        f'<?xml version="1.0"?><package format="3"><name>{name}</name><version>0.0.1</version>'
        f"<description>d</description><maintainer email=\"a@b.c\">m</maintainer>"
        f"<license>MIT</license>{export}</package>", encoding="utf-8")
    for rel, content in files:
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return d


def test_build_type_from_export_element(tmp_path):
    """package.xml 的 build_type 在 <export> 内（标准写法）→ 必须能读到。"""
    from fast_ros2_launch.core.workspace import scan_workspace
    _mk_pkg(tmp_path, "cmake_pkg", build_type="ament_cmake")
    scan = scan_workspace(tmp_path)
    assert scan.packages[0].build_type == "ament_cmake"


def test_build_type_inferred_when_missing(tmp_path):
    """未声明 build_type 时按文件推断（否则可执行发现永不命中）。"""
    from fast_ros2_launch.core.workspace import scan_workspace
    _mk_pkg(tmp_path / "a", "py_pkg", files=[("setup.py", "")])
    _mk_pkg(tmp_path / "b", "cm_pkg", files=[("CMakeLists.txt", "add_executable(talker main.cpp)\n")])
    scans = [scan_workspace(p) for p in (tmp_path / "a", tmp_path / "b")]
    got = {p.name: p.build_type for s in scans for p in s.packages}
    assert got["py_pkg"] == "ament_python"
    assert got["cm_pkg"] == "ament_cmake"


def test_executables_from_setup_py_single_equals(tmp_path):
    """回归：旧正则要求两个等号，ament_python 的 console_scripts 永远发现不到。"""
    from fast_ros2_launch.core.workspace import scan_workspace
    _mk_pkg(tmp_path, "py_demo", build_type="ament_python", files=[
        ("setup.py", "setup(\n  entry_points={'console_scripts': ['talker = py_demo.talker:main']},\n)\n")
    ])
    scan = scan_workspace(tmp_path)
    assert "talker" in scan.packages[0].executables


def test_executables_from_setup_cfg(tmp_path):
    from fast_ros2_launch.core.workspace import scan_workspace
    _mk_pkg(tmp_path, "cfg_demo", build_type="ament_python", files=[
        ("setup.cfg", "[options.entry_points]\nconsole_scripts =\n    listener = cfg_demo.listener:main\n")
    ])
    scan = scan_workspace(tmp_path)
    assert "listener" in scan.packages[0].executables


def test_executables_installed_isolated_layout(tmp_path):
    """已安装包 isolated 布局：可执行在 lib/<pkg>/<exe>（旧实现只扫 lib/<exe>）。"""
    from fast_ros2_launch.core.workspace import scan_workspace
    inst = tmp_path / "install" / "demo_pkg"
    (inst / "share" / "demo_pkg").mkdir(parents=True)
    (inst / "share" / "demo_pkg" / "package.xml").write_text(
        "<package format='3'><name>demo_pkg</name><version>0.0.1</version>"
        "<description>d</description><maintainer email='a@b.c'>m</maintainer>"
        "<license>MIT</license></package>", encoding="utf-8")
    exe_dir = inst / "lib" / "demo_pkg"
    exe_dir.mkdir(parents=True)
    exe = exe_dir / "talker"
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    exe.chmod(0o755)
    scan = scan_workspace(tmp_path)
    inst_pkgs = [p for p in scan.packages if p.is_installed]
    assert inst_pkgs, "应扫到已安装包"
    assert "talker" in inst_pkgs[0].executables


def test_installed_isolated_launch_relpath_is_share_relative(tmp_path):
    """回归（M1）：isolated 包的 launch relpath 相对 share/<pkg>，ros2 launch 才找得到。"""
    from fast_ros2_launch.core.launch_cmd import build_launch_argv
    from fast_ros2_launch.core.workspace import scan_workspace
    inst = tmp_path / "install" / "demo"
    (inst / "share" / "demo" / "launch").mkdir(parents=True)
    (inst / "share" / "demo" / "package.xml").write_text(
        "<package format='3'><name>demo</name><version>0.0.1</version><description>d</description>"
        "<maintainer email='a@b.c'>m</maintainer><license>MIT</license></package>", encoding="utf-8")
    (inst / "share" / "demo" / "launch" / "x.launch.py").write_text("#\n", encoding="utf-8")
    pkg = [p for p in scan_workspace(tmp_path).packages if p.is_installed][0]
    assert pkg.launch_files[0].relpath == "launch/x.launch.py"
    argv = build_launch_argv(pkg="demo", launch_path=pkg.launch_files[0].path,
                             relpath=pkg.launch_files[0].relpath, source="inst")
    assert argv == ["ros2", "launch", str(pkg.launch_files[0].path)]


def test_share_only_installed_package_is_scanned(tmp_path):
    """回归（M2）：只装了 share（无 lib）的包曾被当空壳丢掉。"""
    from fast_ros2_launch.core.workspace import scan_workspace
    share = tmp_path / "install" / "descpkg" / "share" / "descpkg"
    (share / "launch").mkdir(parents=True)
    (share / "package.xml").write_text(
        "<package format='3'><name>descpkg</name><version>0.0.1</version><description>d</description>"
        "<maintainer email='a@b.c'>m</maintainer><license>MIT</license>"
        "<export><build_type>ament_cmake</build_type></export></package>", encoding="utf-8")
    (share / "launch" / "display.launch.py").write_text("#\n", encoding="utf-8")
    names = [p.name for p in scan_workspace(tmp_path).packages]
    assert "descpkg" in names


def test_package_from_dict_preserves_ws_rel(tmp_path):
    """回归（M5）：from_dict 曾丢 ws_rel（缓存往返后来源子目录消失）。"""
    from fast_ros2_launch.core.workspace import PackageInfo
    p = PackageInfo(name="demo", path="/x/src/demo", is_installed=False, ws_rel="jazzy")
    assert PackageInfo.from_dict(p.to_dict()).ws_rel == "jazzy"


def test_scan_unreadable_subdir_does_not_raise(tmp_path):
    """回归（P1-1）：无权限子目录不能让整次扫描炸掉（Python 3.12 is_dir 会抛 EACCES）。"""
    import os
    import pytest
    from fast_ros2_launch.core.workspace import scan_workspace
    _mk_pkg(tmp_path, "ok_pkg")
    bad = tmp_path / "src" / "secret"
    bad.mkdir()
    bad.chmod(0o000)
    try:
        scan = scan_workspace(tmp_path)
    finally:
        bad.chmod(0o755)
    assert [p.name for p in scan.packages] == ["ok_pkg"]


def test_package_from_dict_roundtrip_no_error(tmp_path):
    from fast_ros2_launch.core.workspace import scan_workspace
    _mk_pkg(tmp_path, "p1")
    s1 = scan_workspace(tmp_path)
    from fast_ros2_launch.core.workspace import WorkspaceScan
    s2 = WorkspaceScan.from_dict(s1.to_dict())
    assert [p.name for p in s2.packages] == [p.name for p in s1.packages]


def test_merged_install_keeps_subworkspace_and_real_lib(tmp_path):
    for name in ("jazzy", "other"):
        base = tmp_path / name
        _make_installed_pkg(base, "demo")
        exe = base / "install/lib/demo/talker"
        exe.parent.mkdir(parents=True)
        exe.write_text("#!/bin/sh\n")
        exe.chmod(0o755)
    packages = scan_workspace(tmp_path).packages
    assert [(p.ws_rel, p.name, p.executables) for p in packages] == [
        ("jazzy", "demo", ["talker"]), ("other", "demo", ["talker"])
    ]


def test_isolated_no_duplicate_launch(tmp_path):
    share = tmp_path / "nested/install/demo/share/demo"
    (share / "launch").mkdir(parents=True)
    (share / "launch/test.launch.py").touch()
    pkg, = scan_workspace(tmp_path).packages
    assert pkg.ws_rel == "nested"
    assert [item.relpath for item in pkg.launch_files] == ["launch/test.launch.py"]
