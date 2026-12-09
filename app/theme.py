"""色票、字型與全域 QSS 樣式（深色／淺色，可跟隨 Windows）。"""
from __future__ import annotations

import sys

from PySide6.QtCore import QEvent, QObject, QPointF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPalette, QPixmap, QRadialGradient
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
MODE = "dark"            # 目前主題的明暗：dark / light（午夜藍、高對比屬於 dark；實體佈告欄屬於 light）
STYLE = "dark"           # 目前的顏色風格：dark / midnight / contrast / light / cork
BORDER_W = 1.0           # 便利貼邊框粗細（高對比較粗）
STYLES = [("dark", "深色"), ("midnight", "午夜藍"), ("contrast", "高對比"), ("light", "淺色"), ("mist", "晨霧"),
          ("cork", "實體佈告欄")]
STYLE_LABELS = dict(STYLES)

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
# 實體佈告欄：軟木塞底，介面沿用淺色主題；便利貼用像真的便利貼紙的飽和色
_CORK_CONST = dict(_LIGHT_CONST, BOARD_BG="#B8875A", BOARD_DOT="#9C6E44")
_CORK_NOTES = {
    "yellow": {"bg": "#FFF18C", "bd": "#E2C94E", "ac": "#A07F00", "fg": "#3E3408"},
    "blue":   {"bg": "#BFE0FF", "bd": "#86B8E6", "ac": "#1F64B4", "fg": "#14304D"},
    "green":  {"bg": "#CDF0A8", "bd": "#98CC6E", "ac": "#2F7F1E", "fg": "#1E3810"},
    "pink":   {"bg": "#FFC6DC", "bd": "#EE93B6", "ac": "#B83468", "fg": "#4A1229"},
    "purple": {"bg": "#DCCDFF", "bd": "#AF98EE", "ac": "#6A45CC", "fg": "#2A1C52"},
    "orange": {"bg": "#FFCF9E", "bd": "#EDA664", "ac": "#B65A0C", "fg": "#47260A"},
}
PIN_COLORS = ["#D93A35", "#2F6FD6", "#2E9E4F", "#E5A812", "#8A4FD0", "#E8E4DA"]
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


def _cool(c: str) -> str:
    """晨霧：中性灰白往藍灰靠（純白改成帶一點藍的白），有顏色的不動。"""
    body, alpha = c[:7], c[7:]
    r, g, b = (int(body[i:i + 2], 16) for i in (1, 3, 5))
    if max(r, g, b) - min(r, g, b) > 14:
        return c
    v = (r + g + b) / 3
    if v >= 254:
        return "#FAFBFD" + alpha
    t = 1.0 if v >= 150 else 0.6               # 亮的灰（底色、邊框）藍一點，深的文字色只帶一點
    return "#{:02X}{:02X}{:02X}".format(max(0, round(v - 6 * t)), round(v - 1 * t),
                                        min(255, round(v + 6 * t))) + alpha


_MIST_MAP_UP = {k.upper(): _cool(v) for k, v in _LIGHT_MAP.items()}
_LIGHT_MAP = {k: _warm(v) for k, v in _LIGHT_MAP.items()}
_LIGHT_MAP_UP = {k.upper(): v for k, v in _LIGHT_MAP.items()}

# 晨霧：冷色調的淺色主題（藍灰底、帶藍的白色介面），便利貼用清爽的粉彩色
_MIST_CONST = dict(BG_MAIN="#E8EDF3", TEXT_MAIN="#1C2330", TEXT_DIM="#5D6778", TEXT_FAINT="#8790A0",
                   TOOLBAR_BG="#F6F8FB", TOOLBAR_BORDER="#D2D9E3", BOARD_BG="#DCE4EE",
                   BOARD_DOT="#B3BFCF", LINK_COLOR="#2563C9", TEXT_SOFT="#343E4E", CODE_FG="#8A4B00")
_MIST_NOTES = {
    "yellow": {"bg": "#FFF7D1", "bd": "#ECD98C", "ac": "#A88300", "fg": "#40360E"},
    "blue":   {"bg": "#E3EEFF", "bd": "#B2CBF4", "ac": "#2D6BD6", "fg": "#18305A"},
    "green":  {"bg": "#DEF6EB", "bd": "#A6DCC3", "ac": "#1C8F62", "fg": "#123A29"},
    "pink":   {"bg": "#FDE4EF", "bd": "#F0B3CE", "ac": "#C93B7B", "fg": "#4F1834"},
    "purple": {"bg": "#EDE7FF", "bd": "#C8BAF4", "ac": "#6B4FD8", "fg": "#2B2158"},
    "orange": {"bg": "#FFEADA", "bd": "#F2C19A", "ac": "#CC6616", "fg": "#4A2A0F"},
}


# ---------------------------------------------------------------- 深色的其他風格
# 深色樣式裡的中性灰（底色、邊框、文字）依風格換色調；有顏色的（強調色、便利貼）不動。
def _rgb(c: str):
    return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))


def _hex(r: float, g: float, b: float) -> str:
    return "#{:02X}{:02X}{:02X}".format(*(max(0, min(255, round(v))) for v in (r, g, b)))


def _tone_midnight(v: float):
    """午夜藍：藍灰底，稍微亮一點、對比柔和。"""
    if v < 100:
        n = v * 1.22 + 6
        return n - 6, n, n + 13
    if v < 180:
        return v - 8, v - 1, v + 12
    return v - 13, v - 6, v + 2


def _tone_contrast(v: float):
    """高對比：底色更黑、邊框與次要文字更亮、主要文字接近白。"""
    if v < 40:
        return (v * 0.4,) * 3
    if v < 90:
        n = v * 1.7
        return n, n, n
    if v < 180:
        return (min(235, v * 1.35),) * 3
    return (v + (255 - v) * 0.8,) * 3


_TONES = {"midnight": _tone_midnight, "contrast": _tone_contrast}
_tone_cache: dict[tuple[str, str], str] = {}


def _toned(color: str, style: str) -> str:
    key = (style, color)
    out = _tone_cache.get(key)
    if out is None:
        out = color
        body, alpha = color[:7], color[7:]
        if len(body) == 7 and body.startswith("#"):
            try:
                r, g, b = _rgb(body)
            except ValueError:
                r = g = b = None
            if r is not None and max(r, g, b) - min(r, g, b) <= 14:
                out = _hex(*_TONES[style]((r + g + b) / 3)) + alpha
        _tone_cache[key] = out
    return out


def hx(color: str) -> str:
    """把深色主題的色碼換成目前主題（風格）的色碼。"""
    if STYLE == "dark":
        return color
    if MODE == "light":
        return (_MIST_MAP_UP if STYLE == "mist" else _LIGHT_MAP_UP).get(color.upper(), color)
    return _toned(color, STYLE)


# ---------------------------------------------------------------- 實體佈告欄
CORK_TILE = 240                  # 軟木塞紋理一格的邏輯大小（無縫重複）
_cork_tiles: dict[float, QPixmap] = {}


def cork_tile(dpr: float) -> QPixmap:
    """軟木塞紋理：固定亂數種子畫顆粒，左右上下接得起來。每種螢幕縮放只產生一次。"""
    tile = _cork_tiles.get(dpr)
    if tile is not None:
        return tile
    import random
    rnd = random.Random(20261205)
    n = CORK_TILE
    tile = QPixmap(round(n * dpr), round(n * dpr))
    tile.setDevicePixelRatio(dpr)
    tile.fill(QColor(BOARD_BG))
    p = QPainter(tile)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    tones = [(92, 58, 28), (120, 80, 42), (150, 106, 64), (204, 160, 108), (222, 184, 132), (70, 44, 22)]
    weights = [3, 4, 4, 4, 2, 1]
    for _ in range(2600):
        r, g, b = rnd.choices(tones, weights)[0]
        p.setBrush(QColor(r, g, b, rnd.randint(40, 150)))
        x, y = rnd.uniform(0, n), rnd.uniform(0, n)
        rw, rh = rnd.uniform(0.6, 2.4), rnd.uniform(0.5, 1.8)
        for ox in (-n, 0, n) if (x < 3 or x > n - 3) else (0,):
            for oy in (-n, 0, n) if (y < 3 or y > n - 3) else (0,):
                p.drawEllipse(QPointF(x + ox, y + oy), rw, rh)
    p.end()
    _cork_tiles[dpr] = tile
    return tile


def paint_pin(p: QPainter, center: QPointF, color: str, r: float = 6.0) -> None:
    """圖釘：落在佈告欄上的影子＋有亮點的圓頭。"""
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(0, 0, 0, 70))
    p.drawEllipse(center + QPointF(r * 0.45, r * 0.55), r * 1.02, r * 1.02)
    base = QColor(color)
    grad = QRadialGradient(center - QPointF(r * 0.35, r * 0.4), r * 1.35)
    grad.setColorAt(0.0, base.lighter(165))
    grad.setColorAt(0.45, base)
    grad.setColorAt(1.0, base.darker(150))
    p.setBrush(grad)
    p.setPen(QColor(0, 0, 0, 60))
    p.drawEllipse(center, r, r)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(255, 255, 255, 170))
    p.drawEllipse(center - QPointF(r * 0.35, r * 0.38), r * 0.28, r * 0.22)
    p.restore()


def paper_color(accent: QColor, t: float) -> QColor:
    """實體佈告欄的紙板色：米色紙帶一點群組顏色。"""
    return _mix(QColor("#F3EAD7"), QColor(accent), t)


def tape_path(r) -> QPainterPath:
    """紙膠帶：左右兩端撕開的鋸齒邊。"""
    path = QPainterPath()
    teeth = max(3, round(r.height() / 4))
    step = r.height() / teeth
    path.moveTo(r.left(), r.top())
    path.lineTo(r.right(), r.top())
    for i in range(teeth):
        path.lineTo(r.right() - (2.5 if i % 2 == 0 else 0), r.top() + (i + 0.5) * step)
        path.lineTo(r.right(), r.top() + (i + 1) * step)
    path.lineTo(r.left(), r.bottom())
    for i in range(teeth):
        path.lineTo(r.left() + (2.5 if i % 2 == 0 else 0), r.bottom() - (i + 0.5) * step)
        path.lineTo(r.left(), r.bottom() - (i + 1) * step)
    path.closeSubpath()
    return path


def pin_color(key: int) -> str:
    return PIN_COLORS[key % len(PIN_COLORS)]


def overlay(alpha: int) -> QColor:
    """滑鼠移過按鈕時的淡淡底色：深色主題用白、淺色主題用黑。"""
    return QColor(255, 255, 255, alpha) if MODE != "light" else QColor(0, 0, 0, max(8, round(alpha * 0.7)))


def mark_bg() -> QColor:
    """==螢光標記== 的底色。"""
    if MODE == "light":
        return QColor(255, 208, 0, 115)
    return QColor(240, 200, 60, 120 if STYLE == "contrast" else 80)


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
    """設定值（各風格 / system）→ 實際的顏色風格。"""
    if pref in STYLE_LABELS:
        return pref
    if pref == "system":
        return "light" if system_prefers_light() else "dark"
    return "dark"


def _style_notes(style: str) -> dict[str, dict[str, str]]:
    """各風格的便利貼色票。"""
    if style == "light":
        return _LIGHT_NOTES
    if style == "cork":
        return _CORK_NOTES
    if style == "mist":          # 接近白色的卡片，邊框帶顏色，放在藍灰底上清爽俐落
        white = QColor("#FFFFFF")
        return {k: {**v, "bg": _mix(white, QColor(v["ac"]), 0.09).name().upper(),
                    "bd": _mix(white, QColor(v["ac"]), 0.42).name().upper()} for k, v in _MIST_NOTES.items()}
    if style == "contrast":
        out = {}
        for k, v in _DARK_NOTES.items():
            ac = QColor(v["ac"]).lighter(118)
            out[k] = {"bg": _mix(QColor("#0B0B0B"), ac, 0.1).name().upper(), "bd": ac.name().upper(),
                      "ac": ac.name().upper(), "fg": _mix(QColor("#FFFFFF"), ac, 0.08).name().upper()}
        return out
    if style == "midnight":      # 底色往藍灰靠一點，和佈告欄搭配
        base = QColor(_toned("#1A1C21", style))
        return {k: {**v, "bg": _mix(base, QColor(v["ac"]), 0.12).name().upper()} for k, v in _DARK_NOTES.items()}
    return _DARK_NOTES


def set_mode(mode: str) -> None:
    """切換色票（模組層級的常數與 NOTE_COLORS 會就地更新）。"""
    global MODE, STYLE, BORDER_W
    STYLE = mode if mode in STYLE_LABELS else "dark"
    MODE = "light" if STYLE in ("light", "mist", "cork") else "dark"
    if STYLE == "cork":
        consts = _CORK_CONST
    elif STYLE == "mist":
        consts = _MIST_CONST
    elif MODE == "light":
        consts = _LIGHT_CONST
    elif STYLE == "dark":
        consts = _DARK_CONST
    else:
        consts = {k: _toned(v, STYLE) for k, v in _DARK_CONST.items()}
        if STYLE == "contrast":
            consts.update(BOARD_BG="#050505", BOARD_DOT="#5A5A5A", LINK_COLOR="#9CC8FF", CODE_FG="#FFD866")
    globals().update(consts)
    BORDER_W = 1.6 if STYLE == "contrast" else 1.0
    for k, v in _style_notes(STYLE).items():
        NOTE_COLORS[k] = dict(v)
    _qcolor_cache.clear()


def _map_qss(qss: str) -> str:
    if STYLE == "dark":
        return qss
    import re
    return re.sub(r"#[0-9A-Fa-f]{6}\b", lambda m: hx(m.group(0)), qss)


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
        paper = QColor("#F9FBFE" if STYLE == "mist" else "#FCFAF6")
        bg = _mix(QColor(hexcode), paper, 0.78)
        bd = _mix(QColor(hexcode), paper, 0.55)
        fg = _mix(ac, QColor("#000000"), 0.6)
    else:
        h, s, l, _ = ac.getHslF()
        if l < 0.45:                    # 太暗的顏色在深色底上看不清楚：調亮當強調色
            ac = QColor.fromHslF(h, s, 0.62)
        base = QColor(hx("#16181C"))
        bg = _mix(base, ac, 0.13)
        bd = ac if STYLE == "contrast" else _mix(base, ac, 0.28)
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

QFrame#cloudBox { background: #1D2026; border: 1px solid #2A2E35; border-radius: 8px; }
QWidget#fmtBar { background: #1D2026; border: 1px solid #2A2E35; border-radius: 8px; }
QFrame#fmtSep { background: #2E323A; border: none; }
QToolButton#fmtButton {
    min-width: 24px; min-height: 22px; padding: 1px 4px; border-radius: 5px;
    color: #C3C7CF; background: transparent; border: 1px solid transparent;
}
QToolButton#fmtButton:hover { background: #2C3038; color: #F1F2F5; }
QToolButton#fmtButton:checked { background: #2D3139; color: #F1F2F5; border-color: #3A3F48; }
QToolButton#fmtButton:pressed { background: #23262D; }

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
        "%ARROW%": (f"arrow-{STYLE}.svg", arrow.format(c=hx("#A3A8B2"))),
        "%ARROW_DIM%": (f"arrow-dim-{STYLE}.svg", arrow.format(c=hx("#5C616B"))),
        "%CHECK%": (f"check-{STYLE}.svg", check.format(c="#1A1A1A" if MODE != "light" else "#FFFFFF")),
        "%PREV%": (f"prev-{STYLE}.svg", side.format(c=hx("#E6E7EB"), d="M10 3.5 5.5 8 10 12.5")),
        "%NEXT%": (f"next-{STYLE}.svg", side.format(c=hx("#E6E7EB"), d="M6 3.5 10.5 8 6 12.5")),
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
