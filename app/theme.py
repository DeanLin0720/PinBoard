"""色票、字型與全域 QSS 樣式（深色／淺色，可跟隨 Windows）。"""
from __future__ import annotations

import sys

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication, QMenu, QWidget

# ---------------------------------------------------------------- 基本色
BG_MAIN = "#121317"
TEXT_MAIN = "#E6E7EB"
TEXT_DIM = "#8A8F99"
TEXT_FAINT = "#727782"
TOOLBAR_BG = "#17191E"
TOOLBAR_BORDER = "#23262C"
BOARD_BG = "#14161A"
BOARD_DOT = "#3A3F49"
LINK_COLOR = "#8AB8F5"
TEXT_SOFT = "#C3C7CF"
CODE_FG = "#F0C674"
MODE = "dark"            # 目前實際使用的主題：dark / light

FONT_FAMILIES = ["Inter", "Microsoft JhengHei UI", "Microsoft JhengHei", "Noto Sans TC", "sans-serif"]

# ---------------------------------------------------------------- 便利貼色票
NOTE_COLORS: dict[str, dict[str, str]] = {
    "yellow": {"bg": "#2B2719", "bd": "#463D24", "ac": "#E8C547", "fg": "#F2E7C2"},
    "blue":   {"bg": "#1B2430", "bd": "#2B3D52", "ac": "#6AA8F0", "fg": "#D6E6FA"},
    "green":  {"bg": "#1C2922", "bd": "#2C4537", "ac": "#5FC28E", "fg": "#D3F0DF"},
    "pink":   {"bg": "#2C1D26", "bd": "#4A2E3E", "ac": "#E87FAF", "fg": "#F6D5E5"},
    "purple": {"bg": "#231E31", "bd": "#3A3150", "ac": "#A68BF0", "fg": "#E2DAFB"},
    "orange": {"bg": "#2C2219", "bd": "#4A3828", "ac": "#EE9A55", "fg": "#F7DEC6"},
}
COLOR_ORDER = ["yellow", "blue", "green", "pink", "purple", "orange"]
COLOR_LABELS = {
    "yellow": "黃色", "blue": "藍色", "green": "綠色",
    "pink": "粉紅色", "purple": "紫色", "orange": "橘色",
}
DEFAULT_COLOR = {"text": "yellow", "img": "green", "link": "blue", "file": "purple"}
TYPE_LABELS = {"text": "文字", "img": "圖片", "link": "網址", "file": "檔案"}
DEFAULT_WIDTH = {"text": 240.0, "img": 240.0, "link": 260.0, "file": 260.0}

_qcolor_cache: dict[str, dict[str, QColor]] = {}

# ---------------------------------------------------------------- 淺色主題
_DARK_CONST = dict(BG_MAIN=BG_MAIN, TEXT_MAIN=TEXT_MAIN, TEXT_DIM=TEXT_DIM, TEXT_FAINT=TEXT_FAINT,
                   TOOLBAR_BG=TOOLBAR_BG, TOOLBAR_BORDER=TOOLBAR_BORDER, BOARD_BG=BOARD_BG,
                   BOARD_DOT=BOARD_DOT, LINK_COLOR=LINK_COLOR, TEXT_SOFT=TEXT_SOFT, CODE_FG=CODE_FG)
# 淺色主題用偏暖的紙張色（不是純白、冷灰），長時間看比較不刺眼
_LIGHT_CONST = dict(BG_MAIN="#EFECE6", TEXT_MAIN="#24211D", TEXT_DIM="#6E6960", TEXT_FAINT="#8E887E",
                    TOOLBAR_BG="#F8F6F2", TOOLBAR_BORDER="#DCD7CE", BOARD_BG="#E7E3DB",
                    BOARD_DOT="#C4BDB0", LINK_COLOR="#2F6FC9", TEXT_SOFT="#3F3A33", CODE_FG="#9A5B00")
_DARK_NOTES = {k: dict(v) for k, v in NOTE_COLORS.items()}
_LIGHT_NOTES = {
    "yellow": {"bg": "#FCF0BE", "bd": "#E3CC78", "ac": "#B8900A", "fg": "#4A3E12"},
    "blue":   {"bg": "#DDE9F8", "bd": "#AEC7E8", "ac": "#2F74C9", "fg": "#1E3550"},
    "green":  {"bg": "#DAF0E2", "bd": "#A7D3B9", "ac": "#24935A", "fg": "#183A28"},
    "pink":   {"bg": "#F9DFEA", "bd": "#E8B3CA", "ac": "#C8497F", "fg": "#4D1D33"},
    "purple": {"bg": "#E8E1F9", "bd": "#C6B8EE", "ac": "#7558D6", "fg": "#2F2550"},
    "orange": {"bg": "#FBE3CF", "bd": "#EBBE97", "ac": "#C96A1E", "fg": "#4A2C12"},
}
# 深色樣式裡出現的顏色 → 淺色主題的對應色
_LIGHT_MAP = {
    "#121317": "#F3F4F6", "#E6E7EB": "#1F2329", "#23262C": "#FFFFFF", "#30343B": "#D0D4DA",
    "#17191E": "#FFFFFF", "#E8C547": "#C99A06", "#5C616B": "#A0A5AE", "#B9BDC6": "#4A505A",
    "#1F2228": "#FFFFFF", "#2A2E35": "#D5D8DE", "#3E4450": "#9AA1AD", "#3A4A63": "#CFE0F7",
    "#8A8F99": "#6B717C", "#262A31": "#DADDE2", "#1A1C21": "#FFFFFF", "#22252B": "#EEF0F3",
    "#2D3139": "#E3E6EA", "#3A3F48": "#B9BEC6", "#A3A8B2": "#5A606B", "#F1F2F5": "#111418",
    "#3A3320": "#FFF3C4", "#F5D865": "#9A7209", "#2F333B": "#D5D8DE", "#1E2126": "#E3E6EA",
    "#F0D060": "#B88C05", "#D6B43C": "#A47807", "#C3C7CF": "#3D434C", "#E06C6C": "#D04848",
    "#3A2326": "#FBE3E3", "#5A3036": "#F0B9B9", "#15171B": "#E9EBEE", "#23262D": "#FFFFFF",
    "#2E323A": "#D5D8DE", "#2C3038": "#F0F2F5", "#1C1F24": "#E3E6EA", "#1C1F25": "#FFFFFF",
    "#1D2026": "#F7F8FA", "#14161A": "#ECEEF1", "#3C414A": "#B0B5BD", "#0E0F12": "#C0C4CB",
    "#727782": "#8D929B", "#8AB8F5": "#2F6FC9", "#23262C80": "#FFFFFF80",
}


def _warm(c: str) -> str:
    """淺色主題的中性灰白改成偏暖的紙張色（純白改米白），有顏色的不動。"""
    body, alpha = c[:7], c[7:]
    r, g, b = (int(body[i:i + 2], 16) for i in (1, 3, 5))
    if max(r, g, b) - min(r, g, b) > 14 or (r + g + b) / 3 < 150:
        return c
    v = (r + g + b) / 3
    if v >= 254:
        return "#FAF8F4" + alpha
    t = min(1.0, (v - 150) / 100)          # 越亮越偏暖
    return "#{:02X}{:02X}{:02X}".format(min(255, round(v + 3 * t)), round(v), max(0, round(v - 7 * t))) + alpha


_LIGHT_MAP = {k: _warm(v) for k, v in _LIGHT_MAP.items()}
_LIGHT_MAP_UP = {k.upper(): v for k, v in _LIGHT_MAP.items()}


def hx(color: str) -> str:
    """把深色主題的色碼換成目前主題的色碼。"""
    if MODE != "light":
        return color
    return _LIGHT_MAP_UP.get(color.upper(), color)


def overlay(alpha: int) -> QColor:
    """滑鼠移過按鈕時的淡淡底色：深色主題用白、淺色主題用黑。"""
    return QColor(255, 255, 255, alpha) if MODE != "light" else QColor(0, 0, 0, max(8, round(alpha * 0.7)))


def code_bg() -> QColor:
    return QColor(0, 0, 0, 80) if MODE != "light" else QColor(0, 0, 0, 20)


def system_prefers_light() -> bool:
    """Windows「應用程式模式」是否為淺色。"""
    if sys.platform != "win32":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 1
    except OSError:
        return False


def resolve_mode(pref: str | None) -> str:
    """設定值（dark / light / system）→ 實際主題。"""
    if pref == "light":
        return "light"
    if pref == "system":
        return "light" if system_prefers_light() else "dark"
    return "dark"


def set_mode(mode: str) -> None:
    """切換色票（模組層級的常數與 NOTE_COLORS 會就地更新）。"""
    global MODE
    MODE = "light" if mode == "light" else "dark"
    consts = _LIGHT_CONST if MODE == "light" else _DARK_CONST
    globals().update(consts)
    src = _LIGHT_NOTES if MODE == "light" else _DARK_NOTES
    for k, v in src.items():
        NOTE_COLORS[k] = dict(v)
    _qcolor_cache.clear()


def _map_qss(qss: str) -> str:
    if MODE != "light":
        return qss
    import re
    return re.sub(r"#[0-9A-Fa-f]{6}\b", lambda m: _LIGHT_MAP_UP.get(m.group(0).upper(), m.group(0)), qss)


FONT_SCALE = 1.0       # 便利貼內文字體大小倍率（設定：外觀 → 字體大小）
FONT_SCALES = [(0.9, "小"), (1.0, "標準"), (1.15, "大"), (1.3, "特大")]


def _mix(a: QColor, b: QColor, t: float) -> QColor:
    """a 與 b 混色，t=0 為 a、t=1 為 b。"""
    return QColor(round(a.red() + (b.red() - a.red()) * t), round(a.green() + (b.green() - a.green()) * t),
                  round(a.blue() + (b.blue() - a.blue()) * t))


def is_custom_color(name: str | None) -> bool:
    return bool(name) and name.startswith("#") and QColor(name).isValid()


def _custom_colors(hexcode: str) -> dict[str, QColor]:
    """自訂顏色（#RRGGBB）：由強調色推出底色、邊框與文字色，深淺主題各自調整。"""
    ac = QColor(hexcode)
    if MODE == "light":
        h, s, l, _ = ac.getHslF()
        if l > 0.5:                     # 太亮的顏色在淺色底上看不清楚：壓暗當強調色
            ac = QColor.fromHslF(h, s, 0.42)
        bg = _mix(QColor(hexcode), QColor("#FCFAF6"), 0.78)
        bd = _mix(QColor(hexcode), QColor("#FCFAF6"), 0.55)
        fg = _mix(ac, QColor("#000000"), 0.6)
    else:
        h, s, l, _ = ac.getHslF()
        if l < 0.45:                    # 太暗的顏色在深色底上看不清楚：調亮當強調色
            ac = QColor.fromHslF(h, s, 0.62)
        base = QColor("#16181C")
        bg = _mix(base, ac, 0.13)
        bd = _mix(base, ac, 0.28)
        fg = _mix(ac, QColor("#FFFFFF"), 0.72)
    return {"bg": bg, "bd": bd, "ac": ac, "fg": fg}


def color_label(name: str) -> str:
    return COLOR_LABELS.get(name) or (f"自訂 {name.upper()}" if is_custom_color(name) else "")


def note_colors(name: str) -> dict[str, QColor]:
    """回傳某色票的 QColor（bg / bd / ac / fg）。可用色票名稱或自訂的 #RRGGBB；未知名稱退回 yellow。"""
    if name not in NOTE_COLORS and not is_custom_color(name):
        name = "yellow"
    cached = _qcolor_cache.get(name)
    if cached is None:
        if name in NOTE_COLORS:
            cached = {k: QColor(v) for k, v in NOTE_COLORS[name].items()}
        else:
            cached = _custom_colors(name)
        _qcolor_cache[name] = cached
    return cached


def make_font(px: float, weight: QFont.Weight = QFont.Weight.Normal,
              letter_spacing: float | None = None) -> QFont:
    font = QFont()
    font.setFamilies(FONT_FAMILIES)
    font.setPixelSize(max(1, round(px)))
    font.setWeight(weight)
    if letter_spacing:
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, letter_spacing)
    return font


# ---------------------------------------------------------------- QSS
QSS = """
QMainWindow, QDialog { background: #121317; }
QLabel { background: transparent; color: #E6E7EB; }
QToolTip {
    background: #23262C; color: #E6E7EB; border: 1px solid #30343B;
    border-radius: 6px; padding: 4px 8px;
}

/* ---------- 頂部工具列 ---------- */
#toolbar { background: #17191E; border: none; border-bottom: 1px solid #23262C; }
#appLogo { background: #E8C547; border-radius: 8px; }
#appName { color: #E6E7EB; font-size: 16px; font-weight: 700; }
#crumbSep { color: #5C616B; font-size: 15px; }
#boardName { color: #B9BDC6; font-size: 14px; }

#searchBox {
    background: #1F2228; border: 1px solid #2A2E35; border-radius: 8px;
}
#searchBox[focused="true"] { border-color: #3E4450; }
#searchEdit {
    background: transparent; border: none; padding: 0; color: #E6E7EB;
    font-size: 13px; selection-background-color: #3A4A63;
}
#kbdHint {
    color: #8A8F99; background: #2A2E35; border-radius: 4px;
    padding: 1px 6px; font-size: 11px;
}

QPushButton#addText, QPushButton#addImage, QPushButton#addLink {
    min-height: 34px; max-height: 34px; border-radius: 8px; padding: 0 14px;
    font-size: 13px; font-weight: 600;
}
QPushButton#addText  { background: #2A2619; border: 1px solid #3A3524; color: #F2E7C2; }
QPushButton#addText:hover  { background: #332E1D; }
QPushButton#addText:pressed { background: #241F14; }
QPushButton#addImage { background: #1C2922; border: 1px solid #2C4537; color: #C6EBD6; }
QPushButton#addImage:hover { background: #213128; }
QPushButton#addImage:pressed { background: #18231D; }
QPushButton#addLink  { background: #1B2430; border: 1px solid #2B3D52; color: #C9DDF7; }
QPushButton#addLink:hover  { background: #202B3A; }
QPushButton#addLink:pressed { background: #161E28; }

QPushButton#toolBtn {
    min-height: 34px; max-height: 34px; border-radius: 8px; padding: 0 12px;
    background: #1F2228; border: 1px solid #2A2E35; color: #B9BDC6; font-size: 13px;
}
QPushButton#toolBtn:hover { background: #262A31; color: #E6E7EB; }
QPushButton#toolBtn:pressed { background: #1A1C21; }
#toolDivider { background: #2A2E35; }

/* ---------- 佈告欄浮動元件 ---------- */
#filterBar { background: #1A1C21; border: 1px solid #262A31; border-radius: 10px; }
QPushButton#filterChip {
    background: transparent; border: none; border-radius: 7px;
    padding: 0; min-height: 28px; max-height: 28px;
}
QPushButton#filterChip:hover { background: #22252B; }
QPushButton#filterChip:checked { background: #2D3139; }
QPushButton#tagFilterButton {
    background: transparent; border: 1px dashed #3A3F48; border-radius: 7px;
    padding: 0 10px; min-height: 26px; max-height: 26px; color: #A3A8B2; font-size: 13px;
}
QPushButton#tagFilterButton:hover { background: #22252B; color: #F1F2F5; }
QPushButton#tagFilterButton[active="true"] {
    background: #3A3320; border: 1px solid #E8C547; color: #E8C547; font-weight: 600;
}

#hintBar {
    background: #1A1C21; border: 1px solid #262A31; border-radius: 8px;
    color: #8A8F99; font-size: 12px; padding: 6px 12px;
}
#mergeHint {
    background: #E8C547; color: #1A1A1A; border-radius: 10px;
    padding: 4px 10px; font-size: 12px; font-weight: 600;
}
#toast { background: #23262C; border: 1px solid #30343B; border-radius: 10px; }
#toastText { color: #E6E7EB; font-size: 13px; }
QPushButton#toastUndo {
    background: transparent; border: none; color: #E8C547; font-weight: 600;
    padding: 0 4px; min-height: 22px; font-size: 13px;
}
QPushButton#toastUndo:hover { color: #F5D865; text-decoration: underline; }

/* ---------- 一般按鈕與輸入框 ---------- */
QPushButton {
    background: #23262C; border: 1px solid #2F333B; border-radius: 8px;
    color: #E6E7EB; padding: 0 14px; min-height: 32px;
}
QPushButton:hover { background: #2A2E35; }
QPushButton:pressed { background: #1E2126; }
QPushButton:disabled { color: #5C616B; }
QPushButton#primary {
    background: #E8C547; border: 1px solid #E8C547; color: #1A1A1A; font-weight: 600;
}
QPushButton#primary:hover { background: #F0D060; }
QPushButton#primary:pressed { background: #D6B43C; }
QCheckBox { color: #C3C7CF; font-size: 13px; spacing: 8px; }
QCheckBox::indicator {
    width: 16px; height: 16px; border-radius: 4px; border: 1px solid #3A3F48; background: #1F2228;
}
QCheckBox::indicator:checked { background: #E8C547; border-color: #E8C547; image: url(%CHECK%); }
QDateTimeEdit {
    background: #1F2228; border: 1px solid #2A2E35; border-radius: 8px; color: #E6E7EB;
    padding: 5px 8px; font-size: 13px;
}
QDateTimeEdit:disabled { color: #5C616B; }
QCalendarWidget QWidget { background: #1F2228; color: #E6E7EB; }
QCalendarWidget QToolButton { color: #E6E7EB; background: transparent; }
QCalendarWidget QToolButton#qt_calendar_prevmonth { qproperty-icon: url(%PREV%); }
QCalendarWidget QToolButton#qt_calendar_nextmonth { qproperty-icon: url(%NEXT%); }
QCalendarWidget QAbstractItemView:enabled { selection-background-color: #3A4A63; }
QPushButton#dangerButton { color: #E06C6C; }
QPushButton#dangerButton:hover { background: #3A2326; border-color: #5A3036; }
QPushButton#dangerButton:disabled { color: #5C616B; }
QListWidget#trashList {
    background: #1A1C21; border: 1px solid #2A2E35; border-radius: 8px; color: #E6E7EB;
    font-size: 13px; padding: 4px; outline: none;
}
QListWidget#trashList::item { padding: 8px 6px; border-radius: 6px; color: #E6E7EB; }
QListWidget#trashList::item:selected { background: #2D3139; }
QListWidget#trashList::item:hover:!selected { background: #22252B; }
QMessageBox { background: #17191E; }
QMessageBox QLabel { color: #E6E7EB; font-size: 13px; }
#boardTabs { background: #15171B; border: none; border-bottom: 1px solid #23262C; }
QPushButton#boardTab {
    background: transparent; border: none; border-radius: 7px; padding: 4px 12px;
    color: #A3A8B2; font-size: 13px; min-height: 0;
}
QPushButton#boardTab:hover { background: #22252B; color: #E6E7EB; }
QPushButton#boardTab:checked { background: #2D3139; color: #F1F2F5; font-weight: 600; }
QPushButton#boardTabAdd {
    background: transparent; border: none; border-radius: 7px; padding: 4px 10px;
    color: #8A8F99; font-size: 14px; min-height: 0;
}
QPushButton#boardTabAdd:hover { background: #22252B; color: #E8C547; }
QPushButton#chipButton {
    padding: 3px 10px; min-height: 0; border-radius: 11px; font-size: 12px;
    background: #23262D; border: 1px solid #2E323A; color: #C3C7CF;
}
QPushButton#chipButton:hover { background: #2C3038; color: #F1F2F5; border-color: #3A3F48; }
QPushButton#chipButton:pressed { background: #1C1F24; }

QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox {
    background: #1F2228; border: 1px solid #2A2E35; border-radius: 8px;
    color: #E6E7EB; padding: 6px 10px;
    selection-background-color: #3A4A63; selection-color: #F1F2F5;
}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus { border-color: #4A5262; }
QLineEdit[error="true"] { border-color: #E06C6C; }

QToolButton {
    background: transparent; border: 1px solid transparent; border-radius: 6px;
    color: #E6E7EB; padding: 3px;
}
QToolButton:hover { background: #2A2E35; }
QToolButton:pressed { background: #30343B; }

QComboBox {
    background: #1F2228; border: 1px solid #2A2E35; border-radius: 6px;
    color: #E6E7EB; padding: 4px 8px; min-height: 22px;
}
QComboBox:hover { border-color: #3A3F48; }
QComboBox::drop-down, QDateTimeEdit::drop-down {
    subcontrol-origin: padding; subcontrol-position: center right;
    width: 22px; border: none; background: transparent;
}
QComboBox::down-arrow, QDateTimeEdit::down-arrow { image: url(%ARROW%); width: 10px; height: 10px; }
QComboBox::down-arrow:disabled, QDateTimeEdit::down-arrow:disabled { image: url(%ARROW_DIM%); }
QComboBox QAbstractItemView {
    background: #1C1F25; border: 1px solid #2A2E35; color: #E6E7EB;
    selection-background-color: #2D3139; outline: none;
}

QTreeView, QListView, QTableView {
    background: #1A1C21; alternate-background-color: #1D2026;
    border: 1px solid #2A2E35; border-radius: 6px; color: #E6E7EB;
    selection-background-color: #2D3139; selection-color: #F1F2F5; outline: none;
}
QHeaderView::section {
    background: #1A1C21; color: #A3A8B2; border: none;
    border-right: 1px solid #2A2E35; border-bottom: 1px solid #2A2E35; padding: 4px 8px;
}
QSplitter::handle { background: #23262C; }

/* ---------- 選單 ---------- */
QMenu {
    background: #1C1F25; border: 1px solid #2A2E35; border-radius: 10px;
    padding: 5px; color: #E6E7EB;
}
QMenu::item { padding: 6px 28px 6px 10px; border-radius: 6px; background: transparent; }
QMenu::item:selected { background: #2D3139; color: #F1F2F5; }
QMenu::item:disabled { color: #5C616B; }
QMenu::icon { padding-left: 6px; }
QMenu::separator { height: 1px; background: #2A2E35; margin: 4px 6px; }

/* ---------- 細捲軸 ---------- */
QScrollBar:vertical { background: transparent; width: 10px; margin: 0; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 0; }
QScrollBar::handle:vertical { background: #30343B; border-radius: 3px; min-height: 32px; margin: 2px 2px; }
QScrollBar::handle:horizontal { background: #30343B; border-radius: 3px; min-width: 32px; margin: 2px 2px; }
QScrollBar::handle:hover { background: #3C414A; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; border: none; background: none; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }
QAbstractScrollArea::corner { background: #14161A; border: none; }

/* ---------- 編輯對話框 ---------- */
#dialogTitle { font-size: 16px; font-weight: 700; color: #F1F2F5; }
#fieldLabel { color: #8A8F99; font-size: 12px; }
#dialogHint { color: #5C616B; font-size: 12px; }
#errorLabel { color: #E06C6C; font-size: 12px; }
#imageName { color: #B9BDC6; }
#imagePreview { background: #1F2228; border: 1px solid #2A2E35; border-radius: 6px; }
"""


def _dark_palette() -> QPalette:
    """目前主題的調色盤（名稱沿用，淺色主題也走這裡）。"""
    pal = QPalette()
    roles = {
        QPalette.ColorRole.Window: "#121317",
        QPalette.ColorRole.WindowText: TEXT_MAIN,
        QPalette.ColorRole.Base: "#1A1C21",
        QPalette.ColorRole.AlternateBase: "#1D2026",
        QPalette.ColorRole.ToolTipBase: "#23262C",
        QPalette.ColorRole.ToolTipText: TEXT_MAIN,
        QPalette.ColorRole.PlaceholderText: "#5C616B",
        QPalette.ColorRole.Text: TEXT_MAIN,
        QPalette.ColorRole.Button: "#23262C",
        QPalette.ColorRole.ButtonText: TEXT_MAIN,
        QPalette.ColorRole.BrightText: "#FFFFFF",
        QPalette.ColorRole.Light: "#30343B",
        QPalette.ColorRole.Midlight: "#2A2E35",
        QPalette.ColorRole.Mid: "#23262C",
        QPalette.ColorRole.Dark: "#0E0F12",
        QPalette.ColorRole.Shadow: "#000000",
        QPalette.ColorRole.Highlight: "#3A4A63",
        QPalette.ColorRole.HighlightedText: "#F1F2F5",
        QPalette.ColorRole.Link: LINK_COLOR,
        QPalette.ColorRole.LinkVisited: LINK_COLOR,
    }
    for role, color in roles.items():
        pal.setColor(role, QColor(hx(color)))
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.WindowText,
                 QPalette.ColorRole.ButtonText):
        pal.setColor(QPalette.ColorGroup.Disabled, role, QColor(hx("#5C616B")))
    return pal


def set_dark_titlebar(widget: QWidget, dark: bool | None = None) -> None:
    """Windows 10/11：標題列跟著主題（深色／淺色）；失敗或其他平台直接忽略。"""
    if sys.platform != "win32":
        return
    if dark is None:
        dark = MODE != "light"
    try:
        import ctypes
        hwnd = int(widget.winId())
        value = ctypes.c_int(1 if dark else 0)
        dwm = ctypes.windll.dwmapi
        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20（舊版 Win10 為 19）
        if dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), ctypes.sizeof(value)) != 0:
            dwm.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(value), ctypes.sizeof(value))
    except Exception:
        pass


class DarkTitleBarFilter(QObject):
    """所有頂層視窗（主視窗、對話框、檔案選擇器）第一次顯示時套用深色標題列。"""

    def eventFilter(self, obj, event):  # noqa: N802
        if event.type() == QEvent.Type.Show and isinstance(obj, QWidget) and obj.isWindow():
            wtype = obj.windowType()
            if wtype in (Qt.WindowType.Window, Qt.WindowType.Dialog) and not obj.property("_darkTitle"):
                obj.setProperty("_darkTitle", True)
                set_dark_titlebar(obj)
        return False


def dark_menu(parent: QWidget | None = None, title: str = "") -> QMenu:
    """建立圓角深色選單（背景透明才能顯示圓角）。"""
    menu = QMenu(title, parent)
    menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    menu.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
    menu.setWindowFlag(Qt.WindowType.NoDropShadowWindowHint, True)
    return menu


def _qss_image_dir() -> str:
    """樣式表用到的小圖（下拉箭頭、勾選記號）寫到暫存資料夾，回傳路徑（用 / 分隔）。"""
    import tempfile
    from pathlib import Path
    d = Path(tempfile.gettempdir()) / "PinBoard-qss"
    d.mkdir(parents=True, exist_ok=True)
    return d.as_posix()


def _with_images(qss: str) -> str:
    """把 %ARROW% 等佔位字換成依目前主題顏色產生的 SVG 檔路徑。"""
    d = _qss_image_dir()
    arrow = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><path d="M2 3.5 5 6.5 8 3.5" ' \
            'fill="none" stroke="{c}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    check = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><path d="M3.5 8.5 6.5 11.5 12.5 5" ' \
            'fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    side = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><path d="{d}" ' \
           'fill="none" stroke="{c}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    files = {
        "%ARROW%": (f"arrow-{MODE}.svg", arrow.format(c=hx("#A3A8B2"))),
        "%ARROW_DIM%": (f"arrow-dim-{MODE}.svg", arrow.format(c=hx("#5C616B"))),
        "%CHECK%": (f"check-{MODE}.svg", check.format(c="#1A1A1A" if MODE != "light" else "#FFFFFF")),
        "%PREV%": (f"prev-{MODE}.svg", side.format(c=hx("#E6E7EB"), d="M10 3.5 5.5 8 10 12.5")),
        "%NEXT%": (f"next-{MODE}.svg", side.format(c=hx("#E6E7EB"), d="M6 3.5 10.5 8 6 12.5")),
    }
    from pathlib import Path
    for key, (name, svg) in files.items():
        path = Path(d) / name
        try:
            if not path.exists() or path.read_text(encoding="utf-8") != svg:
                path.write_text(svg, encoding="utf-8")
        except OSError:
            pass
        qss = qss.replace(key, path.as_posix())
    return qss


def ask_text(parent: QWidget | None, title: str, label: str, text: str = "") -> tuple[str, bool]:
    """取代 QInputDialog.getText：按鈕用中文（確定／取消）。"""
    from PySide6.QtWidgets import QInputDialog
    dlg = QInputDialog(parent)
    dlg.setWindowTitle(title)
    dlg.setLabelText(label)
    dlg.setTextValue(text)
    dlg.setOkButtonText("確定")
    dlg.setCancelButtonText("取消")
    from PySide6.QtWidgets import QLineEdit
    edit = dlg.findChild(QLineEdit)
    if edit is not None:
        edit.setMinimumWidth(320)
    ok = dlg.exec() == QInputDialog.DialogCode.Accepted
    return dlg.textValue(), ok


def apply_theme(app: QApplication, mode: str | None = None) -> None:
    """套用主題；mode 為 dark / light（None 表示維持目前的）。可在執行中重複呼叫來切換。"""
    if mode is not None:
        set_mode(mode)
    app.setStyle("Fusion")
    try:
        app.styleHints().setColorScheme(Qt.ColorScheme.Light if MODE == "light" else Qt.ColorScheme.Dark)
    except Exception:
        pass
    app.setPalette(_dark_palette())
    app.setFont(make_font(13))
    app.setStyleSheet(_with_images(_map_qss(QSS)))
    if getattr(app, "_dark_title_filter", None) is None:
        flt = DarkTitleBarFilter(app)
        app.installEventFilter(flt)
        app._dark_title_filter = flt  # 保持參照
    for w in app.topLevelWidgets():
        if w.isVisible() and w.isWindow():
            set_dark_titlebar(w)
        w.update()
    for w in app.allWidgets():
        w.update()
