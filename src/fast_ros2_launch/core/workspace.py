"""工作区扫描：源码包 + 已安装包 + launch 文件 + 可执行文件发现（core 层）。

扫描约定：
- 源码包：src 递归找 package.xml（maxdepth 3），排除 build/install/log 与 COLCON_IGNORE。
- 已安装包：<ws>/install/share/<pkg> 目录（含 package.xml 或 share 结构）。
- launch 文件正则：(?:[.]launch[.](py|xml|yaml)|_launch[.](py|xml|yaml)|[.]launch)$
- 可执行文件：静态发现 setup.py console_scripts / CMakeLists add_executable
  （ros2pkg.api.get_executable_paths 作权威见 env/proc 层；此处仅 dev 期 fallback）。
"""
from __future__ import annotations

import hashlib
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

__all__ = [
    "PackageInfo",
    "LaunchFile",
    "WorkspaceScan",
    "scan_workspace",
    "LAUNCH_FILE_RE",
    "SCAN_EXCLUDE_DIRS",
]

# 排除目录（扫描约定）：任何层级的 build/install/log 与隐藏目录
SCAN_EXCLUDE_DIRS = {"build", "install", "log", ".git", "__pycache__"}
_IGNORE_MARKER = "COLCON_IGNORE"

# launch 文件识别（改进自 ROS2_app_launcher 的严格正则）
LAUNCH_FILE_RE = re.compile(
    r"(?:\.launch\.(?:py|xml|yaml)|_launch\.(?:py|xml|yaml)|\.launch)$"
)


@dataclass
class PackageInfo:
    """一个 ROS 2 包（源码或已安装）。"""

    name: str
    path: str            # 包根目录（源码包=src/<pkg>，已安装=install/share/<pkg>）
    is_installed: bool
    build_type: str = "unknown"   # ament_python / ament_cmake / 其他
    description: str = ""
    source_root: str = ""         # 源码包所在 src 根
    ws_rel: str = ""              # 相对工作区根的来源目录（""=工作区本身，如 "jazzy"）
    launch_files: List["LaunchFile"] = field(default_factory=list)
    executables: List[str] = field(default_factory=list)  # 可执行文件名清单
    fingerprint: str = ""         # package.xml 指纹（mtime+hash，用于缓存失效）

    @property
    def kind(self) -> str:
        """`"src"` 或 `"inst"`（UI 分组与命令构造分支都看它）。"""
        return "inst" if self.is_installed else "src"

    def to_dict(self) -> dict:
        """序列化为 JSON 友好 dict（含 `ws_rel`，供扫描缓存）。"""
        return {
            "name": self.name,
            "path": self.path,
            "is_installed": self.is_installed,
            "ws_rel": self.ws_rel,
            "build_type": self.build_type,
            "description": self.description,
            "source_root": self.source_root,
            "launch_files": [lf.to_dict() for lf in self.launch_files],
            "executables": self.executables,
            "fingerprint": self.fingerprint,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "PackageInfo":
        """从 dict 还原（`ws_rel` 缺省为空串；缺 `name` 会抛 KeyError）。"""
        p = cls(
            name=d["name"], path=d["path"], is_installed=d["is_installed"],
            build_type=d.get("build_type", "unknown"),
            description=d.get("description", ""),
            source_root=d.get("source_root", ""),
            ws_rel=d.get("ws_rel", ""),
            executables=list(d.get("executables", [])),
            fingerprint=d.get("fingerprint", ""),
        )
        p.launch_files = [LaunchFile.from_dict(x) for x in d.get("launch_files", [])]
        return p


@dataclass
class LaunchFile:
    """一个 launch 文件条目。"""

    pkg: str
    path: str           # 绝对路径
    relpath: str        # 相对包根的路径（如 launch/sim.launch.py）
    source: str         # "src" 或 "inst"

    def to_dict(self) -> dict:
        """序列化 launch 条目；`source` 取 `src`（源码包）或 `inst`（已安装包）。"""
        return {"pkg": self.pkg, "path": self.path, "relpath": self.relpath, "source": self.source}

    @classmethod
    def from_dict(cls, d: dict) -> "LaunchFile":
        return cls(pkg=d["pkg"], path=d["path"], relpath=d["relpath"], source=d["source"])


@dataclass
class WorkspaceScan:
    """一次扫描的结果。"""

    root: str
    packages: List[PackageInfo] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)  # 坏 package.xml 等，不致命
    scanned_at: str = ""

    def by_name(self) -> Dict[str, PackageInfo]:
        return {p.name: p for p in self.packages}

    def to_dict(self) -> dict:
        """序列化整个扫描结果（缓存用；当前无生产缓存消费者）。"""
        return {
            "root": self.root,
            "packages": [p.to_dict() for p in self.packages],
            "errors": self.errors,
            "scanned_at": self.scanned_at,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "WorkspaceScan":
        ws = cls(root=d["root"], errors=list(d.get("errors", [])), scanned_at=d.get("scanned_at", ""))
        ws.packages = [PackageInfo.from_dict(x) for x in d.get("packages", [])]
        return ws


# ---------------------------------------------------------------- 工具
def _is_excluded(rel: Path) -> bool:
    """路径任一段命中排除目录（含隐藏目录）→ 跳过。"""
    return any(part in SCAN_EXCLUDE_DIRS or part.startswith(".") for part in rel.parts)


def _has_ignore_marker_chain(start: Path, stop: Path) -> bool:
    """从 start 逐级向上（到 stop 为止）检查是否存在 COLCON_IGNORE。"""
    cur = start
    while True:
        if (cur / _IGNORE_MARKER).exists():
            return True
        if cur == stop or cur.parent == cur:
            return False
        cur = cur.parent


def _isdir(p: Path) -> bool:
    """`is_dir()` 的安全版：Python 3.12 遇 EACCES 会抛 PermissionError（不吞）。"""
    try:
        return p.is_dir()
    except OSError:
        return False


def _isfile(p: Path) -> bool:
    """`is_file()` 的安全版（同上）。"""
    try:
        return p.is_file()
    except OSError:
        return False


def _infer_build_type(pkg_dir: Path) -> str:
    """package.xml 未声明 build_type 时按文件推断（很多包省略该项）。

    有 `CMakeLists.txt` → ament_cmake；有 `setup.py`/`setup.cfg` → ament_python；
    否则 unknown。
    """
    if _isfile(pkg_dir / "CMakeLists.txt"):
        return "ament_cmake"
    if _isfile(pkg_dir / "setup.py") or _isfile(pkg_dir / "setup.cfg"):
        return "ament_python"
    return "unknown"


def _parse_package_xml(path: Path) -> Tuple[Optional[str], str, str]:
    """解析 package.xml，返回 (name, build_type, description)。坏文件返回 (None, '', '')。"""
    try:
        tree = ET.parse(path)
        root = tree.getroot()
        name_el = root.find("name")
        name = name_el.text.strip() if name_el is not None and name_el.text else None
        # ROS 2 标准写法是 <export><build_type>ament_cmake</build_type></export>；
        # 旧写法可能在顶层，或带 rosdep 命名空间。都试一遍，再不行按文件推断。
        build_el = root.find("export/build_type")
        if build_el is None:
            build_el = root.find("build_type")
        if build_el is None:
            build_el = root.find("{http://www.ros.org/rosdep}build_type")
        build_type = build_el.text.strip() if build_el is not None and build_el.text else ""
        if not build_type:
            build_type = _infer_build_type(path.parent)
        desc_el = root.find("description")
        desc = desc_el.text.strip() if desc_el is not None and desc_el.text else ""
        return name, build_type, desc
    except (ET.ParseError, OSError, AttributeError):
        return None, "", ""


def _package_fingerprint(pkg_xml: Path) -> str:
    """package.xml 指纹：mtime + 内容哈希前 64 KiB（缓存失效依据）。"""
    try:
        st = pkg_xml.stat()
        with open(pkg_xml, "rb") as f:
            digest = hashlib.sha256(f.read(64 * 1024)).hexdigest()[:16]
        return f"{int(st.st_mtime_ns)}-{digest}"
    except OSError:
        return ""


def _find_launch_files(pkg_root: Path) -> List[Path]:
    """在包根下找 launch 文件（launch/ 目录优先 + 全包扫尾，去重）。"""
    out: List[Path] = []
    seen: set = set()

    def walk(base: Path):
        if not _isdir(base):
            return
        for p in sorted(base.rglob("*")):
            if p in seen or not LAUNCH_FILE_RE.search(p.name):
                continue
            try:
                rel = p.relative_to(pkg_root)
            except ValueError:
                continue
            # 排除 build/install/log 与隐藏目录（扫描约定）：包内 `.hidden/`、`build/` 不算
            if any(part.startswith(".") or part in {"build", "install", "log"}
                   for part in rel.parts[:-1]):
                continue
            if _isfile(p):
                seen.add(p)
                out.append(p)

    launch_dir = pkg_root / "launch"
    if _isdir(launch_dir):
        walk(launch_dir)
    walk(pkg_root)
    return out


def _console_script_names(text: str) -> List[str]:
    """从 Python 源码/配置文本里挑出 console_scripts 的**可执行名**。

    兼容两种写法：
    - 标准：`'talker = pkg.talker:main'`
    - 本仓库测试/部分模板：`'pkg=talker = pkg.talker:main'`（取最后一个 `=` 前一段）
    只认「含冒号的模块:函数」条目，避免把其它 `k=v` 配置误当可执行。
    """
    names: List[str] = []
    for m in re.finditer(r"['\"]([^'\"\n]+:[^'\"\n]+)['\"]", text):
        entry = m.group(1)
        if "=" not in entry:
            continue
        left = entry.rsplit("=", 1)[0]
        name = left.split("=")[-1].strip()
        if name:
            names.append(name)
    return names


def _discover_executables_src(pkg_root: Path, build_type: str) -> List[str]:
    """源码包可执行文件静态发现（dev 期 fallback）。"""
    exes: List[str] = []
    if build_type == "ament_python":
        # 1) setup.py: entry_points={'console_scripts': ['talker = demo.talker:main']}
        #    —— 注意是**单个**等号（旧正则要求两个等号，永远匹配不到）
        setup_py = pkg_root / "setup.py"
        if setup_py.is_file():
            try:
                text = setup_py.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            exes += _console_script_names(text)
        # 2) setup.cfg: [options.entry_points] console_scripts =\n  talker = demo.talker:main
        setup_cfg = pkg_root / "setup.cfg"
        if setup_cfg.is_file():
            try:
                cfg = setup_cfg.read_text(encoding="utf-8", errors="replace")
            except OSError:
                cfg = ""
            exes += [m.group(1) for m in
                     re.finditer(r"^\s*([\w.\-]+)\s*=\s*[\w.]+\s*:\s*[\w.]+\s*$", cfg, re.M)]
    elif build_type in ("ament_cmake", "cmake"):
        f = pkg_root / "CMakeLists.txt"
        if f.is_file():
            try:
                text = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass
            else:
                exes = [m.group(1) for m in re.finditer(r"add_executable\s*\(\s*([\w.]+)", text)]
    return list(dict.fromkeys(exes))


def _discover_executables_inst(pkg_dir: Path) -> List[str]:
    """支持 isolated、merged 的 lib/<pkg> 和包内 lib，保持顺序去重。"""
    lib = pkg_dir / "lib"
    dirs = [lib, lib / pkg_dir.name]
    if pkg_dir.parent.name == "share":
        dirs.append(pkg_dir.parent.parent / "lib" / pkg_dir.name)
    exes = []
    for directory in dirs:
        if not _isdir(directory):
            continue
        try:
            entries = sorted(directory.iterdir())
        except OSError:
            continue
        exes.extend(p.name for p in entries if _isfile(p) and os.access(p, os.X_OK))
    return list(dict.fromkeys(exes))


# ---------------------------------------------------------------- 主扫描
def scan_workspace(root: str | Path, *, with_installed: bool = True,
                   max_src_depth: int = 3) -> WorkspaceScan:
    """扫描一个工作区根目录。

    - 源码包：<root>/src 下递归 package.xml（默认深度 3），排除 build/install/log
      与 COLCON_IGNORE 标记目录（含向上链）。
    - 已安装包：<root>/install/share/<pkg>（with_installed=True）。
    """
    root_p = Path(root)
    ws = WorkspaceScan(root=str(root_p.resolve()))
    if _isfile(root_p / "COLCON_IGNORE"):
        # colcon 语义：工作区根有 COLCON_IGNORE 就整体忽略
        ws.errors.append(f"工作区被 COLCON_IGNORE 标记忽略：{root_p}")
        return ws

    # 用户选的目录就是工作区；但**自动深入**其中的子工作区（如 ddpg_drlnav/jazzy/src），
    # 这样不必让用户改选层级，也不会把工作区改名成 jazzy。
    src_roots = _collect_src_roots(root_p, max_src_depth=max_src_depth, errors=ws.errors)
    for src_root in src_roots:
        try:
            rel = str(src_root.parent.relative_to(root_p))
        except ValueError:
            rel = ""
        if rel == ".":
            rel = ""
        for pkg_xml in _find_package_xmls(src_root, max_src_depth):
            # COLCON_IGNORE：包目录或 src 根到包目录链上任一键 → 跳过
            if _has_ignore_marker_chain(pkg_xml.parent, src_root):
                continue
            name, build_type, desc = _parse_package_xml(pkg_xml)
            if not name:
                ws.errors.append(f"坏 package.xml: {pkg_xml}")
                continue
            pkg_dir = pkg_xml.parent
            pkg = PackageInfo(
                name=name,
                path=str(pkg_dir),
                is_installed=False,
                build_type=build_type,
                description=desc,
                source_root=str(src_root),
                ws_rel=rel,
                fingerprint=_package_fingerprint(pkg_xml),
            )
            for lf in _find_launch_files(pkg_dir):
                pkg.launch_files.append(LaunchFile(
                    pkg=name, path=str(lf),
                    relpath=str(lf.relative_to(pkg_dir)), source="src"))
            pkg.executables = _discover_executables_src(pkg_dir, build_type)
            ws.packages.append(pkg)

    if with_installed:
        # 两种已安装布局（merged / isolated）+ 子工作区 install 根
        seen = {(p.ws_rel, p.name) for p in ws.packages}
        for install_root in _collect_install_roots(root_p, max_depth=max_src_depth):
            rel = install_root.parent.relative_to(root_p).as_posix()
            for base in (install_root, install_root / "share"):
                _scan_installed(ws, base, "" if rel == "." else rel, seen)

    ws.scanned_at = datetime.now().isoformat(timespec="seconds")
    return ws


def _collect_src_roots(root_p: Path, *, max_src_depth: int = 2,
                       errors: Optional[List[str]] = None) -> List[Path]:
    """收集工作区内的所有 src 根：工作区自身 <root>/src + 向下 ≤max_src_depth 的子工作区 src。

    子工作区判定：该目录下有 src/（源码）或 install/setup.bash（已构建）。
    这样用户选外层工程目录也能看到内层（如 jazzy）的包，且工作区定义不变。
    """
    roots: List[Path] = []

    def has_src(d: Path) -> bool:
        return _isdir(d / "src")

    if has_src(root_p):
        roots.append(root_p / "src")
    # 向下探测子工作区（跳过 build/install/log/.git 等）
    def _probe(d: Path) -> bool:
        """能否访问目录；不能则记进 errors（无权限目录会被静默跳过，用户看不到原因）。"""
        try:
            d.stat()
            return True
        except OSError as e:
            if errors is not None:
                errors.append(f"无法访问目录 {d}：{e}")
            return False

    try:
        level1 = [d for d in sorted(root_p.iterdir()) if _isdir(d) and _probe(d)
                  and not d.name.startswith(".") and not _is_excluded(Path(d.name))]
    except OSError as e:
        if errors is not None:
            errors.append(f"无法读取工作区 {root_p}：{e}")
        level1 = []
    for d in level1:
        if has_src(d) or _isfile(d / "install" / "setup.bash"):
            if has_src(d):
                roots.append(d / "src")
            continue                      # 已是子工作区，不再深入
        if max_src_depth >= 2:
            try:
                level2 = [x for x in sorted(d.iterdir()) if _isdir(x)
                          and not x.name.startswith(".") and not _is_excluded(Path(x.name))]
            except OSError:
                level2 = []
            for x in level2:
                if has_src(x):
                    roots.append(x / "src")
    # 去重（保持顺序）
    seen, out = set(), []
    for r in roots:
        if str(r) not in seen:
            seen.add(str(r)); out.append(r)
    return out


def _scan_installed(ws: WorkspaceScan, install_root: Path, ws_rel: str,
                    seen: set[tuple[str, str]]) -> None:
    """扫描一个已安装根（`install` 或 `install/share`），包目录为其直接子目录。

    两种布局都要成立（扫描约定）：
    - **merged**：`install/share/<pkg>/{package.xml,launch,...}` —— 包根就是 share/<pkg>
    - **isolated**：`install/<pkg>/{share/<pkg>/{package.xml,launch,...}, lib/<pkg>/<exe>}`

    launch 标签使用相对 share/<pkg> 的路径，执行传绝对路径。同名去重限于同一子工作区。
    """
    if not _isdir(install_root):
        return
    try:
        entries = sorted(install_root.iterdir())
    except OSError:
        return
    for pkg_dir in entries:
        if not _isdir(pkg_dir):
            continue
        if _is_excluded(pkg_dir.relative_to(install_root)):
            continue
        share_dir = pkg_dir / "share" / pkg_dir.name
        if not _isdir(share_dir):
            share_dir = pkg_dir
        pkg_xml = share_dir / "package.xml"
        if not _isfile(pkg_xml):
            pkg_xml = pkg_dir / "package.xml"
        if _isfile(pkg_xml):
            name, build_type, desc = _parse_package_xml(pkg_xml)
            if not name:
                name = pkg_dir.name
        else:
            name, build_type, desc = pkg_dir.name, "unknown", ""
        has_content = (
            _isdir(share_dir / "launch")
            or _isdir(pkg_dir / "lib")
            or _isdir(pkg_dir / "msg")
            or _isdir(pkg_dir / "srv")
            or _isdir(pkg_dir / "share")          # 只装了 share 的包（纯 launch/description）
        )
        if not has_content and not _isfile(pkg_xml):
            continue
        if (ws_rel, name) in seen:
            continue
        seen.add((ws_rel, name))
        pkg = PackageInfo(
            name=name, path=str(pkg_dir), is_installed=True, ws_rel=ws_rel,
            build_type=build_type, description=desc,
            fingerprint=_package_fingerprint(pkg_xml) if _isfile(pkg_xml) else "",
        )
        for lf in _find_launch_files(pkg_dir):
            base = share_dir if lf.is_relative_to(share_dir) else pkg_dir
            pkg.launch_files.append(LaunchFile(
                pkg=name, path=str(lf), relpath=str(lf.relative_to(base)), source="inst"))
        pkg.executables = _discover_executables_inst(pkg_dir)
        ws.packages.append(pkg)


def _collect_install_roots(root_p: Path, *, max_depth: int = 2) -> List[Path]:
    """收集工作区内的 install 根：`<root>/install` + 向下 ≤max_depth 的子工作区 install。

    支持"外层目录 + 内层已构建子工作区"（如 `ddpg_drlnav/jazzy/install`）——
    v1.0.0 只扫 `<root>/install`，子工作区只有 install 没有 src 时其包完全不可见。
    """
    roots: List[Path] = []
    if _isdir(root_p / "install"):
        roots.append(root_p / "install")
    try:
        level1 = [d for d in sorted(root_p.iterdir()) if _isdir(d)
                  and not d.name.startswith(".") and not _is_excluded(Path(d.name))]
    except OSError:
        level1 = []
    for d in level1:
        if _isdir(d / "install"):
            roots.append(d / "install")
            continue
        if max_depth >= 2:
            try:
                level2 = [x for x in sorted(d.iterdir()) if _isdir(x)
                          and not x.name.startswith(".") and not _is_excluded(Path(x.name))]
            except OSError:
                level2 = []
            for x in level2:
                if _isdir(x / "install"):
                    roots.append(x / "install")
    seen, out = set(), []
    for r in roots:
        if str(r) not in seen:
            seen.add(str(r)); out.append(r)
    return out


def _find_package_xmls(src_root: Path, max_depth: int) -> Iterable[Path]:
    """递归找 package.xml，深度有界 + 排除目录。"""
    for p in src_root.rglob("package.xml"):
        rel = p.relative_to(src_root)
        if len(rel.parts) > max_depth:
            continue
        if _is_excluded(rel.parent):
            continue
        yield p