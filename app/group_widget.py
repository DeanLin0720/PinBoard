"""群組框：佈告欄上有名稱的區塊，便利貼放進框內會跟著框一起移動。

群組永遠在所有便利貼的下層。只有「標題列」與「右下角縮放把手」會攔截滑鼠，
框內其他區域的事件會交回佈告欄處理（雙擊新增、拖放、右鍵選單都照常運作）。
所屬關係用幾何判斷：便利貼中心點落在群組框內就算屬於該群組。
標題列右側的箭頭可以收合群組：收合後只剩標題列，裡面的便利貼暫時隱藏。
"""
from __future__ import annotations

import math
from typing import TYPE_CHECKING

from PySide6.QtCore import QEasingCurve, QEvent, QPointF, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QGraphicsEffect, QLineEdit, QWidget

from . import icons, theme
from .storage import Group

if TYPE_CHECKING:
    from .board import Board

HEADER_H = 40.0
GROUP_HEADER_H = HEADER_H
GRIP = 18.0
PAD = 20.0
COLLAPSED_MIN_W = 150.0     # 收合後最窄的寬度
MIN_W = 220.0
MIN_H = 140.0
RADIUS = 14.0
CORK_RADIUS = 3.0           # 實體佈告欄：紙板的小圓角
CORK_SHADOW = 3.0           # 實體佈告欄：紙板右下留給陰影的寬度（畫在框內，平常不多加陰影效果）


def radius() -> float:
    return CORK_RADIUS if theme.STYLE == "cork" else RADIUS
DRAG_LIFT = 0.03   # 拖曳時拿起來放大的比例（和便利貼一樣）


class GroupShadow(QGraphicsEffect):
    """拖曳群組時框的陰影：只畫在框外（群組底色半透明，框內不要被陰影弄暗），跟著一起放大。"""

    def __init__(self, gw: "GroupWidget"):
        super().__init__(gw)
        self.gw = gw
        self.blur = 0.0
        self.offset = 0.0
        self.color = QColor(0, 0, 0, 0)

    def set_strength(self, t: float) -> None:
        """t：0（沒有陰影）～1（完全拿起）。"""
        z = self.gw.zoom
        strength = 0.6 if theme.MODE == "dark" else 0.45
        blur, off, col = 40 * z, 18 * z, QColor(0, 0, 0, round(255 * strength * t))   # 和便利貼拿起來一樣
        if (blur, off, col) == (self.blur, self.offset, self.color):
            return
        changed = (blur, off) != (self.blur, self.offset)
        self.blur, self.offset, self.color = blur, off, col
        if changed:
            self.updateBoundingRect()
        self.update()

    def boundingRectFor(self, rect: QRectF) -> QRectF:  # noqa: N802
        pad = self.blur + 2
        return rect.united(rect.adjusted(-pad, -pad, pad, pad).translated(0, self.offset))

    def draw(self, painter: QPainter) -> None:
        from .note_widget import _nine_slice, _shadow_tile
        g = self.gw
        if self.color.alpha() > 0 and self.blur > 0:
            z = g.zoom
            m = g._margin * z
            box = QRectF(m, m, g.visual_width() * z, g.visual_height() * z)
            dev = painter.device()
            dpr = dev.devicePixelRatioF() if dev is not None else 1.0
            pm, corner = _shadow_tile(self.blur, radius() * z, self.color, dpr)
            pad = self.blur + 2
            outer = box.adjusted(-pad, -pad, pad, pad).translated(0, self.offset)
            painter.save()
            tilt = g._tilt or g._outer_tilt
            if tilt:
                ctr = box.center()
                painter.translate(ctr)
                painter.scale(1 + tilt, 1 + tilt)
                painter.translate(-ctr)
            clip = QPainterPath()
            clip.setFillRule(Qt.FillRule.OddEvenFill)
            clip.addRect(outer.adjusted(-4, -4, 4, 4))
            clip.addRoundedRect(box.adjusted(z, z, -z, -z), radius() * z, radius() * z)
            painter.setClipPath(clip)
            _nine_slice(painter, outer, pm, corner, dpr)
            painter.restore()
        self.drawSource(painter)


class GroupWidget(QWidget):
    def __init__(self, group: Group, board: "Board"):
        super().__init__(board)
        self.group = group
        self.board = board
        self.zoom = board.zoom
        self.selected = False
        self.highlight = False
        self.count = 0
        self.dragging = False
        self._area: str | None = None
        self._editor: QLineEdit | None = None
        self._edit_cancel = False
        # 拖曳時整組拿起來（群組框與框內便利貼一起放大）
        self._tilt = 0.0
        self._margin = 0.0
        self._lifted = False
        self._tilt_members: list[int] = []
        self._tilt_kids: list[int] = []
        self._outer_tilt = 0.0           # 上層群組拖曳時跟著放大的比例與位移
        self._outer_off = QPointF()
        self._tilt_anim = QVariantAnimation(self)
        self._tilt_anim.setDuration(140)
        self._tilt_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._tilt_anim.valueChanged.connect(self._on_tilt)
        self._tilt_anim.finished.connect(self._on_tilt_finished)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._title_font = theme.make_font(14, QFont.Weight.Bold)
        self._count_font = theme.make_font(12)
        self.apply_geometry()

    # ---------------------------------------------------------------- 幾何
    @property
    def collapsed(self) -> bool:
        return bool(self.group.collapsed)

    def visual_height(self) -> float:
        return HEADER_H if self.collapsed else self.group.height

    def visual_width(self) -> float:
        """畫面上的寬度：收合時縮成剛好放得下標題、「已收合」與展開箭頭。"""
        g = self.group
        if not self.collapsed:
            return g.width
        name = g.name or "未命名群組"
        cached = getattr(self, "_vw_cache", None)
        if cached is None or cached[0] != name:
            fm = QFontMetricsF(self._title_font)
            cached = (name, PAD * 2 + fm.horizontalAdvance(name) + 110)
            self._vw_cache = cached
        return min(g.width, max(COLLAPSED_MIN_W, cached[1]))

    def logical_rect(self) -> QRectF:
        """畫面上看得到的範圍（收合時只有標題列）。"""
        g = self.group
        return QRectF(g.x, g.y, self.visual_width(), self.visual_height())

    def full_rect(self) -> QRectF:
        """展開時的完整範圍。"""
        g = self.group
        return QRectF(g.x, g.y, g.width, g.height)

    def toggle_rect(self) -> QRectF:
        return QRectF(self.visual_width() - PAD - 22 + 6, (HEADER_H - 24) / 2, 24, 24)

    def apply_geometry(self) -> None:
        z = self.zoom
        g = self.group
        m = self._margin
        ox, oy = self._outer_off.x(), self._outer_off.y()
        self.setGeometry(round((g.x + ox - m) * z), round((g.y + oy - m) * z),
                         max(1, round((self.visual_width() + 2 * m) * z)),
                         max(1, round((self.visual_height() + 2 * m) * z)))
        self._links_dirty()

    def _links_dirty(self) -> None:
        layer = getattr(self.board, "link_layer", None)
        if layer is not None and getattr(self.board, "links", None):
            layer.note_moved(("g", self.group.id))     # 只重畫跟這個群組有關的連線

    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        self._links_dirty()

    def hideEvent(self, e):  # noqa: N802
        super().hideEvent(e)
        self._links_dirty()

    # ---------------------------------------------------------------- 拖曳時拿起來
    def _tilt_margin(self) -> float:
        return math.ceil(max(self.visual_width(), self.visual_height()) * DRAG_LIFT / 2) + 3

    def set_lifted(self, on: bool, member_ids=(), kid_ids=()) -> None:
        """拖曳群組時整組（含子群組）微微放大、陰影加深，像拿起來；放開後落回原尺寸。"""
        if on == self._lifted:
            return
        self._lifted = on
        if on:
            if not isinstance(self.graphicsEffect(), GroupShadow):
                self.setGraphicsEffect(GroupShadow(self))
            self._tilt_members = list(member_ids)
            self._tilt_kids = list(kid_ids)
            self._margin = self._tilt_margin()
            self.apply_geometry()
        self._tilt_anim.stop()
        self._tilt_anim.setStartValue(self._tilt)
        self._tilt_anim.setEndValue(DRAG_LIFT if on else 0.0)
        self._tilt_anim.start()

    def _on_tilt(self, value) -> None:
        self._tilt = float(value)
        eff = self.graphicsEffect()
        if isinstance(eff, GroupShadow):
            eff.set_strength(self._tilt / DRAG_LIFT)
        self._sync_members()
        self.update()

    def _on_tilt_finished(self) -> None:
        if not self._lifted:
            self._tilt = 0.0
            self._margin = 0.0
            self._sync_members()
            self._tilt_members = []
            self._tilt_kids = []
            self.setGraphicsEffect(None)       # 放下後移除陰影效果，平常不多花繪製成本
            self.apply_geometry()
            self.update()

    def _sync_members(self) -> None:
        """框內便利貼用同樣比例、以群組中心放大後的位置。"""
        notes = getattr(self.board, "notes", {})
        center = self.logical_rect().center()
        k = self._tilt
        for nid in self._tilt_members:
            w = notes.get(nid)
            if w is None:
                continue
            v = w.logical_rect().center() - center
            w.set_outer_tilt(self._tilt, QPointF(v.x() * k, v.y() * k) if self._tilt else QPointF())
        groups = getattr(self.board, "groups", {})
        for gid in self._tilt_kids:
            c = groups.get(gid)
            if c is None:
                continue
            v = c.logical_rect().center() - center
            c.set_outer_tilt(self._tilt, QPointF(v.x() * k, v.y() * k) if self._tilt else QPointF())

    def set_outer_tilt(self, angle: float, off: QPointF) -> None:
        """子群組：上層群組拖曳時，用同樣比例以上層群組中心放大（off 是框中心的位移）。"""
        self._outer_tilt = angle
        self._outer_off = QPointF(off) if angle else QPointF()
        if not self._lifted:
            self._margin = self._tilt_margin() if angle else 0.0
            # 跟著上層群組拿起來：子群組框也有陰影（放下後移除，平常不多花繪製成本）
            eff = self.graphicsEffect()
            if angle:
                if not isinstance(eff, GroupShadow):
                    eff = GroupShadow(self)
                    self.setGraphicsEffect(eff)
                eff.set_strength(0.8 * angle / DRAG_LIFT)
            elif isinstance(eff, GroupShadow):
                self.setGraphicsEffect(None)
        self.apply_geometry()
        self.update()

    def set_zoom(self, zoom: float) -> None:
        self.zoom = zoom
        self.apply_geometry()
        self.update()

    def set_selected(self, on: bool) -> None:
        if on != self.selected:
            self.selected = on
            self.update()

    def set_highlight(self, on: bool) -> None:
        if on != self.highlight:
            self.highlight = on
            self.update()

    def set_count(self, n: int) -> None:
        if n != self.count:
            self.count = n
            self.update()

    # ---------------------------------------------------------------- 繪製
    _PAD = 2       # 快取四周留透明邊（裝置像素），放大貼圖時邊緣才平滑

    def paintEvent(self, e):  # noqa: N802
        # 群組框畫成點陣圖快取（不含放大）：拖曳便利貼經過、拖動整個群組時只貼圖或放大貼圖，
        # 不必每一格重畫半透明的大圓角框與標題。外觀有關的狀態都放進 key，變了才重畫。
        g = self.group
        dpr = self.devicePixelRatioF()
        z = self.zoom
        cw, ch = self.visual_width() * z, self.visual_height() * z
        pad = self._PAD
        key = (round(cw * dpr), round(ch * dpr), dpr, z, theme.STYLE, g.color, g.name, self.collapsed,
               self.selected, self.highlight, self._area, self._editor is None, getattr(self, "count", None),
               g.parent_id)
        pm = getattr(self, "_cache", None)
        if pm is None or self._cache_key != key:
            pm = QPixmap(key[0] + 2 * pad, key[1] + 2 * pad)
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.GlobalColor.transparent)
            pp = QPainter(pm)
            pp.translate(pad / dpr, pad / dpr)
            self._render(pp)
            pp.end()
            self._cache, self._cache_key = pm, key
        p = QPainter(self)
        m = self._margin * z - pad / dpr
        tilt = self._tilt or self._outer_tilt
        if tilt:
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.translate(m + pad / dpr + cw / 2, m + pad / dpr + ch / 2)
            p.scale(1 + tilt, 1 + tilt)
            p.translate(-cw / 2 - pad / dpr, -ch / 2 - pad / dpr)
            p.drawPixmap(QPointF(0, 0), pm)
        else:
            r = QRectF(e.rect())
            src = r.translated(-m, -m)
            p.drawPixmap(r, pm, QRectF(src.x() * dpr, src.y() * dpr, src.width() * dpr, src.height() * dpr))
        p.end()

    def _render(self, p: QPainter) -> None:
        c = theme.note_colors(self.group.color)
        g = self.group
        w, h = self.visual_width(), self.visual_height()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        p.scale(self.zoom, self.zoom)
        if theme.STYLE == "cork":
            self._render_cork(p, c, w, h)
            return

        outer = QRectF(1, 1, w - 2, h - 2)
        fill = QColor(c["bg"])
        fill.setAlphaF(0.55 if not self.highlight else 0.8)
        active = self.selected or self.highlight
        p.setPen(QPen(c["ac"] if active else c["bd"], 2 if active else 1.5,
                      Qt.PenStyle.SolidLine if active else Qt.PenStyle.DashLine))
        p.setBrush(fill)
        p.drawRoundedRect(outer, RADIUS, RADIUS)

        # 標題列底色
        path = QPainterPath()
        path.addRoundedRect(outer, RADIUS, RADIUS)
        p.save()
        p.setClipPath(path)
        head = QColor(c["bd"])
        if theme.STYLE == "contrast":       # 高對比的邊框是亮色：標題列只淡淡上色，白字才清楚
            head.setAlphaF(0.2 if self._area != "header" else 0.32)
        else:
            head.setAlphaF(0.45 if self._area != "header" else 0.7)
        p.fillRect(QRectF(0, 0, w, HEADER_H), head)
        p.restore()

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c["ac"])
        p.drawEllipse(QPointF(PAD, HEADER_H / 2), 4.5, 4.5)

        name = g.name or "未命名群組"
        if self._editor is not None:
            name = " " * 40
        p.setFont(self._title_font)
        fm = QFontMetricsF(self._title_font)
        count_txt = "已收合" if self.collapsed else ""
        max_name = max(40.0, w - PAD * 2 - 16 - (60 if self.collapsed else 0) - 30)
        name = fm.elidedText(name, Qt.TextElideMode.ElideRight, max_name)
        p.setPen(c["fg"])
        name_rect = QRectF(PAD + 14, 0, fm.horizontalAdvance(name) + 2, HEADER_H)
        p.drawText(name_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, name)
        p.setFont(self._count_font)
        p.setPen(QColor(theme.TEXT_DIM))
        p.drawText(QRectF(name_rect.right() + 10, 0, 120, HEADER_H),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, count_txt)

        # 收合／展開箭頭
        tr = self.toggle_rect()
        if self._area == "toggle":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.overlay(24))
            p.drawRoundedRect(tr, 6, 6)
        icons.paint(p, tr.adjusted(4, 4, -4, -4),
                    "chevron-right" if self.collapsed else "chevron-down",
                    c["fg"] if self._area == "toggle" else theme.TEXT_DIM)
        if self.collapsed:
            return

        # 右下角縮放把手
        p.setPen(QPen(c["ac"] if self._area == "grip" else c["bd"], 1.6,
                      Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for d in (5.0, 10.0):
            p.drawLine(QPointF(w - 5, h - 5 - d), QPointF(w - 5 - d, h - 5))

    def _render_cork(self, p: QPainter, c: dict, w: float, h: float) -> None:
        """實體佈告欄：一張釘在軟木塞上的紙板，標題寫在紙膠帶上。"""
        g = self.group
        sh = CORK_SHADOW
        paper = QRectF(0, 0, w - sh, h - sh)
        # 落在軟木塞上的影子（往右下，幾層半透明疊出柔邊）
        p.setPen(Qt.PenStyle.NoPen)
        for i, a in enumerate((26, 22, 18)):
            p.setBrush(QColor(40, 22, 8, a))
            p.drawRoundedRect(paper.translated(1 + i * 0.8, 1.5 + i * 0.8), CORK_RADIUS + 1, CORK_RADIUS + 1)
        sub = self.board.parent_of(self) is not None if hasattr(self.board, "parent_of") else False
        fill = theme.paper_color(c["ac"], 0.15 if sub else 0.06)
        if self.highlight:
            fill = theme.paper_color(c["ac"], 0.26)
        p.setBrush(fill)
        active = self.selected or self.highlight
        if active:
            p.setPen(QPen(c["ac"], 2, Qt.PenStyle.SolidLine if self.selected else Qt.PenStyle.DashLine))
        else:
            p.setPen(QPen(QColor(90, 60, 30, 60), 1))
        p.drawRoundedRect(paper.adjusted(0.5, 0.5, -0.5, -0.5), CORK_RADIUS, CORK_RADIUS)

        # 紙膠帶標題
        name = g.name or "未命名群組"
        if self._editor is not None:
            name = " " * 40
        fm = QFontMetricsF(self._title_font)
        count_txt = "已收合" if self.collapsed else ""
        max_name = max(40.0, w - PAD * 2 - 16 - (60 if self.collapsed else 0) - 30)
        name = fm.elidedText(name, Qt.TextElideMode.ElideRight, max_name)
        name_rect = QRectF(PAD + 4, 0, fm.horizontalAdvance(name) + 2, HEADER_H)
        tape_h = HEADER_H - 14
        tape = QRectF(PAD - 10, (HEADER_H - tape_h) / 2, name_rect.right() + 14 - (PAD - 10), tape_h)
        tape_col = QColor(c["bg"])
        tape_col.setAlphaF(0.95 if self._area == "header" else 0.8)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(tape_col)
        p.drawPath(theme.tape_path(tape))
        p.setFont(self._title_font)
        p.setPen(c["fg"])
        p.drawText(name_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, name)
        p.setFont(self._count_font)
        p.setPen(QColor(theme.TEXT_DIM))
        p.drawText(QRectF(tape.right() + 8, 0, 120, HEADER_H),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, count_txt)

        tr = self.toggle_rect()
        if self._area == "toggle":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.overlay(24))
            p.drawRoundedRect(tr, 6, 6)
        icons.paint(p, tr.adjusted(4, 4, -4, -4),
                    "chevron-right" if self.collapsed else "chevron-down",
                    c["fg"] if self._area == "toggle" else theme.TEXT_DIM)
        if self.collapsed:
            return
        # 上方中間一顆圖釘（避開左邊的膠帶與右邊的箭頭）
        px = (tape.right() + tr.left()) / 2
        if tr.left() - tape.right() > 40:
            theme.paint_pin(p, QPointF(px, HEADER_H / 2), theme.pin_color(g.id + 3), 7.0)
        p.setPen(QPen(c["ac"] if self._area == "grip" else QColor(90, 60, 30, 110), 1.6,
                      Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for d in (5.0, 10.0):
            p.drawLine(QPointF(w - sh - 5, h - sh - 5 - d), QPointF(w - sh - 5 - d, h - sh - 5))

    # ---------------------------------------------------------------- 滑鼠
    def area_at(self, pos: QPointF) -> str | None:
        x, y = pos.x() / self.zoom - self._margin, pos.y() / self.zoom - self._margin
        g = self.group
        if self.toggle_rect().contains(QPointF(x, y)):
            return "toggle"
        if not self.collapsed and x >= g.width - GRIP and y >= g.height - GRIP:
            return "grip"
        if y <= HEADER_H:
            return "header"
        return None

    def _set_area(self, area: str | None) -> None:
        if area == self._area:
            return
        self._area = area
        if area == "toggle":
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        elif area == "grip":
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        elif area == "header":
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.unsetCursor()
        self.update()

    def mousePressEvent(self, e):  # noqa: N802
        area = self.area_at(e.position())
        if e.button() == Qt.MouseButton.LeftButton and area and self.board.finish_link(self):
            e.accept()      # 連線模式：點群組標題列完成連線
            return
        if e.button() == Qt.MouseButton.LeftButton and area and self.board.link_press_at(e.globalPosition()):
            self._link_drag = True          # 按在連線端點上：拖曳改出入口
            e.accept()
            return
        if e.button() == Qt.MouseButton.LeftButton and area == "toggle":
            self.board.toggle_group(self)
            e.accept()
            return
        if e.button() == Qt.MouseButton.LeftButton and area:
            self.dragging = True
            if area == "header":
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.board.group_press(self, e, area)
            e.accept()
            return
        if e.button() == Qt.MouseButton.RightButton and area:
            e.accept()
            return
        e.ignore()   # 交給佈告欄

    def mouseMoveEvent(self, e):  # noqa: N802
        if getattr(self, "_link_drag", False):
            self.board.link_move_at(e.globalPosition())
            e.accept()
            return
        if self.dragging:
            self.board.group_drag_move(self, e)
            e.accept()
            return
        area = self.area_at(e.position())
        self._set_area(area)
        if area is None:
            e.ignore()

    def mouseReleaseEvent(self, e):  # noqa: N802
        if getattr(self, "_link_drag", False) and e.button() == Qt.MouseButton.LeftButton:
            self._link_drag = False
            self.board.link_release_at(e.globalPosition())
            e.accept()
            return
        if self.dragging and e.button() == Qt.MouseButton.LeftButton:
            self.dragging = False
            self.board.group_release(self, e)
            self._area = None
            self._set_area(self.area_at(e.position()))
            e.accept()
            return
        e.ignore()

    def mouseDoubleClickEvent(self, e):  # noqa: N802
        area = self.area_at(e.position())
        if e.button() == Qt.MouseButton.LeftButton and area and self.board.finish_link(self):
            e.accept()      # 連線模式：點群組標題列完成連線
            return
        if e.button() == Qt.MouseButton.LeftButton and area == "toggle":
            self.board.toggle_group(self)   # 快速連點箭頭也只是切換
            e.accept()
            return
        if e.button() == Qt.MouseButton.LeftButton and area == "header":
            e.accept()
            self.start_rename()         # 雙擊標題列：直接修改群組名稱
            return
        if e.button() == Qt.MouseButton.LeftButton and area == "grip":
            self.mousePressEvent(e)
            return
        e.ignore()

    # ---------------------------------------------------------------- 改名
    def start_rename(self) -> None:
        if self._editor is not None:
            return
        z = self.zoom
        ed = QLineEdit(self)
        ed.setText(self.group.name)
        ed.setFrame(False)
        c = {k: v.name() for k, v in theme.note_colors(self.group.color).items()}
        ed.setStyleSheet(
            f"QLineEdit {{ background:{theme.hx('#1F2228')}; color:{c['fg']}; border:1px solid {c['ac']};"
            f" border-radius:{round(6 * z)}px; padding:0 {round(6 * z)}px;"
            f" font-size:{max(8, round(14 * z))}px; font-weight:700; }}")
        width = max(120.0, min(280.0, self.group.width - PAD * 2 - 14 - 40))
        ed.setGeometry(round((PAD + 8) * z), round((HEADER_H - 28) / 2 * z),
                       round(width * z), round(28 * z))
        ed.installEventFilter(self)
        ed.editingFinished.connect(self._finish_rename)
        self._editor = ed
        self._edit_cancel = False
        ed.show()
        ed.selectAll()
        ed.setFocus(Qt.FocusReason.MouseFocusReason)

    def _finish_rename(self) -> None:
        ed, self._editor = self._editor, None
        if ed is None:
            return
        if not self._edit_cancel:
            self.board.rename_group(self, ed.text())
        ed.hide()
        ed.deleteLater()
        self.board.setFocus()
        self.update()

    def eventFilter(self, obj, event):  # noqa: N802
        if obj is self._editor:
            # 讓 Esc 交給輸入框（不要觸發主視窗的 Esc 快捷鍵）
            if event.type() == QEvent.Type.ShortcutOverride and event.key() == Qt.Key.Key_Escape:
                event.accept()
                return True
            if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                self._edit_cancel = True
                self._finish_rename()
                return True
        return super().eventFilter(obj, event)

    def leaveEvent(self, e):  # noqa: N802
        if not self.dragging:
            self._set_area(None)
        super().leaveEvent(e)

    def contextMenuEvent(self, e):  # noqa: N802
        if self.area_at(QPointF(e.pos())) is not None:
            self.board.show_group_menu(self, e.globalPos())
            e.accept()
        else:
            e.ignore()
