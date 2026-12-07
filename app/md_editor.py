"""便利貼內文的即時預覽編輯框：顯示得和佈告欄上的便利貼一樣（底色、字體、行高、項目符號、勾選框、
粗體、程式碼…），Markdown 記號在其他行藏起來，游標所在的那一行才顯示（變淡），方便修改。
存的仍是純文字 Markdown。"""
from __future__ import annotations

import re

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QSyntaxHighlighter,
                           QTextBlockFormat, QTextCharFormat, QTextCursor, QTextFormat)
from PySide6.QtWidgets import QTextEdit

from . import theme

INLINE_RE = re.compile(
    r"(`[^`]+`)"                         # 1 `程式碼`
    r"|(\*\*[^*]+\*\*|__[^_]+__)"        # 2 **粗體**
    r"|(~~[^~]+~~)"                      # 3 ~~刪除線~~
    r"|(\[[^\]]+\]\([^)\s]+\))"          # 4 [文字](網址)
    r"|(\*[^*\s][^*]*\*)"                # 5 *斜體*
    r"|((?:https?://|www\.)[^\s<>()（）「」，。]+)"  # 6 網址
    r"|(==[^=\n]+==)"                    # 7 ==螢光標記==
)
CHECK_RE = re.compile(r"^(\s*)((?:[-*]\s+)?\[([ xX])\]\s?)(.*)$")
HEADING_RE = re.compile(r"^(#{1,3}\s+)(.*)$")
BULLET_RE = re.compile(r"^(\s*)([-*•])(\s+)")
NUM_RE = re.compile(r"^(\s*)(\d{1,3}[.)])(\s+)")
QUOTE_RE = re.compile(r"^(>\s?)")
RULE_RE = re.compile(r"^\s*(-{3,}|\*{3,}|_{3,})\s*$")
FENCE_RE = re.compile(r"^\s*```")
MONO = ["Cascadia Mono", "Consolas", "Microsoft JhengHei UI"]
CHECK_BOX = 15.0
IN_FENCE = 1


def _px(cf: QTextCharFormat, px: float) -> None:
    cf.setProperty(QTextFormat.Property.FontPixelSize, max(1, round(px)))
    cf.clearProperty(QTextFormat.Property.FontPointSize)


class MarkdownHighlighter(QSyntaxHighlighter):
    def __init__(self, edit: "MarkdownEdit"):
        super().__init__(edit.document())
        self.edit = edit
        self.active = -1          # 游標所在的行：記號顯示（變淡）

    # 共用格式
    def _hidden(self, collapse: bool) -> QTextCharFormat:
        """其他行的記號：透明；collapse 時幾乎不佔寬度（行內記號、標題的 #），否則保留寬度畫符號。"""
        cf = QTextCharFormat()
        cf.setForeground(QColor(0, 0, 0, 0))
        if collapse:
            _px(cf, 1)       # 字距 1%：幾乎不佔寬度（0 會被當成沒設定）
            cf.setFontLetterSpacingType(QFont.SpacingType.PercentageSpacing)
            cf.setFontLetterSpacing(1)
        return cf

    def _dim(self) -> QTextCharFormat:
        cf = QTextCharFormat()
        col = QColor(theme.TEXT_DIM)
        col.setAlphaF(0.75)
        cf.setForeground(col)
        return cf

    def _marker(self, start: int, length: int, active: bool, collapse: bool) -> None:
        if length > 0:
            self.setFormat(start, length, self._dim() if active else self._hidden(collapse))

    def highlightBlock(self, text: str) -> None:  # noqa: N802
        c = self.edit.colors
        s = theme.FONT_SCALE
        active = self.currentBlock().blockNumber() == self.active
        prev = self.previousBlockState()
        self.setCurrentBlockState(0)
        if FENCE_RE.match(text):
            cf = self._dim()
            cf.setFontFamilies(MONO)
            self.setFormat(0, len(text), cf)
            self.setCurrentBlockState(0 if prev == IN_FENCE else IN_FENCE)
            return
        if prev == IN_FENCE:
            cf = QTextCharFormat()
            cf.setFontFamilies(MONO)
            cf.setForeground(QColor(theme.CODE_FG))
            cf.setBackground(theme.code_bg())
            _px(cf, 12 * s)
            self.setFormat(0, len(text), cf)
            self.setCurrentBlockState(IN_FENCE)
            return
        if RULE_RE.match(text):
            self._marker(0, len(text), active, False)
            return
        start = 0
        base = QTextCharFormat()
        if (m := CHECK_RE.match(text)):
            start = len(m.group(1)) + len(m.group(2))
            self._marker(len(m.group(1)), len(m.group(2)), active, False)
            if m.group(3) in "xX":
                base.setFontStrikeOut(True)
                base.setForeground(QColor(theme.TEXT_DIM))
        elif (m := HEADING_RE.match(text)):
            level = len(m.group(1).strip())
            start = len(m.group(1))
            self._marker(0, start, active, True)
            base.setFontWeight(QFont.Weight.DemiBold if level == 3 else QFont.Weight.Bold)
            _px(base, (17, 15, 14)[level - 1] * s)
        elif (m := NUM_RE.match(text)):
            start = m.end()
            cf = QTextCharFormat()
            cf.setForeground(c["ac"])
            self.setFormat(len(m.group(1)), len(m.group(2)), cf)
        elif (m := BULLET_RE.match(text)):
            start = m.end()
            if active:
                cf = QTextCharFormat()
                cf.setForeground(c["ac"])
                self.setFormat(len(m.group(1)), 1, cf)
            else:                # 項目符號的位置加寬，和便利貼一樣在文字前留出空間
                cf = self._hidden(False)
                cf.setFontLetterSpacingType(QFont.SpacingType.AbsoluteSpacing)
                cf.setFontLetterSpacing(5)
                self.setFormat(len(m.group(1)), 1, cf)
        elif (m := QUOTE_RE.match(text)):
            start = m.end()
            self._marker(0, start, active, False)
            base.setFontItalic(True)
            base.setForeground(QColor(theme.TEXT_DIM))
        if start < len(text) and base.properties():
            self.setFormat(start, len(text) - start, base)
        self._inline(text, start, base, active)

    def _inline(self, text: str, start: int, base: QTextCharFormat, active: bool) -> None:
        for m in INLINE_RE.finditer(text, start):
            a, b = m.start(), m.end()
            cf = QTextCharFormat(base)
            if m.group(1):
                left, right = 1, 1
                cf.setFontFamilies(MONO)
                cf.setBackground(theme.code_bg())
                cf.setForeground(QColor(theme.CODE_FG))
            elif m.group(2):
                left, right = 2, 2
                cf.setFontWeight(QFont.Weight.Bold)
            elif m.group(3):
                left, right = 2, 2
                cf.setFontStrikeOut(True)
                cf.setForeground(QColor(theme.TEXT_DIM))
            elif m.group(4):
                left = 1
                right = len(m.group(4)) - m.group(4).index("](")
                cf.setForeground(QColor(theme.LINK_COLOR))
                cf.setFontUnderline(True)
            elif m.group(5):
                left, right = 1, 1
                cf.setFontItalic(True)
            elif m.group(7):
                left, right = 2, 2
                cf.setBackground(theme.mark_bg())
            else:
                left = right = 0
                cf.setForeground(QColor(theme.LINK_COLOR))
                cf.setFontUnderline(True)
            self.setFormat(a + left, b - a - left - right, cf)
            self._marker(a, left, active, True)
            self._marker(b - right, right, active, True)


class MarkdownEdit(QTextEdit):
    """純文字編輯，但以便利貼的樣子顯示。"""

    def __init__(self, text: str = "", color: str = "yellow", parent=None):
        super().__init__(parent)
        self.setObjectName("mdEdit")
        self.setAcceptRichText(False)
        self.colors = theme.note_colors(color)
        s = theme.FONT_SCALE
        self._line_h = 13 * s * 1.6
        self.setFont(theme.make_font(13 * s))
        self.document().setDocumentMargin(8)
        self.highlighter = MarkdownHighlighter(self)
        self.setPlainText(text)
        self.cursorPositionChanged.connect(self._cursor_moved)
        # 清空或打第一個字時整格重畫，提示文字才會完整出現或消失
        self.textChanged.connect(
            lambda: self.document().characterCount() <= 2 and self.viewport().update())
        self.set_note_color(color)

    # ---------------------------------------------------------------- 文字與行高
    def setPlainText(self, text: str) -> None:  # noqa: N802
        super().setPlainText(text)
        self._apply_line_height()

    def _apply_line_height(self) -> None:
        """每行固定的最小行高（和便利貼相同）；新行會沿用所在行的格式。"""
        doc = self.document()
        undo = doc.isUndoRedoEnabled()
        doc.setUndoRedoEnabled(False)
        cur = QTextCursor(doc)
        cur.select(QTextCursor.SelectionType.Document)
        bf = QTextBlockFormat()
        bf.setLineHeight(self._line_h, QTextBlockFormat.LineHeightTypes.MinimumHeight.value)
        cur.mergeBlockFormat(bf)
        doc.setUndoRedoEnabled(undo)

    def setPlaceholderText(self, text: str) -> None:  # noqa: N802
        # Qt 只在第一行的高度內畫提示文字，多行時會被截掉，改成自己畫
        self._placeholder = text
        self.viewport().update()

    def placeholderText(self) -> str:  # noqa: N802
        return getattr(self, "_placeholder", "")

    def _paint_placeholder(self, p: QPainter) -> None:
        text = self.placeholderText()
        if not text or not self.document().isEmpty():
            return
        cr = self.cursorRect()
        r = QRectF(self.viewport().rect()).adjusted(cr.left(), cr.top(), -cr.left(), -cr.left())
        col = QColor(self.colors["fg"])
        col.setAlphaF(0.45)
        p.setPen(col)
        p.setFont(self.font())
        p.drawText(r, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap), text)

    def insertFromMimeData(self, source) -> None:  # noqa: N802
        if source.hasText():
            self.textCursor().insertText(source.text())
            self.ensureCursorVisible()

    def set_note_color(self, color: str) -> None:
        c = self.colors = theme.note_colors(color)
        sel = QColor(c["ac"])
        sel.setAlphaF(0.35)
        self.setStyleSheet(
            f"#mdEdit {{ background:{c['bg'].name()}; color:{c['fg'].name()}; border:1px solid {c['bd'].name()};"
            f" border-radius:10px; padding:4px 6px; selection-background-color:{sel.name(QColor.NameFormat.HexArgb)};"
            f" selection-color:{c['fg'].name()}; }}"
            f"#mdEdit:focus {{ border-color:{c['ac'].name()}; }}")
        self.highlighter.rehighlight()
        self.viewport().update()

    def _cursor_moved(self) -> None:
        h = self.highlighter
        n = self.textCursor().blockNumber()
        if n == h.active:
            return
        old, h.active = h.active, n
        doc = self.document()
        for i in (old, n):
            b = doc.findBlockByNumber(i)
            if b.isValid():
                h.rehighlightBlock(b)
        self.viewport().update()

    # ---------------------------------------------------------------- 畫項目符號、勾選框、引用線、分隔線
    def _visible_blocks(self):
        doc = self.document()
        lay = doc.documentLayout()
        dy = self.verticalScrollBar().value()
        dx = self.horizontalScrollBar().value()
        h = self.viewport().height()
        b = self.cursorForPosition(self.viewport().rect().topLeft()).block()
        while b.isValid():
            r = lay.blockBoundingRect(b).translated(-dx, -dy)
            if r.top() > h:
                break
            yield b, r
            b = b.next()

    def _check_box(self, b, r: QRectF) -> QRectF | None:
        m = CHECK_RE.match(b.text())
        if not m or b.blockNumber() == self.highlighter.active or self._in_fence(b):
            return None
        line = b.layout().lineAt(0)
        x, _ = line.cursorToX(len(m.group(1)))
        cy = r.top() + line.y() + line.height() / 2
        return QRectF(r.left() + x, cy - CHECK_BOX / 2, CHECK_BOX, CHECK_BOX)

    @staticmethod
    def _in_fence(b) -> bool:
        return b.userState() == IN_FENCE and not FENCE_RE.match(b.text())

    def paintEvent(self, e):  # noqa: N802
        super().paintEvent(e)
        c = self.colors
        p = QPainter(self.viewport())
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._paint_placeholder(p)
        ac = QColor(c["ac"])
        active = self.highlighter.active
        for b, r in self._visible_blocks():
            if b.blockNumber() == active or self._in_fence(b) or b.layout().lineCount() == 0:
                continue
            text = b.text()
            line = b.layout().lineAt(0)
            cy = r.top() + line.y() + line.height() / 2
            if (box := self._check_box(b, r)) is not None:
                self._paint_check(p, box, CHECK_RE.match(text).group(3) in "xX")
            elif RULE_RE.match(text):
                rule = QColor(c["fg"])
                rule.setAlphaF(0.18)
                p.setPen(QPen(rule, 1))
                p.drawLine(QPointF(r.left() + 4, cy), QPointF(r.right() - 4, cy))
            elif (m := BULLET_RE.match(text)):
                x0, _ = line.cursorToX(len(m.group(1)))
                x1, _ = line.cursorToX(len(m.group(1)) + 1)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(ac)
                p.drawEllipse(QPointF(r.left() + (x0 + x1) / 2, cy), 2.3, 2.3)
            elif QUOTE_RE.match(text):
                top = r.top() + line.y()
                last = b.layout().lineAt(b.layout().lineCount() - 1)
                bottom = r.top() + last.y() + last.height()
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(ac)
                p.drawRoundedRect(QRectF(r.left() + 1, top + 2, 3, bottom - top - 4), 1.5, 1.5)
        p.end()

    def _paint_check(self, p: QPainter, r: QRectF, checked: bool) -> None:
        c = self.colors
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
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(c["ac"]), 1.6))
        p.drawRoundedRect(r.adjusted(0.8, 0.8, -0.8, -0.8), 4, 4)

    # ---------------------------------------------------------------- 點勾選框切換
    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton:
            pos = QPointF(e.position())
            for b, r in self._visible_blocks():
                box = self._check_box(b, r)
                if box is not None and box.adjusted(-4, -4, 4, 4).contains(pos):
                    self._toggle_check(b)
                    e.accept()
                    return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):  # noqa: N802
        super().mouseMoveEvent(e)
        if e.buttons() == Qt.MouseButton.NoButton:
            pos = QPointF(e.position())
            hit = any((box := self._check_box(b, r)) is not None and box.adjusted(-4, -4, 4, 4).contains(pos)
                      for b, r in self._visible_blocks())
            self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if hit else Qt.CursorShape.IBeamCursor)

    def _toggle_check(self, b) -> None:
        m = CHECK_RE.match(b.text())
        if not m:
            return
        i = m.start(3)
        cur = QTextCursor(b)
        cur.setPosition(b.position() + i)
        cur.setPosition(b.position() + i + 1, QTextCursor.MoveMode.KeepAnchor)
        cur.insertText(" " if m.group(3) in "xX" else "x")
