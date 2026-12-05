"""便利貼卡片：文字／圖片／網址三種顯示，自行繪製以支援佈告欄縮放。

所有版面以「邏輯座標」（100% 縮放時的像素）計算，繪製時用 painter.scale(zoom)，
因此縮放時文字與圖片都會等比例放大縮小，滑鼠判斷也換算回邏輯座標。
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import (QEasingCurve, QEvent, QMimeData, QPointF, QRectF, QSize, Qt, QUrl,
                            QVariantAnimation)
from PySide6.QtGui import (QColor, QDesktopServices, QDrag, QFont, QFontMetricsF, QImageReader,
                           QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QTextCharFormat, QTextLayout,
                           QTextOption)
from PySide6.QtWidgets import QApplication, QGraphicsEffect, QWidget

from . import icons, theme
from .clipboard import to_qurl
from .storage import Note

if TYPE_CHECKING:
    from .board import Board

PAD_X = 14.0
PAD_Y = 12.0
GAP = 10.0
HEADER_H = 24.0
FOOTER_H = 16.0
RADIUS = 12.0
CORK_RADIUS = 2.0       # 實體佈告欄：便利貼紙幾乎是直角


def radius() -> float:
    return CORK_RADIUS if theme.STYLE == "cork" else RADIUS
THUMB_H = 120.0
LINK_BOX = 36.0
CLOSE_SIZE = 24.0
RESIZE_W = 7.0          # 右緣調整寬度的感應區
DRAG_LIFT = 0.03   # 拖曳時拿起來放大的比例（不旋轉，文字保持清楚）
LINK_THUMB_H = 120.0
CHECK_INDENT = 24.0   # 勾選框佔的寬度
HANDLE_EXTRA = 12.0   # 勾選項目往右縮排，讓左側的拖曳把手更好抓（把手寬 = PAD_X + 此值）
CHECK_BOX = 15.0


# 「- [ ] 項目」「- [x] 項目」或「[ ] 項目」
CHECK_RE = re.compile(r"^(\s*)(?:[-*]\s+)?\[([ xX])\]\s?(.*)$")
FENCE_RE = re.compile(r"^\s*```(.*)$")          # 程式碼區塊的開頭／結尾
FOLD_MAX = 300.0      # 長文字：內文超過這個高度（再加上 FOLD_SLACK）時只顯示這麼高
FOLD_SLACK = 90.0
FOLD_BAR_H = 26.0
CODE_PAD = 8.0


def fenced_lines(lines: list[str]) -> set[int]:
    """在 ``` 程式碼區塊裡（含開頭與結尾那行）的行號。"""
    out, inside = set(), False
    for i, t in enumerate(lines):
        if FENCE_RE.match(t):
            out.add(i)
            inside = not inside
        elif inside:
            out.add(i)
    return out


def toggle_check_line(line: str) -> str | None:
    m = CHECK_RE.match(line)
    if not m:
        return None
    a, b = m.span(2)
    return line[:a] + (" " if m.group(2) in "xX" else "x") + line[b:]


def checklist_counts(body: str) -> tuple[int, int]:
    """回傳 (已完成, 全部) 勾選項目數（程式碼區塊裡的不算）。"""
    done = total = 0
    lines = body.split("\n")
    code = fenced_lines(lines) if "```" in body else ()
    for i, line in enumerate(lines):
        if i in code:
            continue
        m = CHECK_RE.match(line)
        if m:
            total += 1
            done += m.group(2) in "xX"
    return done, total


TEXT_EXTS = {
    "txt", "md", "markdown", "log", "csv", "tsv", "json", "xml", "yaml", "yml", "ini", "cfg", "conf",
    "toml", "py", "pyw", "js", "ts", "jsx", "tsx", "html", "htm", "css", "bat", "cmd", "ps1", "sh",
    "c", "h", "cpp", "hpp", "cs", "java", "kt", "go", "rs", "rb", "php", "sql", "lua", "vb", "srt",
}
FILE_PREVIEW_LINES = 6
FILE_PREVIEW_LINE_H = 16.0
_IMAGE_EXTS: set[str] | None = None


def _image_exts() -> set[str]:
    global _IMAGE_EXTS
    if _IMAGE_EXTS is None:
        _IMAGE_EXTS = {bytes(f).decode().lower() for f in QImageReader.supportedImageFormats()}
        _IMAGE_EXTS -= {"svg", "svgz", "pdf"}
    return _IMAGE_EXTS


def file_preview(p: Path):
    """檔案便利貼的預覽內容：("image", None)、("text", [行])、("dir", [名稱], 總數) 或 None。"""
    try:
        if p.is_dir():
            entries = sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
            names = [("📁 " if e.is_dir() else "") + e.name for e in entries[:FILE_PREVIEW_LINES]]
            return ("dir", names, len(entries))
        if not p.is_file():
            return None
        ext = p.suffix[1:].lower()
        if ext in _image_exts():
            return ("image", None)
        if ext in TEXT_EXTS:
            with open(p, "rb") as fh:
                raw = fh.read(8192)
            for enc in ("utf-8-sig", "cp950", "utf-16"):
                try:
                    text = raw.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            else:
                text = raw.decode("utf-8", errors="replace")
            lines = [ln.rstrip().expandtabs(4) for ln in text.replace("\r\n", "\n").split("\n")]
            while lines and not lines[0].strip():
                lines.pop(0)
            lines = lines[:FILE_PREVIEW_LINES]
            while lines and not lines[-1].strip():
                lines.pop()
            return ("text", lines or ["（空白檔案）"])
    except OSError:
        return None
    return None


_shadow_tiles: dict[tuple, tuple[QPixmap, float]] = {}


def _shadow_tile(blur: float, radius: float, color: QColor, dpr: float) -> tuple[QPixmap, float]:
    """模糊過的圓角矩形小圖（九宮格切片用），回傳 (圖, 角落寬度)。依參數快取，只算一次。"""
    key = (round(blur, 1), round(radius, 1), color.rgba(), round(dpr, 2))
    hit = _shadow_tiles.get(key)
    if hit is not None:
        return hit
    from PySide6.QtWidgets import QGraphicsBlurEffect, QGraphicsRectItem, QGraphicsScene
    from PySide6.QtGui import QBrush, QImage, QPainterPath
    pad = blur * 1.0 + 2           # 模糊往外擴的範圍（與 QGraphicsDropShadowEffect 的半徑相近）
    corner = pad + radius + 1
    size = corner * 2 + 2          # 中間留 2 個邏輯像素給延展
    px = max(1, round(size * dpr))
    img = QImage(px, px, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    scene = QGraphicsScene(0, 0, px, px)
    path = QPainterPath()
    path.addRoundedRect(QRectF(pad * dpr, pad * dpr, px - 2 * pad * dpr, px - 2 * pad * dpr),
                        radius * dpr, radius * dpr)
    from PySide6.QtWidgets import QGraphicsPathItem
    item = QGraphicsPathItem(path)
    item.setBrush(QBrush(color))
    item.setPen(Qt.PenStyle.NoPen)
    eff = QGraphicsBlurEffect()
    eff.setBlurRadius(blur * dpr)
    eff.setBlurHints(QGraphicsBlurEffect.BlurHint.QualityHint)
    item.setGraphicsEffect(eff)
    scene.addItem(item)
    p = QPainter(img)
    scene.render(p, QRectF(0, 0, px, px), QRectF(0, 0, px, px))
    p.end()
    pm = QPixmap.fromImage(img)
    if len(_shadow_tiles) > 64:
        _shadow_tiles.clear()
    _shadow_tiles[key] = (pm, corner)
    return pm, corner


class CardShadow(QGraphicsEffect):
    """便利貼的陰影。效果與 QGraphicsDropShadowEffect 相同，但模糊結果會快取並用九宮格延展，
    不會每次重畫都重新模糊（拖曳、捲動時才不會卡）。"""

    def __init__(self, card: "NoteWidget"):
        super().__init__(card)
        self.card = card
        self.blur = 14.0
        self.offset = 4.0
        self.color = QColor(0, 0, 0, 90)
        self._adj = self._bounds_adjust()

    def _bounds_adjust(self) -> tuple[float, float, float, float]:
        """陰影外擴量（rect 與「外擴後下移 offset」的聯集），先算好給 boundingRectFor 用。"""
        pad = self.blur + 2
        return (-pad, min(0.0, -pad + self.offset), pad, max(0.0, pad + self.offset))

    def set_params(self, blur: float, offset: float, color: QColor) -> None:
        if (blur, offset, color) == (self.blur, self.offset, self.color):
            return
        self.blur, self.offset, self.color = blur, offset, QColor(color)
        self._adj = self._bounds_adjust()
        self.updateBoundingRect()
        self.update()

    def boundingRectFor(self, rect: QRectF) -> QRectF:  # noqa: N802
        # 重畫時 Qt 會對每張重疊的便利貼呼叫很多次（便利貼多時每格上萬次）：只做一次運算
        return rect.adjusted(*self._adj)

    def draw(self, painter: QPainter) -> None:
        c = self.card
        if self.color.alpha() > 0 and self.blur > 0:
            z = c.zoom
            m = c._margin * z
            card = QRectF(m, m, c.note.width * z, c.logical_h * z)
            dev = painter.device()
            dpr = dev.devicePixelRatioF() if dev is not None else 1.0
            pm, corner = _shadow_tile(self.blur, radius() * z, self.color, dpr)
            pad = self.blur + 2
            outer = card.adjusted(-pad, -pad, pad, pad).translated(0, self.offset)
            painter.save()
            if c._tilt:
                ctr = card.center()
                painter.translate(ctr)
                painter.scale(1 + c._tilt, 1 + c._tilt)
                painter.translate(-ctr)
            _nine_slice(painter, outer, pm, corner, dpr)
            painter.restore()
        self.drawSource(painter)


def _nine_slice(p: QPainter, target: QRectF, pm: QPixmap, corner: float, dpr: float) -> None:
    sw, sh = pm.width(), pm.height()
    cp = corner * dpr
    c = min(corner, target.width() / 2, target.height() / 2)
    xs_t = [target.left(), target.left() + c, target.right() - c, target.right()]
    ys_t = [target.top(), target.top() + c, target.bottom() - c, target.bottom()]
    xs_s = [0, cp, sw - cp, sw]
    ys_s = [0, cp, sh - cp, sh]
    for i in range(3):
        for j in range(3):
            t = QRectF(QPointF(xs_t[i], ys_t[j]), QPointF(xs_t[i + 1], ys_t[j + 1]))
            if t.width() <= 0 or t.height() <= 0:
                continue
            s = QRectF(QPointF(xs_s[i], ys_s[j]), QPointF(xs_s[i + 1], ys_s[j + 1]))
            p.drawPixmap(t, pm, s)


class _RenderBudget:
    """便利貼繪製快取的總記憶體上限：最近畫過的保留，超過上限時丟掉最久沒畫的。
    （畫面外的便利貼不會被重畫，自然會被淘汰，便利貼再多也不會一直吃記憶體。）"""
    LIMIT = 64 * 1024 * 1024
    _items: "dict[int, tuple[object, int]]" = {}      # id(widget) → (weakref, bytes)；dict 保持使用順序
    _total = 0

    @classmethod
    def touch(cls, widget, pm: QPixmap) -> None:
        import weakref
        k = id(widget)
        size = pm.width() * pm.height() * 4
        old = cls._items.pop(k, None)
        if old is not None:
            cls._total -= old[1]
        cls._items[k] = (weakref.ref(widget), size)
        cls._total += size
        while cls._total > cls.LIMIT and len(cls._items) > 1:
            ok = next(iter(cls._items))
            ref, sz = cls._items.pop(ok)
            cls._total -= sz
            wdg = ref()
            if wdg is not None:
                try:
                    wdg._render_cache = None
                except RuntimeError:
                    pass

    @classmethod
    def forget(cls, widget) -> None:
        old = cls._items.pop(id(widget), None)
        if old is not None:
            cls._total -= old[1]


class _Fonts:
    _inst: "_Fonts | None" = None

    def __init__(self):
        W = QFont.Weight
        s = self.scale = theme.FONT_SCALE
        self.label = theme.make_font(11, W.DemiBold, letter_spacing=11 * 0.06)
        self.text_title = theme.make_font(15 * s, W.Bold)
        self.text_body = theme.make_font(13 * s)
        self.small_title = theme.make_font(13, W.Bold)
        self.meta = theme.make_font(11)
        self.url = theme.make_font(12)
        self.footer = theme.make_font(11)
        self.initial = theme.make_font(15, W.Bold)
        self.placeholder = theme.make_font(13)
        self.h1 = theme.make_font(17 * s, W.Bold)
        self.h2 = theme.make_font(15 * s, W.Bold)
        self.h3 = theme.make_font(14 * s, W.DemiBold)
        self.mono = QFont()
        self.mono.setFamilies(["Cascadia Mono", "Consolas", "Microsoft JhengHei UI"])
        self.mono.setPixelSize(max(1, round(11 * s)))

    @classmethod
    def get(cls) -> "_Fonts":
        if cls._inst is None or cls._inst.scale != theme.FONT_SCALE:
            cls._inst = cls()
        return cls._inst


def format_time(iso: str) -> str:
    try:
        dt = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return ""
    today = datetime.now().date()
    if dt.date() == today:
        return f"今天 {dt:%H:%M}"
    if dt.date() == today - timedelta(days=1):
        return f"昨天 {dt:%H:%M}"
    return f"{dt:%m/%d}"


def format_due(iso: str | None) -> str:
    try:
        dt = datetime.fromisoformat(iso) if iso else None
    except ValueError:
        dt = None
    if dt is None:
        return ""
    today = datetime.now().date()
    if dt.date() == today:
        return f"今天 {dt:%H:%M}"
    if dt.date() == today + timedelta(days=1):
        return f"明天 {dt:%H:%M}"
    if dt.date() == today - timedelta(days=1):
        return f"昨天 {dt:%H:%M}"
    if dt.year != today.year:
        return f"{dt:%Y/%m/%d %H:%M}"
    return f"{dt.month}/{dt.day} {dt:%H:%M}"


def due_state(iso: str | None) -> str | None:
    """overdue（已過）／soon（24 小時內）／later。"""
    try:
        dt = datetime.fromisoformat(iso) if iso else None
    except ValueError:
        return None
    if dt is None:
        return None
    now = datetime.now()
    if dt <= now:
        return "overdue"
    return "soon" if dt - now <= timedelta(hours=24) else "later"


def format_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n / 1024 / 1024:.1f} MB"


# ---------------------------------------------------------------- 簡易 Markdown
INLINE_RE = re.compile(
    r"(`[^`]+`)"                         # 1 `程式碼`
    r"|(\*\*[^*]+\*\*|__[^_]+__)"        # 2 **粗體**
    r"|(~~[^~]+~~)"                      # 3 ~~刪除線~~
    r"|(\[[^\]]+\]\([^)\s]+\))"          # 4 [文字](網址)
    r"|(\*[^*\s][^*]*\*)"                # 5 *斜體*
    r"|((?:https?://|www\.)[^\s<>()（）「」，。]+)"  # 6 網址
    r"|(==[^=\n]+==)"                    # 7 ==螢光標記==
)
LINK_MD_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
HEADING_RE = re.compile(r"^(#{1,3})\s+(.*)$")
BULLET_RE = re.compile(r"^(\s*)[-*•]\s+(.*)$")
NUM_RE = re.compile(r"^(\s*)(\d{1,3})[.)]\s+(.*)$")
QUOTE_RE = re.compile(r"^>\s?(.*)$")
RULE_RE = re.compile(r"^\s*(-{3,}|\*{3,}|_{3,})\s*$")


def parse_inline(s: str) -> tuple[str, list[tuple[int, int, str, str | None]]]:
    """去掉 Markdown 記號，回傳 (純文字, [(起點, 長度, 種類, 網址)])。"""
    out, fmts, pos, n = [], [], 0, 0
    for m in INLINE_RE.finditer(s):
        out.append(s[pos:m.start()])
        n += m.start() - pos
        tok = m.group(0)
        url = None
        if m.group(1):
            inner, kind = tok[1:-1], "code"
        elif m.group(2):
            inner, kind = tok[2:-2], "bold"
        elif m.group(3):
            inner, kind = tok[2:-2], "strike"
        elif m.group(4):
            inner, url = LINK_MD_RE.match(tok).groups()
            kind = "link"
        elif m.group(5):
            inner, kind = tok[1:-1], "italic"
        elif m.group(7):
            inner, kind = tok[2:-2], "mark"
        else:
            inner, kind, url = tok.rstrip(".,;:!?"), "link", tok.rstrip(".,;:!?")
            tail = tok[len(inner):]
            out.append(inner)
            fmts.append((n, len(inner), kind, url))
            n += len(inner)
            out.append(tail)
            n += len(tail)
            pos = m.end()
            continue
        out.append(inner)
        fmts.append((n, len(inner), kind, url))
        n += len(inner)
        pos = m.end()
    out.append(s[pos:])
    return "".join(out), fmts


def make_formats(fmts) -> list:
    ranges = []
    for start, length, kind, _url in fmts:
        cf = QTextCharFormat()
        if kind == "bold":
            cf.setFontWeight(QFont.Weight.Bold)
        elif kind == "italic":
            cf.setFontItalic(True)
        elif kind == "strike":
            cf.setFontStrikeOut(True)
            cf.setForeground(QColor(theme.TEXT_DIM))
        elif kind == "code":
            cf.setFontFamilies(["Cascadia Mono", "Consolas", "Microsoft JhengHei UI"])
            cf.setBackground(theme.code_bg())
            cf.setForeground(QColor(theme.CODE_FG))
        elif kind == "link":
            cf.setForeground(QColor(theme.LINK_COLOR))
            cf.setFontUnderline(True)
        elif kind == "mark":
            cf.setBackground(theme.mark_bg())
        elif kind == "quote":
            cf.setFontItalic(True)
            cf.setForeground(QColor(theme.TEXT_DIM))
        r = QTextLayout.FormatRange()
        r.start, r.length, r.format = start, length, cf
        ranges.append(r)
    return ranges


def link_rects(tl: QTextLayout, fmts, x0: float, y0: float) -> list[tuple[QRectF, str]]:
    """排版後每個連結在畫面上的範圍（換行時分成多段）。"""
    out = []
    for start, length, kind, url in fmts:
        if kind != "link" or not url:
            continue
        end = start + length
        for i in range(tl.lineCount()):
            line = tl.lineAt(i)
            a, b = max(start, line.textStart()), min(end, line.textStart() + line.textLength())
            if a >= b:
                continue
            xa, _ = line.cursorToX(a)
            xb, _ = line.cursorToX(b)
            out.append((QRectF(x0 + xa, y0 + line.y(), xb - xa, line.height()), url))
    return out


def layout_text(text: str, font: QFont, width: float, line_h: float,
                formats: list | None = None) -> tuple[list[QTextLayout], float]:
    """以固定行高排版多行文字（保留換行），回傳 (layouts, 總高度)。"""
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    layouts: list[QTextLayout] = []
    y = 0.0
    for para in text.replace("\r\n", "\n").split("\n"):
        tl = QTextLayout(para, font)
        tl.setTextOption(option)
        if formats:
            tl.setFormats(formats)
        tl.setCacheEnabled(True)
        tl.beginLayout()
        while True:
            line = tl.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            line.setPosition(QPointF(0, y + (line_h - line.height()) / 2))
            y += line_h
        tl.endLayout()
        layouts.append(tl)
    return layouts, y


class NoteWidget(QWidget):
    def __init__(self, note: Note, board: "Board"):
        super().__init__(board)
        self.note = note
        self.board = board
        self.zoom = board.zoom
        self.selected = False
        self.dimmed = False
        self.dragging = False
        self._hover: str | None = None
        self._press_target: str | None = None
        self._thumb_key = None
        self._thumb: QPixmap | None = None
        self._meta_text = ""
        self.logical_h = 100.0
        self.preview_loading = False
        self.merge_target = False   # 其他便利貼拖到這張上方（放開即建立群組）
        self._hover_row: int | None = None   # 滑鼠所在的勾選項目（顯示拖曳把手）
        self._row_drag: dict | None = None    # 拖曳勾選項目調整順序中
        self._preview_body: str | None = None
        self._file_exists = True
        self._file_preview = None
        self._file_sig = None
        self.fpreview_rect = QRectF()
        self._file_is_dir = False
        self._press_pos = QPointF()
        self._press_event = None
        self._tilt = 0.0      # 拖曳時拿起來放大的比例（0 = 原尺寸）
        self._margin = 0.0    # 放大時外擴的邏輯邊距，避免放大後邊緣被裁掉
        self._vis_off = QPointF()   # 跟著群組一起放大時，以群組中心放大造成的畫面位移（邏輯座標）
        self._lifted = False        # 所在群組正被拖曳（陰影加大）
        self._tilt_anim = QVariantAnimation(self)
        self._tilt_anim.setDuration(140)
        self._tilt_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._tilt_anim.valueChanged.connect(self._on_tilt)
        self._tilt_anim.finished.connect(self._on_tilt_finished)

        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._shadow = CardShadow(self)
        self.setGraphicsEffect(self._shadow)
        self.refresh()

    # ------------------------------------------------------------------ 資料／版面
    def image_file(self) -> Path | None:
        return self.board.storage.image_file(self.note.image_path)

    def has_preview(self) -> bool:
        """圖片、網址、可預覽的檔案、含勾選清單的文字便利貼：可以收起／展開。"""
        if self.note.type == "file":
            return self._file_preview is not None
        if self.note.type == "text":
            return checklist_counts(self.note.body)[1] > 0
        return self.note.type in ("img", "link")

    def preview_hidden(self) -> bool:
        """目前沒有顯示預覽圖（被收起，或網址還沒有預覽圖）。"""
        if not self.has_preview():
            return False
        if self.note.type == "link" and not self.note.image_path:
            return True
        return bool(getattr(self.note, "hide_preview", 0))

    def refresh(self) -> None:
        """便利貼資料變更後重新計算版面並重繪。"""
        self._thumb_key = None
        self._thumb = None
        if self.note.type == "img":
            path = self.image_file()
            size_txt = ""
            try:
                if path and path.is_file():
                    size_txt = format_size(path.stat().st_size)
            except OSError:
                pass
            name = self.note.body or (self.note.image_path or "")
            self._meta_text = " · ".join(t for t in (name, size_txt) if t)
            self._file_sig = self.file_signature()
        elif self.note.type == "file":
            p = Path(self.note.body)
            self._file_sig = self.file_signature()
            self._file_preview = file_preview(p)
        self.relayout()
        self.update()

    def file_signature(self):
        """檔案是否存在與修改時間：切回程式時比對，有變動才重新讀取預覽。"""
        if self.note.type == "img":
            if not self.board.storage.is_external_image(self.note.image_path):
                return None             # images/ 裡的副本不會被別人改
            path = self.image_file()
        else:
            path = Path(self.note.body)
        try:
            st = path.stat()
            return (True, st.st_mtime_ns, st.st_size)
        except OSError:
            return (False, 0, 0)

    def relayout(self) -> None:
        f = _Fonts.get()
        n = self.note
        w = float(n.width)
        inner = w - 2 * PAD_X
        self.close_rect = QRectF(w - PAD_X - CLOSE_SIZE + 5, PAD_Y, CLOSE_SIZE, CLOSE_SIZE)
        self.eye_rect = (QRectF(self.close_rect.left() - CLOSE_SIZE - 2, PAD_Y, CLOSE_SIZE, CLOSE_SIZE)
                         if self.has_preview() else QRectF())
        right = (self.eye_rect if not self.eye_rect.isEmpty() else self.close_rect).left()
        self.pin_rect = (QRectF(right - CLOSE_SIZE - 2, PAD_Y, CLOSE_SIZE, CLOSE_SIZE)
                         if n.pinned else QRectF())
        self.thumb_rect = QRectF()
        self.fpreview_rect = QRectF()
        self.url_rect = QRectF()
        self.toggle_rect = QRectF()
        y = PAD_Y + HEADER_H + GAP

        if n.type == "text":
            self._title_layouts, th = ([], 0.0)
            self._body_layouts, bh = ([], 0.0)
            if n.title.strip():
                self._title_layouts, th = layout_text(n.title.strip(), f.text_title, inner, 15 * f.scale * 1.35)
            self._check_rows = []
            self._md_bullets, self._md_quotes, self._md_rules, self._link_areas = [], [], [], []
            self._md_numbers, self._code_blocks = [], []
            self._fold = None
            body = self._preview_body if self._preview_body is not None else n.body
            self._collapsed_summary = None
            if self.preview_hidden() and self._row_drag is None:
                # 清單收合：只顯示標題與完成數
                done, total = checklist_counts(n.body)
                self._collapsed_summary = (done, total)
                bh = 20.0
            elif body.strip("\n"):
                bh = self._layout_body(body, f, inner, 13 * f.scale * 1.6)
                limit = FOLD_MAX * f.scale
                if bh > limit + FOLD_SLACK * f.scale and self._row_drag is None:
                    # 長文字：預設只顯示前面一段，底部「展開全文／收合」
                    folded = not getattr(n, "unfold", 0)
                    self._fold = {"folded": folded, "limit": limit, "full": bh,
                                  "lines": max(1, round((bh - limit) / (13 * f.scale * 1.6)))}
                    bh = (limit if folded else bh) + 2 + FOLD_BAR_H
            self._title_y = y
            self._body_y = y + th + (6 if th and bh else 0)
            if self._fold is not None:
                vis = self._fold["limit"] if self._fold["folded"] else self._fold["full"]
                self.toggle_rect = QRectF(PAD_X, self._body_y + vis + 2, inner, FOLD_BAR_H)
            for row in self._check_rows:
                row["box"].translate(0, self._body_y)
                row["top"] += self._body_y
            content = th + bh + (6 if th and bh else 0)
            self._empty = content == 0
            y += content if content else 20

        elif n.type == "img" and self.preview_hidden():
            # 預覽收起：左邊小縮圖，右邊標題與檔名
            self.thumb_rect = QRectF(PAD_X, y, LINK_BOX, LINK_BOX)
            tx = PAD_X + LINK_BOX + 10
            tw = inner - LINK_BOX - 10
            self.title_rect = QRectF(tx, y, tw, 19)
            self.meta_rect = QRectF(tx, y + 20, tw, 16)
            y += LINK_BOX

        elif n.type == "img":
            self.thumb_rect = QRectF(PAD_X, y, inner, THUMB_H)
            y += THUMB_H + GAP
            self.title_rect = QRectF(PAD_X, y, inner, 19)
            y += 19 + 2
            self.meta_rect = QRectF(PAD_X, y, inner, 15)
            y += 15

        elif n.type == "file":
            p = Path(n.body)
            self._file_exists = p.exists()
            self._file_is_dir = p.is_dir()
            parts = []
            if not self._file_exists:
                parts.append("找不到檔案")
            elif self._file_is_dir:
                parts.append("資料夾")
            else:
                if p.suffix:
                    parts.append(p.suffix[1:].upper())
                try:
                    parts.append(format_size(p.stat().st_size))
                except OSError:
                    pass
            parts.append(str(p.parent))
            fp = self._file_preview
            if fp is not None and not self.preview_hidden():
                if fp[0] == "image":
                    self.thumb_rect = QRectF(PAD_X, y, inner, THUMB_H)
                    y += THUMB_H + GAP
                else:
                    rows = len(fp[1]) + (1 if fp[0] == "dir" and fp[2] > len(fp[1]) else 0)
                    h = max(1, rows) * FILE_PREVIEW_LINE_H + 16
                    self.fpreview_rect = QRectF(PAD_X, y, inner, h)
                    y += h + GAP
            self.box_rect = QRectF(PAD_X, y, LINK_BOX, LINK_BOX)
            tx = PAD_X + LINK_BOX + 10
            tw = inner - LINK_BOX - 10
            self.title_rect = QRectF(tx, y, tw, 19)
            self.meta_rect = QRectF(tx, y + 20, tw, 16)
            fm_t = QFontMetricsF(f.small_title)
            self._title_elided = fm_t.elidedText(n.title or p.name or n.body, Qt.TextElideMode.ElideMiddle, tw)
            fm = QFontMetricsF(f.meta)
            self._meta_elided = fm.elidedText(" · ".join(parts), Qt.TextElideMode.ElideMiddle, tw)
            y += LINK_BOX

        else:  # link
            if n.image_path and not self.preview_hidden():
                self.thumb_rect = QRectF(PAD_X, y, inner, LINK_THUMB_H)
                y += LINK_THUMB_H + GAP
            self.box_rect = QRectF(PAD_X, y, LINK_BOX, LINK_BOX)
            tx = PAD_X + LINK_BOX + 10
            tw = inner - LINK_BOX - 10
            self.title_rect = QRectF(tx, y, tw, 19)
            fm = QFontMetricsF(f.url)
            self._url_elided = fm.elidedText(n.body, Qt.TextElideMode.ElideRight, tw)
            self.url_rect = QRectF(tx, y + 20, min(tw, fm.horizontalAdvance(self._url_elided) + 1), 16)
            fm_t = QFontMetricsF(f.small_title)
            self._title_elided = fm_t.elidedText(n.title or n.body, Qt.TextElideMode.ElideRight, tw)
            y += LINK_BOX

        y += GAP
        self.footer_rect = QRectF(PAD_X, y, inner, FOOTER_H)
        y += FOOTER_H + PAD_Y
        self.logical_h = y
        self.apply_geometry()

    def _layout_body(self, body: str, f: "_Fonts", inner: float, line_h: float) -> float:
        """逐行排版內文；勾選項目前面留出勾選框位置。回傳高度。"""
        lines = body.replace("\r\n", "\n").split("\n")
        idx = [i for i, t in enumerate(lines) if t.strip()]
        self._body_layouts = []
        self._md_bullets: list[tuple[float, float]] = []    # (x, y) 項目符號
        self._md_quotes: list[tuple[float, float]] = []     # (y, 高) 引用左邊線
        self._md_rules: list[float] = []                    # 分隔線 y
        self._link_areas: list[tuple[QRectF, str]] = []     # 內文中的連結（相對內文左上角）
        if not idx:
            return 0.0
        strike = QFont(f.text_body)
        strike.setStrikeOut(True)
        ghost = self._row_drag.get("new_index") if self._row_drag else None
        y = 0.0
        i, last = idx[0], idx[-1]
        while i <= last:
            fence = FENCE_RE.match(lines[i])
            if fence:
                # ``` 程式碼區塊：等寬字、深色底，右上角「複製」
                j = i + 1
                while j < len(lines) and not FENCE_RE.match(lines[j]):
                    j += 1
                code = "\n".join(lines[i + 1:j])
                mono_h = 11 * f.scale * 1.55
                tls, ch = layout_text(code, f.mono, inner - 2 * CODE_PAD - 18, mono_h)
                y += 3
                rect = QRectF(0, y, inner, max(ch, mono_h) + 2 * CODE_PAD)
                self._code_blocks.append({"rect": rect, "text": code, "layouts": tls,
                                          "copy": QRectF(inner - 24, y + 4, 20, 20)})
                y += rect.height() + 5
                i = j + 1
                last = max(last, min(j, len(lines) - 1))
                continue
            cur = i
            i += 1
            m = CHECK_RE.match(lines[cur])
            if m:
                checked = m.group(2) in "xX"
                indent = len(m.group(1).expandtabs(4)) * 6 + HANDLE_EXTRA + CHECK_INDENT
                plain, fm_ = parse_inline(m.group(3))
                tls, h = layout_text(plain, strike if checked else f.text_body, inner - indent, line_h,
                                     make_formats(fm_))
                self._link_areas += link_rects(tls[0], fm_, indent, y)
                box = QRectF(indent - CHECK_INDENT, y + (line_h - CHECK_BOX) / 2, CHECK_BOX, CHECK_BOX)
                rh = max(h, line_h)
                self._check_rows.append({"line": cur, "checked": checked, "box": box, "top": y, "h": rh,
                                         "indent": indent, "layout": tls[0], "ghost": cur == ghost})
                self._body_layouts.append((tls[0], indent, y, checked, cur == ghost))
            elif RULE_RE.match(lines[cur]):
                self._md_rules.append(y + line_h * 0.4)
                y += line_h * 0.8
                continue
            else:
                text, font, lh, indent, extra = lines[cur], f.text_body, line_h, 0.0, []
                if (hm := HEADING_RE.match(text)):
                    level = len(hm.group(1))
                    font = (f.h1, f.h2, f.h3)[level - 1]
                    lh = (17, 15, 14)[level - 1] * f.scale * 1.55
                    text = hm.group(2)
                elif (nm := NUM_RE.match(text)):
                    label = nm.group(2) + "."
                    nw = QFontMetricsF(f.text_body).horizontalAdvance(label)
                    indent = max(22.0, nw + 9) + len(nm.group(1).expandtabs(4)) * 6
                    text = nm.group(3)
                    self._md_numbers.append((indent - 6, y, lh, label))
                elif (bm := BULLET_RE.match(text)):
                    indent = 16.0 + len(bm.group(1).expandtabs(4)) * 6
                    text = bm.group(2)
                    self._md_bullets.append((indent - 10, y + line_h / 2))
                elif (qm := QUOTE_RE.match(text)):
                    indent = 12.0
                    text = qm.group(1)
                    extra = [(0, len(text), "quote", None)]
                plain, fm_ = parse_inline(text)
                if extra:
                    extra = [(0, len(plain), "quote", None)]
                tls, h = layout_text(plain, font, inner - indent, lh, make_formats(extra + fm_))
                if extra:
                    self._md_quotes.append((y, max(h, lh)))
                self._link_areas += link_rects(tls[0], fm_, indent, y)
                self._body_layouts.append((tls[0], indent, y, None, False))
                h = max(h, lh)
                y += h
                continue
            y += max(h, line_h)
        return y

    # ---------------------------------------------------------------- 勾選項目拖曳排序
    def _row_at(self, lp: QPointF) -> dict | None:
        for row in getattr(self, "_check_rows", []):
            if row["top"] <= lp.y() < row["top"] + row["h"] and 0 <= lp.x() <= self.note.width:
                return row
        return None

    def _handle_rect(self, row: dict) -> QRectF:
        return QRectF(0, row["top"], PAD_X + row["indent"] - CHECK_INDENT, row["h"])

    def _start_row_drag(self, line: int, lp: QPointF) -> None:
        row = next((r for r in self._check_rows if r["line"] == line), None)
        if row is None:
            return
        self._row_drag = {
            "line": line, "orig": self.note.body, "new_index": line, "body": self.note.body,
            "grab": lp.y() - row["top"], "y": lp.y(), "row": dict(row),
            "slots": [(r["line"], r["top"], r["top"] + r["h"]) for r in self._check_rows],
        }
        self._preview_body = self.note.body
        self.setCursor(Qt.CursorShape.ClosedHandCursor)
        self.relayout()
        self.update()

    def _update_row_drag(self, lp: QPointF) -> None:
        d = self._row_drag
        if d is None:
            return
        slots = d["slots"]
        top = min(s[1] for s in slots)
        bottom = max(s[2] for s in slots)
        half = d["row"]["h"] / 2      # 可以超出清單上下半行，方便拖到最前或最後
        d["y"] = max(top - half + d["grab"], min(bottom - d["row"]["h"] + half + d["grab"], lp.y()))
        cy = d["y"] - d["grab"] + d["row"]["h"] / 2     # 拖曳中那一行的中心
        i = d["line"]
        # 依中心點比較：排在中心點比它高的其他項目之後
        others = [(line, (t + b) / 2) for line, t, b in slots if line != i]
        above = [line for line, center in others if center < cy]
        lines = d["orig"].split("\n")
        item = lines.pop(i)
        if not others:
            idx = i
        elif above:
            last = above[-1]
            idx = (last if last < i else last - 1) + 1          # 放在最後一個比它高的項目之後
        else:
            first = others[0][0]
            idx = first if first < i else first - 1             # 放在第一個項目之前
        lines.insert(idx, item)
        body = "\n".join(lines)
        if body != d["body"] or idx != d["new_index"]:
            d["body"] = body
            d["new_index"] = idx
            self._preview_body = body
            self.relayout()
        self.update()

    def _finish_row_drag(self) -> None:
        d, self._row_drag = self._row_drag, None
        self._preview_body = None
        if d is None:
            return
        if d["body"] != d["orig"]:
            self.board.reorder_lines(self, d["body"], d["orig"])
        else:
            self.relayout()
        self.update()

    def check_at(self, lp: QPointF) -> int | None:
        """邏輯座標 lp 落在某個勾選框上時，回傳該行在內文中的行號。"""
        if self.note.type != "text":
            return None
        for row in getattr(self, "_check_rows", []):
            if row["box"].translated(PAD_X, 0).adjusted(-5, -5, 5, 5).contains(lp):
                return row["line"]
        return None

    def apply_geometry(self) -> None:
        z = self.zoom
        m = self._margin
        ox, oy = self._vis_off.x(), self._vis_off.y()
        self.setGeometry(round((self.note.x - m + ox) * z), round((self.note.y - m + oy) * z),
                         max(1, round((self.note.width + 2 * m) * z)),
                         max(1, round((self.logical_h + 2 * m) * z)))
        self._update_shadow()
        self._links_dirty()

    def _links_dirty(self) -> None:
        layer = getattr(self.board, "link_layer", None)
        if layer is not None and getattr(self.board, "links", None):
            layer.note_moved(self.note.id)     # 只重畫跟這張有關的連線

    def event(self, e):  # noqa: D401
        if e.type() == QEvent.Type.ZOrderChange:
            sched = getattr(self.board, "schedule_top_raise", None)
            if sched is not None:
                sched()          # 便利貼被提到上層後，連線圖層要再回到最上面
        return super().event(e)

    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        self._links_dirty()

    def hideEvent(self, e):  # noqa: N802
        super().hideEvent(e)
        self._links_dirty()

    def apply_position(self) -> None:
        """只移動位置（拖曳中使用）。"""
        z = self.zoom
        m = self._margin
        self.move(round((self.note.x - m + self._vis_off.x()) * z), round((self.note.y - m + self._vis_off.y()) * z))
        self._links_dirty()

    def logical_rect(self) -> QRectF:
        return QRectF(self.note.x, self.note.y, self.note.width, self.logical_h)

    def set_zoom(self, zoom: float) -> None:
        self.zoom = zoom
        self.apply_geometry()
        self.update()

    def set_selected(self, on: bool) -> None:
        if on != self.selected:
            self.selected = on
            self.update()

    def set_dimmed(self, on: bool) -> None:
        if on != self.dimmed:
            self.dimmed = on
            self._update_shadow()
            self.update()

    def set_merge_target(self, on: bool) -> None:
        if on != self.merge_target:
            self.merge_target = on
            self.update()

    def set_dragging(self, on: bool) -> None:
        if on == self.dragging:
            return
        self.dragging = on
        if on:
            # 依卡片尺寸算出放大後需要的外擴空間
            self._margin = self._lift_margin(DRAG_LIFT)
            self.apply_geometry()
        else:
            self._update_shadow()
        self._tilt_anim.stop()
        self._tilt_anim.setStartValue(self._tilt)
        self._tilt_anim.setEndValue(DRAG_LIFT if on else 0.0)
        self._tilt_anim.start()
        self.update()

    def _lift_margin(self, amount: float) -> float:
        return math.ceil(max(self.note.width, self.logical_h) * abs(amount) / 2) + 3

    def set_outer_tilt(self, angle: float, offset: QPointF) -> None:
        """所在群組被拖曳時跟著一起拿起來：angle 是放大比例，offset 是以群組中心放大造成的位移。"""
        if self.dragging:
            return
        self._tilt = angle
        self._vis_off = QPointF(offset)
        lifted = bool(angle)
        if lifted:
            need = self._lift_margin(angle)
            self._margin = max(self._margin, need)
        else:
            self._margin = 0.0
        self._lifted = lifted
        self.apply_geometry()
        QWidget.update(self)          # 只是角度變了：重畫但沿用內容快取

    def _on_tilt(self, value) -> None:
        self._tilt = float(value)
        QWidget.update(self)          # 只是角度變了：重畫但沿用內容快取

    def _on_tilt_finished(self) -> None:
        if not self.dragging and self._margin:
            self._tilt = 0.0
            self._margin = 0.0
            self.apply_geometry()
            QWidget.update(self)

    def _update_shadow(self) -> None:
        z = self.zoom
        if self.dragging or self._lifted:
            blur, off, alpha = 40, 18, 0.55
        elif theme.STYLE == "cork":         # 釘在軟木塞上：影子貼近、比較實
            blur, off, alpha = 7, 3, 0.45
        else:
            blur, off, alpha = 14, 4, 0.35
        if self.dimmed:
            alpha *= 0.25
        self._shadow.set_params(blur * z, off * z, QColor(0, 0, 0, int(255 * alpha)))

    # ------------------------------------------------------------------ 繪製
    def _thumb_pixmap(self) -> QPixmap | None:
        dpr = self.devicePixelRatioF()
        tw = max(1, round(self.thumb_rect.width() * self.zoom * dpr))
        th = max(1, round(self.thumb_rect.height() * self.zoom * dpr))
        path = Path(self.note.body) if self.note.type == "file" else self.image_file()
        key = (str(path), tw, th)
        if key == self._thumb_key:
            return self._thumb
        self._thumb_key = key
        self._thumb = None
        if not path or not path.is_file():
            return None
        reader = QImageReader(str(path))
        reader.setAutoTransform(True)
        size = reader.size()
        if size.isValid() and size.width() > 0 and size.height() > 0:
            s = max(tw / size.width(), th / size.height())
            if s < 1:
                reader.setScaledSize(QSize(max(1, round(size.width() * s)),
                                           max(1, round(size.height() * s))))
        img = reader.read()
        if img.isNull():
            return None
        img = img.scaled(tw, th, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                         Qt.TransformationMode.SmoothTransformation)
        x = max(0, (img.width() - tw) // 2)
        y = max(0, (img.height() - th) // 2)
        self._thumb = QPixmap.fromImage(img.copy(x, y, tw, th))
        return self._thumb

    # ------------------------------------------------------------------ 繪製快取
    # 便利貼內容（文字排版、圖示）畫一次很花時間，而拖曳、捲動時旁邊的便利貼會一直被要求重畫。
    # 畫好的結果存成點陣圖：只有呼叫 update()（內容或狀態真的變了）、大小／縮放改變或
    # 跨過一分鐘（時間文字會變）時才重新繪製。
    def update(self, *args):  # noqa: D401
        self._render_cache = None
        super().update(*args)

    _PAD = 2       # 快取四周留透明邊（裝置像素），放大貼圖時卡片邊緣才平滑

    def paintEvent(self, event):  # noqa: N802
        # 快取存「沒有放大」的內容：拖曳開始／放開時放大比例逐格變化，只縮放點陣圖，
        # 不必每一格重新排版文字（內容多、有 emoji 的便利貼排版很慢）。
        dpr = self.devicePixelRatioF()
        z = self.zoom
        cw, ch = self.note.width * z, self.logical_h * z
        pad = self._PAD
        key = (round(cw * dpr), round(ch * dpr), dpr, int(datetime.now().timestamp() // 60))
        pm = getattr(self, "_render_cache", None)
        if pm is None or self._render_key != key:
            pm = QPixmap(key[0] + 2 * pad, key[1] + 2 * pad)
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.GlobalColor.transparent)
            pp = QPainter(pm)
            pp.translate(pad / dpr, pad / dpr)
            self._render(pp)
            pp.end()
            self._render_cache = pm
            self._render_key = key
        _RenderBudget.touch(self, pm)
        p = QPainter(self)
        m = self._margin * z - pad / dpr
        if self._tilt:
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.translate(m + pad / dpr + cw / 2, m + pad / dpr + ch / 2)
            p.scale(1 + self._tilt, 1 + self._tilt)
            p.translate(-cw / 2 - pad / dpr, -ch / 2 - pad / dpr)
            p.drawPixmap(QPointF(0, 0), pm)
        else:
            r = QRectF(event.rect())
            src = r.translated(-m, -m)
            p.drawPixmap(r, pm, QRectF(src.x() * dpr, src.y() * dpr, src.width() * dpr, src.height() * dpr))
        p.end()

    @staticmethod
    def _paint_paper(p: QPainter, c: dict, w: float, h: float) -> None:
        """實體佈告欄：一張便利貼紙。上方黏膠處稍暗，越往下越翹起（淡淡的陰影），右下角折起一角。"""
        k = max(6.0, min(16.0, w * 0.07, h * 0.12))      # 折角大小
        r = CORK_RADIUS
        paper = QPainterPath()
        paper.moveTo(r, 0)
        paper.lineTo(w - r, 0)
        paper.quadTo(w, 0, w, r)
        paper.lineTo(w, h - k)
        paper.lineTo(w - k, h)
        paper.lineTo(r, h)
        paper.quadTo(0, h, 0, h - r)
        paper.lineTo(0, r)
        paper.quadTo(0, 0, r, 0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c["bg"])
        p.drawPath(paper)
        shade = QLinearGradient(0, 0, 0, h)
        shade.setColorAt(0.0, QColor(0, 0, 0, 14))
        shade.setColorAt(min(0.45, 28 / max(h, 1)), QColor(0, 0, 0, 0))
        shade.setColorAt(0.6, QColor(0, 0, 0, 0))
        shade.setColorAt(1.0, QColor(60, 40, 0, 24))
        p.setBrush(shade)
        p.drawPath(paper)
        # 折起來的一角：背面顏色稍淺，摺線一條淡淡的暗線
        flap = QPainterPath()
        flap.moveTo(w, h - k)
        flap.lineTo(w - k, h)
        flap.lineTo(w - k, h - k)
        flap.closeSubpath()
        p.setBrush(QColor(0, 0, 0, 34))
        p.drawPath(flap.translated(-1.2, -1.2))
        grad = QLinearGradient(w - k, h - k, w - k / 2, h - k / 2)
        grad.setColorAt(0.0, QColor(c["bg"]).lighter(104))
        grad.setColorAt(1.0, QColor(c["bg"]).darker(112))
        p.setBrush(grad)
        p.drawPath(flap)
        p.setPen(QPen(QColor(0, 0, 0, 45), 0.8))
        p.drawLine(QPointF(w, h - k), QPointF(w - k, h))

    def _render(self, p: QPainter) -> None:
        f = _Fonts.get()
        c = theme.note_colors(self.note.color)
        n = self.note
        w = float(n.width)
        h = self.logical_h

        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.scale(self.zoom, self.zoom)       # 不含放大與外擴邊距：由 paintEvent 縮放快取
        base_opacity = 0.25 if self.dimmed else 1.0
        if n.type == "text" and getattr(self, "_collapsed_summary", None) and \
                self._collapsed_summary[0] == self._collapsed_summary[1]:
            base_opacity *= 0.65          # 已完成並收合的清單：淡一點
        p.setOpacity(base_opacity)


        # 卡片底與邊框
        cork = theme.STYLE == "cork"
        rad = radius()
        bw = theme.BORDER_W
        if cork:
            self._paint_paper(p, c, w, h)
        else:
            p.setPen(QPen(c["bd"], bw))
            p.setBrush(c["bg"])
            p.drawRoundedRect(QRectF(bw / 2, bw / 2, w - bw, h - bw), rad, rad)
        if self.merge_target:
            glow = QColor(c["ac"])
            glow.setAlphaF(0.12)
            p.setBrush(glow)
            p.setPen(QPen(c["ac"], 2, Qt.PenStyle.DashLine))
            p.drawRoundedRect(QRectF(1, 1, w - 2, h - 2), max(1.0, rad - 0.5), max(1.0, rad - 0.5))
        elif self.selected:
            p.setPen(QPen(c["ac"], 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(1, 1, w - 2, h - 2), max(1.0, rad - 0.5), max(1.0, rad - 0.5))

        # 頂部列：圓點 + 類型標籤 + ×（實體佈告欄：圓點換成上方中間的圖釘）
        cy = PAD_Y + HEADER_H / 2
        if cork:
            theme.paint_pin(p, QPointF(w / 2, cy), theme.pin_color(n.id))
        else:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c["ac"])
            p.drawEllipse(QPointF(PAD_X + 4, cy), 4, 4)
        p.setFont(f.label)
        p.setPen(c["ac"])
        p.drawText(QRectF(PAD_X + (2 if cork else 16), PAD_Y, 120, HEADER_H),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   theme.TYPE_LABELS.get(n.type, ""))
        if self._hover == "close":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.overlay(22))
            p.drawRoundedRect(self.close_rect, 6, 6)
        icons.paint(p, self.close_rect.adjusted(6, 6, -6, -6), "x",
                    theme.TEXT_SOFT if self._hover == "close" else theme.TEXT_DIM)
        if not self.pin_rect.isEmpty():
            if self._hover == "pin":
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(theme.overlay(22))
                p.drawRoundedRect(self.pin_rect, 6, 6)
            icons.paint(p, self.pin_rect.adjusted(5, 5, -5, -5), "pin-note", c["ac"], 2.2)
        if not self.eye_rect.isEmpty():
            if self._hover == "eye":
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(theme.overlay(22))
                p.drawRoundedRect(self.eye_rect, 6, 6)
            icons.paint(p, self.eye_rect.adjusted(5, 5, -5, -5),
                        "eye-off" if self.preview_hidden() else "eye",
                        theme.TEXT_SOFT if self._hover == "eye" else theme.TEXT_DIM)
        if n.type == "text" and self.has_preview():
            done, total = checklist_counts(n.body)
            p.setFont(f.meta)
            p.setPen(QColor(c["ac"]) if done == total else QColor(theme.TEXT_DIM))
            left = min(r.left() for r in (self.close_rect, self.eye_rect, self.pin_rect) if not r.isEmpty())
            p.drawText(QRectF(left - 80, PAD_Y, 74, HEADER_H),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{done}/{total}")

        # 內容
        if n.type == "text":
            self._paint_text(p, f, c, base_opacity)
        elif n.type == "img":
            self._paint_image(p, f, c)
        elif n.type == "file":
            self._paint_file(p, f, c)
        else:
            self._paint_link(p, f, c)

        # 底部時間
        p.setOpacity(base_opacity)
        p.setFont(f.footer)
        p.setPen(QColor(theme.TEXT_FAINT))
        fr = self.footer_rect
        vc = Qt.AlignmentFlag.AlignVCenter
        created = format_time(n.created_at)
        p.drawText(fr, Qt.AlignmentFlag.AlignLeft | vc, created)
        fm = QFontMetricsF(f.footer)
        x = fr.left() + fm.horizontalAdvance(created) + 10
        if n.due_at:
            state = due_state(n.due_at)
            col = QColor("#E06C6C") if state == "overdue" else (
                QColor(c["ac"]) if state == "soon" else QColor(theme.TEXT_DIM))
            icons.paint(p, QRectF(x, fr.center().y() - 6, 12, 12), "bell", col, 2.2)
            x += 15
            due_txt = format_due(n.due_at) + (" ↻" if n.repeat else "")
            p.setPen(col)
            p.drawText(QRectF(x, fr.top(), fr.right() - x, fr.height()), Qt.AlignmentFlag.AlignLeft | vc,
                       due_txt)
            x += fm.horizontalAdvance(due_txt) + 10
        tags = n.tag_list()
        if tags and not self.preview_loading and fr.right() - x > 24:
            text = fm.elidedText("  ".join("#" + t for t in tags), Qt.TextElideMode.ElideRight,
                                 fr.right() - x)
            p.setPen(QColor(c["ac"]))
            p.drawText(QRectF(x, fr.top(), fr.right() - x, fr.height()), Qt.AlignmentFlag.AlignRight | vc, text)
        if self.preview_loading:
            p.setPen(QColor(theme.LINK_COLOR))
            p.drawText(self.footer_rect, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       "載入預覽中…")
        if self._hover == "resize" or self._press_target == "resize":
            p.setOpacity(1.0)
            p.setPen(QPen(c["ac"], 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            mid = max(PAD_Y + HEADER_H + 14, h / 2)
            p.drawLine(QPointF(w - 3, mid - 14), QPointF(w - 3, mid + 14))

    def _paint_text(self, p: QPainter, f: _Fonts, c, base_opacity: float) -> None:
        p.setPen(c["fg"])
        for tl in self._title_layouts:
            tl.draw(p, QPointF(PAD_X, self._title_y))
        if getattr(self, "_collapsed_summary", None):
            done, total = self._collapsed_summary
            r = QRectF(PAD_X, self._body_y, self.note.width - 2 * PAD_X, 20)
            p.setFont(f.meta)
            if done == total:
                p.setPen(QColor(c["ac"]))
                text = f"✓ 全部完成（{total} 項）· 點 👁 展開"
            else:
                p.setPen(QColor(theme.TEXT_DIM))
                text = f"已完成 {done}/{total} 項 · 點 👁 展開"
            p.drawText(r, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
            return
        fold = getattr(self, "_fold", None)
        if fold is not None and fold["folded"]:
            p.save()
            p.setClipRect(QRectF(0, 0, self.note.width, self._body_y + fold["limit"]))
        if getattr(self, "_code_blocks", None):
            self._paint_code_blocks(p, c, base_opacity)
        if self._body_layouts:
            p.setPen(c["fg"])
            for tl, indent, y, checked, ghost in self._body_layouts:
                if ghost:
                    continue
                p.setOpacity(base_opacity * (0.45 if checked else 0.85))
                tl.draw(p, QPointF(PAD_X + indent, self._body_y + y))
            p.setOpacity(base_opacity)
            ac = QColor(c["ac"])
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(ac)
            for bx, by in getattr(self, "_md_bullets", ()):
                p.drawEllipse(QPointF(PAD_X + bx, self._body_y + by), 2.3, 2.3)
            if getattr(self, "_md_numbers", None):
                p.setFont(f.text_body)
                p.setPen(ac)
                for nx, ny, nh, label in self._md_numbers:
                    p.drawText(QRectF(PAD_X, self._body_y + ny, nx, nh),
                               Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, label)
                p.setPen(Qt.PenStyle.NoPen)
            for qy, qh in getattr(self, "_md_quotes", ()):
                p.drawRoundedRect(QRectF(PAD_X, self._body_y + qy + 2, 3, qh - 4), 1.5, 1.5)
            if getattr(self, "_md_rules", None):
                rule = QColor(c["fg"])
                rule.setAlphaF(0.18)
                p.setPen(QPen(rule, 1))
                for ry in self._md_rules:
                    p.drawLine(QPointF(PAD_X, self._body_y + ry), QPointF(self.note.width - PAD_X, self._body_y + ry))
            for row in self._check_rows:
                if row["ghost"]:
                    # 拖曳中的項目原本位置：虛線框
                    slot = QRectF(PAD_X - 6, row["top"] + 1, self.note.width - 2 * PAD_X + 12, row["h"] - 2)
                    ac = QColor(c["ac"])
                    ac.setAlphaF(0.55)
                    p.setPen(QPen(ac, 1.2, Qt.PenStyle.DashLine))
                    fill = QColor(c["ac"])
                    fill.setAlphaF(0.07)
                    p.setBrush(fill)
                    p.drawRoundedRect(slot, 6, 6)
                    continue
                self._paint_check_box(p, c, row["box"].translated(PAD_X, 0), row["checked"],
                                      self._hover == f"check:{row['line']}")
                if self._row_drag is None and (self._hover_row == row["line"]
                                               or self._hover == f"handle:{row['line']}"):
                    self._paint_handle(p, c, self._handle_rect(row), self._hover == f"handle:{row['line']}")
            if self._row_drag is not None:
                self._paint_floating_row(p, f, c, base_opacity)
        if fold is not None:
            if fold["folded"]:
                p.restore()
                self._paint_fold_fade(p, c, fold)
            self._paint_fold_bar(p, f, c, fold)
        if self._empty:
            p.setFont(f.placeholder)
            p.setPen(QColor(theme.TEXT_FAINT))
            p.drawText(QRectF(PAD_X, self._title_y, self.note.width - 2 * PAD_X, 20),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "（空白便利貼）")

    def _paint_code_blocks(self, p: QPainter, c, base_opacity: float) -> None:
        f = _Fonts.get()
        for i, b in enumerate(self._code_blocks):
            r = b["rect"].translated(PAD_X, self._body_y)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.code_bg())
            p.drawRoundedRect(r, 6, 6)
            p.setPen(QColor(theme.TEXT_SOFT) if theme.MODE != "light" else c["fg"])
            p.setFont(f.mono)
            for tl in b["layouts"]:
                tl.draw(p, QPointF(r.x() + CODE_PAD, r.y() + CODE_PAD))
            cr = b["copy"].translated(PAD_X, self._body_y)
            hover = self._hover == f"codecopy:{i}"
            if hover:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(theme.overlay(26))
                p.drawRoundedRect(cr, 5, 5)
            icons.paint(p, cr.adjusted(3, 3, -3, -3), "copy", c["ac"] if hover else theme.TEXT_DIM)
        p.setOpacity(base_opacity)

    def _paint_fold_fade(self, p: QPainter, c, fold) -> None:
        """折疊處的漸層，讓文字自然淡出。"""
        from PySide6.QtGui import QLinearGradient
        bottom = self._body_y + fold["limit"]
        top = bottom - 34
        g = QLinearGradient(0, top, 0, bottom)
        clear = QColor(c["bg"])
        clear.setAlpha(0)
        g.setColorAt(0, clear)
        g.setColorAt(1, QColor(c["bg"]))
        p.fillRect(QRectF(1, top, self.note.width - 2, bottom - top), g)

    def _paint_fold_bar(self, p: QPainter, f: _Fonts, c, fold) -> None:
        r = self.toggle_rect
        hover = self._hover == "fold"
        line = QColor(c["fg"])
        line.setAlphaF(0.14)
        p.setPen(QPen(line, 1))
        p.drawLine(QPointF(r.left(), r.top() + 0.5), QPointF(r.right(), r.top() + 0.5))
        if hover:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.overlay(18))
            p.drawRoundedRect(r.adjusted(-4, 2, 4, 0), 6, 6)
        p.setFont(f.meta)
        p.setPen(QColor(c["ac"]) if hover else QColor(theme.TEXT_DIM))
        text = f"▾ 展開全文（還有約 {fold['lines']} 行）" if fold["folded"] else "▴ 收合長文字"
        p.drawText(r.adjusted(0, 2, 0, 0), Qt.AlignmentFlag.AlignCenter, text)

    def _paint_handle(self, p: QPainter, c, r: QRectF, strong: bool) -> None:
        col = QColor(c["ac"] if strong else theme.TEXT_DIM)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        cx = r.right() - HANDLE_EXTRA / 2 - 6
        cy = r.top() + min(r.height(), 13 * 1.6) / 2
        for dx in (-2.2, 2.2):
            for dy in (-4, 0, 4):
                p.drawEllipse(QPointF(cx + dx, cy + dy), 1.15, 1.15)

    def _paint_floating_row(self, p: QPainter, f, c, base_opacity: float) -> None:
        d = self._row_drag
        row = d["row"]
        top = d["y"] - d["grab"]
        rect = QRectF(PAD_X - 6, top, self.note.width - 2 * PAD_X + 12, row["h"])
        p.setOpacity(base_opacity)
        shadow = QColor(0, 0, 0, 90)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(shadow)
        p.drawRoundedRect(rect.translated(0, 3), 6, 6)
        p.setBrush(QColor(c["bg"]).lighter(125))
        p.setPen(QPen(c["ac"], 1.2))
        p.drawRoundedRect(rect, 6, 6)
        box = QRectF(PAD_X + row["indent"] - CHECK_INDENT, top + (13 * 1.6 - CHECK_BOX) / 2, CHECK_BOX, CHECK_BOX)
        self._paint_check_box(p, c, box, row["checked"], False)
        p.setPen(c["fg"])
        p.setOpacity(base_opacity * (0.45 if row["checked"] else 0.95))
        row["layout"].draw(p, QPointF(PAD_X + row["indent"], top))
        p.setOpacity(base_opacity)

    def _paint_check_box(self, p: QPainter, c, r: QRectF, checked: bool, hover: bool) -> None:
        if checked:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c["ac"])
            p.drawRoundedRect(r, 4, 4)
            pen = QPen(QColor(c["bg"]), 2)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            path = QPainterPath(QPointF(r.left() + 3.5, r.center().y() + 0.5))
            path.lineTo(r.left() + 6.5, r.bottom() - 4)
            path.lineTo(r.right() - 3.5, r.top() + 4)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
            return
        ac = QColor(c["ac"])
        if hover:
            fill = QColor(ac)
            fill.setAlphaF(0.18)
            p.setBrush(fill)
        else:
            p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(ac, 1.6))
        p.drawRoundedRect(r.adjusted(0.8, 0.8, -0.8, -0.8), 4, 4)

    def _paint_image(self, p: QPainter, f: _Fonts, c) -> None:
        r = self.thumb_rect
        path = QPainterPath()
        path.addRoundedRect(r, 8, 8)
        p.save()
        p.setClipPath(path)
        pm = self._thumb_pixmap()
        if pm is not None:
            p.drawPixmap(r, pm, QRectF(pm.rect()))
        else:
            p.fillRect(r, c["bd"])
            icon_r = QRectF(r.center().x() - 14, r.center().y() - 22, 28, 28)
            icons.paint(p, icon_r, "image", c["ac"])
            p.setFont(f.meta)
            p.setPen(c["fg"])
            p.drawText(QRectF(r.left(), r.center().y() + 10, r.width(), 18),
                       Qt.AlignmentFlag.AlignCenter,
                       "找不到原檔" if self.board.storage.is_external_image(self.note.image_path) else "找不到圖片")
        p.restore()

        p.setFont(f.small_title)
        p.setPen(c["fg"])
        title = QFontMetricsF(f.small_title).elidedText(
            self.note.title or "未命名圖片", Qt.TextElideMode.ElideRight, self.title_rect.width())
        p.drawText(self.title_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, title)
        p.setFont(f.meta)
        p.setPen(QColor(theme.TEXT_DIM))
        meta = QFontMetricsF(f.meta).elidedText(self._meta_text, Qt.TextElideMode.ElideMiddle,
                                               self.meta_rect.width())
        p.drawText(self.meta_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, meta)

    def _paint_file(self, p: QPainter, f: _Fonts, c) -> None:
        if not self.thumb_rect.isEmpty():
            path = QPainterPath()
            path.addRoundedRect(self.thumb_rect, 8, 8)
            p.save()
            p.setClipPath(path)
            pm = self._thumb_pixmap()
            if pm is not None:
                p.drawPixmap(self.thumb_rect, pm, QRectF(pm.rect()))
            else:
                p.fillRect(self.thumb_rect, c["bd"])
            p.restore()
        fp = self._file_preview
        if not self.fpreview_rect.isEmpty() and fp is not None:
            pr = self.fpreview_rect
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 55))
            p.drawRoundedRect(pr, 8, 8)
            font = f.mono if fp[0] == "text" else f.meta
            p.setFont(font)
            fm = QFontMetricsF(font)
            lines = list(fp[1])
            if fp[0] == "dir" and fp[2] > len(lines):
                lines.append(f"…共 {fp[2]} 項")
            tw = pr.width() - 20
            y = pr.top() + 8
            p.setPen(QColor(theme.TEXT_DIM))
            for ln in lines:
                p.drawText(QRectF(pr.left() + 10, y, tw, FILE_PREVIEW_LINE_H),
                           Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                           fm.elidedText(ln, Qt.TextElideMode.ElideRight, tw))
                y += FILE_PREVIEW_LINE_H
        r = self.box_rect
        hover = self._hover == "filebox"
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(c["ac"]).darker(260) if hover else c["bd"])
        p.drawRoundedRect(r, 8, 8)
        icon_col = c["ac"] if self._file_exists else QColor(theme.TEXT_FAINT)
        icons.paint(p, r.adjusted(8, 8, -8, -8), "folder" if self._file_is_dir else "file", icon_col)
        p.setFont(f.small_title)
        p.setPen(c["fg"])
        p.drawText(self.title_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   self._title_elided)
        p.setFont(f.meta)
        p.setPen(QColor("#E06C6C") if not self._file_exists else QColor(theme.TEXT_DIM))
        p.drawText(self.meta_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   self._meta_elided)

    def _paint_link(self, p: QPainter, f: _Fonts, c) -> None:
        from .clipboard import domain_of

        if not self.thumb_rect.isEmpty():
            pm = self._thumb_pixmap()
            path = QPainterPath()
            path.addRoundedRect(self.thumb_rect, 8, 8)
            p.save()
            p.setClipPath(path)
            if pm is not None:
                p.drawPixmap(self.thumb_rect, pm, QRectF(pm.rect()))
            else:
                p.fillRect(self.thumb_rect, c["bd"])
            p.restore()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c["bd"])
        p.drawRoundedRect(self.box_rect, 8, 8)
        dom = domain_of(self.note.body)
        initial = (dom[:1] or "?").upper()
        p.setFont(f.initial)
        p.setPen(c["ac"])
        p.drawText(self.box_rect, Qt.AlignmentFlag.AlignCenter, initial)

        p.setFont(f.small_title)
        p.setPen(c["fg"])
        p.drawText(self.title_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   self._title_elided)
        font = QFont(f.url)
        if self._hover == "url":
            font.setUnderline(True)
        p.setFont(font)
        p.setPen(QColor(theme.LINK_COLOR))
        p.drawText(QRectF(self.url_rect.left(), self.url_rect.top(), self.title_rect.width(), 16),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._url_elided)

    # ------------------------------------------------------------------ 滑鼠
    def _hit(self, pos: QPointF) -> str | None:
        lp = QPointF(pos.x() / self.zoom - self._margin, pos.y() / self.zoom - self._margin)
        if self.close_rect.contains(lp):
            return "close"
        if not self.pin_rect.isEmpty() and self.pin_rect.contains(lp):
            return "pin"
        if not self.eye_rect.isEmpty() and self.eye_rect.contains(lp):
            return "eye"
        if (self.note.width - RESIZE_W <= lp.x() <= self.note.width + 1
                and PAD_Y + HEADER_H < lp.y() <= self.logical_h):
            return "resize"
        if self.note.type == "text":
            fold = getattr(self, "_fold", None)
            if fold is not None and self.toggle_rect.contains(lp):
                return "fold"
            if fold is not None and fold["folded"] and lp.y() > self._body_y + fold["limit"]:
                return None          # 折疊起來看不到的部分
            for i, b in enumerate(getattr(self, "_code_blocks", ())):
                if b["copy"].translated(PAD_X, self._body_y).adjusted(-2, -2, 2, 2).contains(lp):
                    return f"codecopy:{i}"
            row = self._row_at(lp)
            if row is not None and self._handle_rect(row).contains(lp):
                return f"handle:{row['line']}"
        ci = self.check_at(lp)
        if ci is not None:
            return f"check:{ci}"
        if self.note.type == "link" and self.url_rect.contains(lp):
            return "url"
        if self.note.type == "text" and not self._row_drag:
            for i, (r, _url) in enumerate(getattr(self, "_link_areas", ())):
                if r.translated(PAD_X, self._body_y).adjusted(-1, -1, 1, 1).contains(lp):
                    return f"mdlink:{i}"
        if self.note.type == "file" and self.box_rect.contains(lp):
            return "filebox"
        if not self.thumb_rect.isEmpty() and self.thumb_rect.contains(lp):
            return "thumb"
        return None

    def _set_hover(self, hit: str | None) -> None:
        if hit == self._hover:
            return
        self._hover = hit
        if hit in ("close", "eye", "pin"):
            self.setCursor(Qt.CursorShape.ArrowCursor)
        elif hit == "resize":
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif hit == "linkend":
            self.setCursor(Qt.CursorShape.SizeAllCursor)
        elif (hit or "").startswith("handle:"):
            self.setCursor(Qt.CursorShape.SizeVerCursor)
        elif hit in ("url", "fold") or (hit or "").startswith(("check:", "mdlink:", "codecopy:")):
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        elif not self.dragging:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        if hit == "url":
            self.setToolTip(self.note.body)
        elif (hit or "").startswith("mdlink:"):
            self.setToolTip(self._link_url(hit))
        elif hit == "pin":
            self.setToolTip("已釘選：不能拖曳，也不會被自動排列移動\n點一下取消釘選")
        elif hit == "resize":
            self.setToolTip("左右拖曳調整寬度；雙擊恢復預設寬度")
        elif (hit or "").startswith("codecopy:"):
            self.setToolTip("複製程式碼")
        elif hit == "eye" and self.note.type == "text":
            self.setToolTip("展開清單" if self.preview_hidden() else "收合清單")
        elif hit == "eye":
            self.setToolTip("顯示預覽圖" if self.preview_hidden() else "收起預覽圖")
        elif hit == "filebox":
            self.setToolTip(f"{self.note.body}\n\n拖曳圖示可把檔案放到其他程式（檔案總管、Email…）\n雙擊開啟")
        elif self.note.type == "file":
            self.setToolTip(self.note.body)
        else:
            self.setToolTip("")
        self.update()

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.MouseButton.MiddleButton:
            e.ignore()          # 中鍵拖動版面交給佈告欄
            return
        if e.button() == Qt.MouseButton.LeftButton:
            if self.board.link_press_at(e.globalPosition()):
                self._press_target = "link"         # 按在連線端點上：拖曳改出入口
                e.accept()
                return
            hit = self._hit(e.position())
            if hit == "resize":
                self._press_target = "resize"
                self._resize_start = (e.globalPosition().x(), float(self.note.width))
                self.board.begin_note_resize(self)
            elif (hit or "").startswith("handle:"):
                self._press_target = hit
                self._start_row_drag(int(hit.split(":")[1]), self._logical(e.position()))
            elif hit == "url" or (hit or "").startswith("mdlink:"):
                # 點一下開啟網址；按住拖動則改成移動整張便利貼
                self._press_target = hit
                self._press_pos = e.position()
                self._press_event = e.clone()
            elif hit in ("close", "eye", "pin", "fold") or (hit or "").startswith(("check:", "codecopy:")):
                self._press_target = hit
            elif hit == "filebox":
                self._press_target = "filebox"
                self._press_pos = e.position()
                self.board.ensure_selected(self)
            else:
                self._press_target = "drag"
                self.board.note_press(self, e)
        elif e.button() == Qt.MouseButton.RightButton:
            self.board.ensure_selected(self)
        e.accept()

    def _logical(self, pos) -> QPointF:
        return QPointF(pos.x() / self.zoom - self._margin, pos.y() / self.zoom - self._margin)

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._press_target == "resize":
            gx0, w0 = self._resize_start
            self.board.resize_note_live(self, w0 + (e.globalPosition().x() - gx0) / self.zoom)
        elif self._press_target == "drag":
            self.board.note_drag_move(self, e)
        elif self._press_target == "link":
            self.board.link_move_at(e.globalPosition())
        elif (self._press_target or "").startswith("handle:"):
            self._update_row_drag(self._logical(e.position()))
        elif self._press_target == "filebox":
            if (e.position() - self._press_pos).manhattanLength() >= QApplication.startDragDistance():
                self._press_target = None
                self._drag_file_out()
        elif self._press_target == "url" or (self._press_target or "").startswith("mdlink:"):
            if (e.position() - self._press_pos).manhattanLength() >= QApplication.startDragDistance():
                self._press_target = "drag"
                self._set_hover(None)
                self.board.note_press(self, self._press_event)
                self.board.note_drag_move(self, e)
        elif self._press_target is None:
            row = self._row_at(self._logical(e.position())) if self.note.type == "text" else None
            line = row["line"] if row is not None else None
            if line != self._hover_row:
                self._hover_row = line
                self.update()
            self._set_hover("linkend" if self.board.link_end_at(e.globalPosition()) else self._hit(e.position()))
        e.accept()

    def mouseReleaseEvent(self, e):  # noqa: N802
        if e.button() != Qt.MouseButton.LeftButton:
            return
        target, self._press_target = self._press_target, None
        if target == "link":
            self.board.link_release_at(e.globalPosition())
            e.accept()
            return
        if target == "resize":
            self.board.end_note_resize(self)
            self._set_hover(self._hit(e.position()))
            self.update()
            e.accept()
            return
        if (target or "").startswith("handle:"):
            self._finish_row_drag()
            self._set_hover(self._hit(e.position()))
            e.accept()
            return
        hit = self._hit(e.position())
        if target == "close" and hit == "close":
            self.board.delete_notes([self.note.id])
            return
        if target == "pin" and hit == "pin":
            self.board.set_pinned([self], False)
            hit = self._hit(e.position())
        elif target == "eye" and hit == "eye":
            self.board.toggle_preview([self])
            hit = self._hit(e.position())
        elif target == "url" and hit == "url":
            QDesktopServices.openUrl(to_qurl(self.note.body))
        elif target and target.startswith("mdlink:") and hit == target:
            QDesktopServices.openUrl(to_qurl(self._link_url(target)))
        elif target == "fold" and hit == "fold":
            self.board.toggle_fold(self)
            hit = self._hit(e.position())
        elif target and target.startswith("codecopy:") and hit == target:
            try:
                code = self._code_blocks[int(target.split(":")[1])]["text"]
            except (IndexError, ValueError):
                code = None
            if code is not None:
                QApplication.clipboard().setText(code)
                self.board.message.emit("已複製程式碼")
        elif target and target.startswith("check:") and hit == target:
            self.board.toggle_check(self, int(target.split(":")[1]))
            hit = self._hit(e.position())
        elif target == "drag":
            self.board.note_release(self, e)
        self._set_hover(hit)
        e.accept()

    def _link_url(self, hit: str) -> str:
        try:
            return self._link_areas[int(hit.split(":")[1])][1]
        except (IndexError, ValueError, AttributeError):
            return ""

    def drag_grab_offset(self) -> QPointF:
        """拖出時按下的位置（相對便利貼左上角的邏輯座標），放回面板時對齊用。"""
        lp = self._logical(self._press_pos)
        return QPointF(lp.x(), lp.y())

    def _drag_file_out(self) -> None:
        """把檔案拖到其他程式（只傳遞檔案位置，與從檔案總管拖曳相同）。"""
        path = Path(self.note.body)
        if not path.exists():
            self.board.message.emit("找不到檔案，無法拖出")
            return
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(path))])
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.setPixmap(icons.pixmap("folder" if path.is_dir() else "file",
                                    theme.note_colors(self.note.color)["ac"], 28, self.devicePixelRatioF()))
        drag.exec(Qt.DropAction.CopyAction | Qt.DropAction.LinkAction, Qt.DropAction.CopyAction)

    def mouseDoubleClickEvent(self, e):  # noqa: N802
        if e.button() != Qt.MouseButton.LeftButton:
            return
        hit = self._hit(e.position())
        e.accept()
        if hit == "resize":
            self._press_target = None
            self.board.reset_note_width(self)
            return
        if (hit or "").startswith("handle:"):
            self._press_target = None
            return
        if hit in ("close", "url", "eye", "pin") or (hit or "").startswith(("check:", "mdlink:")):
            self._press_target = hit       # 連點勾選框：當成再點一次，不開啟編輯
            return
        self._press_target = None
        if self.note.type == "file":
            self.board.open_file(self)  # 檔案便利貼：雙擊開啟檔案
            return
        self.board.edit_note(self)      # 雙擊便利貼（含縮圖）一律開啟編輯

    def leaveEvent(self, e):  # noqa: N802
        if self._press_target is None:
            if self._hover_row is not None:
                self._hover_row = None
                self.update()
            self._set_hover(None)
        super().leaveEvent(e)

    def contextMenuEvent(self, e):  # noqa: N802
        self.board.show_context_menu(self, e.globalPos())
        e.accept()
