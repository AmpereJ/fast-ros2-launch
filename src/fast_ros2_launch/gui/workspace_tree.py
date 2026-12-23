"""左侧工作区包树：渲染与过滤（Qt widget 层，但**不含业务状态**）。

**职责边界**
- 本模块只做「扫描结果 → 树节点」与「文本 → 显示/隐藏」，不读写任何窗口状态。
- 调用方（`MainWindow`）负责提供 `WorkspaceScan` 与工作区路径；本模块不碰配置、
  不碰进程、不发网络请求。

**节点约定**（第 10 轮工作区语义）
- 顶层三组：`源码包` / `已安装包` / `launch 所在目录`（后者仅在存在 launch 时出现）
- 包节点文本：`<包名>[<来源子目录>]  ◈<launch 数>`（`[jazzy]` 表示该包在 ws 的
  `jazzy/` 子目录里；`◈N` 表示含 N 个 launch 文件）
- 包节点携带 `Qt.ItemDataRole.UserRole = {"kind": "pkg", "ws": <ws>, "pkg": <name>}`
- 空工作区：显示「未找到包：X」+ 原因 + 可点击的子目录工作区建议
  （`{"kind": "switch_ws", "path": ...}`）

**为什么独立**：以前这套逻辑揉在 `MainWindow._rebuild_tree/_apply_filter/
_render_empty_workspace` 里（约 160 行），既难单测也难移植。抽出来以后可以用
offscreen 测试直接断言节点结构。
"""
from __future__ import annotations

from pathlib import Path
from typing import Dict, List

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QBrush, QColor, QFont
from PyQt6.QtWidgets import QTreeWidget, QTreeWidgetItem

from fast_ros2_launch.core.workspace import WorkspaceScan

__all__ = [
    "render_no_workspace",
    "GROUP_SRC",
    "GROUP_INST",
    "GROUP_LAUNCH_DIRS",
    "populate_tree",
    "render_empty_workspace",
    "apply_text_filter",
]

GROUP_SRC = "源码包"
GROUP_INST = "已安装包"
GROUP_LAUNCH_DIRS = "launch 所在目录"

def _muted_color() -> str:
    """分组标题/提示文字的弱化色（来自当前主题 token，禁硬编码）。"""
    from fast_ros2_launch.gui.themes import current_tokens
    return current_tokens()["text_secondary"]


def _muted(text: str, *, parent: QTreeWidgetItem | None = None) -> QTreeWidgetItem:
    """构造一条不可选的灰色提示节点。"""
    item = QTreeWidgetItem([text])
    f = QFont()
    f.setPixelSize(11)
    f.setWeight(QFont.Weight.Medium)
    item.setFont(0, f)
    item.setForeground(0, QBrush(QColor(_muted_color())))
    item.setData(0, Qt.ItemDataRole.UserRole, {"kind": "group"})
    item.setFlags(Qt.ItemFlag.ItemIsEnabled)
    if parent is not None:
        parent.addChild(item)
    return item


def populate_tree(tree: QTreeWidget, scan: WorkspaceScan, *, ws: str) -> None:
    """用一次扫描结果重建整棵树（会先 `clear()`）。

    参数
    ----
    tree : QTreeWidget
        目标树控件（单列、隐藏表头）。
    scan : WorkspaceScan
        `core.workspace.scan_workspace` 的返回值；`packages` 为空时请改用
        :func:`render_empty_workspace`。
    ws : str
        工作区绝对路径，写进每个包节点的 UserRole，供点击回调定位包。
    """
    tree.clear()
    src_group = _muted(GROUP_SRC)
    inst_group = _muted(GROUP_INST)
    tree.addTopLevelItem(src_group)
    tree.addTopLevelItem(inst_group)

    for pkg in scan.packages:
        n_lf = len(pkg.launch_files)
        origin = f"[{pkg.ws_rel}]" if pkg.ws_rel else ""
        badge = f"◈{n_lf}" if n_lf else ""
        text = pkg.name
        if origin:
            text += f" {origin}"
        if badge:
            text += f"  {badge}"
        item = QTreeWidgetItem([text])
        item.setData(0, Qt.ItemDataRole.UserRole, {
            "kind": "pkg", "ws": ws, "pkg": pkg.name, "path": pkg.path,
        })
        tip: List[str] = [pkg.path, f"来源：{pkg.kind}"]
        if pkg.ws_rel:
            tip.append(f"所在子目录：{pkg.ws_rel}")
        if n_lf:
            tip.append(f"含 {n_lf} 个 launch：")
            tip.extend(f"  {lf.relpath}" for lf in pkg.launch_files[:8])
        if pkg.description:
            tip.append(pkg.description)
        item.setToolTip(0, "\n".join(tip))
        (inst_group if pkg.is_installed else src_group).addChild(item)

    # 「launch 所在目录」汇总：一眼看出 launch 分布在哪个子目录
    lf_dirs: Dict[str, int] = {}
    for pkg in scan.packages:
        if pkg.launch_files:
            key = pkg.ws_rel or "工作区根目录"
            lf_dirs[key] = lf_dirs.get(key, 0) + len(pkg.launch_files)
    if lf_dirs:
        group = _muted(GROUP_LAUNCH_DIRS)
        for d in sorted(lf_dirs):
            child = QTreeWidgetItem([f"{d}  （{lf_dirs[d]} 个 launch）"])
            child.setData(0, Qt.ItemDataRole.UserRole, {"kind": "hint"})
            child.setFlags(Qt.ItemFlag.ItemIsEnabled)
            group.addChild(child)
        tree.addTopLevelItem(group)

    tree.expandAll()


def render_no_workspace(tree: QTreeWidget) -> None:
    """还没有任何工作区时的空状态：一句话告诉用户下一步点哪里。"""
    tree.clear()
    item = QTreeWidgetItem(["点工具栏「＋ 添加」选择工作区（含 src/ 的 colcon 目录）"])
    item.setData(0, Qt.ItemDataRole.UserRole, {"kind": "hint"})
    item.setFlags(Qt.ItemFlag.ItemIsEnabled)
    tree.addTopLevelItem(item)


def render_empty_workspace(
    tree: QTreeWidget,
    ws: str,
    *,
    suggestions: List[str] | None = None,
) -> None:
    """工作区扫不到包时，说清原因并可一键把子目录工作区加为额外工作区。

    参数
    ----
    tree : QTreeWidget
        目标树控件。
    ws : str
        当前工作区绝对路径（用于提示文案）。
    suggestions : list[str] | None
        子目录中发现的工作区根；点击对应节点会触发 `switch_ws` 语义。
    """
    tree.clear()
    head = QTreeWidgetItem([f"未找到包：{Path(ws).name}"])
    head.setData(0, Qt.ItemDataRole.UserRole, {"kind": "hint"})
    head.setFlags(Qt.ItemFlag.ItemIsEnabled)
    tree.addTopLevelItem(head)

    if not Path(ws).is_dir():
        reason = "目录不存在（可能已被删除或移动）"
    else:
        reason = "该目录下无 src/ 或 package.xml"
    _muted(reason, parent=head)

    if suggestions:
        _muted("子目录里的工作区（点击加为额外工作区）：", parent=head)
        for s in suggestions:
            item = QTreeWidgetItem([f"↳ {Path(s).name}"])
            item.setData(0, Qt.ItemDataRole.UserRole, {"kind": "switch_ws", "path": s})
            item.setToolTip(0, f"点击加为额外工作区（原工作区保留）：{s}")
            head.addChild(item)
    tree.expandAll()


def apply_text_filter(
    tree: QTreeWidget,
    text: str,
    scans: Dict[str, WorkspaceScan],
) -> None:
    """按文本过滤包节点（匹配包名与描述）；空串恢复全显。

    参数
    ----
    tree : QTreeWidget
        由 :func:`populate_tree` 填充的树。
    text : str
        搜索文本（大小写不敏感，首尾空白忽略）。
    scans : dict[str, WorkspaceScan]
        用于取包描述做匹配。

    说明
    ----
    支持两种布局：顶层是分组（当前布局）；或顶层本身就是包（历史/兼容布局）。
    分组在"所有子项都隐藏"时一并隐藏，避免留下空标题。
    """
    needle = text.strip().lower()
    pkg_cache: Dict[str, dict] = {}

    def _match(item: QTreeWidgetItem, data: dict) -> bool:
        if not needle:
            return True
        name = item.text(0).lower()
        desc = ""
        ws = data.get("ws")
        if ws is not None and data.get("kind") == "pkg":
            if ws not in pkg_cache:
                scan = scans.get(ws)
                pkg_cache[ws] = scan.by_name() if scan else {}
            pkg = pkg_cache[ws].get(data.get("pkg", ""))
            desc = pkg.description if pkg else ""
            if pkg is not None:
                # 也匹配该包下的 launch 路径与可执行名（搜索 "sim.launch.py"/"talker" 也能命中）
                extra = " ".join([lf.relpath for lf in pkg.launch_files] + list(pkg.executables))
                desc = f"{desc} {extra}"
        return needle in f"{name} {desc}".lower()

    # 清掉上一轮的「无匹配」提示项
    for i in range(tree.topLevelItemCount() - 1, -1, -1):
        it = tree.topLevelItem(i)
        if (it.data(0, Qt.ItemDataRole.UserRole) or {}).get("kind") == "no_match":
            tree.takeTopLevelItem(i)

    for i in range(tree.topLevelItemCount()):
        top = tree.topLevelItem(i)
        data = top.data(0, Qt.ItemDataRole.UserRole) or {}
        if data.get("kind") == "hint":
            top.setHidden(False)
            continue
        if top.childCount() == 0:
            top.setHidden(False if data.get("kind") != "pkg" else not _match(top, data))
            continue
        visible = 0
        for c in range(top.childCount()):
            child = top.child(c)
            cdata = child.data(0, Qt.ItemDataRole.UserRole) or {}
            hide = not _match(child, cdata)
            child.setHidden(hide)
            if not hide:
                visible += 1
        top.setHidden(visible == 0)

    if needle:
        real_visible = 0
        for i in range(tree.topLevelItemCount()):
            it = tree.topLevelItem(i)
            if (it.data(0, Qt.ItemDataRole.UserRole) or {}).get("kind") in ("hint", "no_match"):
                continue
            if not it.isHidden():
                real_visible += 1
        if real_visible == 0:
            tip = QTreeWidgetItem([f"未找到匹配「{text.strip()}」的包 / launch"])
            tip.setData(0, Qt.ItemDataRole.UserRole, {"kind": "no_match"})
            tip.setForeground(0, QBrush(QColor(_muted_color())))
            tree.addTopLevelItem(tip)
