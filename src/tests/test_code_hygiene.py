"""代码卫生哨兵：重复方法定义（曾让修复变成死代码）、模块 import 期污染环境。"""
import ast
import pathlib

PKG = pathlib.Path(__file__).resolve().parents[1] / "fast_ros2_launch"


def test_no_duplicate_class_methods():
    """同一类里同名方法定义两次 → 后者静默覆盖前者（曾致日志弹窗修复成死代码）。"""
    dups = []
    for p in sorted(PKG.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                seen = {}
                for it in node.body:
                    if isinstance(it, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if it.name in seen:
                            dups.append(f"{p}:{node.name}.{it.name} 行{seen[it.name]}/{it.lineno}")
                        seen[it.name] = it.lineno
    assert not dups, "重复方法定义：\n" + "\n".join(dups)


def test_no_module_level_qt_platform_mutation():
    """库模块禁止在 import 期改 QT_QPA_PLATFORM（曾致 GUI 离屏、双击无窗口）。"""
    bad = []
    for p in sorted(PKG.rglob("*.py")):
        src = p.read_text(encoding="utf-8")
        tree = ast.parse(src)
        # 只看模块顶层语句（不在 class/def 内）
        for node in tree.body:
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                seg = ast.get_source_segment(src, node) or ""
                if "QT_QPA_PLATFORM" in seg and "environ" in seg:
                    bad.append(f"{p}:{node.lineno}")
    assert not bad, "模块顶层改了 QT_QPA_PLATFORM：" + ", ".join(bad)
