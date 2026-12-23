"""Apple 风格 QSS 主题生成器（fast-ros2-launch GUI）。

Apple 风格亮/暗双主题：色板（§2）、字体（§3）、圆角间距（§4）与组件 QSS（§5）
全部从 ``TOKENS`` 插值，禁用手写魔法色。

本模块是这套视觉规范的唯一生成器：
- ``TOKENS``：§2.1–2.5 全表 light/dark 双列转录，外加 §5.8/§5.10/§5.11 片段中
  规范未单列、但任务点名的派生色（badge_src/badge_inst/badge_running/badge_failed、
  row_running_bg、scrollbar_handle*、tooltip_bg），出处见各 token 注释。
- ``build_qss()``：唯一生成器；QSS 内所有颜色一律从 ``TOKENS`` 插值，禁用手写魔法色。
  几何值（圆角/间距/行高）来自 §4.2/§4.3/§5 数值常量。
- ``apply_theme()``：安装 QSS + 字体回退链（任务链并入 §3.1 实测链）+ 默认字号 13pt
  （§3.2 HIG body 13pt）。

与规范的偏离（任务要求优先，逐条见代码内注释）：
1. QToolTip 用深底浅字（任务要求）；§5.11 片段为浅底深字。底色就近取规范色板：
   light=#262626（§2.2 text_primary 亮色合成参考）、dark=#2C2C2E（§2.1 bg_card_elevated dark）。
2. §5.8 只给 badge 亮色 tinted 值，暗色按「语义色@15% tinted 机制」（§5.8 首行、§2.4 暗色通道）派生〔计算〕。
3. QPushButton 的 .filled/.tinted/.plain（任务字面，类选择器）与 [variant="..."]（§5.3 动态属性）
   并存；Qt 类选择器按类名匹配，实际生效的是 variant 属性写法，.xxx 仅为兼容写入。
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtGui import QFont, QFontDatabase
from PyQt6.QtWidgets import QApplication

# ---------------------------------------------------------------------------
# §2 色板 token（亮/暗双列）。alpha 一律 QSS rgba 百分比写法（§2 约定，Qt 6 支持）。
# ---------------------------------------------------------------------------
TOKENS: dict[str, dict[str, str]] = {
    "light": {
        # §2.1 背景分层
        "bg_window": "#ECECEC",            # 〔文献〕AppKit windowBackgroundColor
        "bg_sidebar": "#F2F2F7",           # 〔估计〕iOS systemGray6
        "bg_content": "#FFFFFF",           # 〔文献〕AppKit controlBackgroundColor
        "bg_card": "#FFFFFF",              # 同 bg_content
        "bg_card_elevated": "#F5F5F7",     # 〔文献〕apple.com 灰
        "bg_toolbar": "#ECECEC",           # 与 window 同色
        "bg_field": "#FFFFFF",             # 〔文献〕textBackgroundColor
        "bg_process_panel": "#F5F5F7",     # 〔估计〕elevated 档
        # §2.2 文字（rgba 为 token 本体）
        "text_primary": "rgba(0,0,0,85%)",
        "text_secondary": "rgba(0,0,0,50%)",
        "text_tertiary": "rgba(0,0,0,26%)",
        "text_quaternary": "rgba(0,0,0,10%)",
        "text_placeholder": "rgba(0,0,0,25%)",
        "text_disabled": "rgba(0,0,0,25%)",
        "text_on_accent": "#FFFFFF",
        # §2.3 线与边框
        "separator": "#D4D4D4",
        "border_control": "#C7C7CC",       # 〔估计〕iOS systemGray3
        "border_card": "rgba(0,0,0,10%)",
        # §2.4 语义色（经典 macOS 值，非 2025 新值）
        "accent_blue": "#007AFF",
        "accent_blue_hover": "#006EE6",    # 〔计算〕darken 10%
        "accent_blue_pressed": "#0062CC",  # 〔计算〕darken 20%
        "success_green": "#28CD41",
        "warning_orange": "#FF9500",
        "danger_red": "#FF3B30",
        "accent_indigo": "#5856D6",        # 备用：仅 inst 徽标等次要语义
        # §2.5 交互态
        "bg_selection": "#007AFF",         # key window 选中=accent
        "bg_selection_unemphasized": "#DCDCDC",
        "bg_hover": "rgba(0,0,0,5%)",
        "bg_pressed": "rgba(0,0,0,10%)",
        "bg_tinted": "rgba(0,122,255,15%)",       # accent@15%
        "bg_tinted_hover": "rgba(0,122,255,20%)",  # 〔计算〕§5.3 片段 accent 通道×20%
        "bg_tinted_pressed": "rgba(0,122,255,25%)",  # 〔计算〕§5.3 片段 accent 通道×25%
        "focus_ring": "rgba(0,103,244,25%)",
        "focus_ring_solid": "rgba(0,122,255,60%)",  # 2px 实边补偿（§6.4）
        "bg_overlay": "rgba(0,0,0,25%)",
        "badge_neutral_bg": "rgba(0,0,0,8%)",
        # §5.8 badge 派生（规范片段直引；暗色对应值见 dark 分支注释）
        "badge_src_bg": "rgba(0,122,255,15%)",     # = bg_tinted（§5.8）
        "badge_src_fg": "#007AFF",                 # = accent_blue（§5.8）
        "badge_inst_bg": "rgba(88,86,214,15%)",    # 〔§5.8〕indigo@15%
        "badge_inst_fg": "#5856D6",                # = accent_indigo（§5.8）
        "badge_running_bg": "rgba(40,205,65,15%)",  # 〔§5.8〕green@15%
        "badge_running_fg": "#28CD41",             # = success_green（§5.8）
        "badge_failed_bg": "rgba(255,59,48,15%)",  # 〔§5.8〕red@15%
        "badge_failed_fg": "#FF3B30",              # = danger_red（§5.8）
        # §5.10 running 行底色；§5.11 滚动条；QToolTip（任务：深底浅字）
        "row_running_bg": "rgba(40,205,65,8%)",    # 〔§5.10〕
        "scrollbar_handle": "rgba(0,0,0,25%)",     # 〔§5.11 估计〕
        "scrollbar_handle_hover": "rgba(0,0,0,40%)",
        "tooltip_bg": "#262626",                   # 〔偏离 1〕= §2.2 text_primary 亮色合成参考
    },
    "dark": {
        "bg_window": "#323232",
        "bg_sidebar": "#28282A",           # 比 window 更深一档（Sonoma 惯例）
        "bg_content": "#1E1E1E",
        "bg_card": "#1E1E1E",
        "bg_card_elevated": "#2C2C2E",     # 〔文献〕iOS systemGray5 dark
        "bg_toolbar": "#323232",
        "bg_field": "#1E1E1E",
        "bg_process_panel": "#28282A",
        "text_primary": "rgba(255,255,255,85%)",
        "text_secondary": "rgba(255,255,255,55%)",
        "text_tertiary": "rgba(255,255,255,26%)",
        "text_quaternary": "rgba(255,255,255,10%)",
        "text_placeholder": "rgba(255,255,255,25%)",
        "text_disabled": "rgba(255,255,255,25%)",
        "text_on_accent": "#FFFFFF",
        "separator": "#464646",
        "border_control": "#48484A",
        "border_card": "rgba(255,255,255,10%)",
        "accent_blue": "#0A84FF",
        "accent_blue_hover": "#0977E6",    # 〔计算〕darken 10%
        "accent_blue_pressed": "#086ACC",  # 〔计算〕darken 20%
        "success_green": "#32D74B",
        "warning_orange": "#FF9F0A",
        "danger_red": "#FF453A",
        "accent_indigo": "#5E5CE6",
        "bg_selection": "#0A84FF",
        "bg_selection_unemphasized": "#464646",
        "bg_hover": "rgba(255,255,255,8%)",
        "bg_pressed": "rgba(255,255,255,10%)",
        "bg_tinted": "rgba(10,132,255,15%)",
        "bg_tinted_hover": "rgba(10,132,255,20%)",   # 〔计算〕§5.3 机制 + §2.4 暗色通道
        "bg_tinted_pressed": "rgba(10,132,255,25%)",  # 〔计算〕同上
        "focus_ring": "rgba(26,169,255,30%)",
        "focus_ring_solid": "rgba(10,132,255,65%)",
        "bg_overlay": "rgba(0,0,0,40%)",
        "badge_neutral_bg": "rgba(255,255,255,8%)",
        # §5.8 只给了亮色值；暗色按「语义色@15%」机制由 §2.4 暗色通道派生〔计算〕
        "badge_src_bg": "rgba(10,132,255,15%)",
        "badge_src_fg": "#0A84FF",
        "badge_inst_bg": "rgba(94,92,230,15%)",
        "badge_inst_fg": "#5E5CE6",
        "badge_running_bg": "rgba(50,215,75,15%)",
        "badge_running_fg": "#32D74B",
        "badge_failed_bg": "rgba(255,69,58,15%)",
        "badge_failed_fg": "#FF453A",
        "row_running_bg": "rgba(50,215,75,8%)",      # 〔计算〕§5.10 机制
        "scrollbar_handle": "rgba(255,255,255,25%)",
        "scrollbar_handle_hover": "rgba(255,255,255,40%)",
        "tooltip_bg": "#2C2C2E",                     # 〔偏离 1〕= §2.1 bg_card_elevated dark
    },
}

# ---------------------------------------------------------------------------
# §4.2 圆角 / §4.3 内边距 / §5 尺寸数值（px，均来自规范表）
# ---------------------------------------------------------------------------
RADIUS = {  # §4.2 圆角表
    "small": 4,           # 分段控件选中块、小控件
    "control": 6,         # 按钮、输入框、下拉框、搜索框
    "card": 10,           # 卡片、inset grouped 容器、菜单、弹层
    "window": 10,         # 仅 frameless 自绘窗（默认不启用 §6.11）
    "sidebar_sel": 6,     # 侧栏选中圆角条（=control 档）
    "switch_track": 11,   # 开关轨道 22/2 全圆
    "badge": 9,           # 徽标胶囊 18/2 全圆
}
ROW_HEIGHTS = {"sidebar": 28, "list": 32, "list_compact": 24, "list_min": 18}  # §5.1/§5.6
CONTROL_HEIGHT = 24      # §5.2/§5.5 控件高（搜索框/按钮 regular/输入框）
TOOLBAR_HEIGHT = 52      # §5.2/§7
SWITCH = {"w": 38, "h": 22}  # §5.4 轨道
SCROLLBAR_W = 8          # §5.11

# §3.3 等宽链（日志/命令）
MONO_STACK = '"SF Mono", "JetBrains Mono", "Noto Sans Mono", "DejaVu Sans Mono", monospace'
# §3.1 字体链：任务链（"Inter, Noto Sans, Noto Sans CJK SC, sans-serif"）并入规范实测链
FONT_STACK_CSS = '"SF Pro Text", "Inter", "Noto Sans", "DejaVu Sans", "Noto Sans CJK SC", sans-serif'
FONT_FAMILIES = ["Inter", "Noto Sans", "DejaVu Sans", "Noto Sans CJK SC", "sans-serif"]
BODY_PT = 13  # §3.2 HIG body 13pt（pt≤13 → px=pt+1，QSS 内用 14px）


_CURRENT = {"theme": "light"}     # 最近一次 apply_theme 的主题（供自绘/状态色取 token）

#: 勾选态的白色对勾图（16x16 PNG；纯 QSS 画不出对勾，见 design-spec §5.4 偏离）。
#: 从 `src/fast_ros2_launch/gui/themes.py` 上溯 3 层到工程根；包装器/桌面入口都从源码运行，
#: 找不到就退回「蓝底无勾」样式（不会崩）。
_CHECK_ICON_PATH = Path(__file__).resolve().parents[3] / "assets" / "icons" / "check.png"
_CHECK_ICON = _CHECK_ICON_PATH.as_posix() if _CHECK_ICON_PATH.is_file() else ""


def current_tokens() -> dict:
    """当前生效主题的 token 表（尚未 apply 过时返回 light）。

    供需要按 token 取色的自绘/状态样式使用（如运行面板状态点颜色）。
    """
    return TOKENS[_CURRENT["theme"]]


def build_qss(theme: str) -> str:
    """按 token 渲染完整 QSS。theme 取值 "light" / "dark"。

    所有颜色均从 ``TOKENS`` 插值（无手写魔法色）；几何值来自 RADIUS/ROW_HEIGHTS 等规范常量。
    """
    if theme not in TOKENS:
        raise ValueError(f"unknown theme {theme!r}; expected one of {sorted(TOKENS)}")
    T = TOKENS[theme]
    check_img = f' image: url("{_CHECK_ICON}");' if _CHECK_ICON else ""
    rc = f"{RADIUS['control']}px"
    rc_s = f"{RADIUS['sidebar_sel']}px"
    rcard = f"{RADIUS['card']}px"

    parts = [
        f"/* fast-ros2-launch · Apple 风格主题 · theme={theme} · 生成自 design-spec.md §2–§5 */",
        # ---- 全局基础（§3.1/§3.2/§2.2）----
        f"QWidget {{ font-family: {FONT_STACK_CSS}; font-size: 14px; color: {T['text_primary']}; }}",
        f"QMainWindow, QDialog {{ background: {T['bg_window']}; }}",
        # ---- §5.1 侧栏 source list ----
        f"QFrame#sidebar {{ background: {T['bg_sidebar']}; border-right: 1px solid {T['separator']}; }}",
        "QTreeView { background: transparent; border: none; }",
        "QTreeView::branch { background: transparent; }",
        (f"QTreeView::item {{ height: {ROW_HEIGHTS['sidebar']}px; padding-left: 8px; padding-right: 8px; "
         f"border-radius: {rc_s}; color: {T['text_primary']}; font-size: 14px; }}"),
        f"QTreeView::item:hover {{ background: {T['bg_hover']}; }}",
        (f"QTreeView::item:selected {{ background: {T['bg_selection']}; color: {T['text_on_accent']}; "
         f"border-radius: {rc_s}; }}"),
        (f"QLabel#sidebar_group {{ font-size: 11px; font-weight: 500; color: {T['text_tertiary']}; "
         "padding: 12px 16px 4px 16px; }"),  # §3.2 caption_2 11px/500
        # ---- §5.2 工具栏 + 搜索框 ----
        (f"QToolBar {{ background: {T['bg_toolbar']}; border: none; border-bottom: 1px solid {T['separator']}; "
         "spacing: 4px; padding: 4px 8px; }"),
        f"QToolBar::separator {{ width: 1px; background: {T['separator']}; margin: 4px 8px; }}",
        (f"QToolBar QToolButton {{ background: transparent; border: none; border-radius: {rc}; "
         f"padding: 4px 8px; color: {T['text_primary']}; font-size: 14px; }}"),
        f"QToolBar QToolButton:hover {{ background: {T['bg_hover']}; }}",
        f"QToolBar QToolButton:pressed {{ background: {T['bg_pressed']}; }}",
        f"QToolBar QToolButton:checked {{ background: {T['bg_tinted']}; color: {T['accent_blue']}; }}",
        (f"QFrame#toolbar {{ background: {T['bg_toolbar']}; border-bottom: 1px solid {T['separator']}; "
         f"min-height: {TOOLBAR_HEIGHT}px; max-height: {TOOLBAR_HEIGHT}px; }}"),
        # 搜索框复用 QLineEdit bezel（§5.5）；放大镜由代码 addAction 添加（§5.2）
        (f"QLineEdit {{ background: {T['bg_field']}; border: 1px solid {T['border_control']}; "
         f"border-radius: {rc}; min-height: {CONTROL_HEIGHT}px; max-height: {CONTROL_HEIGHT}px; "
         f"padding: 0 8px; font-size: 14px; color: {T['text_primary']}; "
         f"selection-background-color: {T['accent_blue']}; selection-color: {T['text_on_accent']}; "
         f"placeholder-text-color: {T['text_placeholder']}; }}"),
        # focus 环 2px 实边 + padding −1 防跳动（§6.4 降级）
        f"QLineEdit:focus {{ border: 2px solid {T['focus_ring_solid']}; padding: 0 7px; }}",
        f"QLineEdit[error=\"true\"] {{ border: 1px solid {T['danger_red']}; }}",  # §5.5 错误态
        # ---- §5.5 下拉/步进框：与 QLineEdit bezel 同族（v0.4 美化）----
        (f"QComboBox {{ background: {T['bg_field']}; border: 1px solid {T['border_control']}; "
         f"border-radius: {rc}; min-height: {CONTROL_HEIGHT}px; max-height: {CONTROL_HEIGHT}px; "
         f"padding: 0 8px; color: {T['text_primary']}; font-size: 14px; selection-background-color: "
         f"{T['bg_selection']}; selection-color: {T['text_on_accent']}; }}"),
        f"QComboBox:focus {{ border: 2px solid {T['focus_ring_solid']}; padding: 0 7px; }}",
        f"QComboBox QAbstractItemView {{ background: {T['bg_window']}; border: 1px solid {T['border_card']}; "
        f"border-radius: {rc}; selection-background-color: {T['bg_selection']}; "
        f"selection-color: {T['text_on_accent']}; }}",
        (f"QSpinBox, QDoubleSpinBox {{ background: {T['bg_field']}; border: 1px solid {T['border_control']}; "
         f"border-radius: {rc}; min-height: {CONTROL_HEIGHT}px; max-height: {CONTROL_HEIGHT}px; "
         f"padding: 0 6px; color: {T['text_primary']}; font-size: 14px; }}"),
        f"QSpinBox:focus, QDoubleSpinBox:focus {{ border: 2px solid {T['focus_ring_solid']}; }}",
        # ---- QSplitter hairline（v0.4 美化：1px 分隔而非默认粗条）----
        (f"QSplitter::handle {{ background: {T['separator']}; }}"),
        "QSplitter::handle:horizontal { width: 1px; }",
        "QSplitter::handle:vertical { height: 1px; }",
        # ---- §5.3 按钮三档 ----
        # 必须显式写 border，否则原生边框盖住 background（§5.3〔手册〕）
        (f"QPushButton {{ background: transparent; color: {T['text_primary']}; border: none; "
         f"border-radius: {rc}; min-height: {CONTROL_HEIGHT}px; padding: 0 12px; font-size: 14px; }}"),
        f"QPushButton:default {{ background: {T['accent_blue']}; color: {T['text_on_accent']}; }}",
        f"QPushButton:default:hover {{ background: {T['accent_blue_hover']}; }}",
        f"QPushButton:default:pressed {{ background: {T['accent_blue_pressed']}; }}",
        f"QPushButton:disabled {{ background: {T['badge_neutral_bg']}; color: {T['text_disabled']}; }}",
        # .filled/.tinted/.plain 是任务字面类选择器（Qt 按类名匹配，通常不命中）；
        # 实际生效的是 §5.3 动态属性 [variant="..."]（规范认可写法）〔偏离 3〕
        (f"QPushButton[variant=\"filled\"], QPushButton.filled {{ background: {T['accent_blue']}; "
         f"color: {T['text_on_accent']}; border: none; border-radius: {rc}; "
         f"min-height: {CONTROL_HEIGHT}px; padding: 0 12px; font-size: 14px; font-weight: 500; }}"),
        f"QPushButton[variant=\"filled\"]:hover, QPushButton.filled:hover {{ background: {T['accent_blue_hover']}; }}",
        f"QPushButton[variant=\"filled\"]:pressed, QPushButton.filled:pressed {{ background: {T['accent_blue_pressed']}; }}",
        (f"QPushButton[variant=\"filled\"]:disabled, QPushButton.filled:disabled "
         f"{{ background: {T['badge_neutral_bg']}; color: {T['text_disabled']}; }}"),
        (f"QPushButton[variant=\"tinted\"], QPushButton.tinted {{ background: {T['bg_tinted']}; "
         f"color: {T['accent_blue']}; border: none; border-radius: {rc}; "
         f"min-height: {CONTROL_HEIGHT}px; padding: 0 12px; font-size: 14px; font-weight: 500; }}"),
        f"QPushButton[variant=\"tinted\"]:hover, QPushButton.tinted:hover {{ background: {T['bg_tinted_hover']}; }}",
        f"QPushButton[variant=\"tinted\"]:pressed, QPushButton.tinted:pressed {{ background: {T['bg_tinted_pressed']}; }}",
        (f"QPushButton[variant=\"tinted\"]:disabled, QPushButton.tinted:disabled "
         f"{{ background: {T['badge_neutral_bg']}; color: {T['text_disabled']}; }}"),
        (f"QPushButton[variant=\"plain\"], QPushButton.plain {{ background: transparent; "
         f"color: {T['text_primary']}; border: none; border-radius: {rc}; "
         f"min-height: {CONTROL_HEIGHT}px; padding: 0 12px; font-size: 14px; }}"),
        (f"QPushButton[variant=\"plain\"]:hover, QPushButton.plain:hover "
         f"{{ background: {T['bg_hover']}; }}"),
        (f"QPushButton[variant=\"plain\"]:pressed, QPushButton.plain:pressed "
         f"{{ background: {T['bg_pressed']}; }}"),
        (f"QPushButton[variant=\"plain\"]:disabled, QPushButton.plain:disabled "
         f"{{ color: {T['text_disabled']}; background: transparent; }}"),
        # ---- §5.4/任务 QCheckBox：方形圆角盒 + iOS switch 轨道（动画留给代码）----
        (f"QCheckBox {{ spacing: 6px; color: {T['text_primary']}; font-size: 14px; }}"),
        (f"QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid {T['border_control']}; "
         f"border-radius: {RADIUS['small']}px; background: {T['bg_field']}; }}"),
        f"QCheckBox::indicator:hover {{ border: 1px solid {T['accent_blue']}; }}",
        (f"QCheckBox::indicator:checked {{ background: {T['accent_blue']}; "
         f"border: 1px solid {T['accent_blue']};{check_img} }}"),
        (f"QCheckBox::indicator:disabled {{ background: {T['bg_hover']}; "
         f"border: 1px solid {T['border_control']}; }}"),
        # 禁用但已勾选（运行中步骤列表只读）：仍保留对勾，不能显示成空框（用户反馈 U7）
        (f"QCheckBox::indicator:checked:disabled {{ background: {T['accent_blue']}; "
         f"border: 1px solid {T['accent_blue']};{check_img} }}"),
        # 对勾图形需图标资源/自绘（纯 QSS 画不出）；#switch 只给轨道两态〔偏离：动画留代码 §5.4 方案 B〕
        (f"QCheckBox#switch::indicator {{ width: {SWITCH['w']}px; height: {SWITCH['h']}px; border: none; "
         f"border-radius: {RADIUS['switch_track']}px; background: {T['bg_pressed']}; }}"),
        f"QCheckBox#switch::indicator:checked {{ background: {T['accent_blue']}; }}",
        f"QCheckBox#switch::indicator:disabled {{ background: {T['badge_neutral_bg']}; }}",
        # ---- QListWidget 可勾选 item 的指示器（V2：列表项 enabled 勾选；亮色/暗色都要可辨）----
        (f"QListWidget::indicator {{ width: 16px; height: 16px; "
         f"border: 1px solid {T['border_control']}; border-radius: {RADIUS['small']}px; "
         f"background: {T['bg_field']}; }}"),
        f"QListWidget::indicator:hover {{ border: 1px solid {T['accent_blue']}; }}",
        (f"QListWidget::indicator:checked {{ background: {T['accent_blue']}; "
         f"border: 1px solid {T['accent_blue']};{check_img} }}"),
        (f"QListWidget::indicator:disabled {{ background: {T['bg_hover']}; "
         f"border: 1px solid {T['border_control']}; }}"),
        # 运行中整个协议页被禁用了：已勾选的步骤仍要显示勾（不能变成空框，U7）
        (f"QListWidget::indicator:checked:disabled {{ background: {T['accent_blue']}; "
         f"border: 1px solid {T['accent_blue']};{check_img} }}"),
        # ---- 通用多行文本（协议面板的 setups / write content；暗色不再白底白字）----
        (f"QPlainTextEdit, QTextEdit {{ background: {T['bg_field']}; color: {T['text_primary']}; "
         f"border: 1px solid {T['separator']}; border-radius: 8px; padding: 6px; "
         f"selection-background-color: {T['accent_blue']}; "
         f"selection-color: {T['text_on_accent']}; }}"),
        # ---- §5.5 下拉框 / 数字框 ----
        (f"QComboBox, QSpinBox, QDoubleSpinBox {{ background: {T['bg_field']}; "
         f"border: 1px solid {T['border_control']}; border-radius: {rc}; "
         f"min-height: {CONTROL_HEIGHT}px; max-height: {CONTROL_HEIGHT}px; padding: 0 8px; "
         f"font-size: 14px; color: {T['text_primary']}; "
         f"selection-background-color: {T['accent_blue']}; selection-color: {T['text_on_accent']}; "
         f"placeholder-text-color: {T['text_placeholder']}; }}"),
        (f"QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus "
         f"{{ border: 2px solid {T['focus_ring_solid']}; padding: 0 7px; }}"),
        (f"QComboBox[error=\"true\"], QSpinBox[error=\"true\"], QDoubleSpinBox[error=\"true\"] "
         f"{{ border: 1px solid {T['danger_red']}; }}"),
        "QComboBox::drop-down { border: none; width: 20px; }",
        # down-arrow：无内置 SVG 资源（:/icons 不存在），走 Fusion 默认箭头
        "QComboBox::down-arrow { width: 10px; height: 10px; }",
        ("QSpinBox::up-button, QSpinBox::down-button, "
         "QDoubleSpinBox::up-button, QDoubleSpinBox::down-button "
         "{ width: 16px; border: none; background: transparent; }"),
        # 下拉弹窗是独立顶层窗口，border-radius 不裁切外框（§6.3，接受直角）
        (f"QComboBox QAbstractItemView {{ background: {T['bg_card_elevated']}; "
         f"border: 1px solid {T['border_control']}; border-radius: {rcard}; padding: 6px; "
         f"color: {T['text_primary']}; selection-background-color: {T['bg_selection']}; "
         f"selection-color: {T['text_on_accent']}; }}"),
        # ---- §5.6 列表与表格（inset grouped 卡片式）----
        "QListView, QListWidget { background: transparent; border: none; }",
        (f"QListView::item, QListWidget::item {{ height: {ROW_HEIGHTS['list']}px; "
         f"border-radius: {rc}; padding: 0 12px; color: {T['text_primary']}; font-size: 14px; }}"),
        f"QListView::item:hover, QListWidget::item:hover {{ background: {T['bg_hover']}; }}",
        (f"QListView::item:selected, QListWidget::item:selected "
         f"{{ background: {T['bg_selection']}; color: {T['text_on_accent']}; }}"),
        f"QFrame#launch_card {{ background: {T['bg_card']}; border: 1px solid {T['border_card']}; "
        f"border-radius: {rcard}; }}",
        "QListView#launch_list { background: transparent; border: none; padding: 10px; }",
        # 斑马纹仅当代码 setAlternatingRowColors(True) 时生效（规范默认关闭 §5.6）；
        # 网格线隐藏：transparent（§5.6「网格线隐藏」+ 任务要求）
        (f"QTableView, QTableWidget {{ background: transparent; border: none; "
         f"alternate-background-color: {T['bg_card_elevated']}; gridline-color: transparent; }}"),
        (f"QTableView::item, QTableWidget::item {{ border-radius: {rc}; padding: 0 12px; "
         f"color: {T['text_primary']}; font-size: 14px; }}"),
        (f"QTableView::item:hover, QTableWidget::item:hover {{ background: {T['bg_hover']}; }}"),
        (f"QTableView::item:selected, QTableWidget::item:selected "
         f"{{ background: {T['bg_selection']}; color: {T['text_on_accent']}; }}"),
        # ::item 的 height 对表格行高无效：行高由代码 verticalHeader().setDefaultSectionSize(32) 控制（§5.6）
        (f"QHeaderView::section {{ background: transparent; border: none; "
         f"border-bottom: 1px solid {T['separator']}; color: {T['text_secondary']}; "
         f"font-size: 12px; padding: 4px 12px; }}"),
        f"QHeaderView::section:hover {{ background: {T['bg_hover']}; }}",
        # ---- 运行面板容器（v0.4 美化：与主区 hairline 分隔 + 浅卡片底）----
        (f"QFrame#run_panel {{ background: {T['bg_card']}; border-top: 1px solid {T['separator']}; }}"),
        # ---- 滚动容器透明（否则暗色下 QScrollArea viewport / 表头会出现白块）----
        ("QScrollArea { background: transparent; border: none; }"),
        ("QScrollArea > QWidget > QWidget { background: transparent; }"),
        (f"QHeaderView::section {{ background: {T['bg_toolbar']}; color: {T['text_secondary']};"
         f" border: none; border-bottom: 1px solid {T['separator']}; padding: 6px 8px; }}"),
        (f"QTableCornerButton::section {{ background: {T['bg_toolbar']}; border: none; }}"),
        # ---- 运行输出视图（v0.9：暗色下曾白底白字，必须显式给背景/前景）----
        f'QPlainTextEdit[mono="true"] {{ font-family: {MONO_STACK}; font-size: 13px; }}',
        (f"QPlainTextEdit#logView {{"
         f" background: {T['bg_field']}; color: {T['text_primary']};"
         f" border: 1px solid {T['separator']}; border-radius: 8px;"
         f" padding: 8px; selection-background-color: {T['accent_blue']}; }}"),
        # ---- 参数表单容器（v0.6：左 hairline 分隔 + 内边距，避免贴中间页边沿）----
        (f"QWidget#argForm {{ background: {T['bg_window']}; border-left: 1px solid {T['separator']}; }}"),
        # ---- 启动协议面板 + QTabWidget（V2）：暗色下必须显式给背景/文字，否则白底白字 ----
        (f"QWidget#protocolPanel {{ background: {T['bg_window']}; }}"),
        (f"QTabWidget::pane {{ border: none; background: {T['bg_window']}; }}"),
        (f"QTabBar::tab {{ background: transparent; color: {T['text_secondary']}; "
         f"padding: 6px 12px; border: none; border-bottom: 2px solid transparent; font-size: 14px; }}"),
        (f"QTabBar::tab:selected {{ color: {T['text_primary']}; "
         f"border-bottom: 2px solid {T['accent_blue']}; }}"),
        f"QTabBar::tab:hover {{ background: {T['bg_hover']}; }}",
        "QTableCornerButton::section { background: transparent; border: none; }",
        f"QTableCornerButton::section {{ background: transparent; border: none; "
        f"border-bottom: 1px solid {T['separator']}; }}",
        # ---- §5.11 滚动条（macOS overlay：细、圆角、无按钮、轨道透明）----
        (f"QScrollBar:vertical {{ background: transparent; width: {SCROLLBAR_W}px; margin: 0; }}"),
        (f"QScrollBar::handle:vertical {{ background: {T['scrollbar_handle']}; "
         f"border-radius: {RADIUS['small']}px; min-height: 24px; }}"),
        f"QScrollBar::handle:vertical:hover {{ background: {T['scrollbar_handle_hover']}; }}",
        (f"QScrollBar:horizontal {{ background: transparent; height: {SCROLLBAR_W}px; margin: 0; }}"),
        (f"QScrollBar::handle:horizontal {{ background: {T['scrollbar_handle']}; "
         f"border-radius: {RADIUS['small']}px; min-width: 24px; }}"),
        f"QScrollBar::handle:horizontal:hover {{ background: {T['scrollbar_handle_hover']}; }}",
        "QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }",
        "QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }",
        "QScrollBar::up-arrow, QScrollBar::down-arrow, QScrollBar::left-arrow, QScrollBar::right-arrow { width: 0; height: 0; }",
        # ---- QStatusBar（底部面板档）+ QGroupBox（卡片感：hairline + 圆角 + 浅背景）----
        (f"QStatusBar {{ background: {T['bg_process_panel']}; border-top: 1px solid {T['separator']}; "
         f"color: {T['text_secondary']}; font-size: 12px; }}"),
        "QStatusBar::item { border: none; }",
        f"QStatusBar QLabel {{ color: {T['text_secondary']}; }}",
        (f"QGroupBox {{ background: {T['bg_card']}; border: 1px solid {T['border_card']}; "
         f"border-radius: {rcard}; margin-top: 14px; padding: 20px 24px 16px 24px; "
         f"font-size: 14px; color: {T['text_primary']}; }}"),
        (f"QGroupBox::title {{ subcontrol-origin: margin; subcontrol-position: top left; left: 16px; "
         f"padding: 0 6px; background: {T['bg_card']}; color: {T['text_primary']}; "
         "font-weight: 700; font-size: 14px; }"),
        # ---- QToolTip（任务：深底浅字；§5.11 片段为浅底，故偏离，底色就近取规范色板〔偏离 1〕）----
        f"QToolTip {{ background: {T['tooltip_bg']}; color: {T['text_on_accent']}; "
        f"border: 1px solid {T['border_control']}; border-radius: {rc}; "
        "padding: 4px 8px; font-size: 12px; }",
        # ---- §5.7 参数表单 ----
        f"QLabel#form_label {{ font-size: 14px; color: {T['text_primary']}; }}",
        f"QLabel#form_hint {{ font-size: 12px; color: {T['text_tertiary']}; padding-top: 2px; }}",
        (f"QLabel#emptyState {{ font-size: 14px; color: {T['text_tertiary']}; padding: 40px 0;"
         f" background: transparent; }}"),
        f"QLabel#required_mark {{ color: {T['danger_red']}; font-size: 14px; font-weight: 700; }}",
        f"QLabel#form_section {{ font-size: 14px; font-weight: 700; color: {T['text_primary']}; padding: 8px 0; }}",
        # ---- §5.8 徽标 badge（胶囊；tinted 机制）----
        (f"QLabel#badge {{ border-radius: {RADIUS['badge']}px; min-height: 18px; max-height: 18px; "
         f"padding: 0 8px; font-size: 11px; font-weight: 500; background: {T['badge_neutral_bg']}; "
         f"color: {T['text_secondary']}; }}"),
        f"QLabel#badge[kind=\"src\"] {{ background: {T['badge_src_bg']}; color: {T['badge_src_fg']}; }}",
        f"QLabel#badge[kind=\"inst\"] {{ background: {T['badge_inst_bg']}; color: {T['badge_inst_fg']}; }}",
        f"QLabel#badge[kind=\"running\"] {{ background: {T['badge_running_bg']}; color: {T['badge_running_fg']}; }}",
        f"QLabel#badge[kind=\"failed\"] {{ background: {T['badge_failed_bg']}; color: {T['badge_failed_fg']}; }}",
        f"QLabel#status_dot {{ min-width: 8px; max-width: 8px; min-height: 8px; max-height: 8px; "
        f"border-radius: {RADIUS['small']}px; background: {T['success_green']}; }}",
        # ---- §5.9 弹层（sheet；圆角画在内层 frame，外层 QDialog 只给背景色）----
        f"QWidget#overlay {{ background: {T['bg_overlay']}; }}",
        f"QFrame#sheet {{ background: {T['bg_window']}; border: 1px solid {T['border_card']}; "
        f"border-radius: {rcard}; }}",
        f"QLabel#sheet_title {{ font-size: 14px; font-weight: 700; color: {T['text_primary']}; "
        "qproperty-alignment: AlignCenter; }",
        f"QLabel#sheet_body {{ font-size: 14px; color: {T['text_primary']}; "
        "qproperty-alignment: AlignCenter; }",
        "QDialogButtonBox { button-layout: 1; }",  # MacLayout（§5.9〔手册〕）
        # ---- §5.10 底部运行面板 ----
        f"QFrame#process_panel {{ background: {T['bg_process_panel']}; border-top: 1px solid {T['separator']}; }}",
        (f"QFrame#process_row {{ background: transparent; border-left: 3px solid transparent; "
         f"min-height: {ROW_HEIGHTS['list']}px; }}"),
        f"QFrame#process_row:hover {{ background: {T['bg_hover']}; }}",
        f"QFrame#process_row[running=\"true\"] {{ border-left: 3px solid {T['success_green']}; "
        f"background: {T['row_running_bg']}; }}",
        f"QFrame#process_row[failed=\"true\"] {{ border-left: 3px solid {T['danger_red']}; }}",
        f"QLabel#proc_cmd {{ font-family: {MONO_STACK}; font-size: 12px; color: {T['text_tertiary']}; }}",
        f"QLabel#proc_time {{ font-family: {MONO_STACK}; font-size: 12px; color: {T['text_secondary']}; }}",
        (f"QPushButton#stop_btn {{ background: transparent; border: none; border-radius: {rc}; "
         "min-width: 20px; max-width: 20px; min-height: 20px; max-height: 20px; "
         f"color: {T['text_secondary']}; }}"),
        f"QPushButton#stop_btn:hover {{ background: {T['badge_failed_bg']}; color: {T['danger_red']}; }}",
        # ---- 弹出菜单（来源 8 菜单 13pt；§6.3 顶层圆角不裁切，接受）----
        f"QMenu {{ background: {T['bg_card_elevated']}; border: 1px solid {T['border_control']}; "
        f"border-radius: {rcard}; padding: 6px; font-size: 13px; }}",
        f"QMenu::item {{ padding: 4px 12px; border-radius: {rc}; color: {T['text_primary']}; }}",
        f"QMenu::item:selected {{ background: {T['bg_selection']}; color: {T['text_on_accent']}; }}",
        f"QMenu::separator {{ height: 1px; background: {T['separator']}; margin: 4px 8px; }}",
    ]
    return "\n".join(parts)


def _pick_font_family() -> str:
    """按优先级挑第一个本机存在的字体族（任务要求；QSS 的 font-family 列表 Qt 不保证回退）。"""
    installed = set(QFontDatabase.families())
    for fam in FONT_FAMILIES:
        if fam in installed:
            return fam
    return "sans-serif"  # 交给 fontconfig 默认映射


def apply_theme(app: QApplication, theme: str) -> None:
    """安装主题：QSS + 字体回退链（中文回退 Noto Sans CJK SC）+ 默认字号 13pt（§3.2 body）。"""
    if theme not in TOKENS:
        raise ValueError(f"unknown theme {theme!r}; expected one of {sorted(TOKENS)}")
    family = _pick_font_family()
    font = QFont(family, BODY_PT)
    if hasattr(font, "setFamilies"):  # Qt ≥ 6.0：显式字形回退链，中文落到 Noto Sans CJK SC
        chain = [f for f in FONT_FAMILIES if f != family]
        font.setFamilies([family, *chain])
    app.setFont(font)
    # PyQt6 的 setStyle 不接受字符串（PyQt5 才支持）→ 必须传 QStyle 对象，否则点主题必崩
    from PyQt6.QtWidgets import QStyleFactory
    _style = QStyleFactory.create("Fusion")
    if _style is not None:
        app.setStyle(_style)
    _CURRENT["theme"] = theme
    app.setStyleSheet(build_qss(theme))


if __name__ == "__main__":
    # 演示：offscreen 建 QApplication（仅演示块设置，绝不污染库 import），
    # 两套主题各生成一次并 setStyleSheet（Qt 真实解析 QSS），打印长度证明可生成。
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _app = QApplication([])
    for _theme in ("light", "dark"):
        _qss = build_qss(_theme)
        _app.setStyleSheet(_qss)
        print(f"{_theme:5s} QSS: {len(_qss):5d} chars, {len(_qss.encode('utf-8')):6d} bytes")
    print("ok: both themes rendered without KeyError")