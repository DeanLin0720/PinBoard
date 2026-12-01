"""佈告欄的延伸功能：複製、框選、調整寬度、群組排序、Markdown、封存、重複提醒、連線、備份、文字辨識、主題。

以 mixin 的方式掛在 Board 上（使用 Board 的 notes / groups / storage 等屬性）。
"""
from __future__ import annotations

import calendar
import math
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QCursor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QApplication, QWidget

from . import theme
from .clipboard import NoteSpec

REPEAT_LABELS = {"": "不重複", "daily": "每天", "weekdays": "平日（週一～週五）", "weekly": "每週", "monthly": "每月"}
MIN_NOTE_W = 160.0
MAX_NOTE_W = 760.0
DUP_OFFSET = 24.0
SORT_OPTIONS = [
    ("title", "依標題（A→Z）"),
    ("created", "依建立時間（舊→新）"),
    ("created_desc", "依建立時間（新→舊）"),
    ("color", "依顏色"),
    ("due", "依提醒時間"),
    ("type", "依類型"),
]
THEME_OPTIONS = [("dark", "深色"), ("light", "淺色"), ("system", "跟隨 Windows")]


ALIGN_OPTIONS = [
    ("left", "靠左對齊"), ("hcenter", "水平置中對齊"), ("right", "靠右對齊"),
    ("top", "靠上對齊"), ("vcenter", "垂直置中對齊"), ("bottom", "靠下對齊"),
    ("hdist", "水平平均分佈"), ("vdist", "垂直平均分佈"),
]
DEFAULT_TEMPLATES = [
    {"name": "待辦清單", "type": "text", "title": "待辦", "body": "- [ ] \n- [ ] \n- [ ] ", "color": "yellow", "tags": ""},
    {"name": "會議紀錄", "type": "text", "title": "會議紀錄 {date}",
     "body": "**與會：**\n\n## 討論\n- \n\n## 決議\n- \n\n## 待辦\n- [ ] ", "color": "blue", "tags": "會議"},
    {"name": "每週回顧", "type": "text", "title": "第 {week} 週回顧",
     "body": "## 完成\n- \n\n## 學到\n- \n\n## 下週\n- [ ] ", "color": "green", "tags": "回顧"},
    {"name": "今日日誌", "type": "text", "title": "{date}（{weekday}）",
     "body": "## 今天\n- \n\n## 想法\n- ", "color": "purple", "tags": "日誌"},
]
_WEEKDAYS = "一二三四五六日"


def template_values(now: datetime | None = None) -> dict:
    now = now or datetime.now()
    return {"date": f"{now:%Y/%m/%d}", "time": f"{now:%H:%M}", "weekday": "週" + _WEEKDAYS[now.weekday()],
            "week": str(now.isocalendar()[1]), "month": str(now.month), "year": str(now.year)}


def fill_template(text: str, values: dict) -> str:
    """把 {date}、{time}、{weekday}、{week}、{month}、{year} 換成目前日期時間（其他大括號保留原樣）。"""
    for k, v in values.items():
        text = text.replace("{" + k + "}", v)
    return text


def clip_is_private(mime) -> bool:
    """密碼管理器等程式複製時會標記「不要記錄」：遵守這個標記。"""
    for f in mime.formats():
        if "ExcludeClipboardContentFromMonitorProcessing" in f or "Clipboard Viewer Ignore" in f:
            return True
        if "CanIncludeInClipboardHistory" in f or "CanUploadToCloudClipboard" in f:
            data = bytes(mime.data(f))
            if "CanIncludeInClipboardHistory" in f and data[:4] == b"\x00\x00\x00\x00":
                return True
    return False


# ================================================================== 重複提醒
def _add_month(dt: datetime, day: int) -> datetime:
    y, m = (dt.year + 1, 1) if dt.month == 12 else (dt.year, dt.month + 1)
    return dt.replace(year=y, month=m, day=min(day, calendar.monthrange(y, m)[1]))


def next_due(due_iso: str | None, repeat: str, now: datetime | None = None) -> str | None:
    """重複提醒的下一次時間（一定在 now 之後）；不重複或格式錯誤回傳 None。"""
    if not due_iso or repeat not in REPEAT_LABELS or not repeat:
        return None
    try:
        dt = datetime.fromisoformat(due_iso)
    except ValueError:
        return None
    now = now or datetime.now()
    anchor_day = dt.day
    for _ in range(5000):
        if dt > now:
            break
        if repeat == "daily":
            dt += timedelta(days=1)
        elif repeat == "weekdays":
            dt += timedelta(days=1)
            while dt.weekday() >= 5:
                dt += timedelta(days=1)
        elif repeat == "weekly":
            dt += timedelta(days=7)
        elif repeat == "monthly":
            dt = _add_month(dt, anchor_day)
    return dt.isoformat(timespec="seconds")


# ================================================================== Markdown
def _first_line(n) -> str:
    return n.title or (n.body.split("\n")[0] if n.body else "")


def note_markdown(n, storage) -> str:
    """一張便利貼轉成 Markdown。"""
    parts: list[str] = []
    if n.type == "section":
        return f"---\n\n### {n.title.strip() or '分區'}"
    if n.type == "text":
        if n.title.strip():
            parts.append(f"### {n.title.strip()}")
        if n.body.strip():
            parts.append(n.body.rstrip())
    elif n.type == "link":
        parts.append(f"- [{n.title or n.body}]({n.body})")
    elif n.type == "img":
        path = storage.image_file(n.image_path)
        url = QUrl.fromLocalFile(str(path)).toString() if path else ""
        parts.append(f"![{n.title or n.body or '圖片'}]({url})")
        if n.ocr_text.strip():
            parts.append("\n".join("> " + ln for ln in n.ocr_text.strip().split("\n")))
    elif n.type == "file":
        name = n.title or Path(n.body).name or n.body
        parts.append(f"- 📎 [{name}]({QUrl.fromLocalFile(n.body).toString()})")
    extra = []
    if n.due_at:
        from .note_widget import format_due
        extra.append(f"⏰ {format_due(n.due_at)}" + (f"（{REPEAT_LABELS.get(n.repeat, '')}）" if n.repeat else ""))
    if n.tag_list():
        extra.append(" ".join("#" + t for t in n.tag_list()))
    if extra:
        parts.append(" · ".join(extra))
    return "\n\n".join(parts)


# ================================================================== 連線圖層
def _edge_point(r: QRectF, toward: QPointF) -> QPointF:
    """從矩形中心往 toward 的射線與矩形邊的交點。"""
    c = r.center()
    dx, dy = toward.x() - c.x(), toward.y() - c.y()
    if abs(dx) < 1e-6 and abs(dy) < 1e-6:
        return c
    sx = (r.width() / 2) / abs(dx) if abs(dx) > 1e-6 else math.inf
    sy = (r.height() / 2) / abs(dy) if abs(dy) > 1e-6 else math.inf
    s = min(sx, sy)
    return QPointF(c.x() + dx * s, c.y() + dy * s)


class LinkLayer(QWidget):
    """畫便利貼之間的箭頭：在便利貼上方（群組內便利貼間距小，畫在下面會被擋住），不攔截滑鼠。
    起點畫小圓點、終點畫箭頭，外圍加一圈半透明描邊，壓在便利貼內容上也看得清楚。"""
    INSET = 6.0       # 端點稍微伸進便利貼裡，相鄰便利貼之間的短連線也看得出來

    def __init__(self, board):
        super().__init__(board)
        self.board = board
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        # 這個圖層蓋住整個佈告欄：整片重畫會連帶讓底下所有便利貼重畫，
        # 所以便利貼移動時只重畫跟它有關的連線範圍（上一次畫的位置＋新位置）。
        self._rects: dict[int, QRect] = {}
        self._pending_rect = QRect()

    def _segment(self, lid: int, s: int, d: int, sel=()):
        b = self.board
        a, c = b.notes.get(s), b.notes.get(d)
        if a is None or c is None or a.isHidden() or c.isHidden():
            return None
        ra, rc = a.logical_rect(), c.logical_rect()
        if ra.intersects(rc):
            return None
        k = self.INSET
        p1 = _edge_point(ra.adjusted(k, k, -k, -k), rc.center())
        p2 = _edge_point(rc.adjusted(k / 2, k / 2, -k / 2, -k / 2), ra.center())
        return (lid, p1, p2, theme.note_colors(a.note.color)["ac"], s in sel or d in sel)

    def segments(self):
        """[(連線 id, 起點, 終點, 顏色, 是否強調)]，邏輯座標。"""
        sel = getattr(self.board, "selection", set())
        out = []
        for lid, (s, d) in self.board.links.items():
            seg = self._segment(lid, s, d, sel)
            if seg is not None:
                out.append(seg)
        return out

    def _seg_rect(self, p1: QPointF, p2: QPointF) -> QRect:
        z = self.board.zoom
        m = 16 * max(z, 0.5) + 6          # 箭頭、圓點、描邊與強調時加粗的範圍
        return QRectF(QPointF(p1.x() * z, p1.y() * z), QPointF(p2.x() * z, p2.y() * z)).normalized() \
            .adjusted(-m, -m, m, m).toAlignedRect()

    def note_moved(self, nid: int) -> None:
        """便利貼移動／顯示／隱藏：只重畫跟它相連的連線（舊位置與新位置）。"""
        b = self.board
        if not b.links:
            return
        for lid, (s, d) in b.links.items():
            if nid != s and nid != d:
                continue
            old = self._rects.pop(lid, None)
            if old is not None:
                self.update(old)
            seg = self._segment(lid, s, d)
            if seg is not None:
                r = self._seg_rect(seg[1], seg[2])
                self._rects[lid] = r
                self.update(r)

    def pending_moved(self) -> None:
        """連線模式：跟著游標的虛線只重畫舊範圍與新範圍。"""
        b = self.board
        src = b.notes.get(b._link_from) if b._link_from is not None else None
        if not self._pending_rect.isNull():
            self.update(self._pending_rect)
        if src is None:
            self._pending_rect = QRect()
            return
        z = b.zoom
        c = src.logical_rect().center()
        cur = QPointF(self.mapFromGlobal(QCursor.pos()))
        self._pending_rect = QRectF(QPointF(c.x() * z, c.y() * z), cur).normalized() \
            .adjusted(-6, -6, 6, 6).toAlignedRect()
        self.update(self._pending_rect)

    @staticmethod
    def _halo() -> QColor:
        return QColor(0, 0, 0, 150) if theme.MODE != "light" else QColor(255, 255, 255, 220)

    def paintEvent(self, e):  # noqa: N802
        b = self.board
        if not b.links and b._link_from is None:
            return
        z = b.zoom
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        segs = sorted(self.segments(), key=lambda s: s[4])      # 強調的畫在最上面
        clip = e.rect()
        rects = {}
        for lid, p1, p2, col, hot in segs:
            r = self._seg_rect(p1, p2)
            rects[lid] = r
            if not r.intersects(clip):
                continue
            col = QColor(col)
            col.setAlpha(255 if hot else 225)
            self._arrow(p, QPointF(p1.x() * z, p1.y() * z), QPointF(p2.x() * z, p2.y() * z), col,
                        z * (1.35 if hot else 1.0), self._halo())
        self._rects = rects
        src = b.notes.get(b._link_from) if b._link_from is not None else None
        if src is not None:
            cur = QPointF(self.mapFromGlobal(QCursor.pos()))
            c = src.logical_rect().center()
            col = QColor(theme.note_colors(src.note.color)["ac"])
            p.setPen(QPen(col, 2 * z, Qt.PenStyle.DashLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(c.x() * z, c.y() * z), cur)
        p.end()

    @staticmethod
    def _arrow(p: QPainter, a: QPointF, b: QPointF, col: QColor, z: float, halo: QColor | None = None) -> None:
        length = math.hypot(b.x() - a.x(), b.y() - a.y())
        if length < 2:
            return
        ux, uy = (b.x() - a.x()) / length, (b.y() - a.y()) / length
        head = min(11 * z, length * 0.45)
        base = QPointF(b.x() - ux * head, b.y() - uy * head)
        nx, ny = -uy, ux
        w = head * 0.55
        tri = QPolygonF([b, QPointF(base.x() + nx * w, base.y() + ny * w),
                         QPointF(base.x() - nx * w, base.y() - ny * w)])
        dot = 3.2 * z
        if halo is not None:
            hw = 2 * z + 3.5
            p.setPen(QPen(halo, hw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.setBrush(halo)
            p.drawLine(a, base)
            p.drawPolygon(tri)
            p.drawEllipse(a, dot, dot)
        p.setPen(QPen(col, 2 * z, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(a, base)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawPolygon(tri)
        if halo is not None:
            p.drawEllipse(a, dot, dot)        # 起點小圓點：看得出是從哪張連出去


class SelectBand(QWidget):
    """框選範圍：半透明的強調色方框。
    元件比框大一圈（PAD），邊框畫在內側：Windows 縮放 125%／150% 時元件邊緣那一列像素
    可能被裁掉，邊框若剛好畫在邊緣就會缺一邊。"""
    PAD = 2

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

    def set_band(self, r) -> None:
        """r：框選範圍（父元件座標）。"""
        p = self.PAD
        self.setGeometry(r.adjusted(-p, -p, p, p))

    def paintEvent(self, e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        ac = QColor(theme.hx("#E8C547"))
        fill = QColor(ac)
        fill.setAlpha(30)
        box = QRectF(self.rect()).adjusted(self.PAD, self.PAD, -self.PAD, -self.PAD)
        p.fillRect(box, fill)
        # 四條邊各用實心矩形畫，寬度至少一個實體像素，不會因為縮放落在兩個像素之間而消失
        t = 1.0
        p.fillRect(QRectF(box.left(), box.top(), box.width(), t), ac)
        p.fillRect(QRectF(box.left(), box.bottom() - t, box.width(), t), ac)
        p.fillRect(QRectF(box.left(), box.top(), t, box.height()), ac)
        p.fillRect(QRectF(box.right() - t, box.top(), t, box.height()), ac)
        p.end()


# ================================================================== Mixin
class BoardFeatures:
    """Board 的延伸功能（需由 Board 在 __init__ 中呼叫 _init_features）。"""

    def _init_features(self) -> None:
        from .ocr import OcrRunner
        self.links: dict[int, tuple[int, int]] = {}
        self._link_from: int | None = None
        self._band: dict | None = None
        self._resize: dict | None = None
        self.link_layer = LinkLayer(self)
        self._band_frame = SelectBand(self)
        self._band_frame.hide()
        # 連線畫在便利貼上方（群組裡便利貼間距很小，畫在下面會被擋住）：
        # 任何便利貼改變上下層時，稍後把連線圖層再提到最上面。
        self._top_timer = QTimer(self)
        self._top_timer.setSingleShot(True)
        self._top_timer.setInterval(0)
        self._top_timer.timeout.connect(self.raise_top_layers)
        self._link_timer = QTimer(self)
        self._link_timer.setInterval(30)
        self._link_timer.timeout.connect(self.link_layer.pending_moved)
        self.ocr = OcrRunner(self)
        self.ocr.finished.connect(self._on_ocr)
        self._ocr_show: set[int] = set()
        self._init_clip_watch()
        self._auto: tuple | None = None
        self._auto_timer = QTimer(self)
        self._auto_timer.setInterval(16)
        self._auto_timer.timeout.connect(self._edge_tick)

    # ------------------------------------------------------------ 拖到邊緣自動捲動
    EDGE = 40          # 距離可視範圍邊緣多少 px 內開始捲動
    EDGE_MAX = 32      # 每次（16 ms）最多捲動幾 px

    def edge_scroll(self, gpos, replay) -> None:
        """拖曳中游標靠近或超出可視範圍邊緣時持續捲動畫面；每捲一次就用同一個游標位置呼叫 replay(gpos)，
        讓拖曳的東西留在游標下。replay 回傳 False 代表拖曳已結束。"""
        gpos = QPointF(gpos)
        self._auto = (gpos, replay)
        if self._edge_speed(gpos) != (0, 0):
            if not self._auto_timer.isActive():
                self._auto_timer.start()
        else:
            self._auto_timer.stop()

    def stop_edge_scroll(self) -> None:
        self._auto = None
        self._auto_timer.stop()

    def _edge_speed(self, gpos: QPointF) -> tuple[int, int]:
        vp = self.view.viewport()
        p = vp.mapFromGlobal(gpos)

        def axis(v: float, size: int) -> int:
            edge = min(self.EDGE, size / 4)
            if v < edge:
                depth = edge - v
                sign = -1
            elif v > size - edge:
                depth = v - (size - edge)
                sign = 1
            else:
                return 0
            return sign * round(min(self.EDGE_MAX, 2 + depth * 0.5))
        return axis(p.x(), vp.width()), axis(p.y(), vp.height())

    def _edge_tick(self) -> None:
        if self._auto is None:
            self._auto_timer.stop()
            return
        gpos, replay = self._auto
        sx, sy = self._edge_speed(gpos)
        if (sx, sy) == (0, 0):
            self.stop_edge_scroll()
            return
        hs, vs = self.view.horizontalScrollBar(), self.view.verticalScrollBar()
        before = (hs.value(), vs.value())
        hs.setValue(hs.value() + sx)
        vs.setValue(vs.value() + sy)
        if (hs.value(), vs.value()) != before and replay(gpos) is False:
            self.stop_edge_scroll()

    def resizeEvent(self, e):  # noqa: N802
        self.link_layer.setGeometry(0, 0, self.width(), self.height())
        super().resizeEvent(e)

    def schedule_top_raise(self) -> None:
        if not self._top_timer.isActive():
            self._top_timer.start()

    def raise_top_layers(self) -> None:
        """連線圖層在所有便利貼之上；框選框、合併提示再在它上面。"""
        self.link_layer.raise_()
        if self._band_frame.isVisible():
            self._band_frame.raise_()
        hint = getattr(self, "_merge_hint", None)
        if hint is not None and hint.isVisible():
            hint.raise_()

    def _notes_changed(self) -> None:
        self.refresh_group_counts()
        self.update_extent()
        self._emit_counts()
        self.link_layer.update()

    # ------------------------------------------------------------ 複製一份（Ctrl+D）
    def duplicate_selected(self) -> None:
        ws = [self.notes[i] for i in sorted(self.selection) if i in self.notes]
        if not ws:
            self.message.emit("先選取要複製的便利貼")
            return
        self.duplicate_notes(ws)

    def duplicate_notes(self, ws) -> list[int]:
        self._finish_anim()
        top = max((w.note.z for w in self.notes.values()), default=0)
        created, gs, free = [], {}, []
        for i, w in enumerate(sorted(ws, key=lambda w: (w.note.z, w.note.id))):
            n = w.note
            note = self.storage.add_note(type=n.type, title=n.title,
                                         body="" if n.type == "section" else n.body, color=n.color,
                                         image_path=n.image_path, x=n.x + DUP_OFFSET, y=n.y + DUP_OFFSET,
                                         width=n.width, z=top + 1 + i)
            extra = {"tags": n.tags, "hide_preview": 0 if n.type == "section" else n.hide_preview,
                     "ocr_text": n.ocr_text}
            self.storage.update_note(note.id, **extra)
            for k, v in extra.items():
                setattr(note, k, v)
            nw = self._make_widget(note)
            nw.raise_()
            created.append(note.id)
            g = self._group_at(nw.logical_rect().center())
            if g is not None and g.collapsed:
                self._add_to_collapsed(g, [nw])
            elif g is not None:
                gs[g.group.id] = g
            else:
                free.append(("n", note.id))
        self._raise_pinned()
        if gs:
            self.relayout_groups(list(gs.values()), dropped=set(created))
        if free:
            self.settle(last=free)
        self.set_selection({i for i in created if not self.notes[i].isHidden()})
        self._undo.append({"kind": "created", "notes": created})
        self._notes_changed()
        self.undoable.emit(f"已複製 {len(created)} 張便利貼")
        return created

    def _undo_created(self, entry) -> None:
        ids = [i for i in entry["notes"] if i in self.notes]
        gs = {g.group.id: g for i in ids if (g := self._group_at(self.notes[i].logical_rect().center())) is not None
              and not g.collapsed}
        for i in ids:
            w = self.notes.pop(i)
            w.hide()
            w.deleteLater()
            for hidden in self._collapsed_hidden.values():
                hidden.discard(i)
        self.selection -= set(ids)
        self.storage.soft_delete(ids)
        self.storage.delete_forever(ids)
        if gs:
            self.relayout_groups(list(gs.values()))
        self.message.emit(f"已復原：移除複製的 {len(ids)} 張便利貼")

    # ------------------------------------------------------------ 框選
    def band_press(self, e) -> None:
        ctrl = bool(e.modifiers() & Qt.KeyboardModifier.ControlModifier)
        self._band = {"origin": QPointF(e.position()), "base": set(self.selection) if ctrl else set(),
                      "active": False}

    def band_move(self, e) -> bool:
        b = self._band
        if b is None:
            return False
        pos = QPointF(e.position())
        if not b["active"]:
            if (pos - b["origin"]).manhattanLength() < QApplication.startDragDistance():
                return True
            b["active"] = True
            self._band_frame.show()
        self._band_frame.raise_()
        r = QRectF(b["origin"], pos).normalized()
        self._band_frame.set_band(r.toRect())
        z = self.zoom
        lr = QRectF(r.x() / z, r.y() / z, r.width() / z, r.height() / z)
        hit = {i for i, w in self.notes.items() if not w.isHidden() and lr.intersects(w.logical_rect())}
        sel = b["base"] | hit
        if sel != self.selection:
            self.set_selection(sel)
        from .board import _PosEvent
        self.edge_scroll(e.globalPosition(), lambda g, b=b: self._band is b and self.band_move(_PosEvent(g, self)))
        return True

    def band_release(self, e) -> bool:
        self.stop_edge_scroll()
        b, self._band = self._band, None
        if b is None:
            return False
        self._band_frame.hide()
        if b["active"] and len(self.selection) > 1:
            self.message.emit(f"已選取 {len(self.selection)} 張便利貼")
        return True

    # ------------------------------------------------------------ 調整寬度
    def begin_note_resize(self, w) -> None:
        self._finish_anim()
        self.ensure_selected(w)
        self.bring_to_front(w)
        self._resize = {"id": w.note.id, "w0": float(w.note.width)}

    def resize_note_live(self, w, width: float) -> None:
        width = float(round(max(MIN_NOTE_W, min(MAX_NOTE_W, width))))
        if abs(width - w.note.width) < 0.5:
            return
        w.note.width = width
        w.refresh()
        w.apply_geometry()

    def end_note_resize(self, w) -> None:
        r, self._resize = self._resize, None
        if r is None or abs(w.note.width - r["w0"]) < 0.5:
            return
        self.storage.update_note(w.note.id, width=w.note.width)
        self.after_note_resized(w)
        self.update_extent()

    def reset_note_width(self, w) -> None:
        default = theme.DEFAULT_WIDTH.get(w.note.type, 240.0)
        if abs(w.note.width - default) < 0.5:
            self.message.emit("已經是預設寬度")
            return
        self._finish_anim()
        w.note.width = default
        w.refresh()
        w.apply_geometry()
        self.storage.update_note(w.note.id, width=default)
        self.after_note_resized(w)
        self.update_extent()

    # ------------------------------------------------------------ 群組內排序
    @staticmethod
    def _sort_key(key: str):
        types = ["text", "link", "img", "file"]
        if key == "title":
            return lambda w: (_first_line(w.note).casefold(), w.note.created_at)
        if key in ("created", "created_desc"):
            return lambda w: (w.note.created_at, w.note.id)
        if key == "color":
            return lambda w: (theme.COLOR_ORDER.index(w.note.color) if w.note.color in theme.COLOR_ORDER else 99,
                              w.note.created_at)
        if key == "due":
            return lambda w: (w.note.due_at is None, w.note.due_at or "", w.note.created_at)
        return lambda w: (types.index(w.note.type) if w.note.type in types else 9, w.note.created_at)

    def sort_group(self, g, key: str) -> None:
        self.expand_group(g)
        ws = self.group_members(g)
        if not ws:
            self.message.emit("這個群組裡沒有便利貼")
            return
        if any(w.note.type == "section" for w in ws):
            self._sort_within_sections(g, key)
            return
        from .board import ARRANGE_GAP, GROUP_PAD
        snapshot = self._snapshot()
        ws = sorted(ws, key=self._sort_key(key), reverse=(key == "created_desc"))
        col_w = max(w.note.width for w in ws)
        cols = max(1, int((g.group.width - 2 * GROUP_PAD + ARRANGE_GAP) // (col_w + ARRANGE_GAP)))
        self._layout_into(g, ws, min(cols, len(ws)))
        label = dict(SORT_OPTIONS).get(key, "")
        self._commit_layout(snapshot, [], f"已將群組「{g.group.name}」{label}排序")
        self.settle(first=[("g", g.group.id)])

    # ------------------------------------------------------------ 分區標題
    # 群組裡的一列標題：同一欄、標題下方到下一個分區標題之前的便利貼就是這一區。
    # 收合時把這一區的便利貼藏起來（id 依順序記在標題的 body，hide_preview=1 表示收合），
    # 藏起來的便利貼疊在標題的位置，跟著標題／群組一起移動，展開時再依原順序排回標題下方。
    def _section_hidden_map(self) -> dict:
        out = {}
        for i, w in self.notes.items():
            if w.note.type == "section" and w.note.hide_preview:
                ids = [x for x in w.section_hidden_ids() if x in self.notes and x != i]
                if ids:
                    out[i] = ids
        return out

    def _section_hidden_ids(self) -> set:
        return {i for ids in self._section_hidden_map().values() for i in ids}

    def _section_hidden_of(self, nid: int) -> list:
        w = self.notes.get(nid)
        if w is None:
            return []
        return [x for x in w.section_hidden_ids() if x in self.notes and x != nid]

    def _apply_sections(self) -> None:
        """把收合分區裡的便利貼藏起來（載入、復原後）。"""
        hidden = self._section_hidden_ids()
        for i in hidden:
            self.notes[i].hide()
        if hidden & self.selection:
            self.set_selection(self.selection - hidden)

    @staticmethod
    def _hidden_pos(header_xy, w) -> tuple:
        from .note_widget import SECTION_H
        hx, hy = header_xy
        return (hx, hy + SECTION_H / 2 - w.logical_h / 2)

    def _snap_section_hidden(self) -> None:
        for hid, ids in self._section_hidden_map().items():
            h = self.notes[hid]
            for i in ids:
                w = self.notes[i]
                w.note.x, w.note.y = self._hidden_pos((h.note.x, h.note.y), w)
                w.apply_geometry()

    def _section_members(self, h) -> list:
        """分區標題底下：同一欄、到下一個分區標題為止的便利貼（由上到下）。"""
        g = self._group_at(h.logical_rect().center())
        if g is None:
            return []
        hidden = self._section_hidden_ids()
        col = sorted((w for w in self.group_members(g)
                      if w is not h and w.note.id not in hidden
                      and abs(w.note.x - h.note.x) < 2 and w.note.y > h.note.y),
                     key=lambda w: w.note.y)
        out = []
        for w in col:
            if w.note.type == "section":
                break
            out.append(w)
        return out

    def toggle_section(self, h) -> None:
        if h.section_collapsed():
            self.expand_section(h)
        else:
            self.collapse_section(h)

    def collapse_section(self, h) -> None:
        self._finish_anim()
        g = self._group_at(h.logical_rect().center())
        if g is None:
            self.message.emit("分區標題要放在群組裡才能收合")
            return
        ws = self._section_members(h)
        if not ws:
            self.message.emit("這個分區底下還沒有便利貼")
            return
        h.note.hide_preview = 1
        h.note.body = ",".join(str(w.note.id) for w in ws)
        self.storage.update_note(h.note.id, hide_preview=1, body=h.note.body)
        h.refresh()
        self._apply_sections()
        self.relayout_groups([g])

    def expand_section(self, h, relayout: bool = True) -> None:
        from .board import ARRANGE_GAP
        self._finish_anim()
        ids = self._section_hidden_of(h.note.id)
        h.note.hide_preview = 0
        h.note.body = ""
        self.storage.update_note(h.note.id, hide_preview=0, body="")
        h.refresh()
        g = self._group_at(h.logical_rect().center())
        members = {w.note.id for w in self.group_members(g)} if g is not None else set()
        ws = [self.notes[i] for i in ids]
        moved = []
        if ws:
            total = sum(w.logical_h + ARRANGE_GAP for w in ws)
            if g is not None:
                # 同一欄、標題下方的便利貼往下移，讓出這一區的位置
                for i in members:
                    o = self.notes[i]
                    if o is not h and i not in ids and abs(o.note.x - h.note.x) < 2 and o.note.y > h.note.y:
                        o.note.y += total
                        o.apply_position()
                        moved.append(o)
            y = h.note.y + h.logical_h + ARRANGE_GAP
            for w in ws:
                w.note.x, w.note.y = h.note.x, y
                w.apply_geometry()
                y += w.logical_h + ARRANGE_GAP
                self._apply_visibility(w)
                moved.append(w)
            self.storage.update_positions([(w.note.id, w.note.x, w.note.y) for w in moved])
        if relayout:
            if g is not None and not g.collapsed:
                self.relayout_groups([g], members={g.group.id: members | set(ids)})
            else:
                self.settle(first=[("n", h.note.id)])
        self.refresh_group_counts()

    def _open_sections_for(self, ids) -> None:
        """刪除／封存／移走分區標題前先展開，藏起來的便利貼才不會跟著消失。"""
        ids = set(ids)
        for hid, hidden in self._section_hidden_map().items():
            if hid in ids and not set(hidden) <= ids:
                self.expand_section(self.notes[hid])
        self._finish_anim()

    def rename_section(self, h) -> None:
        text, ok = theme.ask_text(self.window(), "分區標題", "名稱：", h.note.title)
        if ok:
            h.note.title = text.strip()
            self.storage.update_note(h.note.id, title=h.note.title)
            h.refresh()

    def _new_section(self, g, x: float, y: float, width: float, name: str):
        from .board import ARRANGE_GAP  # noqa: F401
        top = max((w.note.z for w in self.notes.values()), default=0)
        note = self.storage.add_note(type="section", title=name, body="", color=g.group.color if g else "yellow",
                                     image_path=None, x=max(0.0, x), y=max(0.0, y), width=width, z=top + 1)
        w = self._make_widget(note)
        w.raise_()
        if g is not None and not g.collapsed:
            self.relayout_groups([g], dropped={note.id})
        else:
            self.settle(last=[("n", note.id)])
        self._emit_counts()
        self.set_selection(set())
        return w

    def _ask_section_name(self):
        text, ok = theme.ask_text(self.window(), "新增分區標題", "名稱（例如：進行中、已完成）：")
        return text.strip() if ok else None

    def add_section_in_group(self, g, pos) -> None:
        """在群組裡點的位置新增分區標題（放進最近的一欄）。"""
        name = self._ask_section_name()
        if name is None:
            return
        self.expand_group(g)
        r = g.full_rect()
        from .board import GROUP_HEADER
        y = max(pos.y(), r.top() + GROUP_HEADER + 1)
        cols = sorted({round(w.note.x) for w in self.group_members(g)})
        width = 240.0
        same = [w for w in self.group_members(g) if cols and round(w.note.x) == min(cols, key=lambda c: abs(c + 120 - pos.x()))]
        if same:
            width = max(w.note.width for w in same)
        self._new_section(g, pos.x() - width / 2, y - 19, width, name)

    def add_section_above(self, w) -> None:
        """在這張便利貼上方插入分區標題。"""
        g = self._group_at(w.logical_rect().center())
        name = self._ask_section_name()
        if name is None:
            return
        self._new_section(g, w.note.x, w.note.y - 1, w.note.width, name)

    def show_section_menu(self, h, global_pos) -> None:
        from . import icons
        dim = theme.TEXT_DIM
        menu = theme.dark_menu(self)
        collapsed = h.section_collapsed()
        act_rename = menu.addAction(icons.icon("edit", dim), "重新命名…")
        act_toggle = menu.addAction(icons.icon("chevron-down" if collapsed else "chevron-right", dim),
                                    "展開分區" if collapsed else "收合分區")
        color_menu = theme.dark_menu(menu, "變更顏色")
        color_menu.setIcon(icons.icon("palette", dim))
        color_actions = {}
        for name in theme.COLOR_ORDER:
            a = color_menu.addAction(icons.color_dot_icon(theme.NOTE_COLORS[name]["ac"]), theme.COLOR_LABELS[name])
            a.setCheckable(True)
            a.setChecked(h.note.color == name)
            color_actions[a] = name
        self._custom_color_items(color_menu, color_actions, [h.note.color])
        menu.addMenu(color_menu)
        act_md = menu.addAction(icons.icon("copy", dim), "這一區複製成 Markdown")
        menu.addSeparator()
        act_del = menu.addAction(icons.icon("trash", "#E06C6C"), "刪除分區標題（保留便利貼）")
        chosen = menu.exec(global_pos)
        if chosen is None:
            return
        if chosen is act_rename:
            self.rename_section(h)
        elif chosen is act_toggle:
            self.toggle_section(h)
        elif chosen in color_actions:
            name = self._resolve_color_choice(color_actions[chosen], h.note.color)
            if name:
                self.set_color([h], name)
        elif chosen is act_md:
            ws = [h] + (self._section_members(h) if not collapsed else [])
            self.copy_markdown(ws)
        elif chosen is act_del:
            self.delete_notes([h.note.id])

    def _sort_within_sections(self, g, key: str) -> None:
        """有分區標題的群組：各欄的分區順序不變，只在每一區裡排序。"""
        from .board import ARRANGE_GAP
        snapshot = self._snapshot()
        hmap = self._section_hidden_map()
        hidden = {i for ids in hmap.values() for i in ids}
        members = self.group_members(g)
        kf = self._sort_key(key)
        rev = key == "created_desc"
        cols: dict = {}
        for w in members:
            if w.note.id not in hidden:
                cols.setdefault(round(w.note.x), []).append(w)
        for col in cols.values():
            col.sort(key=lambda w: w.note.y)
            y = col[0].note.y
            order, seg = [], []
            for w in col + [None]:
                if w is None or w.note.type == "section":
                    order.extend(sorted(seg, key=kf, reverse=rev))
                    seg = []
                    if w is not None:
                        order.append(w)
                else:
                    seg.append(w)
            for w in order:
                w.note.y = y
                w.apply_position()
                y += w.logical_h + ARRANGE_GAP
        for hid, ids in hmap.items():          # 收合的分區裡也照同樣方式排序
            h = self.notes[hid]
            h.note.body = ",".join(str(w.note.id) for w in sorted((self.notes[i] for i in ids), key=kf, reverse=rev))
            self.storage.update_note(hid, body=h.note.body)
        self._snap_section_hidden()
        label = dict(SORT_OPTIONS).get(key, "")
        self._commit_layout(snapshot, [], f"已在群組「{g.group.name}」的各分區內{label}排序")
        self.relayout_groups([g], members={g.group.id: {w.note.id for w in members}})

    # ------------------------------------------------------------ Markdown
    @staticmethod
    def _reading_order(ws):
        return sorted(ws, key=lambda w: (round(w.note.y / 40), w.note.x))

    def markdown_for(self, ws, columns: bool = False) -> str:
        """columns：依欄（由左到右、欄內由上到下）排序，有分區標題的群組用這個才不會把各欄混在一起。
        收合分區裡藏起來的便利貼接在自己的分區標題後面。"""
        hmap = self._section_hidden_map()
        hidden = {i for ids in hmap.values() for i in ids}
        vis = [w for w in ws if w.note.id not in hidden]
        order = sorted(vis, key=lambda w: (round(w.note.x), w.note.y)) if columns else self._reading_order(vis)
        out = []
        for w in order:
            out.append(w)
            out.extend(self.notes[i] for i in hmap.get(w.note.id, ()))
        return "\n\n".join(md for w in out if (md := note_markdown(w.note, self.storage)))

    def group_markdown(self, g) -> str:
        ws = self.group_members(g)
        if g.collapsed:
            ws = [self.notes[i] for i in self._collapsed_hidden.get(g.group.id, set()) if i in self.notes]
        body = self.markdown_for(ws, columns=any(w.note.type == "section" for w in ws))
        return f"## {g.group.name or '群組'}" + (f"\n\n{body}" if body else "")

    def board_markdown(self) -> str:
        name = next((b.name for b in self.storage.all_boards() if b.id == self.storage.board_id), "佈告欄")
        parts = [f"# {name}"]
        in_group: set[int] = set()
        for g in sorted(self.groups.values(), key=lambda g: (round(g.group.y / 40), g.group.x)):
            members = self.group_members(g) if not g.collapsed else \
                [self.notes[i] for i in self._collapsed_hidden.get(g.group.id, set()) if i in self.notes]
            in_group |= {w.note.id for w in members}
            parts.append(self.group_markdown(g))
        free = [w for i, w in self.notes.items() if i not in in_group]
        if free:
            if self.groups:
                parts.append("## 其他")
            parts.append(self.markdown_for(free))
        return "\n\n".join(parts) + "\n"

    def _copy_text(self, text: str, msg: str) -> None:
        QApplication.clipboard().setText(text)
        self.message.emit(msg)

    def copy_markdown(self, ws) -> None:
        self._copy_text(self.markdown_for(ws) + "\n", f"已將 {len(ws)} 張便利貼複製成 Markdown")

    def copy_group_markdown(self, g) -> None:
        self._copy_text(self.group_markdown(g) + "\n", f"已將群組「{g.group.name}」複製成 Markdown")

    def copy_board_markdown(self) -> None:
        self._copy_text(self.board_markdown(), "已將整個佈告欄複製成 Markdown")

    # ------------------------------------------------------------ 封存
    def archive_notes(self, ws) -> None:
        ids = [w.note.id for w in ws if w.note.id in self.notes]
        if not ids:
            return
        self._open_sections_for(ids)
        self._finish_anim()
        src = {g.group.id: g for w in ws if (g := self._group_at(w.logical_rect().center())) is not None
               and not g.collapsed}
        self.storage.set_archived(ids, True)
        for i in ids:
            w = self.notes.pop(i)
            w.hide()
            w.deleteLater()
            for hidden in self._collapsed_hidden.values():
                hidden.discard(i)
        self.selection -= set(ids)
        if src:
            self.relayout_groups(list(src.values()))
        self._undo.append({"kind": "archive", "notes": ids})
        self._notes_changed()
        self.undoable.emit(f"已封存 {len(ids)} 張便利貼（空白處右鍵「封存」可取回）")

    def unarchive(self, ids) -> None:
        self.storage.set_archived(ids, False)
        self._bring_back(ids, "已取回 {n} 張封存的便利貼")

    def _undo_archive(self, entry) -> None:
        self.storage.set_archived(entry["notes"], False)
        self._bring_back(entry["notes"], "已復原：取消封存 {n} 張便利貼")

    def open_archive(self) -> None:
        from .trash_dialog import TrashDialog
        TrashDialog(self, mode="archive").exec()

    # ------------------------------------------------------------ 重複提醒
    def set_repeat(self, ws, repeat: str) -> None:
        ws = [w for w in ws if w.note.due_at]
        if not ws:
            self.message.emit("先設定提醒時間，才能設定重複")
            return
        for w in ws:
            w.note.repeat = repeat
            self.storage.update_note(w.note.id, repeat=repeat)
            w.update()
        self.message.emit("已取消重複提醒" if not repeat else f"提醒會{REPEAT_LABELS[repeat]}重複")

    # ------------------------------------------------------------ 連線
    def load_links(self) -> None:
        self.links = {lid: (s, d) for lid, s, d in self.storage.all_links()}
        self.link_layer.setGeometry(0, 0, self.width(), self.height())
        self.link_layer.update()

    def start_link(self, w) -> None:
        self._link_from = w.note.id
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._link_timer.start()
        self.message.emit("點另一張便利貼來建立連線（Esc 或點空白處取消）")

    def cancel_link(self) -> bool:
        if self._link_from is None:
            return False
        self._link_from = None
        self._link_timer.stop()
        self.unsetCursor()
        self.link_layer.update()
        toast = getattr(self.view, "toast", None)
        if toast is not None and toast.isVisible() and toast.label.text().startswith("點另一張便利貼"):
            toast.hide()     # 連線模式的提示不要在取消後還留著
        return True

    def finish_link(self, w) -> bool:
        """連線模式中按下便利貼：建立連線。回傳 True 表示已處理（不要開始拖曳）。"""
        if self._link_from is None:
            return False
        src = self._link_from
        self.cancel_link()
        if src == w.note.id or src not in self.notes:
            self.message.emit("已取消連線")
            return True
        self.link_notes(self.notes[src], w)
        return True

    def link_notes(self, a, b) -> None:
        lid = self.storage.add_link(a.note.id, b.note.id)
        if lid is None:
            self.message.emit("這兩張便利貼已經連線了")
            return
        self.links[lid] = (a.note.id, b.note.id)
        self.link_layer.update()
        self.message.emit("已建立連線（右鍵便利貼 →「連線」可移除）")

    def links_of(self, nid: int) -> list[tuple[int, int]]:
        """[(連線 id, 另一端的便利貼 id)]"""
        out = []
        for lid, (s, d) in self.links.items():
            if s == nid and d in self.notes:
                out.append((lid, d))
            elif d == nid and s in self.notes:
                out.append((lid, s))
        return out

    def remove_link(self, lid: int) -> None:
        self.storage.remove_link(lid)
        self.links.pop(lid, None)
        self.link_layer.update()
        self.message.emit("已移除連線")

    def remove_links_of(self, ws) -> None:
        ids = {w.note.id for w in ws}
        gone = [lid for lid, (s, d) in self.links.items() if s in ids or d in ids]
        for lid in gone:
            self.storage.remove_link(lid)
            self.links.pop(lid, None)
        self.link_layer.update()
        self.message.emit(f"已移除 {len(gone)} 條連線")

    # ------------------------------------------------------------ 備份
    def backup_keep(self) -> int:
        try:
            return max(1, int(self.storage.get_setting("backup_keep", 14)))
        except (TypeError, ValueError):
            return 14

    def backup_now(self, quiet: bool = False):
        try:
            path = self.storage.backup(keep=self.backup_keep())
        except Exception as ex:  # noqa: BLE001
            self.message.emit(f"備份失敗：{ex}")
            return None
        if not quiet:
            self.message.emit(f"已備份到 backups\\{path.name}")
        return path

    def open_backups(self) -> None:
        from .backup_dialog import BackupDialog
        BackupDialog(self).exec()

    def reload_all(self) -> None:
        """資料庫被換掉（還原備份）後重新載入畫面。"""
        self._unload()
        self.filter_type = "all"
        self.tag_filter = None
        self.load_notes()
        self.filter_changed.emit("all")
        self.tag_filter_changed.emit(None)
        self.boards_changed.emit()
        self.board_switched.emit(self.storage.board_id)

    # ------------------------------------------------------------ 圖片文字辨識
    def ocr_note(self, w, show: bool = True) -> None:
        from .ocr import available
        if not available():
            if show:
                self.message.emit("文字辨識只支援 Windows")
            return
        path = w.image_file()
        if not path or not path.is_file():
            if show:
                self.message.emit("找不到圖片檔")
            return
        if show:
            self._ocr_show.add(w.note.id)
            self.message.emit("正在辨識圖片文字…")
        self.ocr.recognize(w.note.id, str(path))

    def _on_ocr(self, nid, text: str, err: str) -> None:
        show = nid in self._ocr_show
        self._ocr_show.discard(nid)
        if err:
            if show:
                self.message.emit(err)
            return
        self.storage.update_note(nid, ocr_text=text)
        w = self.notes.get(nid)
        if w is not None:
            w.note.ocr_text = text
            self._apply_visibility(w)
        if not show:
            return
        if not text:
            self.message.emit("圖片裡沒有辨識到文字")
            return
        if w is not None:
            from .backup_dialog import OcrDialog
            OcrDialog(self, w, text).exec()

    def text_note_from(self, w, text: str) -> None:
        """把辨識出來的文字建立成文字便利貼，放在圖片旁邊。"""
        r = w.logical_rect()
        title = f"{w.note.title or '圖片'} 的文字"
        self.add_from_spec(NoteSpec("text", title, text), QPointF(r.right() + 16, r.top()))

    # ------------------------------------------------------------ 主題
    def set_theme_pref(self, pref: str) -> None:
        self.storage.set_setting("theme", pref)
        self.apply_theme_mode(theme.resolve_mode(pref))

    def apply_theme_mode(self, mode: str) -> None:
        theme.apply_theme(QApplication.instance(), mode)
        self.view.apply_background()
        for w in self.notes.values():
            w.refresh()
        for g in self.groups.values():
            g.update()
        fb = self.view.filter_bar
        for chip in fb.chips.values():
            chip._restyle(chip.isChecked())
        self.view.hint_bar.set_zoom(self.zoom)
        self.view.minimap.invalidate()
        self.update()
        self.theme_changed.emit(theme.MODE)

    # ------------------------------------------------------------ 自訂顏色與字體大小
    def _custom_color_items(self, color_menu, color_actions: dict, current: list[str]) -> None:
        """顏色選單後面加上：目前使用中的自訂顏色、最近用過的自訂顏色，以及「自訂顏色…」。"""
        from . import icons
        recent = [c for c in (self.storage.get_setting("recent_colors", []) or []) if theme.is_custom_color(c)]
        customs = [c for c in dict.fromkeys(current + recent) if theme.is_custom_color(c)][:6]
        color_menu.addSeparator()
        for c in customs:
            a = color_menu.addAction(icons.color_dot_icon(theme.note_colors(c)["ac"].name()), theme.color_label(c))
            a.setCheckable(True)
            a.setChecked(all(x == c for x in current))
            color_actions[a] = c
        color_actions[color_menu.addAction(icons.icon("palette", theme.TEXT_DIM), "自訂顏色…")] = "__custom__"

    def _resolve_color_choice(self, name: str, current: str) -> str | None:
        if name != "__custom__":
            return name
        from .note_editor import pick_custom_color
        hexcode = pick_custom_color(self.window(), current)
        if hexcode:
            recent = [hexcode] + [c for c in (self.storage.get_setting("recent_colors", []) or []) if c != hexcode]
            self.storage.set_setting("recent_colors", recent[:6])
        return hexcode

    def set_font_scale(self, scale: float) -> None:
        self.storage.set_setting("font_scale", scale)
        self.apply_font_scale(scale)
        label = dict(theme.FONT_SCALES).get(scale, "")
        self.message.emit(f"便利貼字體大小：{label}")

    def apply_font_scale(self, scale: float) -> None:
        self._finish_anim()
        theme.FONT_SCALE = float(scale)
        for w in self.notes.values():
            w.refresh()
        gs = [g for g in self.groups.values() if not g.collapsed]
        free = [("n", i) for i, w in self.notes.items()
                if not self._is_collapsed_hidden(i) and self._group_at(w.logical_rect().center()) is None]
        if gs:
            self.relayout_groups(gs)
        if free:
            self.settle(first=free)
        self._finish_anim()
        self.update_extent()
        self.link_layer.update()

    # ------------------------------------------------------------ 對齊與平均分佈
    def align_notes(self, ws, how: str) -> None:
        """多選的便利貼對齊或平均分佈（只處理不在群組裡、沒有釘選的便利貼）。"""
        self._finish_anim()
        cand = [w for w in ws if w.note.id in self.notes and not self._is_collapsed_hidden(w.note.id)]
        free = [w for w in cand if not w.note.pinned and self._group_at(w.logical_rect().center()) is None]
        skipped = len(cand) - len(free)
        need = 3 if how in ("hdist", "vdist") else 2
        if len(free) < need:
            self.message.emit(f"至少要選 {need} 張不在群組裡、沒有釘選的便利貼"
                              + ("（群組內的便利貼會自動排列）" if skipped else ""))
            return
        from .board import ARRANGE_GAP
        snapshot = self._snapshot()
        rs = {w.note.id: w.logical_rect() for w in free}
        left = min(r.left() for r in rs.values())
        right = max(r.right() for r in rs.values())
        top = min(r.top() for r in rs.values())
        bottom = max(r.bottom() for r in rs.values())
        pos = {}
        if how in ("hdist", "vdist"):
            horiz = how == "hdist"
            order = sorted(free, key=lambda w: (rs[w.note.id].left() if horiz else rs[w.note.id].top()))
            sizes = [rs[w.note.id].width() if horiz else rs[w.note.id].height() for w in order]
            span = (right - left) if horiz else (bottom - top)
            gap = max(ARRANGE_GAP, (span - sum(sizes)) / (len(order) - 1))
            cur = left if horiz else top
            for w, size in zip(order, sizes):
                r = rs[w.note.id]
                pos[w.note.id] = (cur, r.top()) if horiz else (r.left(), cur)
                cur += size + gap
        else:
            for w in free:
                r = rs[w.note.id]
                x, y = r.left(), r.top()
                if how == "left":
                    x = left
                elif how == "right":
                    x = right - r.width()
                elif how == "hcenter":
                    x = (left + right) / 2 - r.width() / 2
                elif how == "top":
                    y = top
                elif how == "bottom":
                    y = bottom - r.height()
                elif how == "vcenter":
                    y = (top + bottom) / 2 - r.height() / 2
                pos[w.note.id] = (x, y)
            # 對齊後彼此重疊時，沿另一個方向依原本順序錯開
            if how in ("left", "right", "hcenter"):
                order = sorted(free, key=lambda w: rs[w.note.id].top())
                cur = None
                for w in order:
                    x, y = pos[w.note.id]
                    if cur is not None and y < cur:
                        y = cur
                    pos[w.note.id] = (x, y)
                    cur = y + rs[w.note.id].height() + ARRANGE_GAP
            else:
                order = sorted(free, key=lambda w: rs[w.note.id].left())
                cur = None
                for w in order:
                    x, y = pos[w.note.id]
                    if cur is not None and x < cur:
                        x = cur
                    pos[w.note.id] = (x, y)
                    cur = x + rs[w.note.id].width() + ARRANGE_GAP
        for w in free:
            w.note.x, w.note.y = max(0.0, pos[w.note.id][0]), max(0.0, pos[w.note.id][1])
            w.apply_geometry()
        label = dict(ALIGN_OPTIONS).get(how, "對齊")
        self._commit_layout(snapshot, [], f"已{label} {len(free)} 張便利貼" + (f"（略過群組內 {skipped} 張）" if skipped else ""))
        self.settle(first=[("n", w.note.id) for w in free])
        self.link_layer.update()

    # ------------------------------------------------------------ 範本
    def templates(self) -> list[dict]:
        t = self.storage.get_setting("templates")
        if not isinstance(t, list):
            t = [dict(x) for x in DEFAULT_TEMPLATES]
        return t

    def _save_templates(self, items: list[dict]) -> None:
        self.storage.set_setting("templates", items)

    def save_as_template(self, w) -> None:
        n = w.note
        default = (n.title or _first_line(n) or "我的範本")[:30]
        name, ok = theme.ask_text(self.window(), "存成範本", "範本名稱：", text=default)
        if not ok or not name.strip():
            return
        name = name.strip()[:40]
        items = [t for t in self.templates() if t.get("name") != name]
        items.append({"name": name, "type": n.type if n.type in ("text", "link") else "text",
                      "title": n.title, "body": n.body if n.type in ("text", "link") else "",
                      "color": n.color, "tags": n.tags})
        self._save_templates(items)
        self.message.emit(f"已存成範本「{name}」（空白處右鍵 →「從範本新增」）")

    def delete_template(self, name: str) -> None:
        self._save_templates([t for t in self.templates() if t.get("name") != name])
        self.message.emit(f"已刪除範本「{name}」")

    def new_from_template(self, t: dict, pos: QPointF | None = None):
        vals = template_values()
        title = fill_template(t.get("title", ""), vals)
        body = fill_template(t.get("body", ""), vals)
        ntype = t.get("type", "text") if t.get("type") in ("text", "link") else "text"
        w = self.add_from_spec(NoteSpec(ntype, title, body), pos, color=t.get("color") or None)
        if t.get("tags"):
            w.note.tags = t["tags"]
            self.storage.update_note(w.note.id, tags=t["tags"])
            w.refresh()
            self.after_note_resized(w)
            self._emit_counts()
        self.view.ensure_note_visible(w)
        return w

    def _template_menu(self, parent_menu, pos: QPointF | None):
        """「從範本新增」子選單，回傳 {action: (動作, 值)}。"""
        from . import icons
        m = theme.dark_menu(parent_menu, "從範本新增")
        m.setIcon(icons.icon("template", theme.TEXT_DIM))
        acts = {}
        items = self.templates()
        for t in items:
            acts[m.addAction(t.get("name", "範本"))] = ("new", t)
        if items:
            m.addSeparator()
            dm = theme.dark_menu(m, "刪除範本")
            for t in items:
                acts[dm.addAction(t.get("name", "範本"))] = ("delete", t.get("name"))
            m.addMenu(dm)
        if self.storage.get_setting("templates") is not None:
            acts[m.addAction("恢復預設範本")] = ("reset", None)
        parent_menu.addMenu(m)
        return acts

    def run_template_action(self, kind: str, value, pos: QPointF | None) -> None:
        if kind == "new":
            self.new_from_template(value, pos)
        elif kind == "delete":
            self.delete_template(value)
        elif kind == "reset":
            self.storage.set_setting("templates", None)
            self.message.emit("已恢復預設範本")

    # ------------------------------------------------------------ 修改歷史
    def record_history(self, w) -> None:
        """內容即將被修改：先把目前內容存一份。"""
        self.storage.add_history(w.note)

    def open_history(self, w) -> None:
        from .history_dialogs import HistoryDialog
        if not self.storage.history_count(w.note.id):
            self.message.emit("這張便利貼還沒有修改紀錄")
            return
        HistoryDialog(self, w).exec()

    def restore_version(self, w, ver: dict) -> None:
        if w.note.id not in self.notes:
            return
        self.record_history(w)
        fields = {k: ver[k] for k in ("title", "body", "color", "tags")}
        if w.note.type not in ("text",):
            fields.pop("body")          # 網址／圖片／檔案只還原標題、顏色、標籤
        self.storage.update_note(w.note.id, **fields)
        for k, v in fields.items():
            setattr(w.note, k, v)
        w.refresh()
        self._apply_visibility(w)
        self.after_note_resized(w)
        self._emit_counts()
        self.message.emit("已還原到選取的版本（還原前的內容也存進了修改歷史）")

    # ------------------------------------------------------------ 剪貼簿歷史
    def _init_clip_watch(self) -> None:
        cb = QApplication.clipboard()
        cb.dataChanged.connect(self._on_clipboard)

    def clip_enabled(self) -> bool:
        return bool(self.storage.get_setting("clip_history", True))

    def set_clip_enabled(self, on: bool) -> None:
        self.storage.set_setting("clip_history", bool(on))
        self.message.emit("已開始記錄剪貼簿歷史" if on else "已停止記錄剪貼簿歷史")

    def _on_clipboard(self) -> None:
        try:
            if not self.clip_enabled():
                return
            mime = QApplication.clipboard().mimeData()
            if mime is None or clip_is_private(mime):
                return
            self.record_clip(mime)
        except Exception:       # noqa: BLE001  剪貼簿讀取失敗不影響主程式
            pass

    def record_clip(self, mime) -> bool:
        from .clipboard import is_url
        if mime.hasImage():
            from .clipboard import _image_from_mime
            img = _image_from_mime(mime)
            if img is None:
                return False
            if img.width() * img.height() > 40_000_000:
                return False
            name = self.storage.new_image_name(".png")
            if not img.save(str(self.storage.image_file(name)), "PNG"):
                return False
            return self.storage.add_clip("img", f"{img.width()}×{img.height()}", name)
        if mime.hasUrls() and any(u.isLocalFile() for u in mime.urls()):
            paths = [u.toLocalFile() for u in mime.urls() if u.isLocalFile()]
            return self.storage.add_clip("files", "\n".join(paths))
        if mime.hasText():
            text = mime.text().replace("\r\n", "\n").strip()
            if not text:
                return False
            text = text[:20_000]
            return self.storage.add_clip("link" if is_url(text) else "text", text)
        return False

    def clip_mime(self, item: dict):
        from PySide6.QtCore import QMimeData
        from PySide6.QtGui import QImage
        mime = QMimeData()
        if item["kind"] == "img":
            path = self.storage.image_file(item["image_name"])
            img = QImage(str(path)) if path else QImage()
            if img.isNull():
                return None
            mime.setImageData(img)
        elif item["kind"] == "files":
            mime.setUrls([QUrl.fromLocalFile(p) for p in item["text"].split("\n") if p])
            mime.setText(item["text"])
        else:
            mime.setText(item["text"])
        return mime

    def note_from_clip(self, item: dict) -> None:
        from .clipboard import specs_from_mime
        mime = self.clip_mime(item)
        specs = specs_from_mime(mime, self.storage) if mime is not None else []
        if not specs:
            self.message.emit("這筆剪貼簿內容無法建立便利貼（檔案或圖片可能已不存在）")
            return
        self.add_specs(specs)

    def copy_clip(self, item: dict) -> None:
        mime = self.clip_mime(item)
        if mime is None:
            self.message.emit("找不到這張圖片")
            return
        QApplication.clipboard().setMimeData(mime)
        self.message.emit("已複製到剪貼簿")

    def open_clip_history(self) -> None:
        from .history_dialogs import ClipHistoryDialog
        ClipHistoryDialog(self).exec()

    # ------------------------------------------------------------ 使用說明
    def show_guide(self) -> None:
        """顯示「使用說明」群組：已經有就捲過去，沒有就放在目前內容的右邊。"""
        from .guide import GUIDE_KIND, add_guide
        self._finish_anim()
        g = next((g for g in self.groups.values() if g.group.kind == GUIDE_KIND), None)
        if g is None:
            rights = [w.logical_rect().right() for i, w in self.notes.items() if not self._is_collapsed_hidden(i)]
            rights += [gr.logical_rect().right() for gr in self.groups.values()]
            x = (max(rights) + 48.0) if rights else 40.0
            gid, ids = add_guide(self.storage, x, 40.0)
            g = self._make_group(self.storage.get_group(gid))
            for nid in ids:
                self._make_widget(self.storage.get_note(nid))
            self._restack()
            self.relayout_groups([g])
            self._finish_anim()
            self.refresh_group_counts()
            self.update_extent()
            self._emit_counts()
            self.boards_changed.emit()
        elif g.collapsed:
            self.expand_group(g)
        self.set_selection(set())
        self.select_group(g.group.id)
        r = g.logical_rect()
        z = self.zoom
        self.view.ensureVisible(round(r.center().x() * z), round(r.top() * z + 200),
                                round(r.width() * z / 2), 200)
        self.message.emit("使用說明在這裡；看完可以在群組標題右鍵刪除")
