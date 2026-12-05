"""佈告欄畫布：點格背景、便利貼拖曳／選取／篩選／搜尋、縮放與捲動、浮動篩選列與提示列。"""
from __future__ import annotations

import math
from collections import deque
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import (QEasingCurve, QMimeData, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, QUrl,
                            QVariantAnimation, Signal)
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QImage, QPainter, QPen, QPixmap, QTransform
from PySide6.QtWidgets import (QApplication, QButtonGroup, QDialog, QFileDialog, QFrame,
                               QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy,
                               QWidget)

from . import icons, theme
from .clipboard import (IMAGE_FILTER, NoteSpec, can_accept, domain_of, spec_from_file,
                        spec_from_image_file, specs_from_mime)
from .board_features import (ALIGN_OPTIONS, REPEAT_LABELS, SORT_OPTIONS, THEME_OPTIONS, BoardFeatures,
                             next_due)
from .group_widget import GROUP_HEADER_H as GROUP_HEADER
from .group_widget import MIN_H as GROUP_MIN_H
from .group_widget import MIN_W as GROUP_MIN_W
from .group_widget import PAD as GROUP_PAD
from .group_widget import GroupWidget
from .link_preview import PreviewFetcher
from .note_editor import GroupEditor, NoteEditor
from .note_widget import NoteWidget
from .storage import Storage

ZOOM_MIN = 0.5
ZOOM_MAX = 2.0
DOT_SPACING = 22.0
GRID_OFF = DOT_SPACING / 2   # 點陣的點在每格正中間：邏輯座標 22k + 11


def snap_value(v: float) -> float:
    """最近的格點座標。"""
    return round((v - GRID_OFF) / DOT_SPACING) * DOT_SPACING + GRID_OFF


def _snap_up(v: float) -> float:
    return math.ceil((v - GRID_OFF) / DOT_SPACING - 1e-6) * DOT_SPACING + GRID_OFF


def _snap_down(v: float) -> float:
    return math.floor((v - GRID_OFF) / DOT_SPACING + 1e-6) * DOT_SPACING + GRID_OFF
EXTENT_MARGIN = 24.0      # 內容右下方保留的空白
SPAWN_OFFSET = 24.0
UNDO_LIMIT = 50  # 至少保留最近 20 筆刪除紀錄
FILTERS = ["all", "text", "img", "link", "file"]
ARRANGE_GAP = 16.0
LANE_GAP = 14.0           # 連線離便利貼、並排連線之間的距離（和連線車道間距一致）
DIRECT_GAP = 40.0         # 相鄰兩張直接連線時的間距：箭頭看得清楚


def lane_gap(n: int) -> float:
    """n 條連線並排穿過的縫隙要多寬：沒有線是一般間距；有線時兩旁各留 LANE_GAP、線與線之間 LANE_GAP。"""
    return ARRANGE_GAP if n < 1 else LANE_GAP * (n + 1)
GROUP_TOP_MIN = 0.0


class _PosEvent:
    """自動捲動時重跑拖曳用：只提供拖曳程式會用到的游標位置。"""

    def __init__(self, gpos: QPointF, widget: QWidget):
        self._g = QPointF(gpos)
        self._w = widget

    def globalPosition(self) -> QPointF:  # noqa: N802
        return self._g

    def position(self) -> QPointF:
        return QPointF(self._w.mapFromGlobal(self._g))


class _Block:
    """上層群組排版時把子群組當成一塊，介面和便利貼相同（note.id/x/width、logical_h、logical_rect）。"""

    def __init__(self, gid: int, rect: QRectF, vis_h: float, vis_w: float | None = None):
        w = rect.width() if vis_w is None else vis_w        # 收合的子群組只佔標題寬度
        self.note = SimpleNamespace(id=("g", gid), x=rect.x(), width=w)
        self.logical_h = vis_h
        self._rect = QRectF(rect.x(), rect.y(), w, vis_h)

    def logical_rect(self) -> QRectF:
        return QRectF(self._rect)


class Board(BoardFeatures, QWidget):
    counts_changed = Signal(object)    # dict: all/text/img/link/file -> int
    filter_changed = Signal(str)
    tags_changed = Signal(object)      # [(標籤, 張數)]
    tag_filter_changed = Signal(object)   # str | None
    zoom_changed = Signal(float)
    undoable = Signal(str)             # 可復原的動作完成（顯示含「復原」的提示）
    board_switched = Signal(int)       # 切換到另一個佈告欄
    boards_changed = Signal()          # 佈告欄清單或各佈告欄張數改變
    message = Signal(str)
    cloud_backup_done = Signal(object)   # 背景 OneDrive 備份完成 (結果或例外, quiet)
    cloud_backup_state = Signal()        # OneDrive 備份狀態改變（備份視窗更新）
    theme_changed = Signal(str)        # 切換深色／淺色主題

    def __init__(self, storage: Storage, view: "BoardView"):
        super().__init__()
        self.storage = storage
        self.view = view
        self.zoom = 1.0
        self.notes: dict[int, NoteWidget] = {}
        self.groups: dict[int, GroupWidget] = {}
        self.selection: set[int] = set()
        self.selected_group: int | None = None
        self.filter_type = "all"
        self.tag_filter: str | None = None
        self.search_text = ""
        self._drag: dict | None = None
        self._gdrag: dict | None = None
        self._undo: deque[dict] = deque(maxlen=UNDO_LIMIT)
        self._remote_images: dict[tuple, QPointF | None] = {}
        self._remote_seq = 0
        self._merge_hint: QLabel | None = None
        self._collapsed_hidden: dict[int, set[int]] = {}   # 群組 id -> 因收合而隱藏的便利貼
        self._pan: dict | None = None
        self._preview_notify: set[int] = set()
        self.previews = PreviewFetcher(storage, self)
        self.previews.finished.connect(self._on_preview)
        self._anim_plan: tuple | None = None       # 自動排列動畫：(notes, groups)
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(180)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.valueChanged.connect(self._on_plan_anim)
        self._anim.finished.connect(self._finish_anim)
        # 群組裡把便利貼疊到另一張上停一下：建立子群組
        self._dwell = QTimer(self)
        self._dwell.setSingleShot(True)
        self._dwell.setInterval(500)
        self._dwell.timeout.connect(self._drag_dwell)
        # 切回程式時重新檢查檔案便利貼（檔案可能在外部被移動或刪除）
        QApplication.instance().applicationStateChanged.connect(self._on_app_state)
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAutoFillBackground(False)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setMouseTracking(True)      # 滑過連線時顯示可拖曳的把手
        self.snap_grid = bool(self.storage.get_setting("snap_grid", True))   # 拖曳時吸附格點
        self._init_features()

    # ================================================================== 載入
    def load_notes(self) -> None:
        for group in self.storage.all_groups():
            self._make_group(group)
        for note in self.storage.all_notes():   # 依 z 由小到大建立，後建立者在上層
            self._make_widget(note)
        self._lower_groups()
        self._convert_sections()
        self._hide_all_collapsed()
        # 啟動時整理一次：群組裡的東西不重疊、群組框包住內容，面板上互不重疊（直接到位，不播動畫）
        from .guide import GUIDE_KIND
        tops = [g for g in self.groups.values() if not g.collapsed and self.parent_of(g) is None]
        fresh = [g for g in tops if g.group.kind == GUIDE_KIND and self._members_overlap(g)]
        if fresh:       # 剛建立的使用說明：便利貼還沒依實際高度排好，整齊排一次
            self.relayout_groups(fresh, grid=True)
            self._finish_anim()
        self.relayout_groups(tops)
        self._finish_anim()
        self.refresh_group_counts()
        self.update_extent()
        self._emit_counts()
        self.load_links()
        QTimer.singleShot(800, self._fetch_missing_previews)

    # ================================================================== 多個佈告欄
    def _unload(self) -> None:
        """移除畫面上所有便利貼與群組（切換佈告欄用）。"""
        self._finish_anim()
        self.stop_edge_scroll()
        self._dwell.stop()
        self._drag = None
        self._gdrag = None
        self._show_merge_hint(None)
        for w in self.notes.values():
            w.hide()
            w.deleteLater()
        for g in self.groups.values():
            g.hide()
            g.deleteLater()
        self.notes.clear()
        self.groups.clear()
        self._collapsed_hidden.clear()
        self.selection = set()
        self.selected_group = None
        self._undo.clear()
        self.cancel_link()
        self.links = {}
        self._band = None
        self._band_frame.hide()

    def _save_view_state(self) -> None:
        views = self.storage.get_setting("board_views", {}) or {}
        views[str(self.storage.board_id)] = list(self.view.scroll_pos())
        self.storage.set_setting("board_views", views)

    def switch_board(self, board_id: int) -> None:
        if board_id == self.storage.board_id or board_id not in {b.id for b in self.storage.all_boards()}:
            return
        self._save_view_state()
        self._unload()
        self.storage.set_current_board(board_id)
        self.filter_type = "all"
        self.tag_filter = None
        self.load_notes()
        self.filter_changed.emit("all")
        self.tag_filter_changed.emit(None)
        pos = (self.storage.get_setting("board_views", {}) or {}).get(str(board_id), [0, 0])
        QTimer.singleShot(0, lambda: self.view.set_scroll_pos(*pos))
        self.board_switched.emit(board_id)

    def move_to_board(self, ws: list[NoteWidget], board_id: int) -> None:
        """把便利貼移到另一個佈告欄（到那邊時會自動避開重疊）。"""
        ids = [w.note.id for w in ws if w.note.id in self.notes]
        if not ids or board_id == self.storage.board_id:
            return
        self._finish_anim()
        src = {g.group.id: g for w in ws if (g := self._group_at(w.logical_rect().center())) is not None
               and not g.collapsed}
        self.storage.move_notes_to_board(ids, board_id)
        for i in ids:
            w = self.notes.pop(i)
            w.hide()
            w.deleteLater()
        self._forget_hidden(ids)
        self.selection -= set(ids)
        if src:
            self.relayout_groups(list(src.values()))
        self.refresh_group_counts()
        self.update_extent()
        self._emit_counts()
        name = next((b.name for b in self.storage.all_boards() if b.id == board_id), "")
        self.message.emit(f"已將 {len(ids)} 張便利貼移到「{name}」")

    def _make_widget(self, note) -> NoteWidget:
        w = NoteWidget(note, self)
        self.notes[note.id] = w
        self._apply_visibility(w)
        self.schedule_top_raise()     # 新元件預設在最上層，連線圖層要再提上來
        return w

    def _make_group(self, group) -> GroupWidget:
        g = GroupWidget(group, self)
        self.groups[group.id] = g
        g.show()
        self.schedule_top_raise()
        return g

    def _lower_groups(self) -> None:
        """群組永遠在便利貼下層；子群組在上層群組上方；z 較大的群組在較上層。連線圖層在最上面。"""
        for g in sorted(self.groups.values(), key=lambda g: (self.parent_of(g) is not None, g.group.z, g.group.id),
                        reverse=True):
            g.lower()
        self.raise_top_layers()

    def _restack(self) -> None:
        for w in sorted(self.notes.values(), key=lambda w: (bool(w.note.pinned), w.note.z, w.note.id)):
            w.raise_()
        self._lower_groups()

    # ================================================================== 背景
    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        r = event.rect()
        dpr = self.devicePixelRatioF()
        cork = theme.STYLE == "cork"
        if cork:
            # 實體佈告欄：軟木塞紋理依目前縮放先縮好一格（每格重畫時直接鋪，不必每次縮放貼圖）
            ckey = (dpr, self.zoom)
            if getattr(self, "_cork_key", None) != ckey:
                n = max(16, round(theme.CORK_TILE * self.zoom * dpr))
                self._cork_pm = theme.cork_tile(dpr).scaled(
                    n, n, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
                self._cork_pm.setDevicePixelRatio(dpr)
                self._cork_key = ckey
            p.setBrushOrigin(0, 0)
            p.fillRect(r, QBrush(self._cork_pm))
        else:
            p.fillRect(r, QColor(theme.BOARD_BG))
        spacing = DOT_SPACING * self.zoom
        if spacing < 4 or cork:     # 軟木塞上不畫格點（紋理裡本來就看不出來，少疊一層比較快）
            return
        # 點陣畫成一格小圖重複鋪滿（比逐點畫反鋸齒圓點快很多，拖曳時每格都要重畫）
        n = max(4, round(spacing * dpr))            # 一格的裝置像素（取整數，避免鋪排時累積誤差）
        key = (n, dpr, theme.BOARD_DOT, self.zoom, cork)
        tile = getattr(self, "_dot_tile", None)
        if tile is None or self._dot_key != key:
            tile = QPixmap(n, n)
            tile.setDevicePixelRatio(dpr)
            tile.fill(Qt.GlobalColor.transparent if cork else QColor(theme.BOARD_BG))
            tp = QPainter(tile)
            tp.setRenderHint(QPainter.RenderHint.Antialiasing)   # 圓點：比 1px 方點清楚又不搶眼
            size = max(1.5, 1.6 * self.zoom)
            tp.setPen(QPen(QColor(theme.BOARD_DOT), size, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            c = n / dpr / 2
            tp.drawPoint(QPointF(c, c))
            tp.end()
            self._dot_tile, self._dot_key = tile, key
        p.setBrushOrigin(0, 0)
        brush = QBrush(tile)
        k = spacing * dpr / n
        if abs(k - 1) > 1e-4:
            brush.setTransform(QTransform.fromScale(k, k))
        p.fillRect(r, brush)

    # ================================================================== 尺寸與縮放
    def update_extent(self, grow_only: bool = False) -> None:
        z = self.zoom
        max_x = max_y = 0.0
        for w in self.notes.values():
            if self._is_collapsed_hidden(w.note.id):
                continue
            max_x = max(max_x, w.note.x + w.note.width)
            max_y = max(max_y, w.note.y + w.logical_h)
        for g in self.groups.values():
            r = g.logical_rect()
            max_x = max(max_x, r.right())
            max_y = max(max_y, r.bottom())
        # 內容放得下就不出現捲軸；超出時才依內容放大
        cw = math.ceil((max_x + EXTENT_MARGIN) * z)
        ch = math.ceil((max_y + EXTENT_MARGIN) * z)
        avail = self.view.maximumViewportSize()
        sbw = self.view.verticalScrollBar().sizeHint().width()
        sbh = self.view.horizontalScrollBar().sizeHint().height()
        need_v = ch > avail.height()
        need_h = cw > avail.width() - (sbw if need_v else 0)
        need_v = ch > avail.height() - (sbh if need_h else 0)
        width = max(cw, avail.width() - (sbw if need_v else 0))
        height = max(ch, avail.height() - (sbh if need_h else 0))
        if grow_only:
            width = max(width, self.width())
            height = max(height, self.height())
        if (width, height) != (self.width(), self.height()):
            self.resize(width, height)

    def set_zoom(self, zoom: float) -> None:
        zoom = max(ZOOM_MIN, min(ZOOM_MAX, zoom))
        if abs(zoom - self.zoom) < 1e-6:
            return
        self.zoom = zoom
        for g in self.groups.values():
            g.set_zoom(zoom)
        for w in self.notes.values():
            w.set_zoom(zoom)
        self.update_extent()
        self.update()
        self.zoom_changed.emit(zoom)

    def to_logical(self, pos: QPointF | QPoint) -> QPointF:
        return QPointF(pos.x() / self.zoom, pos.y() / self.zoom)

    # ================================================================== 篩選與搜尋
    def _passes_filter(self, w: NoteWidget) -> bool:
        if self.filter_type != "all" and w.note.type != self.filter_type:
            return False
        return self.tag_filter is None or self.tag_filter in w.note.tag_list()

    def _matches_search(self, w: NoteWidget) -> bool:
        if not self.search_text:
            return True
        n = w.note
        tags = " ".join("#" + t for t in n.tag_list())
        hay = f"{n.title}\n{n.body}\n{tags}\n{n.ocr_text}".lower()
        return all(term in hay for term in self.search_text.split())

    def all_tags(self) -> list[tuple[str, int]]:
        counts: dict[str, int] = {}
        for w in self.notes.values():
            for t in w.note.tag_list():
                counts[t] = counts.get(t, 0) + 1
        return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))

    def set_tag_filter(self, tag: str | None) -> None:
        self.tag_filter = tag or None
        for w in self.notes.values():
            self._apply_visibility(w)
        hidden = {i for i in self.selection if self.notes[i].isHidden()}
        if hidden:
            self.set_selection(self.selection - hidden)
        self.tag_filter_changed.emit(self.tag_filter)

    def set_tags(self, ws: list[NoteWidget], tags: str) -> None:
        from .storage import parse_tags
        tags = parse_tags(tags)
        for w in ws:
            w.note.tags = tags
            self.storage.update_note(w.note.id, tags=tags)
            w.refresh()
            self._apply_visibility(w)
            self.after_note_resized(w)
        self._emit_counts()

    def add_tag(self, ws: list[NoteWidget], tag: str) -> None:
        for w in ws:
            tags = w.note.tag_list()
            if tag not in tags:
                self.set_tags([w], ",".join(tags + [tag]))

    def _is_collapsed_hidden(self, note_id: int) -> bool:
        return any(note_id in ids for ids in self._collapsed_hidden.values())

    def _apply_visibility(self, w: NoteWidget) -> None:
        w.setVisible(self._passes_filter(w) and not self._is_collapsed_hidden(w.note.id))
        w.set_dimmed(not self._matches_search(w))

    def set_filter(self, ftype: str) -> None:
        if ftype not in FILTERS:
            ftype = "all"
        self.filter_type = ftype
        for w in self.notes.values():
            self._apply_visibility(w)
        hidden = {i for i in self.selection if self.notes[i].isHidden()}
        if hidden:
            self.set_selection(self.selection - hidden)
        self.filter_changed.emit(ftype)

    def set_search(self, text: str) -> None:
        self.search_text = text.strip().lower()
        for w in self.notes.values():
            w.set_dimmed(not self._matches_search(w))

    def counts(self) -> dict[str, int]:
        c = {"all": 0, "text": 0, "img": 0, "link": 0, "file": 0}
        for w in self.notes.values():
            c["all"] += 1
            c[w.note.type] = c.get(w.note.type, 0) + 1
        return c

    def _emit_counts(self) -> None:
        self.counts_changed.emit(self.counts())
        self.boards_changed.emit()
        tags = self.all_tags()
        self.tags_changed.emit(tags)
        if self.tag_filter is not None and self.tag_filter not in {t for t, _ in tags}:
            self.set_tag_filter(None)

    # ================================================================== 選取
    def set_selection(self, ids) -> None:
        ids = {i for i in ids if i in self.notes}
        old = self.selection
        for i, w in self.notes.items():
            w.set_selected(i in ids)
        self.selection = ids
        if getattr(self, "links", None):
            for i in old ^ ids:          # 選取的便利貼，連線會加粗：只重畫有變的
                self.link_layer.note_moved(i)
        if ids:
            self.select_group(None)

    def select_group(self, gid: int | None) -> None:
        old = getattr(self, "selected_group", None)
        self.selected_group = gid if gid in self.groups else None
        if old != self.selected_group and getattr(self, "links", None):
            for i in (old, self.selected_group):     # 選取的群組，連線會加粗
                if i is not None:
                    self.link_layer.note_moved(("g", i))
        for i, g in self.groups.items():
            g.set_selected(i == self.selected_group)

    def clear_selection(self) -> None:
        self.set_selection(set())
        self.select_group(None)

    def select_all(self) -> None:
        self.set_selection({i for i, w in self.notes.items() if not w.isHidden()})

    def ensure_selected(self, w: NoteWidget) -> None:
        if w.note.id not in self.selection:
            self.set_selection({w.note.id})

    def _targets(self, w: NoteWidget) -> list[NoteWidget]:
        """右鍵動作的對象：若點的便利貼在多選內就套用到全部選取，否則只套用到它。"""
        if w.note.id in self.selection and len(self.selection) > 1:
            return [self.notes[i] for i in self.selection if i in self.notes]
        return [w]

    # ================================================================== 層級
    def bring_to_front(self, w: NoteWidget) -> None:
        others = [o.note.z for o in self.notes.values() if o is not w]
        top = max(others, default=w.note.z - 1)
        if w.note.z <= top:
            w.note.z = top + 1
            self.storage.set_z(w.note.id, w.note.z)
        w.raise_()
        self._raise_pinned()

    def _raise_pinned(self) -> None:
        for p in sorted((p for p in self.notes.values() if p.note.pinned), key=lambda p: (p.note.z, p.note.id)):
            p.raise_()

    def set_pinned(self, ws: list[NoteWidget], pinned: bool) -> None:
        for w in ws:
            w.note.pinned = int(pinned)
            self.storage.update_note(w.note.id, pinned=int(pinned))
            w.refresh()
        self._raise_pinned()
        if pinned:
            self.message.emit(f"已釘選 {len(ws)} 張：不能拖曳，也不會被自動排列移動" if len(ws) > 1
                              else "已釘選：不能拖曳，也不會被自動排列移動")
        else:
            self.message.emit("已取消釘選")

    # ================================================================== 便利貼拖曳
    def note_press(self, w: NoteWidget, e) -> None:
        self._finish_anim()
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        if self.finish_link(w):
            self._drag = None
            return
        nid = w.note.id
        ctrl = bool(e.modifiers() & Qt.KeyboardModifier.ControlModifier)
        collapse_to = None
        if ctrl:
            if nid in self.selection:
                self.set_selection(self.selection - {nid})
            else:
                self.set_selection(self.selection | {nid})
        elif nid not in self.selection:
            self.set_selection({nid})
        elif len(self.selection) > 1:
            collapse_to = nid  # 放開時若沒有移動，就只選這一張
        self.bring_to_front(w)
        if nid not in self.selection:
            self._drag = None
            return
        movable = {i for i in self.selection if not self.notes[i].note.pinned}
        if w.note.pinned or not movable:
            # 釘選的便利貼：只選取不移動，拖動時提示
            self._drag = {"widget": w, "pinned": True, "warned": False,
                          "start": QPointF(self.mapFromGlobal(e.globalPosition()))}
            return
        self._drag = {
            "widget": w,
            "start": QPointF(self.mapFromGlobal(e.globalPosition())),
            "items": {i: (self.notes[i].note.x, self.notes[i].note.y) for i in movable},
            "moved": False,
            "collapse_to": collapse_to,
            "src_groups": {g.group.id for i in movable
                           if (g := self._group_at(self.notes[i].logical_rect().center())) is not None},
            # 拖曳中即時讓位用：各群組原本的成員（不含拖曳中的）與範圍
            "members": {gid: {w.note.id for w in self.group_members(g)} - movable
                        for gid, g in self.groups.items() if not g.collapsed},
            "bases": {gid: g.full_rect() for gid, g in self.groups.items() if not g.collapsed},
            "touched": set(),
            "preview_sig": None,
            "orig": {i: (o.note.x, o.note.y) for i, o in self.notes.items()},
            "cursor": QPointF(self.mapFromGlobal(e.globalPosition())),
            "sub_merge": None,
        }

    def note_drag_move(self, w: NoteWidget, e) -> None:
        d = self._drag
        if not d or d["widget"] is not w:
            return
        cur = QPointF(self.mapFromGlobal(e.globalPosition()))
        delta = cur - d["start"]
        if d.get("pinned"):
            if not d["warned"] and delta.manhattanLength() >= QApplication.startDragDistance() * 3:
                d["warned"] = True
                self.message.emit("這張便利貼已釘選，無法移動（點右上角圖釘可取消）")
            return
        if not d["moved"]:
            if delta.manhattanLength() < QApplication.startDragDistance():
                return
            d["moved"] = True
            w.setCursor(Qt.CursorShape.ClosedHandCursor)
            for i in d["items"]:
                self.notes[i].set_dragging(True)
        dx = delta.x() / self.zoom
        dy = delta.y() / self.zoom
        # 位置不可小於 (0, 0)
        if self.snap_active() and w.note.id in d["items"]:
            ax, ay = d["items"][w.note.id]           # 抓住的那張左上角對齊格點，其他一起移動
            dx, dy = snap_value(ax + dx) - ax, snap_value(ay + dy) - ay
        dx = max(dx, -min(x for x, _ in d["items"].values()))
        dy = max(dy, -min(y for _, y in d["items"].values()))
        for i, (x0, y0) in d["items"].items():
            nw = self.notes.get(i)
            if nw is None:
                continue
            nw.note.x = x0 + dx
            nw.note.y = y0 + dy
            nw.apply_position()
        # 拖到群組上方時，群組框高亮
        center = w.logical_rect().center()
        target = self._group_at(center, d.get("bases"))
        for g in self.groups.values():
            g.set_highlight(g is target)
        # 拖到另一張（不在群組內的）便利貼上：提示放開即可建立群組
        merge = None
        if target is None:
            cands = [o for o in self.notes.values()
                     if o.note.id not in d["items"] and not o.isHidden() and not o.note.pinned
                     and o.logical_rect().contains(center)
                     and self._group_at(o.logical_rect().center()) is None]
            merge = max(cands, key=lambda o: (o.note.z, o.note.id)) if cands else None
        old = d.get("merge")
        if old is not merge:
            if old is not None:
                old.set_merge_target(False)
            if merge is not None:
                merge.set_merge_target(True)
            d["merge"] = merge
        d["cursor"] = cur
        sub = d.get("sub_merge")
        if sub is not None:
            if (cur - d["sub_anchor"]).manhattanLength() <= 8:
                # 停在目標上：維持「建立子群組」狀態，其他便利貼不讓位
                self._show_merge_hint(cur, text=f"放開以建立子群組（{len(d['items']) + 1} 張）")
                self.update_extent(grow_only=True)
                return
            sub.set_merge_target(False)          # 移開了：回到一般拖曳
            d["sub_merge"] = None
            d["preview_sig"] = None
        self._show_merge_hint(cur if merge is not None else None, len(d["items"]) + 1)
        live = target if target is not None and not target.collapsed else None
        self._preview_layout(d, live)
        if live is not None:
            self._dwell.start()
        else:
            self._dwell.stop()
        self.update_extent(grow_only=True)
        self.edge_scroll(e.globalPosition(),
                         lambda g, d=d: self._drag is d and self.note_drag_move(w, _PosEvent(g, self)) is None)

    def _drag_dwell(self) -> None:
        """群組裡拖曳時停住：游標下原本是另一張便利貼的話，其他便利貼回到原位，放開就和它建立子群組。"""
        d = self._drag
        if not d or d.get("pinned") or not d.get("moved") or d.get("sub_merge") is not None \
                or d.get("merge") is not None:
            return
        p = self.to_logical(d["cursor"])
        cand = owner = None
        for gid, ids in d["members"].items():
            g = self.groups.get(gid)
            if g is None or g.collapsed or self._group_hidden(g) or self.parent_of(g) is not None:
                continue                         # 只有一層：子群組裡不能再建立子群組
            for i in ids:
                o = self.notes.get(i)
                if o is None or o.isHidden() or o.note.pinned or i not in d["orig"]:
                    continue
                ox, oy = d["orig"][i]
                if QRectF(ox, oy, o.note.width, o.logical_h).contains(p):
                    cand, owner = o, g
        if cand is None:
            return
        self._finish_anim()
        note_pos = {i: pos for i, pos in d["orig"].items() if i not in d["items"] and i in self.notes}
        group_rects = {gid: d["bases"][gid] for gid in d["touched"] if gid in self.groups and gid in d["bases"]}
        self._apply_plan(note_pos, group_rects, persist=False)
        d["preview_sig"] = None
        d["sub_merge"], d["sub_owner"], d["sub_anchor"] = cand, owner, QPointF(d["cursor"])
        cand.set_merge_target(True)
        self._show_merge_hint(d["cursor"], text=f"放開以建立子群組（{len(d['items']) + 1} 張）")
        for nid in d["items"]:
            if nid in self.notes:
                self.notes[nid].raise_()

    def note_release(self, w: NoteWidget, e) -> None:
        self.stop_edge_scroll()
        self._dwell.stop()
        d, self._drag = self._drag, None
        if self.links:
            self.link_layer.kick_gaps()
        w.setCursor(Qt.CursorShape.OpenHandCursor)
        for g in self.groups.values():
            g.set_highlight(False)
        self._show_merge_hint(None)
        if not d or d.get("pinned"):
            return
        if d["moved"]:
            self._persist_preview(d)
        src_gs = [self.groups[gid] for gid in d.get("touched", ())
                  if gid in self.groups and not self.groups[gid].collapsed]
        sub = d.get("sub_merge")
        if sub is not None:
            sub.set_merge_target(False)
            if d["moved"] and sub.note.id in self.notes and d["sub_owner"].group.id in self.groups:
                self._merge_into_subgroup(d, sub, d["sub_owner"])
                return
        merge = d.get("merge")
        if merge is not None:
            merge.set_merge_target(False)
            if d["moved"] and merge.note.id in self.notes:
                self._merge_into_group(d, merge)
                if src_gs:
                    self.relayout_groups(src_gs, members={g.group.id: d["members"].get(g.group.id, set())
                                                          for g in src_gs})
                return
        if d["moved"]:
            target = self._group_at(w.logical_rect().center())
            if target is not None and target.collapsed:
                self._add_to_collapsed(target, [self.notes[i] for i in d["items"] if i in self.notes])
                if src_gs:
                    self.relayout_groups(src_gs, members={g.group.id: d["members"].get(g.group.id, set())
                                                          for g in src_gs})
                return
            items = []
            for i in d["items"]:
                nw = self.notes.get(i)
                if nw is not None:
                    nw.set_dragging(False)
                    items.append((i, nw.note.x, nw.note.y))
            self.storage.update_positions(items)   # 放開時寫入一次
            affected = set(d.get("src_groups", set())) | set(d.get("touched", set()))
            members = {gid: set(ids) for gid, ids in d.get("members", {}).items()}
            loose = []
            for i in d["items"]:
                nw = self.notes.get(i)
                if nw is None:
                    continue
                tg = self._group_at(nw.logical_rect().center())
                if tg is None:
                    loose.append(("n", i))
                else:
                    affected.add(tg.group.id)
                    members.setdefault(tg.group.id, set()).add(i)
            gs = [self.groups[gid] for gid in affected
                  if gid in self.groups and not self.groups[gid].collapsed]
            self.relayout_groups(gs, dropped=set(d["items"]), last=loose, members=members,
                                 bases=d.get("bases"))
        elif d["collapse_to"] is not None:
            self.set_selection({d["collapse_to"]})

    def _preview_layout(self, d: dict, target: GroupWidget | None) -> None:
        """拖曳中：目標群組的框即時長大包住拖曳中的便利貼，其他便利貼不動（只改畫面，放開時才存檔）。"""
        gids = set(d["src_groups"]) | ({target.group.id} if target is not None else set())
        gids = {gid for gid in gids | d["touched"] if gid in d["bases"] and gid in self.groups}
        # 子群組的變化會影響上層群組：整個家族（上層群組與它的子群組）一起排
        tops = {self.top_of(self.groups[gid]).group.id for gid in gids}
        tops = {t for t in tops if t in d["bases"]}
        dragged = [self.notes[i] for i in d["items"] if i in self.notes]
        dragged_ids = {w.note.id for w in dragged}
        note_pos, group_rects = {}, {}
        fam_ids = set()
        for tid in tops:
            t = self.groups[tid]
            fam = [t] + self.children_of(t)
            fam_ids |= {o.group.id for o in fam}
            mem = {o.group.id: set(d["members"].get(o.group.id, ())) for o in fam}
            if target is not None and target.group.id in mem:
                mem[target.group.id] |= dragged_ids
            ws = [self.notes[i] for i in mem[tid] if i in self.notes]
            if not ws and len(fam) == 1:
                group_rects[tid] = d["bases"][tid]
                continue
            rect, pos = self._plan_group_layout(t, ws, None, dragged_ids, d["bases"][tid],
                                                child_members=mem, bases=d["bases"], ghost=dragged_ids)
            notes, kids = self._split_plan(pos)
            group_rects[tid] = rect
            group_rects.update(kids)
            note_pos.update({i: p for i, p in notes.items() if i not in dragged_ids})
        sig = (tuple(sorted((i, round(x), round(y)) for i, (x, y) in note_pos.items())),
               tuple(sorted((gid, round(r.x()), round(r.y()), round(r.width()), round(r.height()))
                            for gid, r in group_rects.items())))
        if sig == d["preview_sig"]:
            return
        d["preview_sig"] = sig
        d["touched"] |= gids | fam_ids
        self._finish_anim()
        self._apply_plan(note_pos, group_rects, persist=False)
        for w in dragged:
            w.raise_()

    def _persist_preview(self, d: dict) -> None:
        """把拖曳中預覽改動過的群組與成員目前的位置寫入資料庫。"""
        self._finish_anim()
        items = []
        for gid in d.get("touched", ()):
            g = self.groups.get(gid)
            if g is None:
                continue
            gr = g.group
            self.storage.update_group(gid, x=gr.x, y=gr.y, width=gr.width, height=gr.height)
            ids = set(d["members"].get(gid, ()))
            if g.collapsed:
                ids |= self._collapsed_hidden.get(gid, set())   # 收合的子群組：藏起來的便利貼跟著移動
            for i in ids:
                w = self.notes.get(i)
                if w is not None:
                    items.append((i, w.note.x, w.note.y))
        if items:
            self.storage.update_positions(items)

    def _show_merge_hint(self, cur: QPointF | None, count: int = 2, text: str | None = None) -> None:
        if cur is None:
            if self._merge_hint is not None:
                self._merge_hint.hide()
            return
        if self._merge_hint is None:
            self._merge_hint = QLabel(self)
            self._merge_hint.setObjectName("mergeHint")
            self._merge_hint.setStyleSheet(
                f"background:{theme.hx('#E8C547')}; color:#1A1A1A; border-radius:10px;"
                "padding:4px 10px; font-size:12px; font-weight:600;")
            self._merge_hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._merge_hint.setText(text or f"放開以建立群組（{count} 張）")
        self._merge_hint.adjustSize()
        self._merge_hint.move(int(cur.x()) + 18, int(cur.y()) + 18)
        self._merge_hint.show()
        self._merge_hint.raise_()

    def _merge_into_group(self, d: dict, target: NoteWidget) -> None:
        """把拖曳中的便利貼和目標便利貼放進一個新群組。"""
        snapshot = self._snapshot()
        for i, pos in d["items"].items():
            snapshot["notes"][i] = pos            # 復原時回到拖曳前的位置
        dragged = [self.notes[i] for i in d["items"] if i in self.notes]
        for nw in dragged:
            nw.set_dragging(False)
        members = [target] + sorted(dragged, key=lambda w: (w.note.y, w.note.x))
        tr = target.logical_rect()
        gx = max(0.0, tr.x() - GROUP_PAD)
        # 群組標題列不要落在左上角浮動篩選列底下
        gy = max(GROUP_TOP_MIN, tr.y() - GROUP_HEADER - GROUP_PAD / 2)
        name = self._next_group_name()
        g = self._create_group(name, target.note.color, gx, gy, GROUP_MIN_W, GROUP_MIN_H)
        cols = 2 if len(members) <= 4 else 3
        self._layout_into(g, members, cols)
        self._commit_layout(snapshot, [g.group.id], f"已建立群組「{name}」")
        self.settle(first=[("g", g.group.id)])
        self.set_selection(set())
        self.select_group(g.group.id)

    def _merge_into_subgroup(self, d: dict, target: NoteWidget, t: GroupWidget) -> None:
        """群組裡把拖曳中的便利貼和目標便利貼放進一個新的子群組。"""
        self._finish_anim()
        snapshot = self._snapshot()
        for i, pos in d["items"].items():
            snapshot["notes"][i] = pos            # 復原時回到拖曳前的位置
        dragged = sorted((self.notes[i] for i in d["items"] if i in self.notes), key=lambda w: (w.note.y, w.note.x))
        moved_ids = {nw.note.id for nw in dragged}
        members = {gid: set(ids) - moved_ids for gid, ids in d["members"].items()}
        tid = t.group.id
        members.setdefault(tid, set()).discard(target.note.id)
        x, y = target.note.x, target.note.y + target.logical_h + ARRANGE_GAP
        for nw in dragged:                        # 排在目標下方
            nw.set_dragging(False)
            nw.note.x, nw.note.y = x, y
            nw.apply_geometry()
            y += nw.logical_h + ARRANGE_GAP
        self.storage.update_positions([(nw.note.id, nw.note.x, nw.note.y) for nw in dragged])
        tr = target.logical_rect()
        name = self._next_group_name()
        group = self.storage.add_group(
            name=name, color=target.note.color, x=tr.x() - GROUP_PAD, y=tr.y() - GROUP_HEADER - GROUP_PAD / 2,
            width=max(GROUP_MIN_W, max([tr.width()] + [nw.note.width for nw in dragged]) + 2 * GROUP_PAD),
            height=max(GROUP_MIN_H, y - ARRANGE_GAP + GROUP_PAD - (tr.y() - GROUP_HEADER - GROUP_PAD / 2)),
            parent_id=tid)
        self._make_group(group)
        self._lower_groups()
        members[group.id] = {target.note.id} | {nw.note.id for nw in dragged}
        gids = {tid} | set(d.get("src_groups", ())) | set(d.get("touched", ()))
        gs = [self.groups[g] for g in gids if g in self.groups and not self.groups[g].collapsed]
        self.relayout_groups(gs, members=members)
        self._undo.append({"kind": "arrange", "snapshot": snapshot, "created": [group.id],
                           "text": "已復原：移除新增的子群組"})
        self.set_selection(set())
        self.select_group(group.id)
        self.undoable.emit(f"已在「{t.group.name or '群組'}」裡建立子群組「{name}」（{len(members[group.id])} 張）")

    # ---------------------------------------------------------------- 自動排列與防重疊
    def _plan_group_layout(self, g: GroupWidget, ws: list[NoteWidget], cols: int | None = None,
                           dropped=(), base: QRectF | None = None, child_members: dict | None = None,
                           bases: dict | None = None, extra: dict | None = None, grid: bool = False,
                           shift: dict | None = None, ghost=()) -> tuple[QRectF, dict]:
        """排列群組：ws 是直接放在群組裡的便利貼；子群組先排好自己的內容，再當成一塊和便利貼一起依欄排列。
        回傳 (群組範圍, {便利貼 id: (x, y), ("g", 子群組 id): 子群組範圍})。
        child_members：{子群組 id: 便利貼 id}，沒給的依幾何判斷；bases：{群組 id: 排列前的範圍}；
        extra：{群組 id: 範圍}，還不是子群組、但要當成子群組一起排（拖曳中預覽放進來的群組）。
        grid：依欄位整齊排列（「整理群組」用）；否則自由擺放，只有重疊時讓開。
        shift：{id: (dx, dy)}，排之前先移動（為連線加寬縫隙時推開）。
        ghost：自由擺放時只用來撐大群組框、不讓其他東西讓開的 id（拖曳中的預覽）。"""
        bases = bases or {}
        child_members = child_members or {}
        items: list = list(ws)
        subs = {}
        for c in self.children_of(g):
            cid = c.group.id
            cbase = QRectF(bases.get(cid, c.full_rect()))
            if c.collapsed:
                # 收合的子群組：只佔標題列高度，藏起來的便利貼跟著平移
                crect = cbase
                cpos = {i: (self.notes[i].note.x, self.notes[i].note.y)
                        for i in self._collapsed_hidden.get(cid, ()) if i in self.notes}
                vis_h = GROUP_HEADER
            else:
                if cid in child_members:
                    cws = [self.notes[i] for i in child_members[cid] if i in self.notes]
                else:
                    cws = self.group_members(c)
                crect, cpos = self._plan_group_layout_core(c, cws, None, dropped, cbase, grid, shift, ghost)
                vis_h = crect.height()
            subs[cid] = (crect, cpos)
            items.append(_Block(cid, crect, vis_h, c.visual_width() if c.collapsed else None))
        for cid, crect in (extra or {}).items():
            subs[cid] = (QRectF(crect), {})
            items.append(_Block(cid, crect, crect.height()))
            ghost = set(ghost) | {("g", cid)}        # 預覽放進來的群組：只撐大群組框，放開後其他才讓開
        rect, pos = self._plan_group_layout_core(g, items, cols, dropped, base, grid, shift, ghost)
        for cid, (crect, cpos) in subs.items():
            x, y = pos.pop(("g", cid))
            dx, dy = x - crect.x(), y - crect.y()
            pos[("g", cid)] = crect.translated(dx, dy)
            for i, (nx, ny) in cpos.items():
                pos[i] = (nx + dx, ny + dy)
        return rect, pos

    @staticmethod
    def _split_plan(pos: dict) -> tuple[dict, dict]:
        """把排列結果分成 ({便利貼 id: (x, y)}, {子群組 id: 範圍})。"""
        notes = {k: v for k, v in pos.items() if not isinstance(k, tuple)}
        groups = {k[1]: v for k, v in pos.items() if isinstance(k, tuple)}
        return notes, groups

    def _plan_free(self, g: GroupWidget, ws: list, dropped=(), base: QRectF | None = None,
                   shift: dict | None = None, ghost=()) -> tuple[QRectF, dict]:
        """群組裡自由擺放：便利貼與子群組留在原位置，重疊時讓開（和佈告欄一樣，剛放下的優先）；
        超出內容區左上方的往內移；群組框只會往右下長大到包住全部內容，不會自動縮小。回傳 (群組範圍, {id: (x, y)})。"""
        base = QRectF(base) if base is not None else g.full_rect()
        x0 = base.x() + GROUP_PAD
        y0 = base.y() + GROUP_HEADER + GROUP_PAD / 2
        shift = shift or {}
        dropped = set(dropped)
        rects = {}
        for w in ws:
            r = w.logical_rect()
            dx, dy = shift.get(w.note.id, (0.0, 0.0))
            rects[w.note.id] = r.translated(dx, dy)
        ghost = set(ghost)
        for k, r in rects.items():      # 超出內容區左上方（例如蓋到標題列）：往內移，不讓群組框往左上長
            if k not in ghost and (r.left() < x0 or r.top() < y0):
                rects[k] = r.translated(max(0.0, x0 - r.left()), max(0.0, y0 - r.top()))
        order = [w.note.id for w in ws if w.note.id in dropped and w.note.id not in ghost] + [w.note.id for w in sorted(
            (w for w in ws if w.note.id not in dropped and w.note.id not in ghost),
            key=lambda w: (rects[w.note.id].y(), rects[w.note.id].x()))]
        placed: list[QRectF] = []
        pos = {}
        for k in rects:
            if k in ghost:
                pos[k] = (rects[k].x(), rects[k].y())
        for k in order:
            r = rects[k]
            if any(r.adjusted(1, 1, -1, -1).intersects(p) for p in placed):
                spot = self._free_spot(r, placed, self.snap_grid, x0, y0)
                r = QRectF(spot.x(), spot.y(), r.width(), r.height())
            placed.append(r)
            pos[k] = (r.x(), r.y())
        left, top = base.x(), base.y()
        right, bottom = base.right(), base.bottom()
        allr = placed + [rects[k] for k in rects if k in ghost]
        if allr:
            left = min(left, min(r.left() for r in allr) - GROUP_PAD)
            top = min(top, min(r.top() for r in allr) - GROUP_HEADER - GROUP_PAD / 2)
            right = max(right, max(r.right() for r in allr) + GROUP_PAD)
            bottom = max(bottom, max(r.bottom() for r in allr) + GROUP_PAD)
        dx, dy = max(0.0, -left), max(0.0, -top)     # 不能超出佈告欄左上角
        if dx or dy:
            pos = {k: (x + dx, y + dy) for k, (x, y) in pos.items()}
            left, top, right, bottom = left + dx, top + dy, right + dx, bottom + dy
        rect = QRectF(left, top, max(GROUP_MIN_W, right - left), max(GROUP_MIN_H, bottom - top))
        return rect, pos

    def _plan_group_layout_core(self, g: GroupWidget, ws: list[NoteWidget], cols: int | None = None,
                                dropped=(), base: QRectF | None = None, grid: bool = False,
                                shift: dict | None = None, ghost=()) -> tuple[QRectF, dict]:
        """依便利貼所在的欄位排進群組（欄內由上到下），回傳 (群組範圍, {id: (x, y)})。"""
        if not grid and cols is None:
            return self._plan_free(g, ws, dropped, base, shift, ghost)
        base = QRectF(base) if base is not None else g.full_rect()
        x0 = base.x() + GROUP_PAD
        half = ARRANGE_GAP / 2
        # 欄位依「原本就在群組裡」的便利貼實際位置分出來；每欄寬度取該欄最寬的便利貼，
        # 這樣放進較寬的便利貼（調寬的圖片等）只會讓自己那欄變寬，不會把其他欄擠成一欄。
        clusters: list[dict] = []           # {"left", "right", "minw", "ws"}
        for w in sorted((w for w in ws if w.note.id not in dropped), key=lambda w: w.note.x):
            r = w.logical_rect()
            cl = clusters[-1] if clusters else None
            if cl is not None and r.left() < cl["left"] + min(cl["minw"], r.width()) / 2:
                cl["right"] = max(cl["right"], r.right())
                cl["minw"] = min(cl["minw"], r.width())
                cl["ws"].append(w)
            else:
                clusters.append({"left": r.left(), "right": r.right(), "minw": r.width(), "ws": [w]})
        new_left: list[NoteWidget] = []
        new_right: list[NoteWidget] = []
        for w in ws:
            if w.note.id not in dropped:
                continue
            r = w.logical_rect()
            cx = r.center().x()
            if r.right() - base.right() > r.width() * 0.25 or not clusters:
                new_right.append(w)         # 明顯超出右邊（或群組是空的）：新增一欄
            elif base.left() - r.left() > r.width() * 0.25:
                new_left.append(w)          # 明顯超出左邊：放到最左邊新的一欄
            elif cx > clusters[-1]["right"] + half:
                new_right.append(w)         # 放在最後一欄右邊的空白處：新增一欄
            else:
                hit = [cl for cl in clusters if cl["left"] - half <= cx <= cl["right"] + half]
                cl = hit[0] if hit else min(
                    clusters, key=lambda cl: abs(cx - (cl["left"] + cl["right"]) / 2))
                cl["ws"].append(w)
        columns = ([new_left] if new_left else []) + [cl["ws"] for cl in clusters] \
            + ([new_right] if new_right else [])
        pos = {}
        top = base.y() + GROUP_HEADER + GROUP_PAD / 2
        bottom = top
        x = x0
        # 有好幾條連線並排穿過的縫隙加寬（依目前的位置與路線判斷是哪個縫隙）
        lanes = self.link_layer.lane_clusters() if self.links else []
        direct = {frozenset(p) for p in self.links.values()} if self.links else set()
        spans = []
        for col in columns:
            rs = [w.logical_rect() for w in col if w.note.id not in dropped]
            spans.append((min(r.left() for r in rs), max(r.right() for r in rs)) if rs else None)
        for ci, col in enumerate(columns):
            y = top
            order = sorted(col, key=lambda w: (w.logical_rect().center().y(), w.note.x))
            for k, w in enumerate(order):
                pos[w.note.id] = (x, y)
                gap = ARRANGE_GAP
                if lanes and k + 1 < len(order) and w.note.id not in dropped and order[k + 1].note.id not in dropped:
                    r1, r2 = w.logical_rect(), order[k + 1].logical_rect()
                    lo, hi = min(r1.left(), r2.left()), max(r1.right(), r2.right())
                    n = max((c[4] for c in lanes if c[0] and r1.bottom() < c[1] < r2.top()
                             and c[2] < hi and c[3] > lo), default=0)
                    gap = lane_gap(n)
                if direct and k + 1 < len(order) and frozenset((w.note.id, order[k + 1].note.id)) in direct:
                    gap = max(gap, DIRECT_GAP)      # 上下相鄰、直接連線
                y += w.logical_h + gap
            bottom = max(bottom, y - ARRANGE_GAP)
            gap = ARRANGE_GAP
            if lanes and ci + 1 < len(columns) and spans[ci] and spans[ci + 1] and spans[ci][1] < spans[ci + 1][0]:
                n = max((c[4] for c in lanes if not c[0] and spans[ci][1] < c[1] < spans[ci + 1][0]
                         and c[2] < base.bottom() and c[3] > base.top()), default=0)
                gap = lane_gap(n)
            if direct and ci + 1 < len(columns):
                for w in col:
                    r1 = w.logical_rect()
                    if any(frozenset((w.note.id, o.note.id)) in direct
                           and o.logical_rect().top() < r1.bottom() and o.logical_rect().bottom() > r1.top()
                           for o in columns[ci + 1]):
                        gap = max(gap, DIRECT_GAP)  # 左右相鄰、直接連線
                        break
            x += max(w.note.width for w in col) + gap
        rect = QRectF(base.x(), base.y(), max(GROUP_MIN_W, x - ARRANGE_GAP + GROUP_PAD - base.x()),
                      max(GROUP_MIN_H, bottom - base.y() + GROUP_PAD))
        return rect, pos

    def relayout_groups(self, gs: list[GroupWidget], dropped=(), cols: int | None = None,
                        last=(), members: dict | None = None, bases: dict | None = None,
                        grid: bool = False, shift: dict | None = None) -> None:
        """重新排列群組內的便利貼（預設自由擺放、只避開重疊；grid：依欄整理）、群組框包住內容，
        再讓整個面板互不重疊。
        子群組會改成排它的上層群組（子群組的大小會影響上層群組）。"""
        self._finish_anim()
        given = members or {}
        tops: dict[int, GroupWidget] = {}
        for g in gs:
            t = self.top_of(g)
            tops[t.group.id] = t
        members, group_rects, note_pos = {}, {}, {}
        for tid, t in tops.items():
            if t.collapsed:
                continue
            if tid in given:
                ws = [self.notes[i] for i in given[tid] if i in self.notes]
            else:
                ws = self.group_members(t)
            members[tid] = {w.note.id for w in ws}
            kids = self.children_of(t)
            for c in kids:
                cid = c.group.id
                members[cid] = set(given[cid]) if cid in given else {w.note.id for w in self.group_members(c)}
            if ws or kids:
                rect, pos = self._plan_group_layout(t, ws, cols, dropped, (bases or {}).get(tid),
                                                    child_members=members, bases=bases, grid=grid, shift=shift)
                notes, sub = self._split_plan(pos)
                group_rects[tid] = rect
                group_rects.update(sub)
                note_pos.update(notes)
        for k, v in given.items():          # 呼叫端事先記下的其他群組成員（例如展開群組前）
            members.setdefault(k, set(v))
        self.settle(first=[("g", tid) for tid in tops], last=last,
                    members=members, group_rects=group_rects, note_pos=note_pos)

    def toggle_preview(self, ws: list[NoteWidget], hide: bool | None = None) -> None:
        """收起／顯示圖片（與網址）便利貼的預覽圖，並重新排列受影響的群組。"""
        ws = [w for w in ws if w.has_preview()]
        if not ws:
            return
        if hide is None:
            hide = not all(w.preview_hidden() for w in ws)
        self._finish_anim()
        gs: dict[int, GroupWidget] = {}
        free = []
        fetch = []
        for w in ws:
            w.note.hide_preview = int(hide)
            self.storage.update_note(w.note.id, hide_preview=int(hide))
            if not hide and w.note.type == "link" and not w.note.image_path:
                fetch.append(w.note.id)     # 還沒有預覽圖：去抓
            w.refresh()
            if self._is_collapsed_hidden(w.note.id):
                continue
            g = self._group_at(w.logical_rect().center())
            if g is None:
                free.append(("n", w.note.id))
            elif not g.collapsed:
                gs[g.group.id] = g
        if gs:
            self.relayout_groups(list(gs.values()))
        if free:
            self.settle(first=free)
        self.update_extent()
        if fetch:
            self.message.emit("正在抓取預覽…")
            for nid in fetch:
                self.request_preview(nid, notify=len(fetch) == 1)

    def toggle_fold(self, w: NoteWidget) -> None:
        """長文字便利貼「展開全文／收合」，狀態會記住。"""
        self._finish_anim()
        w.note.unfold = 0 if w.note.unfold else 1
        self.storage.update_note(w.note.id, unfold=w.note.unfold)
        w.refresh()
        self.after_note_resized(w)
        self.update_extent()

    def after_note_resized(self, w: NoteWidget) -> None:
        """便利貼高度改變（預覽圖載入、編輯）後重新排列。"""
        if w.note.id not in self.notes or self._is_collapsed_hidden(w.note.id):
            return
        g = self._group_at(w.logical_rect().center())
        if g is None:
            self.settle(first=[("n", w.note.id)])
        elif not g.collapsed:
            self.relayout_groups([g])

    @staticmethod
    def _free_spot(r: QRectF, placed: list[QRectF], snap: bool = False,
                   min_x: float = 0.0, min_y: float = 0.0) -> QPointF:
        """找離 r 最近、不與 placed 重疊（保留間距）的位置，不小於 (min_x, min_y)。snap：讓開的位置對齊格點。"""
        gap = ARRANGE_GAP
        w, h = r.width(), r.height()
        xs, ys = {r.x()}, {r.y()}
        for p in placed:
            if snap:
                xs.update((_snap_up(p.right() + gap), _snap_down(p.left() - gap - w)))
                ys.update((_snap_up(p.bottom() + gap), _snap_down(p.top() - gap - h)))
            else:
                xs.update((p.right() + gap, p.left() - gap - w))
                ys.update((p.bottom() + gap, p.top() - gap - h))
        cands = sorted(((x - r.x()) ** 2 + (y - r.y()) ** 2, x, y)
                       for x in xs for y in ys if x >= min_x - 0.01 and y >= min_y - 0.01)
        pad = gap - 0.5
        for _, x, y in cands:
            q = QRectF(x, y, w, h).adjusted(-pad, -pad, pad, pad)
            if not any(q.intersects(p) for p in placed):
                return QPointF(x, y)
        return QPointF(max(p.right() for p in placed) + gap, r.y())

    def check_link_gaps(self) -> None:
        """連線路線穩定後呼叫：好幾條連線並排穿過的縫隙太窄就加寬（群組裡重新排列、面板上推開），
        連線移走後縫隙恢復原本寬度。"""
        if self._drag or self._gdrag or self._link_drag or self._band is not None or self._anims_running():
            self.link_layer._gapcheck.start()
            return
        runs = getattr(self, "_gap_runs", 0)
        if runs >= 10:              # 防止來回調整：連續調整幾次後就停，等下一次使用者操作
            self._gap_runs = 0
            return
        changed = []
        mm = self._members_map()
        child_members = {gid: {w.note.id for w in ws} for gid, ws in mm.items()}
        for g in self.groups.values():
            if self.parent_of(g) is not None or g.collapsed or self._group_hidden(g):
                continue
            ws = mm.get(g.group.id, [])
            if not ws and not self.children_of(g):
                continue
            rect, pos = self._plan_group_layout(g, ws, child_members=child_members)
            notes, subs = self._split_plan(pos)
            full = g.full_rect()
            moved = any(abs(self.notes[i].note.x - x) > 0.5 or abs(self.notes[i].note.y - y) > 0.5
                        for i, (x, y) in notes.items() if i in self.notes)
            moved |= abs(rect.width() - full.width()) > 0.5 or abs(rect.height() - full.height()) > 0.5
            moved |= any(cid in self.groups and (abs(self.groups[cid].group.x - r.x()) > 0.5
                                                 or abs(self.groups[cid].group.y - r.y()) > 0.5)
                         for cid, r in subs.items())
            if moved:
                changed.append(g)
        if changed:
            self._gap_runs = runs + 1
            self.relayout_groups(changed)
            self.link_layer._gapcheck.start()      # 路線重新穩定後再檢查一次（可能還有別的縫隙）
            return
        if self._push_apart_for_lanes(mm):
            self._gap_runs = runs + 1
            self.link_layer._gapcheck.start()
            return
        self._gap_runs = 0

    def _anims_running(self) -> bool:
        return self._anim.state() == QVariantAnimation.State.Running

    def _push_apart_for_lanes(self, members: dict | None = None) -> bool:
        """面板上或群組裡，好幾條連線並排穿過（或直接連線）的縫隙太窄：把右邊（下面）的推開。"""
        if not self.links:
            return False
        lanes = self.link_layer.lane_clusters()
        units = []          # (key, 範圍, 能不能移動)
        for gid, g in self.groups.items():
            if self.parent_of(g) is None and not self._group_hidden(g):
                units.append((("g", gid), g.logical_rect(), True))
        if members is None:
            members = self._members_map()
        owned = {w.note.id for ws in members.values() for w in ws}
        for i, w in self.notes.items():
            if i not in owned and not w.isHidden() and not self._is_collapsed_hidden(i):
                units.append((("n", i), w.logical_rect(), not w.note.pinned))
        containers = [(None, units)]
        for gid, g in self.groups.items():      # 群組裡：直接放在裡面的便利貼與子群組
            if g.collapsed or self._group_hidden(g):
                continue
            us = [(("n", w.note.id), w.logical_rect(), True) for w in members.get(gid, ())]
            us += [(("g", c.group.id), c.logical_rect(), True) for c in self.children_of(g)]
            if len(us) > 1:
                containers.append((g, us))
        for owner, units in containers:
            hit = self._lane_push(units, lanes)
            if hit is None:
                continue
            horiz, d, key, other, coord = hit
            if owner is not None:
                # 群組裡：縫隙另一邊的東西整批推開（像插進一欄／一列），保持原本的相對位置
                def kid(u):
                    return u[0][1] if u[0][0] == "n" else ("g", u[0][1])
                far = [u for u in units if (u[1].top() if horiz else u[1].left()) >= coord - 0.5] if d > 0                     else [u for u in units if (u[1].bottom() if horiz else u[1].right()) <= coord + 0.5]
                mv = (0.0, d) if horiz else (d, 0.0)
                self.relayout_groups([owner], dropped={kid(u) for u in units},
                                     shift={kid(u): mv for u in far})
                return True
            dx, dy = (0.0, d) if horiz else (d, 0.0)
            note_pos, group_rects = {}, {}
            kind, i = key[0]
            if kind == "n":
                w = self.notes[i]
                note_pos[i] = (w.note.x + dx, w.note.y + dy)
            else:
                g = self.groups[i]
                fam = [g] + self.children_of(g)
                for f in fam:
                    group_rects[f.group.id] = f.full_rect().translated(dx, dy)
                    ids = {w.note.id for w in self.group_members(f)} | self._collapsed_hidden.get(f.group.id, set())
                    for m in ids:
                        if m in self.notes:
                            o = self.notes[m]
                            note_pos[m] = (o.note.x + dx, o.note.y + dy)
            if any(x < 0 or y < 0 for x, y in note_pos.values()) \
                    or any(r.x() < 0 or r.y() < 0 for r in group_rects.values()):
                continue
            self.settle(first=[other, key[0]], group_rects=group_rects, note_pos=note_pos)
            return True
        return False

    def _lane_push(self, units: list, lanes: list):
        """在一組互相避讓的東西裡，找第一個「連線並排穿過、縫隙不夠」的地方。
        回傳 (是不是水平縫隙, 要推開的距離, 要移動的 unit, 另一邊的 key, 縫隙位置)；都夠寬回傳 None。"""
        todo = [(horiz, coord, lo, hi, lane_gap(n), None) for horiz, coord, lo, hi, n in sorted(lanes, key=lambda c: -c[4])]
        # 直接連線、面對面的兩個東西：間距至少 DIRECT_GAP
        by_key = {u[0]: u for u in units}
        for s_, d_ in self.links.values():
            ka = ("g", s_[1]) if isinstance(s_, tuple) else ("n", s_)
            kc = ("g", d_[1]) if isinstance(d_, tuple) else ("n", d_)
            if ka not in by_key or kc not in by_key:
                continue
            ra, rc = by_key[ka][1], by_key[kc][1]
            if ra.top() < rc.bottom() and rc.top() < ra.bottom():
                left, right = (ra, rc) if ra.right() <= rc.left() else (rc, ra)
                if left.right() <= right.left():
                    todo.append((False, (left.right() + right.left()) / 2, max(ra.top(), rc.top()),
                                 min(ra.bottom(), rc.bottom()), DIRECT_GAP, (ka, kc)))
            elif ra.left() < rc.right() and rc.left() < ra.right():
                top, bot = (ra, rc) if ra.bottom() <= rc.top() else (rc, ra)
                if top.bottom() <= bot.top():
                    todo.append((True, (top.bottom() + bot.top()) / 2, max(ra.left(), rc.left()),
                                 min(ra.right(), rc.right()), DIRECT_GAP, (ka, kc)))
        for horiz, coord, lo, hi, need, pair in todo:
            if horiz:
                near = [u for u in units if u[1].left() < hi and u[1].right() > lo]
                before = [u for u in near if u[1].bottom() <= coord]
                after = [u for u in near if u[1].top() >= coord]
                if not before or not after:
                    continue
                a = max(before, key=lambda u: u[1].bottom())
                c = min(after, key=lambda u: u[1].top())
                lack = need - (c[1].top() - a[1].bottom())
                if pair is not None and {a[0], c[0]} != set(pair):
                    continue
            else:
                near = [u for u in units if u[1].top() < hi and u[1].bottom() > lo]
                before = [u for u in near if u[1].right() <= coord]
                after = [u for u in near if u[1].left() >= coord]
                if not before or not after:
                    continue
                a = max(before, key=lambda u: u[1].right())
                c = min(after, key=lambda u: u[1].left())
                lack = need - (c[1].left() - a[1].right())
                if pair is not None and {a[0], c[0]} != set(pair):
                    continue
            if lack <= 0.5:
                continue
            if self.snap_grid:
                lack = math.ceil(lack / DOT_SPACING - 1e-6) * DOT_SPACING
            if c[2]:
                key, d = c, lack
            elif a[2]:
                key, d = a, -lack
            else:
                continue
            return horiz, d, key, (a[0] if key is c else c[0]), coord
        return None

    def snap_active(self) -> bool:
        """拖曳時是否吸附格點：開啟「吸附格點」且沒有按住 Alt。"""
        return self.snap_grid and not (QApplication.keyboardModifiers() & Qt.KeyboardModifier.AltModifier)

    def set_snap_grid(self, on: bool) -> None:
        self.snap_grid = bool(on)
        self.storage.set_setting("snap_grid", self.snap_grid)
        self.message.emit("拖曳時會吸附格點（按住 Alt 可自由移動）" if on else "已關閉吸附格點")

    def settle(self, first=(), last=(), members=None, group_rects=None, note_pos=None) -> None:
        """讓群組與（不在群組內的）便利貼互不重疊。
        first：先放、位置不動；其他依位置由上到下放；last：最後放（例如剛拖放的）。"""
        self._finish_anim()
        members = {k: set(v) for k, v in (members or {}).items()}
        group_rects = dict(group_rects or {})
        note_pos = dict(note_pos or {})
        claimed = set().union(*members.values()) if members else set()
        for gid, g in self.groups.items():
            if gid not in members:
                members[gid] = {w.note.id for w in self.group_members(g)} - claimed
        owned = set().union(*members.values()) if members else set()
        free = [i for i in self.notes if i not in owned and not self._is_collapsed_hidden(i)]
        kids = {gid: [c.group.id for c in self.children_of(g)] for gid, g in self.groups.items()}

        def norm(key):          # 子群組不單獨避讓：換成它的上層群組
            if key[0] == "g" and key[1] in self.groups:
                return ("g", self.top_of(self.groups[key[1]]).group.id)
            return key

        first = [norm(k) for k in first]
        last = [norm(k) for k in last]

        def full(gid):
            return QRectF(group_rects.get(gid, self.groups[gid].full_rect()))

        def rect_of(key):
            kind, i = key
            if kind == "g":
                g = self.groups[i]
                r = full(i)
                if g.collapsed:
                    return QRectF(r.x(), r.y(), min(r.width(), g.visual_width()), g.visual_height())
                return r
            w = self.notes[i]
            x, y = note_pos.get(i, (w.note.x, w.note.y))
            return QRectF(x, y, w.note.width, w.logical_h)

        def shift(key, dx, dy):
            kind, i = key
            if kind == "n":
                ids = {i}
            else:
                ids = set(members.get(i, ()))
                if self.groups[i].collapsed:
                    ids |= self._collapsed_hidden.get(i, set())
                group_rects[i] = full(i).translated(dx, dy)
                for c in kids.get(i, ()):          # 子群組與裡面的便利貼一起移動
                    group_rects[c] = full(c).translated(dx, dy)
                    ids |= set(members.get(c, ())) | self._collapsed_hidden.get(c, set())
            for m in ids:
                w = self.notes.get(m)
                if w is not None:
                    x, y = note_pos.get(m, (w.note.x, w.note.y))
                    note_pos[m] = (x + dx, y + dy)

        units = [("g", gid) for gid, g in self.groups.items() if self.parent_of(g) is None] + [("n", i) for i in free]
        exists = set(units)
        pinned = [("n", i) for i in free if self.notes[i].note.pinned]
        pinned_set = set(pinned)
        head = pinned + [k for k in dict.fromkeys(first) if k in exists and k not in pinned_set]
        tail = [k for k in dict.fromkeys(last) if k in exists and k not in head]
        fixed = set(head) | set(tail)
        middle = sorted((k for k in units if k not in fixed),
                        key=lambda k: (rect_of(k).y(), rect_of(k).x()))
        placed: list[QRectF] = []
        for k in head + middle + tail:
            r = rect_of(k)
            if k in pinned_set:          # 釘選：固定不動，其他東西讓開
                placed.append(r)
                continue
            inner = r.adjusted(1, 1, -1, -1)
            if any(inner.intersects(p) for p in placed):
                spot = self._free_spot(r, placed, self.snap_grid)
                shift(k, spot.x() - r.x(), spot.y() - r.y())
                r = rect_of(k)
            placed.append(r)
        self._apply_plan(note_pos, group_rects)

    def _apply_plan(self, note_pos: dict, group_rects: dict, persist: bool = True) -> None:
        notes = {}
        for i, (x, y) in note_pos.items():
            w = self.notes.get(i)
            if w is not None and (abs(w.note.x - x) > 0.5 or abs(w.note.y - y) > 0.5):
                notes[i] = ((w.note.x, w.note.y), (x, y))
        groups = {}
        for gid, r in group_rects.items():
            g = self.groups.get(gid)
            if g is None:
                continue
            cur = g.full_rect()
            if any(abs(a - b) > 0.5 for a, b in ((cur.x(), r.x()), (cur.y(), r.y()),
                                                  (cur.width(), r.width()), (cur.height(), r.height()))):
                groups[gid] = (cur, QRectF(r))
        if persist:
            if notes:
                self.storage.update_positions([(i, *b) for i, (_, b) in notes.items()])
            for gid, (_, r) in groups.items():
                self.storage.update_group(gid, x=r.x(), y=r.y(), width=r.width(), height=r.height())
        if not notes and not groups:
            if persist:
                self.refresh_group_counts()
                self.update_extent()
            return
        self._anim_plan = (notes, groups)
        self._anim.stop()
        self._anim.start()

    def _on_plan_anim(self, t) -> None:
        if self._anim_plan is None:
            return
        t = float(t)
        notes, groups = self._anim_plan
        for i, ((x0, y0), (x1, y1)) in notes.items():
            w = self.notes.get(i)
            if w is not None:
                w.note.x = x0 + (x1 - x0) * t
                w.note.y = y0 + (y1 - y0) * t
                w.apply_position()
        for gid, (a, b) in groups.items():
            g = self.groups.get(gid)
            if g is not None:
                gr = g.group
                gr.x = a.x() + (b.x() - a.x()) * t
                gr.y = a.y() + (b.y() - a.y()) * t
                gr.width = a.width() + (b.width() - a.width()) * t
                gr.height = a.height() + (b.height() - a.height()) * t
                g.apply_geometry()
                g.update()

    def _finish_anim(self) -> None:
        """立即完成進行中的排列動畫（資料庫早已是最終值）。"""
        if self._anim_plan is None:
            return
        self._anim.stop()
        self._on_plan_anim(1.0)
        self._anim_plan = None
        self.refresh_group_counts()
        self.update_extent()

    def _next_group_name(self) -> str:
        names = {g.group.name for g in self.groups.values()}
        n = 1
        while f"群組 {n}" in names:
            n += 1
        return f"群組 {n}"

    # ================================================================== 群組
    # ---------------------------------------------------------------- 子群組（只有一層）
    def parent_of(self, g: GroupWidget) -> GroupWidget | None:
        pid = g.group.parent_id
        p = self.groups.get(pid) if pid is not None else None
        return p if p is not g else None

    def top_of(self, g: GroupWidget) -> GroupWidget:
        return self.parent_of(g) or g

    def children_of(self, g: GroupWidget) -> list[GroupWidget]:
        gid = g.group.id
        if g.group.parent_id is not None and g.group.parent_id in self.groups:
            return []                      # 子群組底下不再有子群組
        return sorted((c for c in self.groups.values() if c.group.parent_id == gid and c is not g),
                      key=lambda c: (c.group.x, c.group.y, c.group.id))

    def _group_hidden(self, g: GroupWidget) -> bool:
        """上層群組收合時，子群組整個藏起來。"""
        p = self.parent_of(g)
        return p is not None and p.collapsed

    def _sync_group_visibility(self) -> None:
        for g in self.groups.values():
            g.setVisible(not self._group_hidden(g))

    def all_members(self, g: GroupWidget) -> list[NoteWidget]:
        """群組裡全部的便利貼（含子群組裡的、收合藏起來的）。"""
        ids = {w.note.id for w in self.group_members(g)}
        if g.collapsed:
            ids |= self._collapsed_hidden.get(g.group.id, set())
        for c in self.children_of(g):
            ids |= {w.note.id for w in self.group_members(c)} | self._collapsed_hidden.get(c.group.id, set())
        return [self.notes[i] for i in ids if i in self.notes]

    # ================================================================== 群組
    def _group_at(self, point: QPointF, rects: dict | None = None) -> GroupWidget | None:
        """點所在的群組；子群組優先於上層群組。rects：{群組 id: 範圍}，用來取代目前的範圍
        （拖曳中群組框為了預覽而長大，判斷時用原本的大小，免得框追著游標一直長大）。"""
        if rects:
            hits = [g for g in self.groups.values() if not self._group_hidden(g)
                    and (rects[g.group.id] if g.group.id in rects and not g.collapsed
                         else g.logical_rect()).contains(point)]
        else:
            hits = [g for g in self.groups.values() if g.logical_rect().contains(point) and not self._group_hidden(g)]
        return max(hits, key=lambda g: (self.parent_of(g) is not None, g.group.z, g.group.id)) if hits else None

    def _owner_full(self, point: QPointF) -> GroupWidget | None:
        """依展開時的完整範圍判斷點屬於哪個群組（收合時用）。"""
        hits = [g for g in self.groups.values() if g.full_rect().contains(point)]
        return max(hits, key=lambda g: (self.parent_of(g) is not None, g.group.z, g.group.id)) if hits else None

    def _members_map(self) -> dict:
        """一次算出每個展開群組直接放在裡面的便利貼（和 group_members 相同的判斷，但只掃一次）：{群組 id: [便利貼]}。"""
        out: dict = {}
        if not self.groups:
            return out
        # 群組範圍只算一次；依 _group_at 的優先順序（子群組、z 較大者優先）排好，找第一個包含的
        gs = sorted(((g, g.logical_rect()) for g in self.groups.values() if not self._group_hidden(g)),
                    key=lambda t: (self.parent_of(t[0]) is not None, t[0].group.z, t[0].group.id), reverse=True)
        for w in self.notes.values():
            if self._is_collapsed_hidden(w.note.id):
                continue
            c = w.logical_rect().center()
            g = next((g for g, r in gs if r.contains(c)), None)
            if g is not None and not g.collapsed:
                out.setdefault(g.group.id, []).append(w)
        return out

    def _members_overlap(self, g: GroupWidget) -> bool:
        rs = [w.logical_rect().adjusted(1, 1, -1, -1) for w in self.group_members(g)]
        return any(rs[i].intersects(rs[j]) for i in range(len(rs)) for j in range(i + 1, len(rs)))

    def group_members(self, g: GroupWidget) -> list[NoteWidget]:
        """直接放在群組裡（不在子群組裡）的便利貼：中心點落在群組內、且最上層群組就是它。
        收合時為隱藏中的便利貼（上層群組收合時扣掉子群組範圍內的）。"""
        if g.collapsed:
            ids = self._collapsed_hidden.get(g.group.id, ())
            kids = [c.full_rect() for c in self.children_of(g)]
            return [self.notes[i] for i in ids if i in self.notes
                    and not any(k.contains(self.notes[i].logical_rect().center()) for k in kids)]
        if self._group_hidden(g):
            return []
        r = g.logical_rect()
        out = []
        for w in self.notes.values():          # 先用自己的範圍篩，只有落在裡面的才判斷是不是被子群組蓋住
            c = w.logical_rect().center()
            if r.contains(c) and not self._is_collapsed_hidden(w.note.id) and self._group_at(c) is g:
                out.append(w)
        return out

    def refresh_group_counts(self) -> None:
        members = self._members_map()
        counts = {gid: len(members.get(gid, ())) for gid in self.groups}
        for gid, ids in self._collapsed_hidden.items():
            if gid in counts:
                counts[gid] = len([i for i in ids if i in self.notes])
        for gid, g in self.groups.items():
            g.set_count(counts[gid])

    # ---------------------------------------------------------------- 收合
    def _hide_all_collapsed(self) -> None:
        """載入或復原後：先處理收合的子群組，再處理收合的上層群組。"""
        self._collapsed_hidden.clear()
        for g in sorted(self.groups.values(), key=lambda g: self.parent_of(g) is None):
            if g.collapsed:
                self._hide_collapsed_members(g)
        self._sync_group_visibility()

    def _forget_hidden(self, ids) -> None:
        """便利貼離開佈告欄（移走、封存、刪除）：從收合群組的記錄裡拿掉。"""
        ids = set(ids)
        for gid, hidden in self._collapsed_hidden.items():
            if hidden & ids:
                hidden -= ids
                self._save_hidden(gid)

    def _save_hidden(self, gid: int) -> None:
        """收合群組藏起來的便利貼記在資料檔裡（展開前其他便利貼可能移進它原本的範圍，不能只靠位置判斷）。"""
        g = self.groups.get(gid)
        ids = ",".join(str(i) for i in sorted(self._collapsed_hidden.get(gid, ()))) if g and g.collapsed else ""
        if g is not None:
            g.group.hidden_ids = ids
        self.storage.update_group(gid, hidden_ids=ids)

    def _hide_collapsed_members(self, g: GroupWidget) -> None:
        """找出收合群組的成員並隱藏（載入或復原時使用）：優先用資料檔記下的；
        舊資料沒有記錄時依完整範圍判斷。上層群組收合時也包含子群組裡的便利貼。"""
        stored = [int(x) for x in (g.group.hidden_ids or "").split(",") if x.strip().isdigit()]
        ids = set()
        for c in self.children_of(g):
            ids |= self._collapsed_hidden.get(c.group.id, set())
        if stored:
            ids |= {i for i in stored if i in self.notes}
        else:
            full = g.full_rect()
            for w in self.notes.values():
                c = w.logical_rect().center()
                if not full.contains(c) or self._is_collapsed_hidden(w.note.id):
                    continue
                o = self._owner_full(c)
                if o is g or (o is not None and self.parent_of(o) is g):
                    ids.add(w.note.id)
        self._collapsed_hidden[g.group.id] = ids
        if not stored:
            self._save_hidden(g.group.id)
        for i in ids:
            self.notes[i].hide()
        self.set_selection(self.selection - ids)

    def _release_collapsed(self, gid: int) -> None:
        """把因收合而隱藏的便利貼重新顯示。"""
        if gid in self.groups and self.groups[gid].group.hidden_ids:
            self.groups[gid].group.hidden_ids = ""
            self.storage.update_group(gid, hidden_ids="")
        for i in self._collapsed_hidden.pop(gid, set()):
            w = self.notes.get(i)
            if w is not None:
                self._apply_visibility(w)

    def toggle_group(self, g: GroupWidget) -> None:
        if g.collapsed:
            self.expand_group(g)
        else:
            self.collapse_group(g)

    def collapse_group(self, g: GroupWidget) -> None:
        if g.collapsed:
            return
        self._finish_anim()
        members = self.all_members(g)          # 上層群組收合時，子群組裡的也一起藏
        g.group.collapsed = 1
        self.storage.update_group(g.group.id, collapsed=1)
        ids = {w.note.id for w in members}
        self._collapsed_hidden[g.group.id] = ids
        self._save_hidden(g.group.id)
        for w in members:
            w.hide()
        self.set_selection(self.selection - ids)
        self._sync_group_visibility()
        g.apply_geometry()
        g.update()
        parent = self.parent_of(g)
        if parent is not None and not parent.collapsed:
            self.relayout_groups([parent])     # 子群組變矮：上層群組重新排
        self.refresh_group_counts()
        self.update_extent()

    def expand_group(self, g: GroupWidget) -> None:
        if not g.collapsed:
            return
        self._finish_anim()
        gid = g.group.id
        hidden = set(self._collapsed_hidden.get(gid, ()))
        parent = self.parent_of(g)
        kids = self.children_of(g)
        # 展開前先決定成員：收合期間別的便利貼可能已經移進這個群組原本的範圍，不能展開後才用位置判斷
        # 其他展開中的群組也先記下成員：展開後若蓋到別的群組，被蓋住的便利貼仍屬於原本的群組，讓開時一起帶走
        members = {oid: {w.note.id for w in ws} for oid, ws in self._members_map().items()}
        for c in kids:
            cid = c.group.id
            if c.collapsed:
                members[cid] = set(self._collapsed_hidden.get(cid, ()))
            else:
                r = c.full_rect()
                members[cid] = {i for i in hidden if i in self.notes
                                and r.contains(self.notes[i].logical_rect().center())}
        members[gid] = hidden - set().union(*(members[c.group.id] for c in kids)) if kids else hidden
        g.group.collapsed = 0
        self.storage.update_group(gid, collapsed=0)
        g.apply_geometry()
        self._release_collapsed(gid)
        self._sync_group_visibility()
        self._restack()
        g.update()
        if parent is not None or kids:
            self.relayout_groups([g], members=members)   # 子群組大小改變／有子群組：整個群組重新排
        else:
            self.settle(first=[("g", gid)], members=members)

    def _add_to_collapsed(self, g: GroupWidget, ws: list[NoteWidget]) -> None:
        """便利貼拖到收合群組的標題列上：放進群組並隱藏。"""
        all_ids = {w.note.id for w in ws}
        full = g.full_rect()
        bottom = max([self.notes[i].logical_rect().bottom()
                      for i in self._collapsed_hidden.get(g.group.id, ()) if i in self.notes]
                     + [c.full_rect().bottom() for c in self.children_of(g)],
                     default=full.top() + GROUP_HEADER - ARRANGE_GAP)
        x = full.left() + GROUP_PAD
        y = bottom + ARRANGE_GAP
        for w in ws:
            w.set_dragging(False)
            w.note.x, w.note.y = x, y
            w.apply_geometry()
            y += w.logical_h + ARRANGE_GAP
        g.group.height = max(g.group.height, y - full.top() - ARRANGE_GAP + GROUP_PAD)
        g.group.width = max(g.group.width, max(w.note.width for w in ws) + 2 * GROUP_PAD)
        self.storage.update_group(g.group.id, height=g.group.height, width=g.group.width)
        self.storage.update_positions([(i, self.notes[i].note.x, self.notes[i].note.y) for i in all_ids])
        ids = all_ids
        self._collapsed_hidden.setdefault(g.group.id, set()).update(ids)
        self._save_hidden(g.group.id)
        for w in ws:
            w.hide()
        self.set_selection(self.selection - ids)
        g.apply_geometry()
        self.refresh_group_counts()
        self.update_extent()
        self.message.emit(f"已放進群組「{g.group.name}」")

    def group_press(self, g: GroupWidget, e, area: str) -> None:
        self._finish_anim()
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self.set_selection(set())
        self.select_group(g.group.id)
        header = area == "header"
        members = self.all_members(g) if header else []
        kids = self.children_of(g) if header else []
        self._gdrag = {
            "widget": g,
            "mode": "move" if header else "resize",
            "start": QPointF(self.mapFromGlobal(e.globalPosition())),
            "rect": (g.group.x, g.group.y, g.group.width, g.group.height),
            "items": {w.note.id: (w.note.x, w.note.y) for w in members},
            "kids": {c.group.id: (c.group.x, c.group.y) for c in kids},
            "moved": False,
            "all_members": {gid: {w.note.id for w in self.group_members(o)}
                            for gid, o in self.groups.items()} if header else {},
            "nest": None,
            "inside_parent": True,
            "snapshot": self._snapshot() if header else None,
        }
        if header:     # 拖曳中的群組框（與它的子群組）顯示在其他群組上方
            fam = {g} | set(kids)
            for o in self.groups.values():
                if o not in fam:
                    o.lower()

    def _group_drop_target(self, g: GroupWidget, p: QPointF, orig: dict | None = None):
        """拖曳群組到 p：回傳要放進去成為子群組的群組（沒有則 None）。
        orig：{群組 id: 範圍}，預覽中長大的群組用原本的範圍判斷。"""
        fam = {g.group.id} | {c.group.id for c in self.children_of(g)}
        orig = orig or {}
        hits = [o for o in self.groups.values()
                if o.group.id not in fam and not self._group_hidden(o)
                and (orig[o.group.id] if o.group.id in orig else o.logical_rect()).contains(p)]
        if not hits:
            return None
        o = max(hits, key=lambda o: (self.parent_of(o) is not None, o.group.z, o.group.id))
        t = self.top_of(o)
        parent = self.parent_of(g)
        if t is parent:
            return None                        # 在自己的上層群組裡移動：調整位置
        if parent is None and o is t and p.y() <= t.group.y + GROUP_HEADER:
            return None                        # 拖到另一個群組的標題列：只是移動（重疊時讓開）
        if self.children_of(g) or t.collapsed:
            return None                        # 只有一層：有子群組的群組不能再放進別的群組
        return t

    def group_drag_move(self, g: GroupWidget, e) -> None:
        d = self._gdrag
        if not d or d["widget"] is not g:
            return
        cur = QPointF(self.mapFromGlobal(e.globalPosition()))
        delta = cur - d["start"]
        if not d["moved"] and delta.manhattanLength() < QApplication.startDragDistance():
            return
        d["moved"] = True
        if d["mode"] == "move":
            g.set_lifted(True, d["items"], d["kids"])      # 整組微微放大（拿起來），和拖曳便利貼一致
        dx = delta.x() / self.zoom
        dy = delta.y() / self.zoom
        x0, y0, w0, h0 = d["rect"]
        snap = self.snap_active()
        if d["mode"] == "resize":
            if snap:                                   # 右下角對齊格點
                dx, dy = snap_value(x0 + w0 + dx) - x0 - w0, snap_value(y0 + h0 + dy) - y0 - h0
            g.group.width = max(GROUP_MIN_W, w0 + dx)
            g.group.height = max(GROUP_MIN_H, h0 + dy)
            g.apply_geometry()
        else:
            if snap:                                   # 群組框左上角對齊格點
                dx, dy = snap_value(x0 + dx) - x0, snap_value(y0 + dy) - y0
            dx = max(dx, -min([x0] + [x for x, _ in d["items"].values()] + [x for x, _ in d["kids"].values()]))
            dy = max(dy, -min([y0] + [y for _, y in d["items"].values()] + [y for _, y in d["kids"].values()]))
            g.group.x, g.group.y = x0 + dx, y0 + dy
            g.apply_geometry()
            for cid, (cx, cy) in d["kids"].items():
                c = self.groups.get(cid)
                if c is not None:
                    c.group.x, c.group.y = cx + dx, cy + dy
                    c.apply_geometry()
            for i, (nx, ny) in d["items"].items():
                nw = self.notes.get(i)
                if nw is not None:
                    nw.note.x, nw.note.y = nx + dx, ny + dy
                    nw.apply_position()
            p = self.to_logical(cur)
            parent = self.parent_of(g)
            d["inside_parent"] = parent is not None and parent.logical_rect().contains(p)
            orig = {}
            for _pos, rs in d.get("nest_orig", {}).values():
                orig.update(rs)
            nest = self._group_drop_target(g, p, orig)
            old = d["nest"]
            if nest is not old:
                if old is not None:
                    old.set_highlight(False)
                if nest is not None:
                    nest.set_highlight(True)
            d["nest"] = nest
            self._preview_nest(g, d, nest)
            if nest is not None:
                hint = f"放開以放進「{nest.group.name}」成為子群組"
            elif parent is not None and not d["inside_parent"]:
                hint = f"放開以移出「{parent.group.name}」"
            else:
                hint = None
            self._show_merge_hint(cur if hint else None, text=hint)
        self.update_extent(grow_only=True)
        self.edge_scroll(e.globalPosition(),
                         lambda gp, d=d: self._gdrag is d and self.group_drag_move(g, _PosEvent(gp, self)) is None)

    def group_release(self, g: GroupWidget, e) -> None:
        self.stop_edge_scroll()
        g.set_lifted(False)
        d, self._gdrag = self._gdrag, None
        if self.links:
            self.link_layer.kick_gaps()
        self._lower_groups()
        if d:
            if d.get("nest") is not None:
                d["nest"].set_highlight(False)
            self._show_merge_hint(None)
        if not d or not d["moved"]:
            return
        nest = d.get("nest")
        if nest is None or nest.group.id not in self.groups or nest.group.id != d.get("nest_prev"):
            self._restore_nest_preview(d)
        gr = g.group
        self.storage.update_group(gr.id, x=gr.x, y=gr.y, width=gr.width, height=gr.height)
        for cid in d.get("kids", ()):
            c = self.groups.get(cid)
            if c is not None:
                self.storage.update_group(cid, x=c.group.x, y=c.group.y)
        if d["items"]:
            self.storage.update_positions(
                [(i, self.notes[i].note.x, self.notes[i].note.y) for i in d["items"] if i in self.notes])
        if d["mode"] == "resize":
            if not g.collapsed:
                self.relayout_groups([g])          # 依新的寬度重新分欄
            return
        members = {k: set(v) for k, v in d["all_members"].items()}
        parent = self.parent_of(g)
        if nest is not None and nest.group.id in self.groups:
            orig = d.get("nest_orig", {}).get(nest.group.id)
            if orig is not None:            # 預覽已經把東西移到位：先存檔（之後的重新排列只存有再變動的）
                self._finish_anim()
                self.storage.update_positions([(i, self.notes[i].note.x, self.notes[i].note.y)
                                               for i in orig[0] if i in self.notes])
                for oid in orig[1]:
                    o = self.groups.get(oid)
                    if o is not None:
                        self.storage.update_group(oid, x=o.group.x, y=o.group.y,
                                                  width=o.group.width, height=o.group.height)
            self._set_parent(g, nest, members, d["snapshot"],
                             f"已把「{gr.name or '群組'}」放進「{nest.group.name or '群組'}」",
                             bases=orig[1] if orig else None)
        elif parent is not None and not d["inside_parent"]:
            self._set_parent(g, None, members, d["snapshot"],
                             f"已把「{gr.name or '群組'}」移出「{parent.group.name or '群組'}」")
        elif parent is not None:
            # 在上層群組裡移動：依放開的位置重新排
            self.relayout_groups([parent], dropped={("g", gr.id)}, members=members)
        else:
            self.settle(last=[("g", gr.id)], members=members)

    def _preview_nest(self, g: GroupWidget, d: dict, nest: GroupWidget | None) -> None:
        """拖曳群組到另一個群組上：目標群組即時放大、讓出位置給它（只改畫面，放開時才存檔）。"""
        if nest is None or nest.collapsed or nest.group.id not in self.groups:
            self._restore_nest_preview(d)
            return
        tid, gid = nest.group.id, g.group.id
        if d.get("nest_prev") not in (None, tid):
            self._restore_nest_preview(d)
        fam = [nest] + self.children_of(nest)
        origs = d.setdefault("nest_orig", {})
        if tid not in origs:
            self._finish_anim()
            ids = set()
            for o in fam:
                ids |= set(d["all_members"].get(o.group.id, ()))
            origs[tid] = ({i: (self.notes[i].note.x, self.notes[i].note.y) for i in ids if i in self.notes},
                          {o.group.id: o.full_rect() for o in fam})
        bases = origs[tid][1]
        mem = {o.group.id: set(d["all_members"].get(o.group.id, ())) for o in fam}
        ws = [self.notes[i] for i in mem[tid] if i in self.notes]
        rect, pos = self._plan_group_layout(nest, ws, None, {("g", gid)}, bases[tid],
                                            child_members=mem, bases=bases, extra={gid: g.full_rect()})
        notes, subs = self._split_plan(pos)
        subs.pop(gid, None)
        subs[tid] = rect
        sig = (tid, tuple(sorted((i, round(x), round(y)) for i, (x, y) in notes.items())),
               tuple(sorted((k, round(r.x()), round(r.y()), round(r.width()), round(r.height()))
                            for k, r in subs.items())))
        d["nest_prev"] = tid
        if sig == d.get("nest_sig"):
            return
        d["nest_sig"] = sig
        self._finish_anim()
        self._apply_plan(notes, subs, persist=False)

    def _restore_nest_preview(self, d: dict) -> None:
        """拖離預覽的目標群組：它與裡面的東西回到原位。"""
        tid = d.pop("nest_prev", None)
        d.pop("nest_sig", None)
        if tid is None:
            return
        orig = d.get("nest_orig", {}).pop(tid, None)
        if orig is not None:
            self._finish_anim()
            self._apply_plan(orig[0], orig[1], persist=False)

    def _set_parent(self, g: GroupWidget, parent: GroupWidget | None, members: dict, snapshot: dict | None,
                    text: str, bases: dict | None = None) -> None:
        """把群組放進 parent 成為子群組（parent 為 None：移出成為一般群組），重新排列並可復原。"""
        old = self.parent_of(g)
        gid = g.group.id
        if snapshot is None:
            snapshot = self._snapshot()
        g.group.parent_id = parent.group.id if parent is not None else None
        self.storage.update_group(gid, parent_id=g.group.parent_id)
        self._lower_groups()
        gs = [o for o in (parent, old) if o is not None and not o.collapsed]
        if gs:
            self.relayout_groups(gs, dropped={("g", gid)}, members=members,
                                 last=[("g", gid)] if parent is None else (), bases=bases)
        else:
            self.settle(last=[("g", gid)], members=members)
        self._undo.append({"kind": "arrange", "snapshot": snapshot, "created": [],
                           "text": "已復原群組的位置"})
        self.refresh_group_counts()
        self.undoable.emit(text)

    def new_group(self) -> None:
        """有選取便利貼時，建立剛好框住它們的群組（都在同一個群組裡時建立子群組）；否則在畫面中央建立空群組。"""
        sel = [self.notes[i] for i in self.selection if i in self.notes]
        if sel:
            owners = {self._group_at(w.logical_rect().center()) for w in sel}
            if len(owners) == 1 and (t := next(iter(owners))) is not None:
                if self.parent_of(t) is not None:
                    self.message.emit("子群組裡不能再建立子群組")
                    return
                self.new_subgroup(t, sel)
                return
            rects = [w.logical_rect() for w in sel]
            left = min(r.left() for r in rects) - GROUP_PAD
            top = min(r.top() for r in rects) - GROUP_HEADER - GROUP_PAD / 2
            right = max(r.right() for r in rects) + GROUP_PAD
            bottom = max(r.bottom() for r in rects) + GROUP_PAD
            if left < 0 or top < 0:   # 太靠近左上角時，連同便利貼一起往右下移
                sx, sy = max(0.0, -left), max(0.0, -top)
                for w in sel:
                    w.note.x += sx
                    w.note.y += sy
                    w.apply_geometry()
                self.storage.update_positions([(w.note.id, w.note.x, w.note.y) for w in sel])
                left, top, right, bottom = left + sx, top + sy, right + sx, bottom + sy
            rect = (left, top, max(GROUP_MIN_W, right - left), max(GROUP_MIN_H, bottom - top))
        else:
            c = self.view.visible_logical_center()
            rect = (max(0.0, c.x() - 260), max(0.0, c.y() - 180), 520.0, 360.0)
        dlg = GroupEditor(self.window(), self._next_group_name(), "yellow", new=True)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        name, color = dlg.result_values()
        g = self._create_group(name, color, *rect)
        self.select_group(g.group.id)
        self._undo.append({"kind": "create_group", "groups": [g.group.id]})
        self.settle(first=[("g", g.group.id)])

    def new_subgroup(self, t: GroupWidget, ws: list[NoteWidget] | None = None,
                     pos: QPointF | None = None) -> GroupWidget | None:
        """在群組 t 裡建立子群組：ws 是要放進去的便利貼（都直接在 t 裡）；沒有時放在 pos 附近的空子群組。"""
        if self.parent_of(t) is not None:
            self.message.emit("子群組裡不能再建立子群組")
            return None
        dlg = GroupEditor(self.window(), self._next_group_name(), t.group.color, new=True)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        name, color = dlg.result_values()
        self.expand_group(t)
        self._finish_anim()
        snapshot = self._snapshot()
        members = {o.group.id: {w.note.id for w in self.group_members(o)} for o in [t] + self.children_of(t)}
        ws = [w for w in (ws or []) if w.note.id in members[t.group.id]]
        if ws:
            rects = [w.logical_rect() for w in ws]
            left = min(r.left() for r in rects) - GROUP_PAD
            top = min(r.top() for r in rects) - GROUP_HEADER - GROUP_PAD / 2
            width = max(r.right() for r in rects) + GROUP_PAD - left
            height = max(r.bottom() for r in rects) + GROUP_PAD - top
            dropped = ()
        else:
            p = pos if pos is not None else t.full_rect().center()
            width, height = GROUP_MIN_W, GROUP_MIN_H
            left, top = p.x() - width / 2, p.y() - GROUP_HEADER / 2
            dropped = None
        group = self.storage.add_group(name=name, color=color, x=max(0.0, left), y=max(0.0, top),
                                       width=max(GROUP_MIN_W, width), height=max(GROUP_MIN_H, height),
                                       parent_id=t.group.id)
        c = self._make_group(group)
        self._lower_groups()
        ids = {w.note.id for w in ws}
        members[t.group.id] -= ids
        members[group.id] = ids
        self.relayout_groups([t], dropped={("g", group.id)} if dropped is None else (), members=members)
        self._undo.append({"kind": "arrange", "snapshot": snapshot, "created": [group.id],
                           "text": "已復原：移除新增的子群組"})
        self.set_selection(set())
        self.select_group(group.id)
        self.undoable.emit(f"已在「{t.group.name or '群組'}」裡建立子群組「{name}」")
        return c

    def move_out_of_parent(self, g: GroupWidget) -> None:
        """子群組移出上層群組，放在上層群組右邊成為一般群組。"""
        parent = self.parent_of(g)
        if parent is None:
            return
        self._finish_anim()
        members = {gid: {w.note.id for w in self.group_members(o)} for gid, o in self.groups.items()}
        snapshot = self._snapshot()
        mine = set(members.get(g.group.id, set())) | self._collapsed_hidden.get(g.group.id, set())
        dx = parent.group.x + parent.group.width + ARRANGE_GAP * 2 - g.group.x
        g.group.x += dx
        g.apply_geometry()
        for i in mine:
            w = self.notes.get(i)
            if w is not None:
                w.note.x += dx
                w.apply_position()
        self.storage.update_group(g.group.id, x=g.group.x)
        self.storage.update_positions([(i, self.notes[i].note.x, self.notes[i].note.y) for i in mine
                                       if i in self.notes])
        self._set_parent(g, None, members, snapshot,
                         f"已把「{g.group.name or '群組'}」移出「{parent.group.name or '群組'}」")

    def _create_group(self, name, color, x, y, w, h, kind="custom") -> GroupWidget:
        group = self.storage.add_group(name=name, color=color, x=x, y=y, width=w, height=h, kind=kind)
        g = self._make_group(group)
        self._lower_groups()
        return g

    def edit_group(self, g: GroupWidget) -> None:
        dlg = GroupEditor(self.window(), g.group.name, g.group.color, new=False)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        name, color = dlg.result_values()
        g.group.name, g.group.color = name, color
        self.storage.update_group(g.group.id, name=name, color=color)
        self._after_rename(g)

    def rename_group(self, g: GroupWidget, name: str) -> None:
        name = name.strip()
        if not name or name == g.group.name:
            return
        g.group.name = name
        self.storage.update_group(g.group.id, name=name)
        self._after_rename(g)

    def _after_rename(self, g: GroupWidget) -> None:
        """改名後：收合的群組寬度跟著標題變，所在的上層群組重新排列。"""
        g.update()
        if not g.collapsed:
            return
        g.apply_geometry()
        parent = self.parent_of(g)
        if parent is not None and not parent.collapsed:
            self.relayout_groups([parent])
        else:
            self.settle(first=[("g", g.group.id)])

    def remove_group(self, g: GroupWidget, with_notes: bool = False) -> None:
        """刪除群組。with_notes：連同裡面的便利貼與子群組；否則便利貼留在原處，子群組變成一般群組。"""
        self._finish_anim()
        snapshot = self._snapshot()
        kids = self.children_of(g)
        parent = self.parent_of(g)
        note_ids = [w.note.id for w in self.all_members(g)] if with_notes else []
        gid = g.group.id
        gids = [gid] + ([c.group.id for c in kids] if with_notes else [])
        reparent = {}
        if not with_notes:
            for c in kids:
                reparent[c.group.id] = gid
                c.group.parent_id = None
                self.storage.update_group(c.group.id, parent_id=None)
        for i in gids:
            self._release_collapsed(i)
        self.storage.set_group_deleted(gids, True)
        for i in gids:
            w = self.groups.pop(i, None)
            if w is not None:
                w.hide()
                w.deleteLater()
        if self.selected_group in gids:
            self.selected_group = None
        if note_ids:
            self._remove_note_widgets(note_ids)
        self._sync_group_visibility()
        self._lower_groups()
        self._undo.append({"kind": "delete", "notes": note_ids, "groups": gids, "reparent": reparent,
                           "snapshot": snapshot})
        if parent is not None and not parent.collapsed:
            self.relayout_groups([parent])
        elif kids and not with_notes:
            self.settle(first=[("g", c.group.id) for c in kids])
        self.refresh_group_counts()
        self.update_extent()
        self._emit_counts()
        name = g.group.name or "未命名群組"
        parts = []
        if with_notes and len(gids) > 1:
            parts.append(f"{len(gids) - 1} 個子群組")
        if note_ids:
            parts.append(f"{len(note_ids)} 張便利貼")
        extra = "與 " + "、".join(parts) if parts else ""
        self.undoable.emit(f"已刪除群組「{name}」{extra}")

    # ---------------------------------------------------------------- 自動整理
    def _snapshot(self) -> dict:
        return {
            "notes": {i: (w.note.x, w.note.y) for i, w in self.notes.items()},
            "group_rects": {i: (g.group.x, g.group.y, g.group.width, g.group.height)
                            for i, g in self.groups.items()},
            "parents": {i: g.group.parent_id for i, g in self.groups.items()},
            "routes": {lid: dict(m) for lid, m in getattr(self, "link_routes", {}).items()},
        }

    def _restore_snapshot(self, snap: dict) -> None:
        """回到快照時的群組範圍、上下層關係與便利貼位置。"""
        for gid, pid in snap.get("parents", {}).items():
            g = self.groups.get(gid)
            if g is not None and g.group.parent_id != pid:
                g.group.parent_id = pid
                self.storage.update_group(gid, parent_id=pid)
        for gid, (x, y, w_, h_) in snap["group_rects"].items():
            g = self.groups.get(gid)
            if g is not None:
                g.group.x, g.group.y, g.group.width, g.group.height = x, y, w_, h_
                g.apply_geometry()
                self.storage.update_group(gid, x=x, y=y, width=w_, height=h_)
        items = []
        for i, (x, y) in snap["notes"].items():
            w = self.notes.get(i)
            if w is not None:
                w.note.x, w.note.y = x, y
                w.apply_geometry()
                items.append((i, x, y))
        self.storage.update_positions(items)
        if "routes" in snap:            # 跟著平移過的自訂路線也回到原位
            for lid in list(self.links):
                want = snap["routes"].get(lid)
                if want != self.link_routes.get(lid):
                    if want is None:
                        self.link_routes.pop(lid, None)
                    else:
                        self.link_routes[lid] = dict(want)
                    self.storage.set_link_route(lid, want)
                    self.link_layer.route_changed(lid)
        self._sync_group_visibility()
        self._lower_groups()

    @staticmethod
    def _masonry(ws: list[NoteWidget], cols: int, col_w: float, gap: float):
        heights = [0.0] * cols
        pos = {}
        for w in ws:
            c = heights.index(min(heights))
            pos[w.note.id] = (c * (col_w + gap), heights[c])
            heights[c] += w.logical_h + gap
        return pos, (max(heights) - gap) if ws else 0.0

    def _layout_into(self, g: GroupWidget, ws: list[NoteWidget], cols: int) -> None:
        """把便利貼以瀑布流排進群組，並調整群組大小。"""
        col_w = max((w.note.width for w in ws), default=240.0)
        pos, height = self._masonry(ws, cols, col_w, ARRANGE_GAP)
        gr = g.group
        gr.width = max(GROUP_MIN_W, GROUP_PAD * 2 + cols * col_w + (cols - 1) * ARRANGE_GAP)
        gr.height = max(GROUP_MIN_H, GROUP_HEADER + GROUP_PAD / 2 + height + GROUP_PAD)
        g.apply_geometry()
        for w in ws:
            px, py = pos[w.note.id]
            w.note.x = gr.x + GROUP_PAD + px
            w.note.y = gr.y + GROUP_HEADER + GROUP_PAD / 2 + py
            w.apply_geometry()

    def _commit_layout(self, snapshot: dict, created: list[int], text: str) -> None:
        self.storage.update_positions([(i, w.note.x, w.note.y) for i, w in self.notes.items()])
        for gid, g in self.groups.items():
            gr = g.group
            self.storage.update_group(gid, x=gr.x, y=gr.y, width=gr.width, height=gr.height)
        self._undo.append({"kind": "arrange", "snapshot": snapshot, "created": created})
        self._lower_groups()
        self.refresh_group_counts()
        self.update_extent()
        self.undoable.emit(text)

    def arrange_group(self, g: GroupWidget) -> None:
        self.expand_group(g)
        ws = sorted(self.group_members(g), key=lambda w: (w.note.y, w.note.x))
        if self.children_of(g):
            # 有子群組：維持便利貼與子群組各欄的順序，只把位置對齊整理
            snapshot = self._snapshot()
            self.relayout_groups([g], grid=True)
            self._finish_anim()
            self._commit_layout(snapshot, [], f"已整理群組「{g.group.name}」")
            return
        if not ws:
            self.message.emit("這個群組裡沒有便利貼")
            return
        snapshot = self._snapshot()
        col_w = max(w.note.width for w in ws)
        cols = max(1, int((g.group.width - 2 * GROUP_PAD + ARRANGE_GAP) // (col_w + ARRANGE_GAP)))
        self._layout_into(g, ws, min(cols, len(ws)))
        self._commit_layout(snapshot, [], f"已整理群組「{g.group.name}」")
        if self.parent_of(g) is not None:
            self.relayout_groups([g])          # 子群組大小改變：上層群組重新排
        else:
            self.settle(first=[("g", g.group.id)])

    # ================================================================== 佈告欄本身的滑鼠事件
    def mousePressEvent(self, e):  # noqa: N802
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        if e.button() == Qt.MouseButton.MiddleButton:
            # 中鍵按住拖動整個版面
            self._pan = {
                "start": e.globalPosition(),
                "h": self.view.horizontalScrollBar().value(),
                "v": self.view.verticalScrollBar().value(),
            }
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            e.accept()
            return
        if e.button() == Qt.MouseButton.LeftButton:
            if self.cancel_link():
                self.message.emit("已取消連線")
                e.accept()
                return
            if self.link_press(e):          # 按在連線上：拖曳調整路線
                e.accept()
                return
            if not (e.modifiers() & Qt.KeyboardModifier.ControlModifier):
                self.clear_selection()
            self.band_press(e)
        e.accept()

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._pan is not None:
            delta = e.globalPosition() - self._pan["start"]
            self.view.horizontalScrollBar().setValue(round(self._pan["h"] - delta.x()))
            self.view.verticalScrollBar().setValue(round(self._pan["v"] - delta.y()))
            e.accept()
            return
        if self._link_drag is not None:
            self.link_drag_move(e)
            e.accept()
            return
        if self.band_move(e):
            e.accept()
            return
        if not e.buttons():
            self.link_hover(e.position())
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):  # noqa: N802
        if self._pan is not None and e.button() == Qt.MouseButton.MiddleButton:
            self._pan = None
            self.unsetCursor()
            e.accept()
            return
        if e.button() == Qt.MouseButton.LeftButton and self.link_release(e):
            e.accept()
            return
        if e.button() == Qt.MouseButton.LeftButton and self.band_release(e):
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def contextMenuEvent(self, e):  # noqa: N802
        if self.links:
            hit = self.link_layer.hit(self.to_logical(e.pos()), self._link_tol())
            if hit is not None:
                self.show_link_menu(hit[0], e.globalPos())
                return
        dim = theme.TEXT_DIM
        menu = theme.dark_menu(self)
        act_paste = menu.addAction(icons.icon("copy", dim), "貼上\tCtrl+V")
        n_clip = len(self.storage.clip_items())
        act_clip = menu.addAction(icons.icon("history", dim), f"剪貼簿歷史（{n_clip}）…\tCtrl+Shift+V")
        menu.addSeparator()
        act_text = menu.addAction(icons.icon("text", dim), "新增文字便利貼\tCtrl+N")
        nm = theme.dark_menu(menu, "新增其他")
        nm.setIcon(icons.icon("plus", dim))
        act_img = nm.addAction(icons.icon("image", dim), "圖片便利貼")
        act_link = nm.addAction(icons.icon("link", dim), "網址便利貼")
        act_file = nm.addAction(icons.icon("file", dim), "檔案便利貼…")
        nm.addSeparator()
        tpl_pos = self.to_logical(e.pos())
        tpl_acts = self._template_menu(nm, QPointF(max(0.0, tpl_pos.x() - 20), max(0.0, tpl_pos.y() - 20)))
        menu.addMenu(nm)
        act_import = menu.addAction(icons.icon("import", dim), "匯入資料…")
        menu.addSeparator()

        # 佈告欄：切換、管理，以及整個佈告欄的動作
        bm = theme.dark_menu(menu, "佈告欄")
        bm.setIcon(icons.icon("layout", dim))
        board_acts = {}
        for bd in self.storage.all_boards():
            a = bm.addAction(bd.name)
            a.setCheckable(True)
            a.setChecked(bd.id == self.storage.board_id)
            board_acts[a] = ("switch", bd.id)
        bm.addSeparator()
        board_acts[bm.addAction("新增佈告欄…")] = ("add", None)
        board_acts[bm.addAction("重新命名目前佈告欄…")] = ("rename", self.storage.board_id)
        if len(self.storage.all_boards()) > 1:
            board_acts[bm.addAction("刪除目前佈告欄…")] = ("delete", self.storage.board_id)
        bm.addSeparator()
        act_board_md = bm.addAction(icons.icon("copy", dim), "整個佈告欄複製成 Markdown")
        act_board_md.setEnabled(bool(self.notes))
        previews = [w for w in self.notes.values() if w.has_preview() and w.note.type != "text"]
        act_all_preview = None
        all_hidden = False
        if previews:
            all_hidden = all(w.preview_hidden() for w in previews)
            act_all_preview = bm.addAction(icons.icon("eye" if all_hidden else "eye-off", dim),
                                           "顯示所有預覽圖" if all_hidden else "收起所有預覽圖")
        menu.addMenu(bm)

        # 外觀：主題、字體大小、小地圖
        look = theme.dark_menu(menu, "外觀")
        look.setIcon(icons.icon("palette", dim))
        theme_acts = {}
        pref = self.storage.get_setting("theme", "dark")
        for key, label in THEME_OPTIONS:
            if key in ("light", "system"):
                look.addSeparator()
            a = look.addAction(label)
            a.setCheckable(True)
            a.setChecked(pref == key)
            theme_acts[a] = key
        look.addSeparator()
        fs = theme.dark_menu(look, "字體大小")
        for scale, label in theme.FONT_SCALES:
            a = fs.addAction(label)
            a.setCheckable(True)
            a.setChecked(abs(theme.FONT_SCALE - scale) < 0.01)
            theme_acts[a] = ("font", scale)
        look.addMenu(fs)
        act_map = look.addAction("顯示小地圖")
        act_map.setCheckable(True)
        act_map.setChecked(self.view.minimap.enabled_by_user)
        act_snap = look.addAction("吸附格點（按住 Alt 可自由移動）")
        act_snap.setCheckable(True)
        act_snap.setChecked(self.snap_grid)
        menu.addMenu(look)
        menu.addSeparator()

        archive_n = len(self.storage.archived_notes()) + len(self.storage.archived_groups())
        act_archive = menu.addAction(icons.icon("archive", dim), f"封存（{archive_n}）…")
        trash_n = len(self.storage.deleted_notes())
        act_trash = menu.addAction(icons.icon("trash", dim), f"垃圾桶（{trash_n}）…")
        bk = theme.dark_menu(menu, "備份")
        bk.setIcon(icons.icon("backup", dim))
        act_backup_now = bk.addAction("立即備份")
        act_backups = bk.addAction("還原備份／開啟資料夾…")
        menu.addMenu(bk)
        act_guide = menu.addAction(icons.icon("help", dim), "使用說明")
        pos = self.to_logical(e.pos())
        chosen = menu.exec(e.globalPos())
        if chosen in board_acts:
            kind, bid = board_acts[chosen]
            win = self.window()
            if kind == "switch":
                self.switch_board(bid)
            elif hasattr(win, f"{kind}_board"):
                getattr(win, f"{kind}_board")(*(() if kind == "add" else (bid,)))
            return
        if chosen is act_guide:
            self.show_guide()
            return
        if chosen is act_import:
            self.import_dialog(QPointF(max(0.0, pos.x() - 20), max(0.0, pos.y() - 20)))
            return
        if chosen in tpl_acts:
            kind, val = tpl_acts[chosen]
            self.run_template_action(kind, val, QPointF(max(0.0, pos.x() - 20), max(0.0, pos.y() - 20)))
            return
        if chosen is act_clip:
            self.open_clip_history()
            return
        if chosen is act_trash:
            self.open_trash()
            return
        if chosen is act_archive:
            self.open_archive()
            return
        if chosen in theme_acts:
            v = theme_acts[chosen]
            if isinstance(v, tuple):
                self.set_font_scale(v[1])
            else:
                self.set_theme_pref(v)
            return
        if chosen is act_board_md:
            self.copy_board_markdown()
            return
        if chosen is act_backup_now:
            self.backup_now()
            return
        if chosen is act_backups:
            self.open_backups()
            return
        if chosen is act_snap:
            self.set_snap_grid(act_snap.isChecked())
            return
        if chosen is act_map:
            mm = self.view.minimap
            mm.enabled_by_user = act_map.isChecked()
            self.storage.set_setting("minimap", mm.enabled_by_user)
            mm.refresh()
            self.message.emit("已顯示小地圖（左下角）" if mm.enabled_by_user else "已隱藏小地圖")
            return
        if chosen is not None and chosen is act_all_preview:
            self.toggle_preview(previews, hide=not all_hidden)
            return
        if chosen is act_paste:
            at = QPointF(max(0.0, pos.x() - 20), max(0.0, pos.y() - 20))
            mime, imported = self._import_packages(QApplication.clipboard().mimeData(), at)
            specs = specs_from_mime(mime, self.storage) if mime is not None else []
            if specs:
                self.add_specs(specs, at)
            elif imported or mime is None:
                pass
            else:
                self.message.emit("剪貼簿沒有可以貼上的內容")
        elif chosen is act_text:
            self.new_text_note(QPointF(max(0.0, pos.x() - 20), max(0.0, pos.y() - 20)))
        elif chosen is act_img:
            self.new_image_note(QPointF(max(0.0, pos.x() - 20), max(0.0, pos.y() - 20)))
        elif chosen is act_link:
            self.new_link_note(QPointF(max(0.0, pos.x() - 20), max(0.0, pos.y() - 20)))
        elif chosen is act_file:
            self.new_file_note(QPointF(max(0.0, pos.x() - 20), max(0.0, pos.y() - 20)))

    # ================================================================== 拖放
    def dragEnterEvent(self, e):  # noqa: N802
        if self._own_note(e) is not None:   # 從檔案便利貼圖示拖出又放回：移動便利貼
            e.setDropAction(Qt.DropAction.MoveAction)
            e.accept()
            return
        if e.source() is not None:      # 其他內部拖曳（例如編輯框文字）不處理
            e.ignore()
            return
        if can_accept(e.mimeData()):
            e.acceptProposedAction()
        else:
            e.ignore()

    def _own_note(self, e) -> NoteWidget | None:
        """拖放來源是面板上的檔案便利貼（從圖示拖出）時回傳它。"""
        src = e.source()
        return src if isinstance(src, NoteWidget) and src.note.id in self.notes else None

    def dragMoveEvent(self, e):  # noqa: N802
        w = self._own_note(e)
        if w is not None:
            # 從圖示拖出又放回面板：當成移動便利貼，群組框高亮
            target = self._group_at(self.to_logical(e.position()))
            for g in self.groups.values():
                g.set_highlight(g is target)
            e.setDropAction(Qt.DropAction.MoveAction)
            e.accept()
            return
        if can_accept(e.mimeData()):
            e.acceptProposedAction()

    def dragLeaveEvent(self, e):  # noqa: N802
        for g in self.groups.values():
            g.set_highlight(False)

    def drop_note_at(self, w: NoteWidget, x: float, y: float) -> None:
        """把便利貼移到 (x, y)，並和一般拖放一樣自動排進群組或避開重疊。"""
        self._finish_anim()
        nid = w.note.id
        src = self._group_at(w.logical_rect().center())
        members = {gid: {m.note.id for m in self.group_members(g)} - {nid}
                   for gid, g in self.groups.items() if not g.collapsed}
        bases = {gid: g.full_rect() for gid, g in self.groups.items() if not g.collapsed}
        w.note.x, w.note.y = max(0.0, x), max(0.0, y)
        w.apply_geometry()
        self.storage.update_positions([(nid, w.note.x, w.note.y)])
        target = self._group_at(w.logical_rect().center())
        affected = {g.group.id for g in (src, target) if g is not None and not g.collapsed}
        gs = [self.groups[gid] for gid in affected]
        if target is not None and target.collapsed:
            self._add_to_collapsed(target, [w])
            if gs:
                self.relayout_groups(gs, members={gid: members.get(gid, set()) for gid in affected})
            return
        if target is not None:
            members.setdefault(target.group.id, set()).add(nid)
        self.relayout_groups(gs, dropped={nid}, last=[] if target is not None else [("n", nid)],
                             members={gid: members.get(gid, set()) for gid in affected}, bases=bases)

    def dropEvent(self, e):  # noqa: N802
        for g in self.groups.values():
            g.set_highlight(False)
        w = self._own_note(e)
        if w is not None:
            pos = self.to_logical(e.position())
            grab = w.drag_grab_offset()
            self.drop_note_at(w, pos.x() - grab.x(), pos.y() - grab.y())
            e.setDropAction(Qt.DropAction.MoveAction)
            e.accept()
            return
        pos = self.to_logical(e.position())
        at = QPointF(max(0.0, pos.x() - 20), max(0.0, pos.y() - 20))
        mime, imported = self._import_packages(e.mimeData(), at)
        if mime is None:                 # 全部都是匯出檔
            e.acceptProposedAction()
            return
        specs = specs_from_mime(mime, self.storage)
        if not specs:
            if not imported:
                self.message.emit("無法辨識拖入的內容")
                e.ignore()
                return
        else:
            self.add_specs(specs, at)
        e.acceptProposedAction()

    def _import_packages(self, mime, pos: QPointF | None):
        """拖入或貼上的檔案裡有 PinBoard 匯出檔（.pinboard）時直接匯入。
        回傳 (其餘內容的 mime，全部都是匯出檔時為 None；是否匯入了東西)。"""
        from .exchange import EXT
        if mime is None or not mime.hasUrls():
            return mime, False
        urls = mime.urls()
        pkgs = [u.toLocalFile() for u in urls if u.isLocalFile() and u.toLocalFile().lower().endswith(EXT)]
        if not pkgs:
            return mime, False
        imported = False
        for path in pkgs:
            imported |= self.import_file(path, pos)
        rest = [u for u in urls if not (u.isLocalFile() and u.toLocalFile().lower().endswith(EXT))]
        if not rest:
            return None, imported
        m = QMimeData()
        m.setUrls(rest)
        return m, imported

    # ================================================================== 新增
    def spawn_position(self, width: float, height: float = 150.0) -> QPointF:
        c = self.view.visible_logical_center()
        x = max(0.0, c.x() - width / 2)
        y = max(0.0, c.y() - height / 2)
        while any(abs(w.note.x - x) < 1 and abs(w.note.y - y) < 1 for w in self.notes.values()):
            x += SPAWN_OFFSET
            y += SPAWN_OFFSET
        return QPointF(x, y)

    def add_from_spec(self, spec: NoteSpec, pos: QPointF | None = None,
                      color: str | None = None, select: bool = True) -> NoteWidget:
        width = theme.DEFAULT_WIDTH.get(spec.type, 240.0)
        if pos is None:
            pos = self.spawn_position(width)
        top = max((w.note.z for w in self.notes.values()), default=0)
        note = self.storage.add_note(
            type=spec.type, title=spec.title, body=spec.body,
            color=color or theme.DEFAULT_COLOR.get(spec.type, "yellow"),
            image_path=spec.image_path, x=pos.x(), y=pos.y(), width=width, z=top + 1,
        )
        w = self._make_widget(note)
        w.raise_()
        if not self._passes_filter(w):
            self.set_filter("all")
        if select:
            self.set_selection({note.id})
        if note.type == "link" and not note.image_path:
            self.request_preview(note.id)
        if note.type == "img":
            self.ocr_note(w, show=False)
        self._emit_counts()
        g = self._group_at(w.logical_rect().center())
        if g is not None and not g.collapsed:
            self.relayout_groups([g], dropped={note.id})
        else:
            self.settle(last=[("n", note.id)])
        return w

    def add_specs(self, specs: list[NoteSpec], pos: QPointF | None = None) -> None:
        created = []
        for i, spec in enumerate(specs):
            p = QPointF(pos.x() + SPAWN_OFFSET * i, pos.y() + SPAWN_OFFSET * i) if pos else None
            if spec.type == "img_url":
                self._download_remote_image(spec, p)
                continue
            created.append(self.add_from_spec(spec, p, select=False).note.id)
        if created:
            self.set_selection(set(created))
            self.view.ensure_note_visible(self.notes[created[-1]])

    def _download_remote_image(self, spec: NoteSpec, pos: QPointF | None) -> None:
        """從瀏覽器拖入的圖片網址：下載後建立圖片便利貼，失敗則改建網址便利貼。"""
        self._remote_seq += 1
        key = ("remote", self._remote_seq)
        self._remote_images[key] = (spec, pos)
        self.message.emit("正在下載圖片…")
        self.previews.fetch_image(key, spec.body)

    def _known_tags(self) -> list[str]:
        return [t for t, _ in self.all_tags()]

    def _apply_extras(self, w: NoteWidget, r) -> None:
        """新增便利貼後套用編輯框裡的標籤與提醒。"""
        fields = {}
        if r.tags:
            fields["tags"] = r.tags
        if r.due_at:
            fields.update(due_at=r.due_at, reminded=0)
            if getattr(r, "repeat", ""):
                fields["repeat"] = r.repeat
        if not fields:
            return
        self.storage.update_note(w.note.id, **fields)
        for k, v in fields.items():
            setattr(w.note, k, v)
        w.refresh()
        self._apply_visibility(w)
        self.after_note_resized(w)
        self._emit_counts()

    def new_text_note(self, pos: QPointF | None = None) -> None:
        dlg = NoteEditor(self.window(), self.storage, "text", known_tags=self._known_tags())
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        r = dlg.result_values()
        w = self.add_from_spec(NoteSpec("text", r.title, r.body), pos, color=r.color)
        self._apply_extras(w, r)

    def new_link_note(self, pos: QPointF | None = None) -> None:
        dlg = NoteEditor(self.window(), self.storage, "link", known_tags=self._known_tags())
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        r = dlg.result_values()
        title = r.title or domain_of(r.body)
        w = self.add_from_spec(NoteSpec("link", title, r.body), pos, color=r.color)
        self._apply_extras(w, r)
        self.view.ensure_note_visible(w)

    # ================================================================== 提醒
    def set_due(self, ws: list[NoteWidget], due_at: str | None) -> None:
        for w in ws:
            w.note.due_at = due_at
            w.note.reminded = 0
            self.storage.update_note(w.note.id, due_at=due_at, reminded=0)
            w.refresh()
            self.after_note_resized(w)
        if due_at:
            from .note_widget import format_due
            self.message.emit(f"已設定提醒：{format_due(due_at)}")

    def _due_menu(self, parent_menu, targets: list[NoteWidget]):
        """右鍵「提醒」子選單，回傳 {action: 動作}。"""
        from datetime import datetime, timedelta
        dim = theme.TEXT_DIM
        m = theme.dark_menu(parent_menu, "提醒")
        m.setIcon(icons.icon("bell", dim))
        now = datetime.now().replace(second=0, microsecond=0)
        options = [("30 分鐘後", now + timedelta(minutes=30)), ("1 小時後", now + timedelta(hours=1)),
                   ("3 小時後", now + timedelta(hours=3))]
        tonight = now.replace(hour=20, minute=0)
        if tonight > now + timedelta(minutes=30):
            options.append(("今天晚上 8:00", tonight))
        tomorrow = (now + timedelta(days=1)).replace(hour=9, minute=0)
        options.append(("明天早上 9:00", tomorrow))
        days = (7 - now.weekday()) % 7 or 7
        options.append(("下週一早上 9:00", (now + timedelta(days=days)).replace(hour=9, minute=0)))
        acts = {}
        for label, t in options:
            acts[m.addAction(label)] = ("set", t.isoformat(timespec="seconds"))
        m.addSeparator()
        acts[m.addAction("自訂時間…")] = ("custom", None)
        if any(t.note.due_at for t in targets):
            rm = theme.dark_menu(m, "重複")
            cur = {t.note.repeat for t in targets if t.note.due_at}
            for key, label in REPEAT_LABELS.items():
                a = rm.addAction(label)
                a.setCheckable(True)
                a.setChecked(cur == {key})
                acts[a] = ("repeat", key)
            m.addMenu(rm)
            acts[m.addAction(icons.icon("x", dim), "清除提醒")] = ("clear", None)
        parent_menu.addMenu(m)
        return acts

    def _tag_menu(self, parent_menu, targets: list[NoteWidget]):
        dim = theme.TEXT_DIM
        m = theme.dark_menu(parent_menu, "標籤")
        m.setIcon(icons.icon("tag", dim))
        acts = {}
        for tag, _ in self.all_tags():
            a = m.addAction(f"#{tag}")
            a.setCheckable(True)
            a.setChecked(all(tag in t.note.tag_list() for t in targets))
            acts[a] = ("toggle", tag)
        if acts:
            m.addSeparator()
        acts[m.addAction("新增標籤…")] = ("new", None)
        if any(t.note.tags for t in targets):
            acts[m.addAction(icons.icon("x", dim), "清除標籤")] = ("clear", None)
        parent_menu.addMenu(m)
        return acts

    def _run_tag_action(self, targets: list[NoteWidget], kind: str, tag: str | None) -> None:
        if kind == "toggle" and tag:
            if all(tag in t.note.tag_list() for t in targets):
                for t in targets:
                    self.set_tags([t], ",".join(x for x in t.note.tag_list() if x != tag))
            else:
                self.add_tag(targets, tag)
        elif kind == "new":
            text, ok = theme.ask_text(self.window(), "新增標籤", "標籤名稱（可用逗號一次輸入多個）：")
            if ok and text.strip():
                from .storage import parse_tags
                for t in parse_tags(text).split(","):
                    self.add_tag(targets, t)
        elif kind == "clear":
            self.set_tags(targets, "")

    def reveal_note(self, w: NoteWidget) -> None:
        """捲到便利貼並選取（被篩選或收合群組藏起來時先顯示出來）。"""
        if w.isHidden():
            self.set_filter("all")
            self.set_tag_filter(None)
            gs = [self.groups[gid] for gid, ids in list(self._collapsed_hidden.items())
                  if w.note.id in ids and gid in self.groups]
            for g in sorted(gs, key=lambda g: self.parent_of(g) is not None):   # 先展開上層群組
                self.expand_group(g)
        self.set_selection({w.note.id})
        self.view.ensure_note_visible(w)

    def check_reminders(self) -> list:
        """提醒時間到的便利貼（所有佈告欄）：標記為已提醒並回傳。"""
        from datetime import datetime
        due = self.storage.due_notes(datetime.now().isoformat(timespec="seconds"))
        for n in due:
            nxt = next_due(n.due_at, n.repeat) if n.repeat else None
            fields = {"due_at": nxt, "reminded": 0} if nxt else {"reminded": 1}
            self.storage.update_note(n.id, **fields)
            w = self.notes.get(n.id)
            if w is not None:
                for k, v in fields.items():
                    setattr(w.note, k, v)
                w.update()
        return due

    def _on_app_state(self, state) -> None:
        if state != Qt.ApplicationState.ApplicationActive:
            return
        for w in list(self.notes.values()):
            if w.note.type in ("file", "img") and w.file_signature() != w._file_sig:
                old_h = w.logical_h
                w.refresh()             # 檔案被刪除、搬走或內容改變：重新讀取
                if w.logical_h != old_h:
                    self.after_note_resized(w)

    def new_file_note(self, pos: QPointF | None = None) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self.window(), "選擇檔案（只記錄位置，不複製）", str(Path.home()), "所有檔案 (*)",
            options=QFileDialog.Option.DontUseNativeDialog,
        )
        specs = [s for s in (spec_from_file(f) for f in files) if s]
        if specs:
            self.add_specs(specs, pos)

    def open_file(self, w: NoteWidget) -> None:
        path = Path(w.note.body)
        w.refresh()
        if not path.exists():
            self.message.emit(f"找不到檔案：{path}")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self.message.emit("無法開啟這個檔案")

    def reveal_file(self, w: NoteWidget) -> None:
        """在檔案總管中顯示並選取檔案（檔案不在時開啟所在資料夾）。"""
        import subprocess
        path = Path(w.note.body)
        try:
            if path.exists():
                subprocess.Popen(f'explorer /select,"{path}"')
            elif path.parent.exists():
                subprocess.Popen(f'explorer "{path.parent}"')
            else:
                self.message.emit(f"找不到檔案或資料夾：{path}")
        except OSError:
            self.message.emit("無法開啟檔案總管")

    def new_image_note(self, pos: QPointF | None = None) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self.window(), "選擇圖片", str(Path.home()), IMAGE_FILTER,
            options=QFileDialog.Option.DontUseNativeDialog,
        )
        specs = [s for s in (spec_from_image_file(f, self.storage) for f in files) if s]
        if files and not specs:
            self.message.emit("無法讀取選擇的圖片")
        if specs:
            self.add_specs(specs, pos)

    def paste_from_clipboard(self) -> None:
        mime, imported = self._import_packages(QApplication.clipboard().mimeData(), None)
        if mime is None:
            return
        specs = specs_from_mime(mime, self.storage)
        if not specs:
            if not imported:
                self.message.emit("剪貼簿沒有可以貼上的內容")
            return
        self.add_specs(specs)

    # ================================================================== 網址預覽
    def request_preview(self, note_id: int, notify: bool = True) -> None:
        w = self.notes.get(note_id)
        if w is None or w.note.type != "link":
            return
        tried = set(self.storage.get_setting("preview_tried", []) or [])
        if note_id not in tried:
            tried.add(note_id)
            self.storage.set_setting("preview_tried", sorted(tried))
        w.preview_loading = True
        w.update()
        if notify:
            self._preview_notify.add(note_id)
        self.previews.fetch(note_id, w.note.body)

    def _fetch_missing_previews(self) -> None:
        tried = set(self.storage.get_setting("preview_tried", []) or [])
        for i, w in list(self.notes.items()):
            if (w.note.type == "link" and not w.note.image_path and i not in tried
                    and not w.note.hide_preview):
                self.request_preview(i, notify=False)

    def _on_preview(self, key, result) -> None:
        if isinstance(key, tuple):
            self._on_remote_image(key, result)
            return
        note = self.storage.get_note(key)
        w = self.notes.get(key)
        notify = key in self._preview_notify
        self._preview_notify.discard(key)
        if w is not None:
            w.preview_loading = False
            w.update()
        if notify and (result is None or not result.image_name) and note is not None:
            self.message.emit(f"無法取得 {domain_of(note.body)} 的預覽圖（可按右鍵「重新抓取預覽」再試）")
        if note is None or note.type != "link" or result is None:
            return
        fields = {}
        if result.image_name:
            fields["image_path"] = result.image_name
        if result.title and (not note.title or note.title == domain_of(note.body)):
            fields["title"] = result.title[:120]
        if not fields:
            return
        old = note.image_path
        self.storage.update_note(key, **fields)
        if old and "image_path" in fields:
            self.storage.remove_image_if_unused(old)
        if w is not None:
            for k, v in fields.items():
                setattr(w.note, k, v)
            w.refresh()
            w.set_dimmed(not self._matches_search(w))
            self.after_note_resized(w)

    def _on_remote_image(self, key, result) -> None:
        spec, pos = self._remote_images.pop(key, (None, None))
        if spec is None:
            return
        if result is not None and result.image_name:
            name = spec.body.rsplit("/", 1)[-1].split("?")[0] or "image"
            w = self.add_from_spec(NoteSpec("img", spec.title, name, result.image_name), pos)
        else:
            self.message.emit("圖片下載失敗，改存成網址便利貼")
            w = self.add_from_spec(NoteSpec("link", domain_of(spec.body), spec.body), pos)
        self.view.ensure_note_visible(w)

    def remove_preview(self, w: NoteWidget) -> None:
        old = w.note.image_path
        if not old:
            return
        w.note.image_path = None
        self.storage.update_note(w.note.id, image_path=None)
        self.storage.remove_image_if_unused(old)
        w.refresh()
        self.after_note_resized(w)

    # ================================================================== 編輯
    def edit_note(self, w: NoteWidget) -> None:
        dlg = NoteEditor(self.window(), self.storage, w.note.type, w.note, known_tags=self._known_tags())
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        r = dlg.result_values()
        n = w.note
        if (r.title, r.body, r.color, r.tags) != (n.title, n.body, n.color, n.tags):
            self.record_history(w)
        fields = {"title": r.title, "body": r.body, "color": r.color, "tags": r.tags,
                  "repeat": getattr(r, "repeat", "")}
        if r.due_at != n.due_at:
            fields.update(due_at=r.due_at, reminded=0)
        old_image = None
        refetch = False
        if n.type == "file" and not r.title:
            fields["title"] = Path(r.body).name or r.body
        if n.type == "link":
            if not r.title:
                fields["title"] = domain_of(r.body)
            if r.body != n.body:
                refetch = True
                if n.image_path:
                    old_image = n.image_path
                    fields["image_path"] = None
        if n.type == "img":
            fields["body"] = n.body
            if r.new_image:
                try:
                    fields["image_path"] = self.storage.image_ref(r.new_image)
                    fields["body"] = Path(r.new_image).name
                    old_image = n.image_path
                except OSError:
                    self.message.emit("無法使用新的圖片")
        if n.type == "img" and r.new_image:
            fields["ocr_text"] = ""
        self.storage.update_note(n.id, **fields)
        for k, v in fields.items():
            setattr(n, k, v)
        if old_image:
            self.storage.remove_image_if_unused(old_image)
        if n.type == "img" and r.new_image:
            self.ocr_note(w, show=False)
        w.refresh()
        self._apply_visibility(w)
        if refetch:
            self.request_preview(n.id)
        self.after_note_resized(w)
        self._emit_counts()

    def toggle_check(self, w: NoteWidget, line_index: int) -> None:
        """切換文字便利貼中第 line_index 行的勾選狀態。"""
        from .note_widget import toggle_check_line
        lines = w.note.body.split("\n")
        if not 0 <= line_index < len(lines):
            return
        new = toggle_check_line(lines[line_index])
        if new is None:
            return
        lines[line_index] = new
        body = "\n".join(lines)
        w.note.body = body
        self.storage.update_note(w.note.id, body=body)
        w.refresh()
        from .note_widget import checklist_counts
        done, total = checklist_counts(body)
        if total and done == total and not w.note.hide_preview:
            nid = w.note.id
            QTimer.singleShot(700, lambda: self._auto_collapse(nid))

    def _auto_collapse(self, nid: int) -> None:
        """清單全部勾完：稍等一下讓人看到打勾，再自動收合。"""
        from .note_widget import checklist_counts
        w = self.notes.get(nid)
        if w is None or w.note.hide_preview:
            return
        done, total = checklist_counts(w.note.body)
        if total and done == total:
            self.toggle_preview([w], hide=True)
            self.message.emit("清單全部完成，已自動收合（點 👁 可展開）")

    def reorder_lines(self, w: NoteWidget, body: str, old_body: str) -> None:
        """勾選項目拖曳排序後存檔（可 Ctrl+Z 復原）。"""
        w.note.body = body
        self.storage.update_note(w.note.id, body=body)
        w.refresh()
        self._undo.append({"kind": "note_body", "id": w.note.id, "body": old_body,
                           "text": "已復原項目順序"})
        self.undoable.emit("已調整項目順序")

    def set_color(self, widgets: list[NoteWidget], color: str) -> None:
        for w in widgets:
            w.note.color = color
            self.storage.update_note(w.note.id, color=color)
            w.update()

    def copy_content(self, w: NoteWidget) -> None:
        cb = QApplication.clipboard()
        n = w.note
        if n.type == "img":
            path = w.image_file()
            img = QImage(str(path)) if path else QImage()
            if img.isNull():
                self.message.emit("找不到圖片檔")
                return
            cb.setImage(img)
        elif n.type == "link":
            cb.setText(n.body)
        elif n.type == "file":
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(n.body)])   # 可在檔案總管貼上（複製檔案）
            mime.setText(n.body)                         # 或在文字欄位貼上路徑
            cb.setMimeData(mime)
        else:
            cb.setText("\n".join(t for t in (n.title, n.body) if t))
        self.message.emit("已複製到剪貼簿")

    # ================================================================== 刪除與復原
    def delete_selected(self) -> None:
        if self.selection:
            self.delete_notes(sorted(self.selection))
        elif self.selected_group in self.groups:
            # 刪除群組時裡面的便利貼與子群組一起刪除（可復原；只拿掉群組框用右鍵「移除群組」）
            self.remove_group(self.groups[self.selected_group], with_notes=True)

    def _remove_note_widgets(self, ids: list[int]) -> None:
        if self._drag and self._drag["widget"].note.id in ids:
            self._drag = None
        self.storage.soft_delete(ids)
        for i in ids:
            w = self.notes.pop(i)
            w.hide()
            w.deleteLater()
        self.selection -= set(ids)

    def open_trash(self) -> None:
        from .trash_dialog import TrashDialog
        TrashDialog(self).exec()

    def restore_from_trash(self, ids: list[int]) -> None:
        """從垃圾桶還原：放回原位置，與其他東西重疊時自動讓開。"""
        self.storage.restore(ids)
        self._bring_back(ids, "已還原 {n} 張便利貼")

    def _bring_back(self, ids: list[int], text: str) -> None:
        """把便利貼放回面板原位置（垃圾桶還原、取回封存、復原封存），重疊時自動讓開。"""
        self._finish_anim()
        restored = []
        for i in ids:
            note = self.storage.get_note(i)
            if note is not None and i not in self.notes:
                note.z = self.storage.max_z() + 1
                self.storage.set_z(i, note.z)
                restored.append(self._make_widget(note))
        if not restored:
            return
        self._restack()
        gs = {}
        free = []
        for w in restored:
            g = self._group_at(w.logical_rect().center())
            if g is not None and g.collapsed:
                self._add_to_collapsed(g, [w])
            elif g is not None:
                gs[g.group.id] = g
            else:
                free.append(("n", w.note.id))
        if gs:
            self.relayout_groups(list(gs.values()))
        if free:
            self.settle(last=free)
        self.refresh_group_counts()
        self.update_extent()
        self._emit_counts()
        self.set_selection({w.note.id for w in restored if not w.isHidden()})
        if restored and not restored[0].isHidden():
            self.view.ensure_note_visible(restored[0])
        self.link_layer.update()
        self.message.emit(text.format(n=len(restored)))

    def delete_notes(self, ids: list[int]) -> None:
        ids = [i for i in ids if i in self.notes]
        if not ids:
            return
        self._finish_anim()
        # 群組裡的便利貼刪掉後，群組重新排列、縮到剛好大小（復原時回到原本的樣子）
        src = {g.group.id: g for i in ids
               if not self.notes[i].isHidden()
               and (g := self._group_at(self.notes[i].logical_rect().center())) is not None
               and not g.collapsed}
        snapshot = self._snapshot() if src else None
        self._remove_note_widgets(ids)
        if src:
            self.relayout_groups([g for g in src.values() if g.group.id in self.groups])
        entry = {"kind": "delete", "notes": ids, "groups": []}
        if snapshot is not None:
            entry["snapshot"] = snapshot
        self._undo.append(entry)
        self.refresh_group_counts()
        self.update_extent()
        self._emit_counts()
        self.undoable.emit(f"已刪除 {len(ids)} 張便利貼")

    def undo(self) -> bool:
        return self._undo_once()

    def _drop_groups(self, gids) -> None:
        for gid in gids:
            self._release_collapsed(gid)
            g = self.groups.pop(gid, None)
            self.storage.set_group_deleted([gid], True)
            if g is not None:
                g.hide()
                g.deleteLater()
        self._sync_group_visibility()

    def _undo_once(self) -> bool:
        if not self._undo:
            return False
        self._finish_anim()
        entry = self._undo.pop()
        kind = entry["kind"]
        if kind == "delete":
            gids = entry.get("groups", [])
            self.storage.set_group_deleted(gids, False)
            for gid in gids:
                group = self.storage.get_group(gid)
                if group is not None and gid not in self.groups:
                    self._make_group(group)
            for cid, pid in entry.get("reparent", {}).items():
                c = self.groups.get(cid)
                if c is not None:
                    c.group.parent_id = pid
                    self.storage.update_group(cid, parent_id=pid)
            ids = entry.get("notes", [])
            self.storage.restore(ids)
            restored = []
            for i in ids:
                note = self.storage.get_note(i)
                if note is not None and i not in self.notes:
                    self._make_widget(note)
                    restored.append(i)
            self._restack()
            if entry.get("snapshot"):
                self._restore_snapshot(entry["snapshot"])
            if gids:
                self._hide_all_collapsed()
            self.set_selection({i for i in restored if not self.notes[i].isHidden()})
            parts = []
            if gids:
                parts.append(f"{len(gids)} 個群組")
            if restored:
                parts.append(f"{len(restored)} 張便利貼")
            self.message.emit("已復原 " + "、".join(parts) if parts else "已復原")
        elif kind == "create_group":
            self._drop_groups(entry["groups"])
            self.select_group(None)
            self.message.emit("已復原：移除新增的群組")
        elif kind == "created":
            self._undo_created(entry)
        elif kind == "imported":
            self._undo_imported(entry)
        elif kind == "archive":
            self._undo_archive(entry)
        elif kind == "archive_group":
            self.unarchive_group(entry["group"], entry["snapshot"])
        elif kind == "link_route":
            self._undo_link_route(entry)
        elif kind == "note_body":
            w = self.notes.get(entry["id"])
            self.storage.update_note(entry["id"], body=entry["body"])
            if w is not None:
                w.note.body = entry["body"]
                w.refresh()
            self.message.emit(entry.get("text", "已復原"))
        elif kind == "arrange":
            self._drop_groups(entry["created"])
            self._restore_snapshot(entry["snapshot"])
            self.message.emit(entry.get("text", "已復原整理前的位置"))
        self.refresh_group_counts()
        self.update_extent()
        self._emit_counts()
        return True
    # 舊名稱相容
    undo_delete = undo

    # ================================================================== 右鍵選單
    def show_context_menu(self, w: NoteWidget, global_pos: QPoint) -> None:
        self.ensure_selected(w)
        targets = self._targets(w)
        multi = len(targets) > 1
        dim = theme.TEXT_DIM
        menu = theme.dark_menu(self)

        # ── 常用：編輯、外觀與分類
        act_edit = None if multi else menu.addAction(icons.icon("edit", dim), "編輯")

        color_menu = theme.dark_menu(menu, "變更顏色")
        color_menu.setIcon(icons.icon("palette", dim))
        color_actions = {}
        for name in theme.COLOR_ORDER:
            a = color_menu.addAction(icons.color_dot_icon(theme.NOTE_COLORS[name]["ac"]),
                                     theme.COLOR_LABELS[name])
            a.setCheckable(True)
            a.setChecked(all(t.note.color == name for t in targets))
            color_actions[a] = name
        self._custom_color_items(color_menu, color_actions, [t.note.color for t in targets])
        menu.addMenu(color_menu)
        tag_acts = self._tag_menu(menu, targets)
        due_acts = self._due_menu(menu, targets)

        # 連線：只有一個選項時直接放在第一層
        link_items = []
        if len(targets) == 2:
            link_items.append(("連線這兩張", None, ("pair", None)))
        elif not multi:
            link_items.append(("連線到…（再點另一張）", None, ("start", None)))
        mine = [] if multi else self.links_of(w.note.id)
        for lid, other in mine:
            link_items.append((f"移除與{self.link_name(other)}的連線", "x", ("remove", lid)))
        if multi and any(self.links_of(t.note.id) for t in targets):
            link_items.append(("移除這些便利貼的所有連線", "x", ("remove_all", None)))
        link_acts = {}
        if len(link_items) == 1:
            text, _ic, val = link_items[0]
            link_acts[menu.addAction(icons.icon("link-arrow", dim), text)] = val
        elif link_items:
            lm = theme.dark_menu(menu, "連線")
            lm.setIcon(icons.icon("link-arrow", dim))
            for i, (text, ic, val) in enumerate(link_items):
                if i and ic and not link_items[i - 1][1]:
                    lm.addSeparator()
                link_acts[lm.addAction(icons.icon(ic, dim), text) if ic else lm.addAction(text)] = val
            menu.addMenu(lm)

        align_acts = {}
        if multi:
            am = theme.dark_menu(menu, "對齊與分佈")
            am.setIcon(icons.icon("align", dim))
            for i, (key, label) in enumerate(ALIGN_OPTIONS):
                if i in (3, 6):
                    am.addSeparator()
                a = am.addAction(label)
                a.setEnabled(len(targets) >= (3 if key in ("hdist", "vdist") else 2))
                align_acts[a] = key
            menu.addMenu(am)

        # ── 內容：複製、這種便利貼專屬的動作
        menu.addSeparator()
        cm = theme.dark_menu(menu, "複製")
        cm.setIcon(icons.icon("copy", dim))
        act_copy = None if multi else cm.addAction("複製內容")
        act_md = cm.addAction("複製成 Markdown")
        cm.addSeparator()
        act_dup = cm.addAction(icons.icon("duplicate", dim), "建立副本\tCtrl+D")
        menu.addMenu(cm)
        act_export = menu.addAction(icons.icon("export", dim),
                                    f"匯出 {len(targets)} 張…\tCtrl+E" if multi else "匯出…\tCtrl+E")
        act_ocr = act_refetch = act_unpreview = act_open_image = act_open_file = act_reveal = None
        if not multi and w.note.type == "img":
            act_open_image = menu.addAction(icons.icon("external", dim), "開啟原圖")
            act_ocr = menu.addAction(icons.icon("text", dim), "辨識圖片文字")
        if not multi and w.note.type == "file":
            act_open_file = menu.addAction(icons.icon("external", dim), "開啟檔案")
            act_reveal = menu.addAction(icons.icon("folder", dim), "在檔案總管中顯示")
        previews = [t for t in targets if t.has_preview()]
        act_preview = None
        hidden = False
        if previews:
            hidden = all(t.preview_hidden() for t in previews)
            word = "清單" if all(t.note.type == "text" for t in previews) else "預覽"
            act_preview = menu.addAction(icons.icon("eye" if hidden else "eye-off", dim),
                                         (f"展開{word}" if word == "清單" else "顯示預覽圖") if hidden
                                         else (f"收合{word}" if word == "清單" else "收起預覽圖"))
        all_pinned = all(t.note.pinned for t in targets)
        act_pin = menu.addAction(icons.icon("pin-note", dim), "取消釘選" if all_pinned else "釘選（固定位置）")

        # ── 較少用：收進「更多」
        more = theme.dark_menu(menu, "更多")
        more.setIcon(icons.icon("more", dim))
        boards = [bd for bd in self.storage.all_boards() if bd.id != self.storage.board_id]
        move_acts = {}
        if boards:
            mm = theme.dark_menu(more, "移到佈告欄")
            mm.setIcon(icons.icon("layout", dim))
            for bd in boards:
                move_acts[mm.addAction(bd.name)] = bd.id
            more.addMenu(mm)
        act_tpl = act_hist = None
        if not multi and w.note.type == "link":
            more.addSeparator()
            act_refetch = more.addAction(icons.icon("image", dim), "重新抓取預覽")
            if w.note.image_path:
                act_unpreview = more.addAction(icons.icon("x", dim), "移除預覽圖")
        act_subgroup = None
        owners = {self._group_at(t.logical_rect().center()) for t in targets}
        sub_parent = next(iter(owners)) if len(owners) == 1 else None
        if sub_parent is not None and self.parent_of(sub_parent) is None:
            more.addSeparator()
            act_subgroup = more.addAction(icons.icon("group", dim),
                                          f"放進新的子群組（{len(targets)} 張）…" if multi else "放進新的子群組…")
        if not multi:
            more.addSeparator()
            if w.note.type in ("text", "link"):
                act_tpl = more.addAction(icons.icon("template", dim), "存成範本…")
            n_hist = self.storage.history_count(w.note.id)
            if n_hist:
                act_hist = more.addAction(icons.icon("history", dim), f"修改歷史（{n_hist}）…")
        menu.addMenu(more)

        menu.addSeparator()
        act_archive = menu.addAction(icons.icon("archive", dim), f"封存 {len(targets)} 張" if multi else "封存")
        label = f"刪除 {len(targets)} 張" if multi else "刪除"
        act_delete = menu.addAction(icons.icon("trash", "#E06C6C"), label)

        chosen = menu.exec(global_pos)
        if chosen is None:
            return
        if act_subgroup is not None and chosen is act_subgroup:
            self.new_subgroup(sub_parent, targets)
            return
        if chosen is act_dup:
            self.duplicate_notes(targets)
            return
        if chosen is act_export:
            self.export_notes(targets)
            return
        if chosen in align_acts:
            self.align_notes(targets, align_acts[chosen])
            return
        if act_tpl is not None and chosen is act_tpl:
            self.save_as_template(w)
            return
        if act_hist is not None and chosen is act_hist:
            self.open_history(w)
            return
        if chosen is act_md:
            self.copy_markdown(targets)
            return
        if act_ocr is not None and chosen is act_ocr:
            self.ocr_note(w)
            return
        if chosen is act_archive:
            self.archive_notes(targets)
            return
        if chosen in link_acts:
            kind, lid = link_acts[chosen]
            if kind == "pair":
                a, b = sorted(targets, key=lambda t: (t.note.y, t.note.x))
                self.link_notes(a, b)
            elif kind == "start":
                self.start_link(w)
            elif kind == "remove":
                self.remove_link(lid)
            elif kind == "remove_all":
                self.remove_links_of(targets)
            return
        if chosen in move_acts:
            self.move_to_board(targets, move_acts[chosen])
            return
        if chosen is act_pin:
            self.set_pinned(targets, not all_pinned)
            return
        if chosen in tag_acts:
            self._run_tag_action(targets, *tag_acts[chosen])
            return
        if chosen in due_acts:
            kind, value = due_acts[chosen]
            if kind == "set":
                self.set_due(targets, value)
            elif kind == "clear":
                self.set_due(targets, None)
            elif kind == "custom":
                self.edit_note(w)
            elif kind == "repeat":
                self.set_repeat(targets, value)
            return
        if chosen is act_edit:
            self.edit_note(w)
        elif chosen in color_actions:
            name = self._resolve_color_choice(color_actions[chosen], w.note.color)
            if name:
                self.set_color(targets, name)
        elif chosen is act_copy:
            self.copy_content(w)
        elif chosen is act_open_image and act_open_image is not None:
            path = w.image_file()
            if path and path.is_file():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
            else:
                self.message.emit("找不到圖片檔")
        elif chosen is act_open_file and act_open_file is not None:
            self.open_file(w)
        elif chosen is act_reveal and act_reveal is not None:
            self.reveal_file(w)
        elif chosen is act_refetch and act_refetch is not None:
            self.message.emit("正在抓取預覽…")
            self.request_preview(w.note.id)
        elif chosen is act_unpreview and act_unpreview is not None:
            self.remove_preview(w)
        elif act_preview is not None and chosen is act_preview:
            self.toggle_preview(previews, hide=not hidden)
        elif chosen is act_delete:
            self.delete_notes([t.note.id for t in targets])

    def show_group_menu(self, g: GroupWidget, global_pos: QPoint) -> None:
        self.set_selection(set())
        self.select_group(g.group.id)
        dim = theme.TEXT_DIM
        menu = theme.dark_menu(self)
        act_edit = menu.addAction(icons.icon("edit", dim), "編輯群組")
        color_menu = theme.dark_menu(menu, "變更顏色")
        color_menu.setIcon(icons.icon("palette", dim))
        color_actions = {}
        for name in theme.COLOR_ORDER:
            a = color_menu.addAction(icons.color_dot_icon(theme.NOTE_COLORS[name]["ac"]),
                                     theme.COLOR_LABELS[name])
            a.setCheckable(True)
            a.setChecked(g.group.color == name)
            color_actions[a] = name
        self._custom_color_items(color_menu, color_actions, [g.group.color])
        menu.addMenu(color_menu)
        act_toggle = menu.addAction(icons.icon("chevron-down" if g.collapsed else "chevron-right", dim),
                                    "展開群組" if g.collapsed else "收合群組")
        sm = theme.dark_menu(menu, "整理與排序")
        sm.setIcon(icons.icon("sort", dim))
        act_arrange = sm.addAction(icons.icon("layout", dim), "自動整理")
        sm.addSeparator()
        sort_acts = {sm.addAction(label): key for key, label in SORT_OPTIONS}
        menu.addMenu(sm)
        parent = self.parent_of(g)
        act_sub = act_out = None
        if parent is None:
            act_sub = menu.addAction(icons.icon("group", dim), "新增子群組…")
        else:
            act_out = menu.addAction(icons.icon("layout", dim), f"移出「{parent.group.name or '群組'}」")
        menu.addSeparator()
        link_acts = {}
        lm = theme.dark_menu(menu, "連線")
        lm.setIcon(icons.icon("link-arrow", dim))
        link_acts[lm.addAction("連線到…（再點便利貼或群組標題）")] = ("start", None)
        mine = self.links_of(("g", g.group.id))
        if mine:
            lm.addSeparator()
        for lid, other in mine:
            link_acts[lm.addAction(icons.icon("x", dim), f"移除與{self.link_name(other)}的連線")] = ("remove", lid)
        menu.addMenu(lm)
        act_select = menu.addAction(icons.icon("group", dim), "選取群組內便利貼")
        act_gmd = menu.addAction(icons.icon("copy", dim), "複製成 Markdown")
        act_gexport = menu.addAction(icons.icon("export", dim), "匯出群組…\tCtrl+E")
        menu.addSeparator()
        act_archive = menu.addAction(icons.icon("archive", dim), "封存群組與其中的便利貼")
        act_remove = menu.addAction(icons.icon("x", dim), "移除群組（保留便利貼）")
        act_delete_all = menu.addAction(icons.icon("trash", "#E06C6C"), "刪除群組與其中的便利貼")
        chosen = menu.exec(global_pos)
        if chosen is None:
            return
        if chosen is act_edit:
            self.edit_group(g)
        elif chosen in color_actions:
            name = self._resolve_color_choice(color_actions[chosen], g.group.color)
            if name:
                g.group.color = name
                self.storage.update_group(g.group.id, color=g.group.color)
                g.update()
        elif chosen is act_toggle:
            self.toggle_group(g)
        elif act_sub is not None and chosen is act_sub:
            self.new_subgroup(g, pos=self.to_logical(self.mapFromGlobal(global_pos)))
        elif act_out is not None and chosen is act_out:
            self.move_out_of_parent(g)
        elif chosen is act_arrange:
            self.arrange_group(g)
        elif chosen in sort_acts:
            self.sort_group(g, sort_acts[chosen])
        elif chosen is act_gmd:
            self.copy_group_markdown(g)
        elif chosen is act_gexport:
            self.export_group(g)
        elif chosen in link_acts:
            kind, lid = link_acts[chosen]
            if kind == "start":
                self.start_link(g)
            else:
                self.remove_link(lid)
        elif chosen is act_select:
            self.set_selection({w.note.id for w in self.all_members(g) if not w.isHidden()})
        elif chosen is act_archive:
            self.archive_group(g)
        elif chosen is act_remove:
            self.remove_group(g)
        elif chosen is act_delete_all:
            self.remove_group(g, with_notes=True)


# ====================================================================== 浮動元件
class FilterChip(QPushButton):
    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        self.setObjectName("filterChip")
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(11, 0, 11, 0)
        lay.setSpacing(6)
        self.name_label = QLabel(text)
        self.count_label = QLabel("0")
        for lbl in (self.name_label, self.count_label):
            lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            lay.addWidget(lbl)
        self.toggled.connect(self._restyle)
        self._restyle(False)

    def _restyle(self, checked: bool) -> None:
        color = theme.hx("#F1F2F5") if checked else theme.hx("#A3A8B2")
        weight = 600 if checked else 400
        self.name_label.setStyleSheet(f"color:{color}; font-size:13px; font-weight:{weight};")
        self.count_label.setStyleSheet(f"color:{theme.TEXT_DIM}; font-size:12px;")
        self.updateGeometry()

    def set_count(self, n: int) -> None:
        self.count_label.setText(str(n))
        self.updateGeometry()

    def sizeHint(self):  # noqa: N802
        s = self.layout().sizeHint()
        s.setHeight(28)
        return s

    def minimumSizeHint(self):  # noqa: N802
        return self.sizeHint()


class FilterBar(QFrame):
    filter_selected = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("filterBar")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(2)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.chips: dict[str, FilterChip] = {}
        for key, text in (("all", "全部"), ("text", "文字"), ("img", "圖片"), ("link", "網址"),
                          ("file", "檔案")):
            chip = FilterChip(text, self)
            self.group.addButton(chip)
            lay.addWidget(chip)
            self.chips[key] = chip
            chip.clicked.connect(lambda _=False, k=key: self.filter_selected.emit(k))
        self.chips["all"].setChecked(True)
        # 標籤：按鈕顯示目前標籤，點開選單選擇
        self.tag_btn = QPushButton("# 標籤", self)
        self.tag_btn.setObjectName("tagFilterButton")
        self.tag_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.tag_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tag_btn.clicked.connect(self._show_tag_menu)
        lay.addSpacing(6)
        lay.addWidget(self.tag_btn)
        self._tags: list[tuple[str, int]] = []
        self._tag: str | None = None
        self._refresh_tag_btn()

    tag_selected = Signal(object)

    def set_tags(self, tags) -> None:
        self._tags = list(tags)
        self._refresh_tag_btn()

    def set_tag(self, tag) -> None:
        self._tag = tag
        self._refresh_tag_btn()

    def _refresh_tag_btn(self) -> None:
        if self._tag:
            self.tag_btn.setText(f"#{self._tag}  ✕")
            self.tag_btn.setProperty("active", True)
            self.tag_btn.setToolTip("點一下清除標籤篩選")
        else:
            self.tag_btn.setText("# 標籤 ▾")
            self.tag_btn.setProperty("active", False)
            self.tag_btn.setToolTip("依標籤篩選" if self._tags else "還沒有標籤：右鍵便利貼「標籤…」可加上")
        self.tag_btn.style().unpolish(self.tag_btn)
        self.tag_btn.style().polish(self.tag_btn)
        self.adjustSize()

    def _show_tag_menu(self) -> None:
        if self._tag:
            self.tag_selected.emit(None)
            return
        menu = theme.dark_menu(self)
        if not self._tags:
            a = menu.addAction("還沒有標籤")
            a.setEnabled(False)
        for tag, n in self._tags:
            a = menu.addAction(f"#{tag}    {n}")
            a.triggered.connect(lambda _=False, t=tag: self.tag_selected.emit(t))
        menu.exec(self.tag_btn.mapToGlobal(self.tag_btn.rect().bottomLeft()))

    def set_counts(self, counts: dict) -> None:
        for k, chip in self.chips.items():
            chip.set_count(counts.get(k, 0))
        self.adjustSize()

    def set_current(self, key: str) -> None:
        chip = self.chips.get(key)
        if chip and not chip.isChecked():
            chip.setChecked(True)


class HintBar(QLabel):
    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("hintBar")
        self.setTextFormat(Qt.TextFormat.RichText)
        self.set_zoom(1.0)

    def set_zoom(self, zoom: float) -> None:
        sep = f'<span style="color:{theme.hx("#3A3F48")}">&nbsp;&nbsp;│&nbsp;&nbsp;</span>'
        self.setText(
            f"拖曳便利貼可自由移動{sep}中鍵拖動版面{sep}Ctrl+F 搜尋{sep}"
            f'<span style="color:{theme.hx("#B9BDC6")}">{round(zoom * 100)}%</span>'
        )
        self.adjustSize()


class MiniMap(QWidget):
    """左下角小地圖：整個佈告欄的縮圖，點擊或拖曳快速移動畫面。開啟時一直顯示。"""
    MAX_W = 220
    MAX_H = 150

    def __init__(self, view: "BoardView"):
        super().__init__(view)
        self.view = view
        self.enabled_by_user = True
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("小地圖：點擊或拖曳移動畫面（空白處右鍵可關閉）")
        self._timer = QTimer(self)
        self._timer.setInterval(300)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self._dragging = False
        self.hide()

    def _extent(self) -> tuple[float, float]:
        b = self.view.board
        return max(1.0, b.width() / b.zoom), max(1.0, b.height() / b.zoom)

    def _scale(self) -> float:
        ew, eh = self._extent()
        return min((self.width() - 8) / ew, (self.height() - 8) / eh)

    def refresh(self) -> None:
        need = self.enabled_by_user
        if need:
            ew, eh = self._extent()
            s = min(self.MAX_W / ew, self.MAX_H / eh)
            size = (max(60, round(ew * s) + 8), max(40, round(eh * s) + 8))
            if (self.width(), self.height()) != size:
                self.resize(*size)
                self.view.place_overlays()
            if self.isHidden():
                self.show()
                self.view.place_overlays()
            # 內容或可見範圍有變才重畫（原本每 0.3 秒都整個重畫，閒置時也在耗 CPU）
            sig = self._content_sig()
            hs, vs, vp = self.view.horizontalScrollBar(), self.view.verticalScrollBar(), self.view.viewport()
            view = (hs.value(), vs.value(), vp.width(), vp.height())
            if sig != getattr(self, "_sig", None):
                self._sig = sig
                self._pix = None
                self._view = view
                self.update()
            elif view != getattr(self, "_view", None):
                self._view = view
                self.update()
        elif self.isVisible():
            self.hide()

    def _content_sig(self) -> tuple:
        b = self.view.board
        notes = tuple((round(w.note.x), round(w.note.y), round(w.note.width), round(w.logical_h),
                       w.note.color, w.dimmed, w.isHidden()) for w in b.notes.values())
        groups = tuple((round(g.group.x), round(g.group.y), round(g.logical_rect().width()), round(g.logical_rect().height()),
                        g.group.color) for g in b.groups.values())
        return (self.width(), self.height(), self.devicePixelRatioF(), theme.STYLE, round(b.zoom, 4),
                b.width(), b.height(), notes, groups)

    def invalidate(self) -> None:
        self._pix = None
        self._sig = None
        self.update()

    def paintEvent(self, e):  # noqa: N802
        dpr = self.devicePixelRatioF()
        pix = getattr(self, "_pix", None)
        if pix is None or pix.size() != QSize(round(self.width() * dpr), round(self.height() * dpr)):
            pix = QPixmap(round(self.width() * dpr), round(self.height() * dpr))
            pix.setDevicePixelRatio(dpr)
            pix.fill(Qt.GlobalColor.transparent)
            pp = QPainter(pix)
            self._paint_content(pp)
            pp.end()
            self._pix = pix
        p = QPainter(self)
        p.drawPixmap(0, 0, pix)
        b = self.view.board
        s = self._scale()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(4, 4)
        hs, vs, vp = self.view.horizontalScrollBar(), self.view.verticalScrollBar(), self.view.viewport()
        z = b.zoom
        view_r = QRectF(hs.value() / z * s, vs.value() / z * s, vp.width() / z * s, vp.height() / z * s)
        p.setBrush(theme.overlay(18))
        p.setPen(QPen(QColor(theme.TEXT_MAIN), 1.2))
        p.drawRect(view_r)
        p.end()

    def _paint_content(self, p: QPainter) -> None:
        b = self.view.board
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(theme.hx("#2E323A")), 1))
        p.setBrush(QColor(23, 25, 30, 225) if theme.MODE != "light" else QColor(255, 255, 255, 250))
        p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1, self.height() - 1), 8, 8)
        s = self._scale()
        p.translate(4, 4)
        for g in b.groups.values():
            r = g.logical_rect()
            col = QColor(theme.note_colors(g.group.color)["ac"])
            col.setAlphaF(0.55)
            p.setPen(QPen(col, 1))
            fill = QColor(col)
            fill.setAlphaF(0.10)
            p.setBrush(fill)
            p.drawRoundedRect(QRectF(r.x() * s, r.y() * s, r.width() * s, r.height() * s), 2, 2)
        p.setPen(Qt.PenStyle.NoPen)
        for w in b.notes.values():
            if w.isHidden():
                continue
            r = w.logical_rect()
            col = QColor(theme.note_colors(w.note.color)["ac"])
            col.setAlphaF(0.35 if w.dimmed else 0.85)
            p.setBrush(col)
            p.drawRoundedRect(QRectF(r.x() * s, r.y() * s, max(2.0, r.width() * s), max(2.0, r.height() * s)),
                              1.5, 1.5)

    def _jump(self, pos) -> None:
        s = self._scale()
        if s <= 0:
            return
        b = self.view.board
        lx, ly = (pos.x() - 4) / s, (pos.y() - 4) / s
        vp = self.view.viewport()
        self.view.horizontalScrollBar().setValue(round(lx * b.zoom - vp.width() / 2))
        self.view.verticalScrollBar().setValue(round(ly * b.zoom - vp.height() / 2))
        self.update()

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._jump(e.position())
        e.accept()

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._dragging:
            self._jump(e.position())
        e.accept()

    def mouseReleaseEvent(self, e):  # noqa: N802
        self._dragging = False
        e.accept()


class Toast(QFrame):
    undo_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("toast")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 8, 10, 8)
        lay.setSpacing(12)
        self.label = QLabel()
        self.label.setObjectName("toastText")
        self.undo_btn = QPushButton("復原")
        self.undo_btn.setObjectName("toastUndo")
        self.undo_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.undo_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.undo_btn.clicked.connect(self.undo_clicked)
        lay.addWidget(self.label)
        lay.addWidget(self.undo_btn)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        self.hide()

    def show_message(self, text: str, undo: bool = False, msec: int = 5000) -> None:
        self.label.setText(text)
        self.undo_btn.setVisible(undo)
        self.adjustSize()
        self.show()
        self.raise_()
        self._timer.start(msec)
        parent = self.parentWidget()
        if isinstance(parent, BoardView):
            parent.place_overlays()


# ====================================================================== 捲動容器
class BoardView(QScrollArea):
    def __init__(self, storage: Storage, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(False)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.viewport().setObjectName("boardViewport")
        self.apply_background()
        self._wheel_acc = 0

        self.board = Board(storage, self)
        self.setWidget(self.board)

        self.filter_bar = FilterBar(self)
        self.filter_bar.hide()          # 分類篩選列不顯示
        self.hint_bar = HintBar(self)
        self.hint_bar.hide()            # 右下提示列不顯示
        self.toast = Toast(self)
        self.minimap = MiniMap(self)
        self.minimap.enabled_by_user = bool(storage.get_setting("minimap", True))

        b = self.board
        b.counts_changed.connect(self.filter_bar.set_counts)
        b.filter_changed.connect(self.filter_bar.set_current)
        b.tags_changed.connect(self.filter_bar.set_tags)
        b.tag_filter_changed.connect(self.filter_bar.set_tag)
        self.filter_bar.filter_selected.connect(b.set_filter)
        self.filter_bar.tag_selected.connect(b.set_tag_filter)
        b.zoom_changed.connect(self._on_zoom_changed)
        b.undoable.connect(lambda t: self.toast.show_message(t, undo=True))
        b.message.connect(lambda t: self.toast.show_message(t, msec=2500))
        self.toast.undo_clicked.connect(b.undo)

    # ---------------------------------------------------------------- 座標
    def apply_background(self) -> None:
        """佈告欄底色。用 #boardViewport 限定範圍，避免樣式往下套到右鍵選單等子元件。"""
        self.viewport().setStyleSheet(f"#boardViewport {{ background:{theme.BOARD_BG}; }}")

    def visible_logical_center(self) -> QPointF:
        vp = self.viewport()
        z = self.board.zoom
        return QPointF((self.horizontalScrollBar().value() + vp.width() / 2) / z,
                       (self.verticalScrollBar().value() + vp.height() / 2) / z)

    def ensure_note_visible(self, w: NoteWidget) -> None:
        g = w.geometry()
        self.ensureVisible(g.center().x(), g.center().y(), g.width() // 2 + 20, g.height() // 2 + 20)

    def scroll_pos(self) -> tuple[int, int]:
        return self.horizontalScrollBar().value(), self.verticalScrollBar().value()

    def set_scroll_pos(self, x: int, y: int) -> None:
        self.horizontalScrollBar().setValue(int(x))
        self.verticalScrollBar().setValue(int(y))

    # ---------------------------------------------------------------- 縮放
    def set_zoom(self, zoom: float, anchor: QPointF | None = None) -> None:
        zoom = round(max(ZOOM_MIN, min(ZOOM_MAX, zoom)), 2)
        old = self.board.zoom
        if abs(zoom - old) < 1e-6:
            return
        vp = self.viewport()
        if anchor is None:
            anchor = QPointF(vp.width() / 2, vp.height() / 2)
        hs, vs = self.horizontalScrollBar(), self.verticalScrollBar()
        lx = (hs.value() + anchor.x()) / old
        ly = (vs.value() + anchor.y()) / old
        self.board.set_zoom(zoom)
        hs.setValue(round(lx * zoom - anchor.x()))
        vs.setValue(round(ly * zoom - anchor.y()))

    def zoom_step(self, steps: int, anchor: QPointF | None = None) -> None:
        current = round(self.board.zoom * 10) / 10
        self.set_zoom(current + 0.1 * steps, anchor)

    def _on_zoom_changed(self, zoom: float) -> None:
        self.hint_bar.set_zoom(zoom)
        self.place_overlays()

    def wheelEvent(self, e):  # noqa: N802
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self._wheel_acc += e.angleDelta().y()
            steps = int(self._wheel_acc / 120)
            if steps:
                self._wheel_acc -= steps * 120
                self.zoom_step(steps, e.position())
            e.accept()
            return
        super().wheelEvent(e)

    # ---------------------------------------------------------------- 浮動元件位置
    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        self.board.update_extent()
        self.place_overlays()

    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        self.place_overlays()

    def place_overlays(self) -> None:
        vp: QRect = self.viewport().geometry()
        m = 16
        if self.toast.isVisible():
            self.toast.adjustSize()
            self.toast.move(vp.right() - self.toast.width() - m + 1,
                            vp.bottom() - self.toast.height() - m + 1)
        if self.minimap.isVisible():
            self.minimap.move(vp.left() + m, vp.bottom() - self.minimap.height() - m + 1)
        for w in (self.hint_bar, self.minimap, self.toast):
            w.raise_()
