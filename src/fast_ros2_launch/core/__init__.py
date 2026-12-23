"""core 包：无 UI 依赖的纯逻辑层（发现、解析、格式化、进程管理）。

本层保证：不 import PyQt6 / PySide6，纯 Python 可单测。
"""

# core 子模块按需由上层 import，这里仅占位