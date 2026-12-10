"""佈告欄的延伸功能：複製、框選、調整寬度、群組排序、Markdown、封存、重複提醒、連線、備份、文字辨識、主題。

以 mixin 的方式掛在 Board 上（使用 Board 的 notes / groups / storage 等屬性）。
"""
from __future__ import annotations

import calendar
import math
import time
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QCursor, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QApplication, QWidget

from . import icons, link_route, theme
from .clipboard import NoteSpec
from .group_widget import MIN_H as GROUP_MIN_H
from .group_widget import MIN_W as GROUP_MIN_W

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
THEME_OPTIONS = [("dark", "深色"), ("midnight", "午夜藍"), ("contrast", "高對比"),
                 ("light", "淺色"), ("mist", "晨霧"), ("cork", "實體佈告欄"), ("system", "跟隨 Windows")]


ALIGN_OPTIONS = [
    ("left", "靠左對齊"), ("hcenter", "水平置中對齊"), ("right", "靠右對齊"),
    ("top", "靠上對齊"), ("vcenter", "垂直置中對齊"), ("bottom", "靠下對齊"),
    ("hdist", "水平平均分佈"), ("vdist", "垂直平均分佈"),
]
DEFAULT_TEMPLATES = [
    {"name": "待辦清單", "type": "text", "title": "待辦", "body": "- [ ] \n- [ ] \n- [ ] ", "color": "yellow", "tags": ""},
    {"name": "會議紀錄", "type": "text", "title": "會議紀錄 {date}",
     "body": "**與會：**\n\n## 討論\n- \n\n## 決議\n- \n\n## 待辦\n- [ ] ", "color": "blue", "tags": "會議"},
    {"name": "今日計畫", "type": "text", "title": "今日計畫 {date}",
     "body": "最重要：\n- [ ] \n\n其他：\n- [ ] \n- [ ] \n\n備註：", "color": "orange", "tags": ""},
    {"name": "購物清單", "type": "text", "title": "購物清單", "body": "- [ ] \n- [ ] \n- [ ] \n- [ ] ",
     "color": "green", "tags": ""},
    {"name": "點子", "type": "text", "title": "點子", "body": "想法：\n\n為什麼：\n\n下一步：\n- [ ] ",
     "color": "purple", "tags": ""},
    {"name": "每週回顧", "type": "text", "title": "第 {week} 週回顧",
     "body": "## 完成\n- \n\n## 學到\n- \n\n## 下週\n- [ ] ", "color": "green", "tags": "回顧"},
    {"name": "今日日誌", "type": "text", "title": "{date}（{weekday}）",
     "body": "## 今天\n- \n\n## 想法\n- ", "color": "purple", "tags": "日誌"},
]
_WEEKDAYS = "一二三四五六日"


def load_templates(storage) -> list[dict]:
    """範本清單（右鍵「從範本新增」與新增便利貼編輯框共用）。"""
    t = storage.get_setting("templates")
    if not isinstance(t, list):
        t = [dict(x) for x in DEFAULT_TEMPLATES]
    return t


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


class _GlobalPos:
    """把螢幕座標包成拖曳連線程式要的游標位置（佈告欄座標）。"""

    def __init__(self, gpos, board):
        self._g = QPointF(gpos)
        self._b = board

    def position(self) -> QPointF:
        return QPointF(self._b.mapFromGlobal(self._g))


class LinkLayer(QWidget):
    """畫便利貼之間的箭頭：在便利貼上方（群組內便利貼間距小，畫在下面會被擋住），不攔截滑鼠。
    路線是直角折線，繞過其他便利貼與收合的群組（見 link_route）；找不到路時才畫直線。
    起點畫小圓點、終點畫箭頭，外圍加一圈半透明描邊，壓在便利貼內容上也看得清楚。"""
    INSET = 6.0       # 端點稍微伸進便利貼裡，相鄰便利貼之間的短連線也看得出來
    RADIUS = 7.0      # 轉角的圓角
    BUDGET = 0.006    # 連續移動時每次重畫找路的時間上限（秒）
    BUSY_OBS = 8      # 拖曳中，找路範圍裡障礙物超過這麼多就先用簡單路線（大範圍找路要十幾毫秒）
    IDLE_BUDGET = 0.012   # 平常（載入、整理後）每次重畫／每一輪找路的時間上限；其餘分次慢慢找
    BUSY = 0.12       # 上次移動後這段時間內算「連續移動中」（秒）
    SETTLE = 150      # 停下來多久後把所有路線重新找好（毫秒）
    SPREAD = 12.0     # 同一端多條連線的出入口間距
    LANE = 14.0       # 好幾條連線走同一條通道時，並排的間距（各走一條「車道」，不疊在一起）
    CHANNEL_MAX = 140.0   # 兩旁便利貼距離在這以內才算「縫隙」：線排在縫隙正中間

    def __init__(self, board):
        super().__init__(board)
        self.board = board
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        # 這個圖層蓋住整個佈告欄：整片重畫會連帶讓底下所有便利貼重畫，
        # 所以便利貼移動時只重畫受影響的連線範圍（上一次畫的位置＋新位置）。
        self._rects: dict[int, QRect] = {}
        self._pending_rect = QRect()
        # 路線快取：連線 id -> (兩端範圍, 障礙物範圍, 路線點, 找路範圍)
        self._routes: dict[int, tuple] = {}
        self._dirty: set[int] = set()           # 需要重新找路的連線
        self._man_ends: dict = {}               # 自訂路線上次畫的時候兩端的位置：兩端一起移動時整條平移
        self._man_save: set = set()             # 平移過、還沒存檔的自訂路線
        self._known: dict = {}                  # 端點／障礙物上次的範圍，用來判斷移動影響哪些路線
        self._obstacles = None                  # 一次重畫／整理裡共用的障礙物清單
        self._offs = None                       # 同一端有多條連線時，各條出入口沿邊錯開的距離
        self._flush_queued = False
        self._drawn: dict[int, tuple] = {}      # 上次畫的路線與是否強調：沒變就不重畫
        self._raw: dict[int, list] = {}         # 直角路線的點（端點還沒往內推），拖曳調整時用
        self._hover = None                      # 滑鼠停在哪一條連線上（顯示可拖曳的把手）
        # 每次重畫最多花 BUDGET（拖曳中）或 IDLE_BUDGET 秒找路；來不及的先用簡單路線（或沿用舊路線），
        # 停下來 SETTLE 毫秒後再分幾輪全部找好，畫面不會卡住。
        self._stale: set[int] = set()
        self._last_move = 0.0
        self._deadline = None
        self._busy = False
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.setInterval(self.SETTLE)
        self._settle.timeout.connect(self._settle_now)
        # 車道：同一條直線上重疊的路段（例如都走兩張便利貼縫隙的正中間）並排錯開。
        # 記錄每條自動路線中間各段在哪條線上；有變動時，同一條線上的其他連線要重新錯開。
        self._lane_segs: dict[int, tuple] = {}     # 連線 id -> ((是否水平, 座標, 起, 迄) 或 None, ...)
        self._lane_pos: dict = {}                  # (連線 id, 段) -> 分配到的車道位置
        self._lane_list: list = []                 # 並排的通道（給排列加寬縫隙用）
        self._lanes_dirty = False
        self._renudge: set[int] = set()            # 車道變了、要重畫（不用重新找路）的連線
        self._lane_pending: set[int] = set()       # 拖曳中算的路線還沒登記車道：停下來再登記
        self._gapcheck = QTimer(self)              # 車道穩定後檢查便利貼之間的縫隙夠不夠寬
        self._gapcheck.setSingleShot(True)
        self._gapcheck.setInterval(300)
        self._gapcheck.timeout.connect(self._check_gaps)

    # ------------------------------------------------------------ 找路
    @staticmethod
    def _rt(r: QRectF) -> tuple:
        return (r.left(), r.top(), r.right(), r.bottom())

    @staticmethod
    def _overlap(r, q) -> bool:
        return r[0] < q[2] and q[0] < r[2] and r[1] < q[3] and q[1] < r[3]

    @staticmethod
    def _contains(r, q) -> bool:
        return r[0] <= q[0] and r[1] <= q[1] and q[2] <= r[2] and q[3] <= r[3]

    def _obstacle_list(self) -> list:
        """看得到的便利貼與收合的群組：[(端點 key, 範圍)]。"""
        if self._obstacles is None:
            b = self.board
            out = [(nid, self._rt(w.logical_rect())) for nid, w in b.notes.items() if not w.isHidden()]
            out += [(("g", gid), self._rt(g.logical_rect())) for gid, g in b.groups.items()
                    if g.collapsed and not g.isHidden()]
            self._obstacles = out
        return self._obstacles

    def _port_offsets(self) -> dict:
        """連線 id -> (起點偏移, 終點偏移)，每個偏移是 (左右邊, 上下邊) 沿著邊的距離。
        同一端的連線依另一端的位置排序後錯開：左右邊依上下排、上下邊依左右排，線不會交叉。"""
        if self._offs is None:
            b = self.board
            ends: dict = {}
            centers: dict = {}
            for lid, (s, d) in b.links.items():
                s, d = b.link_proxy(s), b.link_proxy(d)
                for me, other in ((s, d), (d, s)):
                    if other not in centers:
                        w = b.link_end(other)
                        centers[other] = w.logical_rect().center() if w is not None else None
                    c = centers[other]
                    if c is not None:
                        ends.setdefault(me, []).append((lid, c.x(), c.y()))
            offs: dict = {}
            for me, items in ends.items():
                n = len(items)
                if n < 2:
                    continue
                v = {lid: (k - (n - 1) / 2) * self.SPREAD
                     for k, (lid, _x, _y) in enumerate(sorted(items, key=lambda t: (t[2], t[1], t[0])))}
                h = {lid: (k - (n - 1) / 2) * self.SPREAD
                     for k, (lid, _x, _y) in enumerate(sorted(items, key=lambda t: (t[1], t[2], t[0])))}
                for lid, _x, _y in items:
                    offs[(lid, me)] = (v[lid], h[lid])
            self._offs = offs
        return self._offs

    def _start_budget(self) -> None:
        now = time.perf_counter()
        self._busy = now - self._last_move < self.BUSY
        self._deadline = now + (self.BUDGET if self._busy else self.IDLE_BUDGET)

    def _defer(self, lid: int, ends, cached):
        """先不找路：端點沒動就沿用舊路線，有動（或還沒有路線）就先畫不繞路的簡單折線；停下來再找。"""
        self._stale.add(lid)
        if not self._settle.isActive():
            self._settle.start()
        if cached is not None and cached[0] == ends:
            return cached[2]
        pts = link_route.route(ends[0], ends[1], [], ends[2], ends[3])
        self._routes[lid] = (ends, None, pts, link_route.region(ends[0], ends[1]))
        return pts

    def _route(self, lid: int, s, d, ra: QRectF, rc: QRectF):
        offs = self._port_offsets()
        oa, oc = offs.get((lid, s), (0.0, 0.0)), offs.get((lid, d), (0.0, 0.0))
        ends = (self._rt(ra), self._rt(rc), oa, oc)
        cached = self._routes.get(lid)
        if cached is not None and cached[0] == ends and lid not in self._dirty:
            return cached[2]
        self._dirty.discard(lid)
        busy = self._deadline is not None and self._busy
        if busy and cached is not None and cached[2] and cached[0][2:] == ends[2:]:
            (a0, c0), (a1, c1) = cached[0][:2], ends[:2]
            dx, dy = a1[0] - a0[0], a1[1] - a0[1]
            if all(abs(a1[i] - a0[i] - (dx, dy)[i % 2]) < 1e-6 and abs(c1[i] - c0[i] - (dx, dy)[i % 2]) < 1e-6
                   for i in range(4)):
                # 拖曳中兩端一起移動（拖群組）：整條路線平移，形狀不變；停下來再重新找
                pts = [(x + dx, y + dy) for x, y in cached[2]]
                g = cached[3]
                self._routes[lid] = (ends, None, pts, (g[0] + dx, g[1] + dy, g[2] + dx, g[3] + dy))
                self._stale.add(lid)
                if not self._settle.isActive():
                    self._settle.start()
                return pts
        if self._deadline is not None and (time.perf_counter() > self._deadline
                                           or (busy and cached is not None and cached[0] == ends)):
            # 時間用完，或拖曳中只是旁邊的東西在動：先不找
            return self._defer(lid, ends, cached)
        ea, ec = ends[0], ends[1]
        reg = link_route.region(ea, ec)
        obs = []
        for key, r in self._obstacle_list():
            if key == s or key == d or not self._overlap(r, reg):
                continue
            # 群組端點裡面的便利貼、包住端點的東西都不算障礙
            if (self._contains(ea, r) or self._contains(ec, r)
                    or self._contains(r, ea) or self._contains(r, ec)):
                continue
            obs.append(r)
        okey = tuple(obs)
        if cached is not None and cached[0] == ends and cached[1] == okey:
            self._stale.discard(lid)
            return cached[2]
        if busy and len(obs) > self.BUSY_OBS:
            return self._defer(lid, ends, cached)
        self._stale.discard(lid)
        pts = link_route.route(ea, ec, obs, oa, oc)
        self._routes[lid] = (ends, okey, pts, reg)
        return pts

    def _segment(self, lid: int, s, d, sel=()):
        seg = self._segment_inner(lid, s, d, sel)
        if seg is None and lid in self._lane_segs:
            self._register(lid, None)           # 不畫了（端點刪除、隱藏）：讓出車道
        return seg

    def reset_lanes(self) -> None:
        """換佈告欄：清掉車道登記。"""
        self._man_ends.clear()
        self._man_save.clear()
        self._lane_segs.clear()
        self._lane_pos = {}
        self._lane_list = []
        self._lanes_dirty = False
        self._lane_pending.clear()
        self._renudge.clear()

    def kick_gaps(self) -> None:
        """使用者動作（新增／刪除連線、拖完東西）後：重新算一次縫隙（清掉防止來回調整的計數）。"""
        self.board._gap_runs = 0
        self._gapcheck.start()

    def forget(self, lid: int) -> None:
        """連線刪除：清掉快取與車道。"""
        self.kick_gaps()
        self._register(lid, None)
        self._routes.pop(lid, None)
        self._raw.pop(lid, None)
        self._lane_pending.discard(lid)
        self._stale.discard(lid)
        self._man_ends.pop(lid, None)
        self._man_save.discard(lid)
        r = self._rects.pop(lid, None)
        self._drawn.pop(lid, None)
        if r is not None:
            self.update(r)

    def _segment_inner(self, lid: int, s, d, sel=()):
        b = self.board
        s0, d0 = s, d
        s, d = b.link_proxy(s), b.link_proxy(d)
        proxied = s != s0 or d != d0
        if proxied and s == d:
            return None                     # 兩端都在同一個收合群組裡：不畫
        a, c = b.link_end(s), b.link_end(d)
        if a is None or c is None:
            return None
        ra, rc = a.logical_rect(), c.logical_rect()
        if ra.contains(rc) or rc.contains(ra):      # 便利貼連到自己所在的群組：看不出方向，不畫
            return None
        grouped = isinstance(s, tuple) or isinstance(d, tuple)
        if ra.intersects(rc) and not grouped:
            return None
        k = self.INSET
        # 接到收合群組時用自動路線（自訂路線留著，展開後照舊）
        man = None if proxied else getattr(b, "link_routes", {}).get(lid)
        if man is not None:
            cur = (ra.x(), ra.y(), rc.x(), rc.y())
            last = self._man_ends.get(lid)
            if last is not None and last != cur:
                dax, day = cur[0] - last[0], cur[1] - last[1]
                if abs(dax - (cur[2] - last[2])) < 1e-6 and abs(day - (cur[3] - last[3])) < 1e-6:
                    man = link_route.shift_model(man, dax, day)     # 兩端一起移動（拖群組、復原）：整條跟著
                    b.link_routes[lid] = man
                    self._man_save.add(lid)
                    if not self._settle.isActive():
                        self._settle.start()
            self._man_ends[lid] = cur
        if ra.intersects(rc):
            route = None
        elif man is not None:
            offs = self._port_offsets()
            route = link_route.simplify(link_route.model_points(
                self._rt(ra), self._rt(rc), man, offs.get((lid, s), (0.0, 0.0)), offs.get((lid, d), (0.0, 0.0))))
        else:
            route = self._route(lid, s, d, ra, rc)
        if man is None and route and not ra.intersects(rc):
            if time.perf_counter() - self._last_move >= self.BUSY:
                self._register(lid, route)
                self._lane_pending.discard(lid)
            else:                                   # 拖曳中路線一直變：停下來再登記
                self._lane_pending.add(lid)
                if not self._settle.isActive():
                    self._settle.start()
            route = self._nudge(lid, route)
        elif lid in self._lane_segs:
            self._register(lid, None)
        if route and len(route) >= 2:
            self._raw[lid] = route
        else:
            self._raw.pop(lid, None)
        if route and len(route) >= 2:
            pts = [QPointF(x, y) for x, y in route]
            pts[0] = self._push_in(pts[0], pts[1], k)
            pts[-1] = self._push_in(pts[-1], pts[-2], k / 2)
        else:
            pts = [_edge_point(ra.adjusted(k, k, -k, -k), rc.center()),
                   _edge_point(rc.adjusted(k / 2, k / 2, -k / 2, -k / 2), ra.center())]
        sg = getattr(b, "selected_group", None)
        hot = s0 in sel or d0 in sel or (sg is not None and ("g", sg) in (s, d, s0, d0)) or lid == self._hover
        return (lid, pts[0], pts[-1], theme.note_colors(b.link_color(s0))["ac"], hot, pts)

    # ------------------------------------------------------------ 車道
    # 好幾條連線走同一個縫隙時（路線差不到幾像素、看起來疊在一起），並排錯開：每條一個車道，
    # 車道以縫隙正中間為中心排開。記錄每條自動路線中間各段的位置，有變動時重新分配車道。

    @staticmethod
    def _lane_keys(pts) -> list:
        """路線中間各段（不含接到兩端的第一段、最後一段）：[(是否水平, 座標, 起, 迄)]，依段的順序。"""
        out = []
        for i in range(1, len(pts) - 2):
            a, c = pts[i], pts[i + 1]
            if abs(a[1] - c[1]) < 1e-6 and abs(a[0] - c[0]) > 1e-6:
                out.append((True, a[1], min(a[0], c[0]), max(a[0], c[0])))
            elif abs(a[0] - c[0]) < 1e-6 and abs(a[1] - c[1]) > 1e-6:
                out.append((False, a[0], min(a[1], c[1]), max(a[1], c[1])))
            else:
                out.append(None)
        return out

    def _register(self, lid: int, pts) -> None:
        segs = tuple(self._lane_keys(pts)) if pts and len(pts) >= 4 else ()
        if not any(segs):
            segs = ()
        if self._lane_segs.get(lid, ()) == segs:
            return
        if segs:
            self._lane_segs[lid] = segs
        else:
            self._lane_segs.pop(lid, None)
        self._lanes_dirty = True
        self._gapcheck.start()
        if not self._flush_queued:
            self._flush_queued = True
            QTimer.singleShot(0, self._flush)

    def _assign_lanes(self) -> None:
        """重新分配車道。平行、範圍重疊、中間沒有隔著便利貼的路段算走同一個縫隙，分成一束；
        縫隙兩旁的便利貼夠近（CHANNEL_MAX 內）時，整束以縫隙正中間為中心，依原本的位置排好、每條隔 LANE。"""
        self._lanes_dirty = False
        items = [(sg[0], sg[1], sg[2], sg[3], lid, i) for lid, segs in self._lane_segs.items()
                 for i, sg in enumerate(segs) if sg is not None]
        saved, self._obstacles = self._obstacles, None
        obs = [r for _k, r in self._obstacle_list()]
        self._obstacles = saved
        pos: dict = {}
        clusters = []
        reach = self.CHANNEL_MAX
        for horiz in (True, False):
            group = sorted((t for t in items if t[0] == horiz), key=lambda t: t[1])
            n = len(group)
            if not n:
                continue
            # 每段附近（沿著段的範圍、垂直方向 reach 內）的便利貼：(垂直方向的起, 迄, 沿段方向的起, 迄)
            near = []
            for _h, c, lo, hi, _lid, _i in group:
                if horiz:
                    near.append([(r[1], r[3], r[0], r[2]) for r in obs
                                 if r[0] < hi and r[2] > lo and r[3] > c - reach and r[1] < c + reach])
                else:
                    near.append([(r[0], r[2], r[1], r[3]) for r in obs
                                 if r[1] < hi and r[3] > lo and r[2] > c - reach and r[0] < c + reach])
            parent = list(range(n))

            def find(k):
                while parent[k] != k:
                    parent[k] = parent[parent[k]]
                    k = parent[k]
                return k
            for a in range(n):
                ta = group[a]
                for c in range(a + 1, n):
                    tc = group[c]
                    if tc[1] - ta[1] >= reach:
                        break
                    lo, hi = max(ta[2], tc[2]), min(ta[3], tc[3])
                    if hi - lo <= 0.5:
                        continue
                    # 兩段之間隔著便利貼：不是同一個縫隙
                    if any(o[0] < tc[1] and o[1] > ta[1] and o[2] < hi and o[3] > lo for o in near[a]):
                        continue
                    parent[find(c)] = find(a)
            comps: dict = {}
            for k in range(n):
                comps.setdefault(find(k), []).append(k)
            for ks in comps.values():
                comp = [group[k] for k in ks]
                lo, hi = min(t[2] for t in comp), max(t[3] for t in comp)
                c_lo, c_hi = comp[0][1], comp[-1][1]
                before = after = None
                for k in ks:
                    for o in near[k]:
                        if o[1] <= c_lo + 0.5:
                            before = o[1] if before is None else max(before, o[1])
                        elif o[0] >= c_hi - 0.5:
                            after = o[0] if after is None else min(after, o[0])
                in_gap = before is not None and after is not None and after - before <= reach
                if not in_gap and len(comp) < 2:
                    continue                    # 開闊的地方只有一條：不用動
                center = (before + after) / 2 if in_gap else sum(t[1] for t in comp) / len(comp)
                m = len(comp)
                for k, t in enumerate(sorted(comp, key=lambda t: (t[1], t[4], t[5]))):
                    pos[(t[4], t[5])] = center + (k - (m - 1) / 2) * self.LANE
                if in_gap:
                    clusters.append((horiz, center, lo, hi, m))
        old = self._lane_pos
        self._lane_pos = pos
        self._lane_list = clusters
        for key in set(old) | set(pos):
            if old.get(key) != pos.get(key) and key[0] in self.board.links:
                self._renudge.add(key[0])
        if self._renudge and not self._flush_queued:
            self._flush_queued = True
            QTimer.singleShot(0, self._flush)

    def _nudge(self, lid: int, pts):
        """依分配好的車道移動路線中間各段。"""
        segs = self._lane_segs.get(lid)
        if not segs:
            return pts
        if getattr(self, "_lanes_dirty", False):
            self._assign_lanes()
        if tuple(self._lane_keys(pts)) != segs:
            return pts                  # 路線還沒登記（拖曳中）：先不錯開
        lanes = self._lane_pos
        out = None
        for j, sg in enumerate(segs):
            v = lanes.get((lid, j)) if sg is not None else None
            if v is None or abs(v - sg[1]) < 1e-6:
                continue
            if out is None:
                out = [tuple(q) for q in pts]
            i = j + 1
            if sg[0]:
                out[i] = (out[i][0], v)
                out[i + 1] = (out[i + 1][0], v)
            else:
                out[i] = (v, out[i][1])
                out[i + 1] = (v, out[i + 1][1])
        return pts if out is None else out

    def lane_clusters(self) -> list:
        """有連線穿過的縫隙：[(是否水平, 中心座標, 起, 迄, 條數)]。"""
        if getattr(self, "_lanes_dirty", False):
            self._assign_lanes()
        return list(getattr(self, "_lane_list", []))

    def _check_gaps(self) -> None:
        if self._stale or time.perf_counter() - self._last_move < self.BUSY or self._flush_queued:
            self._gapcheck.start()
            return
        check = getattr(self.board, "check_link_gaps", None)
        if check is not None:
            check()

    @staticmethod
    def _push_in(p: QPointF, nxt: QPointF, k: float) -> QPointF:
        """端點往便利貼裡面（與下一點相反的方向）推 k。"""
        dx, dy = p.x() - nxt.x(), p.y() - nxt.y()
        n = math.hypot(dx, dy)
        if n < 1e-6:
            return p
        return QPointF(p.x() + dx / n * k, p.y() + dy / n * k)

    def segments(self):
        """[(連線 id, 起點, 終點, 顏色, 是否強調, 路線點)]，邏輯座標。"""
        sel = getattr(self.board, "selection", set())
        self._obstacles = self._offs = None
        self._start_budget()
        links = self.board.links
        if len(self._routes) > len(links):          # 刪掉的連線不留快取
            for lid in [k for k in self._routes if k not in links]:
                del self._routes[lid]
        out = []
        for lid, (s, d) in links.items():
            seg = self._segment(lid, s, d, sel)
            if seg is not None:
                out.append(seg)
        self._obstacles = self._offs = None
        return out

    def _seg_rect(self, pts) -> QRect:
        z = self.board.zoom
        m = 16 * max(z, 0.5) + 6          # 箭頭、圓點、描邊與強調時加粗的範圍
        xs = [q.x() for q in pts]
        ys = [q.y() for q in pts]
        return QRectF(QPointF(min(xs) * z, min(ys) * z), QPointF(max(xs) * z, max(ys) * z)) \
            .adjusted(-m, -m, m, m).toAlignedRect()

    def note_moved(self, key) -> None:
        """便利貼／群組移動、顯示、隱藏或選取改變：
        跟它相連的連線，以及路線範圍碰到它舊位置或新位置的連線，都要重新找路、重畫。"""
        b = self.board
        if not b.links:
            return
        w = b.link_end(key)
        new = self._rt(w.logical_rect()) if w is not None else None
        old = self._known.get(key)
        if new is None:
            self._known.pop(key, None)
        else:
            self._known[key] = new
        changed = old != new
        if changed:
            self._last_move = time.perf_counter()
            self._settle.start()
        grp = isinstance(key, tuple) and key[1] in b.groups and b.groups[key[1]].collapsed
        for lid, (s, d) in b.links.items():
            touch = key == s or key == d or (grp and key in (b.link_proxy(s), b.link_proxy(d)))
            if not changed:
                # 只是選取改變（連線加粗）：重畫就好，不用重新找路
                r = self._rects.get(lid) if touch else None
                if r is not None:
                    self.update(r)
                continue
            if not touch:
                cached = self._routes.get(lid)
                if cached is None or not any(r is not None and self._overlap(r, cached[3]) for r in (old, new)):
                    continue
            self._dirty.add(lid)
        if self._dirty and not self._flush_queued:
            self._flush_queued = True
            QTimer.singleShot(0, self._flush)

    def _flush(self) -> None:
        """一次處理這段時間內需要重新找路的連線：重畫舊位置與新位置。"""
        self._flush_queued = False
        if self._lanes_dirty:
            self._assign_lanes()
        if not self._dirty and not self._renudge:
            return
        b = self.board
        sel = getattr(b, "selection", set())
        self._obstacles = self._offs = None
        self._start_budget()
        for lid in list(self._dirty):
            self._redo(lid, sel)
            self._dirty.discard(lid)
        for lid in list(self._renudge):
            self._renudge.discard(lid)
            self._redo(lid, sel)
        self._obstacles = self._offs = None

    def _redo(self, lid: int, sel) -> None:
        """重新算一條連線；路線真的變了才重畫舊位置與新位置（重畫大範圍會連帶重畫底下的便利貼）。"""
        pair = self.board.links.get(lid)
        old = self._rects.get(lid)
        if pair is None:
            self._routes.pop(lid, None)
            self._drawn.pop(lid, None)
            self._register(lid, None)
            if old is not None:
                self.update(self._rects.pop(lid))
            return
        seg = self._segment(lid, pair[0], pair[1], sel)
        sig = None if seg is None else (tuple((q.x(), q.y()) for q in seg[5]), seg[4])
        if sig == self._drawn.get(lid, ()) and old is not None:
            return
        if old is not None:
            self.update(old)
        if seg is None:
            self._rects.pop(lid, None)
            self._drawn.pop(lid, None)
            return
        r = self._seg_rect(seg[5])
        self._rects[lid] = r
        self._drawn[lid] = sig
        self.update(r)

    # ------------------------------------------------------------ 拖曳調整路線
    def hit(self, lp: QPointF, tol: float):
        """邏輯座標 lp 附近的連線線段：(連線 id, 是否水平段)；沒有回傳 None。"""
        best = None
        x, y = lp.x(), lp.y()
        for lid, (pts, _hot) in self._drawn.items():
            if lid not in self.board.links:
                continue
            for (ax, ay), (bx, by) in zip(pts, pts[1:]):
                if abs(ay - by) < 1e-6 and min(ax, bx) - tol <= x <= max(ax, bx) + tol:
                    dist, horiz = abs(y - ay), True
                elif abs(ax - bx) < 1e-6 and min(ay, by) - tol <= y <= max(ay, by) + tol:
                    dist, horiz = abs(x - ax), False
                else:
                    continue
                if dist <= tol and (best is None or dist < best[0]):
                    best = (dist, lid, horiz)
        return None if best is None else (best[1], best[2])

    def hit_end(self, lp: QPointF, tol: float):
        """邏輯座標 lp 附近的連線端點：(連線 id, 0 起點／1 終點)；沒有回傳 None。"""
        best = None
        for lid in self._drawn:
            pts = self._raw.get(lid)
            if lid not in self.board.links or not pts or len(pts) < 2:
                continue
            for end, (x, y) in ((0, pts[0]), (1, pts[-1])):
                dist = math.hypot(lp.x() - x, lp.y() - y)
                if dist <= tol and (best is None or dist < best[0]):
                    best = (dist, lid, end)
        return None if best is None else (best[1], best[2])

    def route_ports(self, lid: int, side_a: int, off_a, side_b: int | None, off_b):
        """指定出入口的直角路線（繞過中間的便利貼）；off_a／off_b 為 None 時用自動錯開的位置。"""
        b = self.board
        s, d = b.links[lid]
        ra, rc = self._rt(b.link_end(s).logical_rect()), self._rt(b.link_end(d).logical_rect())
        self._offs = None
        offs = self._port_offsets()
        oa = (off_a, off_a) if off_a is not None else offs.get((lid, s), (0.0, 0.0))
        oc = (off_b, off_b) if off_b is not None else offs.get((lid, d), (0.0, 0.0))
        reg = link_route.region(ra, rc)
        self._obstacles = None
        obs = [r for key, r in self._obstacle_list()
               if key != s and key != d and self._overlap(r, reg)
               and not (self._contains(ra, r) or self._contains(rc, r) or self._contains(r, ra) or self._contains(r, rc))]
        self._obstacles = None
        pts = link_route.route(ra, rc, obs, oa, oc, side_a, side_b)
        if pts is None:
            pts = link_route.route(ra, rc, [], oa, oc, side_a, side_b)
        return pts

    def route_info(self, lid: int):
        """(起點範圍, 終點範圍, 起點偏移, 終點偏移, 路線) 給拖曳用；不是直角路線時回傳 None。"""
        b = self.board
        pair = b.links.get(lid)
        if pair is None:
            return None
        if b.link_proxy(pair[0]) != pair[0] or b.link_proxy(pair[1]) != pair[1]:
            return None                     # 接到收合群組的連線不能調整路線
        a, c = b.link_end(pair[0]), b.link_end(pair[1])
        if a is None or c is None:
            return None
        self._offs = None
        offs = self._port_offsets()
        oa, oc = offs.get((lid, pair[0]), (0.0, 0.0)), offs.get((lid, pair[1]), (0.0, 0.0))
        model = b.link_routes.get(lid)
        if model is None:
            raw = self._raw.get(lid)
            model = link_route.to_model(raw) if raw else None
        if model is None:
            return None
        out = {"sa": model["sa"], "sb": model["sb"], "c": [round(v, 1) for v in model["c"]]}
        for k in ("pa", "pb"):
            if model.get(k) is not None:
                out[k] = model[k]
        return (self._rt(a.logical_rect()), self._rt(c.logical_rect()), oa, oc, out)

    def route_changed(self, lid: int) -> None:
        """使用者調整（或重設）了路線：馬上重算、重畫。"""
        self._routes.pop(lid, None)
        self._man_ends.pop(lid, None)       # 以目前兩端的位置為準，不再平移
        self._man_save.discard(lid)
        self._stale.discard(lid)
        self._dirty.add(lid)
        self._flush()

    def set_hover(self, lid) -> None:
        if lid == self._hover:
            return
        old, self._hover = self._hover, lid
        for i in (old, lid):
            if i is not None:
                self._dirty.add(i)
        self._flush()

    def _paint_handles(self, p: QPainter, pts, col: QColor, z: float) -> None:
        """滑過連線時，每一段中間畫一個小把手：提示可以拖曳調整；兩端畫空心圓：拖曳可改出入口。"""
        p.setPen(QPen(col, 2))
        p.setBrush(self._halo())
        r = 5.0 * max(z, 0.7)
        raw = self._raw.get(self._hover) or [(pts[0].x(), pts[0].y()), (pts[-1].x(), pts[-1].y())]
        for q in (raw[0], raw[-1]):         # 畫在邊上（不是伸進便利貼裡的端點）
            p.drawEllipse(QPointF(q[0] * z, q[1] * z), r, r)
        p.setPen(QPen(self._halo(), 2))
        p.setBrush(col)
        for a, c in zip(pts, pts[1:]):
            if math.hypot(c.x() - a.x(), c.y() - a.y()) < 26:
                continue
            m = QPointF((a.x() + c.x()) / 2 * z, (a.y() + c.y()) / 2 * z)
            p.drawEllipse(m, 4.2 * max(z, 0.7), 4.2 * max(z, 0.7))

    def _settle_now(self) -> None:
        """停下來了：把先用簡單路線、舊路線頂著的連線重新找好。每一輪最多 IDLE_BUDGET 秒，其餘下一輪再做。"""
        if time.perf_counter() - self._last_move < self.BUSY:
            self._settle.start()
            return
        b = self.board
        for lid in list(self._man_save):            # 跟著平移的自訂路線：停下來再存檔
            self._man_save.discard(lid)
            m = getattr(b, "link_routes", {}).get(lid)
            if m is not None and lid in b.links:
                b.storage.set_link_route(lid, m)
        sel = getattr(b, "selection", set())
        stop = time.perf_counter() + self.IDLE_BUDGET
        self._obstacles = self._offs = None
        self._deadline = None
        if (self._stale or self._lane_pending) and self._lane_segs:
            self._lanes_dirty = True        # 便利貼移動過：縫隙兩旁的位置變了，車道重新排（路線本身可能沒變）
            if not self._flush_queued:
                self._flush_queued = True
                QTimer.singleShot(0, self._flush)
        for lid in list(self._stale):
            if time.perf_counter() > stop:
                QTimer.singleShot(0, self._settle_now)
                break
            self._stale.discard(lid)
            if lid in b.links:
                self._dirty.add(lid)
            self._redo(lid, sel)
            self._dirty.discard(lid)
        if not self._stale:
            for lid in list(self._lane_pending):      # 路線沒變、只是還沒登記車道：用快取的路線登記
                self._lane_pending.discard(lid)
                if lid in b.links:
                    self._redo(lid, sel)
        self._obstacles = self._offs = None

    def pending_moved(self) -> None:
        """連線模式：跟著游標的虛線只重畫舊範圍與新範圍。"""
        b = self.board
        src = b.link_end(b._link_from) if b._link_from is not None else None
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
        clip = e.rect()
        full = clip.contains(self.rect())
        rects = {}
        segs = []
        sel = getattr(b, "selection", set())
        self._obstacles = self._offs = None
        self._start_budget()
        for lid, (s, d) in b.links.items():
            # 只重畫一小塊時，不在這塊、也不用重新找路的連線不用重算
            old = self._rects.get(lid)
            if not full and old is not None and lid not in self._dirty and not old.intersects(clip):
                rects[lid] = old
                continue
            seg = self._segment(lid, s, d, sel)
            if seg is not None:
                segs.append(seg)
        self._obstacles = self._offs = None
        segs.sort(key=lambda s: s[4])      # 強調的畫在最上面
        for lid, _p1, _p2, col, hot, pts in segs:
            r = self._seg_rect(pts)
            rects[lid] = r
            self._drawn[lid] = (tuple((q.x(), q.y()) for q in pts), hot)
            if not r.intersects(clip):
                continue
            col = QColor(col)
            col.setAlpha(255 if hot else 225)
            draw = self._yarn if theme.STYLE == "cork" else self._arrow
            draw(p, [QPointF(q.x() * z, q.y() * z) for q in pts], col,
                 z * (1.35 if hot else 1.0), self._halo(), self.RADIUS * z)
            if lid == self._hover and lid in self._raw:
                self._paint_handles(p, pts, col, z)
        self._rects = rects
        src = b.link_end(b._link_from) if b._link_from is not None else None
        if src is not None:
            cur = QPointF(self.mapFromGlobal(QCursor.pos()))
            c = src.logical_rect().center()
            col = QColor(theme.note_colors(b.link_color(b._link_from))["ac"])
            p.setPen(QPen(col, 2 * z, Qt.PenStyle.DashLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(c.x() * z, c.y() * z), cur)
        p.end()

    @staticmethod
    def _polyline(pts: list[QPointF], radius: float) -> QPainterPath:
        """折線，轉角畫成小圓角。"""
        path = QPainterPath(pts[0])
        for k in range(1, len(pts) - 1):
            a, c, n = pts[k - 1], pts[k], pts[k + 1]
            l1 = math.hypot(c.x() - a.x(), c.y() - a.y())
            l2 = math.hypot(n.x() - c.x(), n.y() - c.y())
            r = min(radius, l1 / 2, l2 / 2)
            if r < 0.5:
                path.lineTo(c)
                continue
            path.lineTo(QPointF(c.x() - (c.x() - a.x()) / l1 * r, c.y() - (c.y() - a.y()) / l1 * r))
            path.quadTo(c, QPointF(c.x() + (n.x() - c.x()) / l2 * r, c.y() + (n.y() - c.y()) / l2 * r))
        path.lineTo(pts[-1])
        return path

    @classmethod
    def _arrow(cls, p: QPainter, pts: list[QPointF], col: QColor, z: float,
               halo: QColor | None = None, radius: float = 0.0) -> None:
        a, b = pts[-2], pts[-1]
        length = math.hypot(b.x() - a.x(), b.y() - a.y())
        if length < 2:
            return
        ux, uy = (b.x() - a.x()) / length, (b.y() - a.y()) / length
        head = min(11 * z, length * (0.8 if len(pts) > 2 else 0.45))
        base = QPointF(b.x() - ux * head, b.y() - uy * head)
        nx, ny = -uy, ux
        w = head * 0.55
        tri = QPolygonF([b, QPointF(base.x() + nx * w, base.y() + ny * w),
                         QPointF(base.x() - nx * w, base.y() - ny * w)])
        line = cls._polyline(pts[:-1] + [base], radius)
        dot = 3.2 * z
        start = pts[0]
        p.setBrush(Qt.BrushStyle.NoBrush)
        if halo is not None:
            hw = 2 * z + 3.5
            p.setPen(QPen(halo, hw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.drawPath(line)
            p.setBrush(halo)
            p.drawPolygon(tri)
            p.drawEllipse(start, dot, dot)
            p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(col, 2 * z, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPath(line)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawPolygon(tri)
        if halo is not None:
            p.drawEllipse(start, dot, dot)        # 起點小圓點：看得出是從哪張連出去

    @classmethod
    def _yarn(cls, p: QPainter, pts: list[QPointF], col: QColor, z: float,
              halo: QColor | None = None, radius: float = 0.0) -> None:
        """實體佈告欄：兩端用圖釘固定的毛線，落在佈告欄上有影子，線上有扭轉的紋路；終點留小箭頭標方向。"""
        a, b = pts[-2], pts[-1]
        length = math.hypot(b.x() - a.x(), b.y() - a.y())
        if length < 2:
            return
        ux, uy = (b.x() - a.x()) / length, (b.y() - a.y()) / length
        head = min(10 * z, length * (0.8 if len(pts) > 2 else 0.45))
        tip = QPointF(b.x() - ux * 7 * z, b.y() - uy * 7 * z)     # 箭頭停在圖釘前
        base = QPointF(tip.x() - ux * head, tip.y() - uy * head)
        nx, ny = -uy, ux
        w = head * 0.5
        tri = QPolygonF([tip, QPointF(base.x() + nx * w, base.y() + ny * w),
                         QPointF(base.x() - nx * w, base.y() - ny * w)])
        line = cls._polyline(pts, radius)
        width = 2.6 * z
        sh = QPointF(1.2 * z, 2.0 * z)
        shadow = QColor(30, 15, 0, 70)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(shadow, width + 0.6 * z, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                      Qt.PenJoinStyle.RoundJoin))
        p.drawPath(line.translated(sh))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(shadow)
        p.drawPolygon(tri.translated(sh))
        yarn = QColor(col)
        yarn.setAlpha(255)
        p.setPen(QPen(yarn.darker(115), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                      Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(line)
        # 毛線的光澤：偏上的一條細亮線（實線；虛線每次重畫都要切整條路徑，拖曳時會變慢）
        shine = QColor(yarn.lighter(150))
        shine.setAlpha(150)
        p.setPen(QPen(shine, max(0.7, width * 0.32), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                      Qt.PenJoinStyle.RoundJoin))
        p.drawPath(line.translated(-0.45 * z, -0.45 * z))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(yarn.darker(115))
        p.drawPolygon(tri)
        r = 4.6 * z
        theme.paint_pin(p, pts[0], yarn.name(), r)
        theme.paint_pin(p, pts[-1], yarn.name(), r)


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
        self.link_routes: dict[int, dict] = {}      # 使用者拖曳調整過的路線
        self._link_drag: dict | None = None
        self._link_from = None          # 連線模式的起點：便利貼 id 或 ("g", 群組 id)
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
                                         body=n.body, color=n.color,
                                         image_path=n.image_path, x=n.x + DUP_OFFSET, y=n.y + DUP_OFFSET,
                                         width=n.width, z=top + 1 + i)
            extra = {"tags": n.tags, "hide_preview": n.hide_preview,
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
            self.relayout_groups(list(gs.values()))     # 副本蓋到原本那張：副本讓開（原本的不動）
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
        self._forget_hidden(ids)
        self.selection -= set(ids)
        self.storage.soft_delete(ids)
        self.storage.delete_forever(ids)
        if gs:
            self.relayout_groups(list(gs.values()))
        self.message.emit(f"已復原：移除複製的 {len(ids)} 張便利貼")

    # ------------------------------------------------------------ 匯出／匯入（.pinboard 檔）
    def _exchange_dir(self) -> str:
        d = self.storage.get_setting("exchange_dir", "")
        if d and Path(d).is_dir():
            return d
        docs = Path.home() / "Documents"
        return str(docs if docs.is_dir() else Path.home())

    @staticmethod
    def _safe_filename(text: str, fallback: str) -> str:
        text = (text or "").strip().split("\n")[0][:40]
        text = "".join("_" if c in '<>:"/\\|?*' or ord(c) < 32 else c for c in text).strip(" .")
        return text or fallback

    def export_selected(self) -> None:
        """有選取便利貼時匯出它們；否則匯出選取的群組。"""
        ws = [self.notes[i] for i in sorted(self.selection) if i in self.notes]
        if ws:
            self.export_notes(ws)
        elif self.selected_group in self.groups:
            self.export_group(self.groups[self.selected_group])
        else:
            self.message.emit("先選取要匯出的便利貼或群組")

    def export_notes(self, ws) -> None:
        notes = [w.note for w in ws]
        ids = {n.id for n in notes}
        links = [(a, b) for a, b in self.links.values()
                 if not isinstance(a, tuple) and not isinstance(b, tuple) and a in ids and b in ids]
        first = min(notes, key=lambda n: (n.y, n.x))
        name = self._safe_filename(first.title or first.body, "便利貼")
        if len(notes) > 1:
            name += f" 等 {len(notes)} 張"
        self._export(notes, [], links, name)

    def export_group(self, g) -> None:
        import dataclasses
        gs = [g] + self.children_of(g)
        groups = []
        for x in gs:
            hidden = self._collapsed_hidden.get(x.group.id, set()) if x.collapsed else set()
            groups.append(dataclasses.replace(x.group, hidden_ids=",".join(str(i) for i in sorted(hidden))))
        notes = [w.note for w in self.all_members(g)]
        nids = {n.id for n in notes}
        gids = {x.group.id for x in gs}

        def inside(key):
            return key[1] in gids if isinstance(key, tuple) else key in nids

        links = [(a, b) for a, b in self.links.values() if inside(a) and inside(b)]
        self._export(notes, groups, links, self._safe_filename(g.group.name, "群組"))

    def _export(self, notes, groups, links, name: str) -> None:
        from PySide6.QtWidgets import QFileDialog
        from . import exchange
        start = str(Path(self._exchange_dir()) / (name + exchange.EXT))
        path, _ = QFileDialog.getSaveFileName(self.window(), "匯出", start, exchange.FILTER)
        if not path:
            return
        if not path.lower().endswith(exchange.EXT):
            path += exchange.EXT
        try:
            n = exchange.write_package(path, self.storage, notes, groups, links)
        except OSError as e:
            self.message.emit(f"匯出失敗：{e}")
            return
        self.storage.set_setting("exchange_dir", str(Path(path).parent))
        parts = [f"{n['notes']} 張便利貼"]
        if n["groups"]:
            parts.insert(0, f"{n['groups']} 個群組")
        if n["links"]:
            parts.append(f"{n['links']} 條連線")
        self.message.emit(f"已匯出 {'、'.join(parts)} 到 {Path(path).name}")

    def import_dialog(self, pos: QPointF | None = None) -> None:
        from PySide6.QtWidgets import QFileDialog
        from . import exchange
        path, _ = QFileDialog.getOpenFileName(self.window(), "匯入", self._exchange_dir(),
                                              exchange.FILTER + ";;所有檔案 (*)")
        if path:
            self.storage.set_setting("exchange_dir", str(Path(path).parent))
            self.import_file(path, pos)

    def import_file(self, path, pos: QPointF | None = None) -> bool:
        """匯入 .pinboard 檔：左上角放在 pos（預設畫面中央），整批保持原本的相對位置；
        和現有的東西重疊時整批移到最近的空位。可以 Ctrl+Z 復原。"""
        from . import exchange
        from .storage import NOTE_TYPES
        try:
            data, z = exchange.read_package(path)
        except exchange.ImportError_ as e:
            self.message.emit(f"無法匯入：{e}")
            return False
        self._finish_anim()

        def num(v, default=0.0):
            try:
                return float(v)
            except (TypeError, ValueError):
                return default

        with z:
            src_notes = [d for d in data.get("notes", []) if isinstance(d, dict) and d.get("type") in NOTE_TYPES]
            src_groups = [d for d in data.get("groups", []) if isinstance(d, dict)]
            if not src_notes and not src_groups:
                self.message.emit("匯入檔裡沒有便利貼")
                return False
            xs = [num(d.get("x")) for d in src_notes + src_groups]
            ys = [num(d.get("y")) for d in src_notes + src_groups]
            if pos is None:
                c = self.view.visible_logical_center()
                pos = QPointF(max(0.0, c.x() - 200), max(0.0, c.y() - 150))
            dx, dy = pos.x() - min(xs), pos.y() - min(ys)

            # 群組：上層群組先建立（子群組要知道上層的新 id）
            gmap, new_groups = {}, []
            by_id = {d.get("id"): d for d in src_groups}
            order = sorted(src_groups, key=lambda d: (d.get("parent") in by_id, num(d.get("z"))))
            for d in order:
                parent = gmap.get(d.get("parent"))
                grp = self.storage.add_group(
                    name=str(d.get("name", "")), color=str(d.get("color", "yellow")),
                    x=num(d.get("x")) + dx, y=num(d.get("y")) + dy,
                    width=max(GROUP_MIN_W, num(d.get("width"), 520.0)),
                    height=max(GROUP_MIN_H, num(d.get("height"), 360.0)), parent_id=parent)
                gmap[d.get("id")] = grp.id
                new_groups.append((grp, d))

            # 便利貼：保持原本的上下層順序，放在現有便利貼上面
            nmap, created = {}, []
            top = max((w.note.z for w in self.notes.values()), default=0)
            images: dict[str, str | None] = {}
            for k, d in enumerate(sorted(src_notes, key=lambda d: num(d.get("z")))):
                img = d.get("image") or ""
                if img and img not in images:
                    images[img] = exchange.extract_image(z, img, self.storage)
                note = self.storage.add_note(
                    type=d["type"], title=str(d.get("title", "")), body=str(d.get("body", "")),
                    color=str(d.get("color", "yellow")), image_path=images.get(img) if img else None,
                    x=num(d.get("x")) + dx, y=num(d.get("y")) + dy,
                    width=num(d.get("width"), 240.0) or 240.0, z=top + 1 + k, commit=False)
                extra = {"hide_preview": int(num(d.get("hide_preview"))), "tags": str(d.get("tags", "")),
                         "pinned": int(num(d.get("pinned"))), "repeat": str(d.get("repeat", "")),
                         "ocr_text": str(d.get("ocr_text", "")), "unfold": int(num(d.get("unfold")))}
                if d.get("due_at"):
                    extra["due_at"] = str(d["due_at"])
                self.storage.update_note(note.id, commit=False, **extra)
                for f, v in extra.items():
                    setattr(note, f, v)
                nmap[d.get("id")] = note.id
                created.append(note)

            def end(e):
                if not (isinstance(e, list) and len(e) == 2):
                    return None
                if e[0] == "g":
                    return ("g", gmap[e[1]]) if e[1] in gmap else None
                return nmap.get(e[1])

            self.storage.conn.commit()
            n_links = 0
            for pair in data.get("links", []):
                if isinstance(pair, list) and len(pair) == 2:
                    a, b = end(pair[0]), end(pair[1])
                    if a is not None and b is not None and self.storage.add_link(a, b) is not None:
                        n_links += 1

        gws = [self._make_group(grp) for grp, _d in new_groups]
        nws = [self._make_widget(note) for note in created]
        self._restack()

        # 整批和現有的東西重疊時，整批移到最近的空位
        mine = set(gws) | set(nws)
        rects = [w.logical_rect() for w in nws] + [g.full_rect() for g in gws]
        box = rects[0]
        for r in rects[1:]:
            box = box.united(r)
        placed = [g.logical_rect() for g in self.groups.values()
                  if g not in mine and self.parent_of(g) is None and not g.isHidden()]
        placed += [w.logical_rect() for w in self.notes.values() if w not in mine and not w.isHidden()]
        inner = box.adjusted(1, 1, -1, -1)
        if any(inner.intersects(p) for p in placed):
            spot = self._free_spot(box, placed, self.snap_grid)
            sx, sy = spot.x() - box.x(), spot.y() - box.y()
            for g in gws:
                g.group.x += sx
                g.group.y += sy
                g.apply_geometry()
                self.storage.update_group(g.group.id, x=g.group.x, y=g.group.y)
            for w in nws:
                w.note.x += sx
                w.note.y += sy
                w.apply_geometry()
            self.storage.update_positions([(w.note.id, w.note.x, w.note.y) for w in nws])
            box.translate(sx, sy)

        # 原本收合的群組：子群組先收合，上層群組再把子群組裡的一起藏起來
        for g, d in sorted(zip(gws, (d for _g, d in new_groups)), key=lambda t: t[0].group.parent_id is None):
            if not num(d.get("collapsed")):
                continue
            hidden = [nmap[i] for i in d.get("hidden", []) if i in nmap]
            g.group.collapsed = 1
            g.group.hidden_ids = ",".join(str(i) for i in sorted(hidden))
            self.storage.update_group(g.group.id, collapsed=1, hidden_ids=g.group.hidden_ids)
            self._hide_collapsed_members(g)
            g.apply_geometry()
            g.update()
        self._sync_group_visibility()
        self._lower_groups()
        self._raise_pinned()
        self.load_links()

        self._undo.append({"kind": "imported", "notes": [n.id for n in created], "groups": [g.group.id for g in gws]})
        self.set_selection({w.note.id for w in nws if not w.isHidden()})
        self.select_group(gws[0].group.id if gws and not nws else None)
        self._notes_changed()
        z_ = self.zoom
        self.view.ensureVisible(round(box.center().x() * z_), round(box.center().y() * z_),
                                round(min(box.width() * z_, self.view.viewport().width()) / 2),
                                round(min(box.height() * z_, self.view.viewport().height()) / 2))
        parts = []
        if gws:
            parts.append(f"{len(gws)} 個群組")
        parts.append(f"{len(created)} 張便利貼")
        if n_links:
            parts.append(f"{n_links} 條連線")
        self.undoable.emit(f"已匯入 {'、'.join(parts)}")
        return True

    def _undo_imported(self, entry) -> None:
        ids = [i for i in entry["notes"] if i in self.notes]
        self._drop_groups(entry.get("groups", []))
        for i in ids:
            w = self.notes.pop(i)
            w.hide()
            w.deleteLater()
        self.selection -= set(ids)
        self.storage.soft_delete(ids)
        self.storage.delete_forever(ids)
        self.storage._clean_links()
        self.storage.conn.commit()
        self.load_links()
        self.select_group(None)
        self._notes_changed()
        self.message.emit("已復原：移除匯入的內容")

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
        from .board import ARRANGE_GAP, GROUP_PAD
        self.expand_group(g)
        self._finish_anim()
        kids = self.children_of(g)
        ws = self.group_members(g)
        if not ws and not kids:
            self.message.emit("這個群組裡沒有便利貼")
            return
        snapshot = self._snapshot()
        kf = self._sort_key(key)
        rev = key == "created_desc"
        label = dict(SORT_OPTIONS).get(key, "")
        if kids:
            # 有子群組：各子群組裡各自排序；直接放在群組裡的便利貼在原本的位置之間交換順序
            for c in kids:
                cws = self.group_members(c)
                if c.collapsed or not cws:
                    continue
                col_w = max(w.note.width for w in cws)
                cols = max(1, int((c.group.width - 2 * GROUP_PAD + ARRANGE_GAP) // (col_w + ARRANGE_GAP)))
                self._layout_into(c, sorted(cws, key=kf, reverse=rev), min(cols, len(cws)))
            slots = sorted(((w.note.x, w.note.y) for w in ws), key=lambda p: (round(p[0]), p[1]))
            for w, (x, y) in zip(sorted(ws, key=kf, reverse=rev), slots):
                w.note.x, w.note.y = x, y
                w.apply_position()
            self._commit_layout(snapshot, [], f"已將群組「{g.group.name}」{label}排序")
            self.relayout_groups([g], grid=True)
            return
        ws = sorted(ws, key=kf, reverse=rev)
        col_w = max(w.note.width for w in ws)
        cols = max(1, int((g.group.width - 2 * GROUP_PAD + ARRANGE_GAP) // (col_w + ARRANGE_GAP)))
        self._layout_into(g, ws, min(cols, len(ws)))
        self._commit_layout(snapshot, [], f"已將群組「{g.group.name}」{label}排序")
        if self.parent_of(g) is not None:
            self.relayout_groups([g])
        else:
            self.settle(first=[("g", g.group.id)])

    # ------------------------------------------------------------ 舊版分區標題 → 子群組
    def _convert_sections(self) -> None:
        """v1.1.0 的分區標題（type='section' 的便利貼）載入時轉成子群組：
        標題所在群組裡、同一欄、標題下方到下一個分區標題之前的便利貼（收合時是記在標題裡的那些）放進子群組。"""
        from .board import ARRANGE_GAP, GROUP_HEADER, GROUP_PAD
        heads = sorted((w for w in self.notes.values() if w.note.type == "section"),
                       key=lambda w: (w.note.x, w.note.y))
        if not heads:
            return
        plans = []
        for h in heads:
            hidden = [int(x) for x in h.note.body.split(",") if x.strip().isdigit()] if h.note.hide_preview else []
            hidden = [i for i in hidden if i in self.notes and self.notes[i].note.type != "section"]
            g = self._owner_full(h.logical_rect().center())     # 群組收合時也要找得到
            if g is not None and self.parent_of(g) is not None:
                g = self.parent_of(g)
            if h.note.hide_preview:
                ws = [self.notes[i] for i in hidden]
            elif g is not None:
                full = g.full_rect()
                col = sorted((w for w in self.notes.values()
                              if w is not h and full.contains(w.logical_rect().center())
                              and abs(w.note.x - h.note.x) < 2 and w.note.y > h.note.y),
                             key=lambda w: w.note.y)
                ws = []
                for w in col:
                    if w.note.type == "section":
                        break
                    ws.append(w)
            else:
                ws = []
            plans.append((h, g, ws))
        touched = {}
        for h, g, ws in plans:
            n = h.note
            x, y = n.x, n.y
            yy = y + GROUP_HEADER + GROUP_PAD / 2
            for w in ws:
                w.note.x, w.note.y = x + GROUP_PAD, yy
                w.apply_geometry()
                yy += w.logical_h + ARRANGE_GAP
            width = max([n.width] + [w.note.width for w in ws]) + 2 * GROUP_PAD
            height = max(yy - ARRANGE_GAP + GROUP_PAD - y, GROUP_HEADER + GROUP_PAD)
            group = self.storage.add_group(name=n.title.strip() or "分區", color=n.color, x=x, y=y,
                                           width=width, height=height,
                                           parent_id=g.group.id if g is not None else None)
            c = self._make_group(group)
            if n.hide_preview:
                c.group.collapsed = 1
                self.storage.update_group(group.id, collapsed=1)
            for w in ws:
                self._apply_visibility(w)
            self.storage.update_positions([(w.note.id, w.note.x, w.note.y) for w in ws])
            w = self.notes.pop(n.id)
            w.hide()
            w.deleteLater()
            self.storage.drop_note(n.id)
            if g is not None:
                touched[g.group.id] = g
        self.storage.drop_hidden_sections()
        self._lower_groups()
        self._sync_group_visibility()

    # ------------------------------------------------------------ Markdown
    @staticmethod
    def _reading_order(ws):
        return sorted(ws, key=lambda w: (round(w.note.y / 40), w.note.x))

    def markdown_for(self, ws, columns: bool = False) -> str:
        """columns：依欄（由左到右、欄內由上到下）排序。"""
        order = sorted(ws, key=lambda w: (round(w.note.x), w.note.y)) if columns else self._reading_order(ws)
        return "\n\n".join(md for w in order if (md := note_markdown(w.note, self.storage)))

    def group_markdown(self, g, level: int = 2) -> str:
        """群組轉成 Markdown：子群組是下一層標題，和便利貼一起依欄排列。"""
        ws = self.group_members(g)
        kids = self.children_of(g)
        head = "#" * level + f" {g.group.name or '群組'}"
        if not kids:
            body = self.markdown_for(ws)
            return head + (f"\n\n{body}" if body else "")
        units = [(w.note.x, w.note.y, w) for w in ws] + [(c.group.x, c.group.y, c) for c in kids]
        parts = [head]
        for _, _, u in sorted(units, key=lambda t: (round(t[0]), t[1])):
            if u in kids:
                parts.append(self.group_markdown(u, level + 1))
            elif md := note_markdown(u.note, self.storage):
                parts.append(md)
        return "\n\n".join(parts)

    def board_markdown(self) -> str:
        name = next((b.name for b in self.storage.all_boards() if b.id == self.storage.board_id), "佈告欄")
        parts = [f"# {name}"]
        in_group: set[int] = set()
        tops = [g for g in self.groups.values() if self.parent_of(g) is None]
        for g in sorted(tops, key=lambda g: (round(g.group.y / 40), g.group.x)):
            in_group |= {w.note.id for w in self.all_members(g)}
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
        self._finish_anim()
        src = {g.group.id: g for w in ws if (g := self._group_at(w.logical_rect().center())) is not None
               and not g.collapsed}
        self.storage.set_archived(ids, True)
        for i in ids:
            w = self.notes.pop(i)
            w.hide()
            w.deleteLater()
        self._forget_hidden(ids)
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

    def archive_group(self, g) -> None:
        """封存群組：連同子群組與裡面的便利貼一起收起來，取回時一起回來。"""
        self._finish_anim()
        snapshot = self._snapshot()
        root, parent = g.group.id, self.parent_of(g)
        gids = [root] + [c.group.id for c in self.children_of(g)]
        ids = [w.note.id for w in self.all_members(g)]
        self.storage.archive_group(root, gids, ids)
        for i in gids:
            self._collapsed_hidden.pop(i, None)         # 資料檔裡的記錄留著，取回時維持收合
        for w in [self.notes.pop(i) for i in ids] + [self.groups.pop(i) for i in gids]:
            w.hide()
            w.deleteLater()
        self.selection -= set(ids)
        if self.selected_group in gids:
            self.selected_group = None
        if parent is not None and not parent.collapsed:
            self.relayout_groups([parent])
        self._undo.append({"kind": "archive_group", "group": root, "snapshot": snapshot})
        self._notes_changed()
        extra = f"與 {len(ids)} 張便利貼" if ids else ""
        self.undoable.emit(f"已封存群組「{g.group.name or '未命名群組'}」{extra}（空白處右鍵「封存」可取回）")

    def unarchive_group(self, root: int, snapshot: dict | None = None) -> None:
        """取回封存的群組，放回原位置，重疊時自動讓開。snapshot：復原封存時回到當時的位置。"""
        self._finish_anim()
        gids, ids = self.storage.unarchive_group(root)
        if not gids:
            return
        pid = self.storage.get_group(root).parent_id
        parent = self.groups.get(pid) if pid is not None else None
        if parent is not None and self.parent_of(parent) is not None:
            parent = None                               # 上層群組自己變成子群組了（只有一層）
        if parent is not None and parent.collapsed:
            self.expand_group(parent)
            self._finish_anim()
        if pid is not None and parent is None:
            self.storage.update_group(root, parent_id=None)
        # 先記下其他群組的成員：取回的群組可能蓋到它們
        members = {gid: {w.note.id for w in ws} for gid, ws in self._members_map().items()}
        notes = [n for i in ids if i not in self.notes
                 and (n := self.storage.get_note(i)) is not None and not n.deleted]
        ids = {n.id for n in notes}
        for gid in gids:
            o = self._make_group(self.storage.get_group(gid))
            if o.collapsed:
                self._collapsed_hidden[gid] = ids & {int(x) for x in o.group.hidden_ids.split(",") if x}
        for n in notes:
            self._make_widget(n)
        g = self.groups[root]
        self._sync_group_visibility()
        self._restack()
        if snapshot is not None:
            self._restore_snapshot(snapshot)
        else:
            if parent is not None and not parent.full_rect().contains(g.full_rect().center()):
                from .board import GROUP_PAD
                # 上層群組搬走了：跟過去，放在它的內容下面
                self.link_layer.segments()              # 記下兩端位置，調整過的路線才會跟著平移
                p, gr = parent.group, g.group
                dx, dy = p.x + GROUP_PAD - gr.x, p.y + p.height - gr.y
                gr.x, gr.y = gr.x + dx, gr.y + dy
                g.apply_geometry()
                self.storage.update_group(root, x=gr.x, y=gr.y)
                for i in ids:
                    w = self.notes[i]
                    w.note.x, w.note.y = w.note.x + dx, w.note.y + dy
                    w.apply_position()
                self.storage.update_positions([(i, self.notes[i].note.x, self.notes[i].note.y) for i in ids])
            rest = set(ids)
            if not g.collapsed:
                for c in self.children_of(g):
                    r = c.full_rect()
                    mine = self._collapsed_hidden[c.group.id] if c.collapsed else \
                        {i for i in rest if r.contains(self.notes[i].logical_rect().center())}
                    members[c.group.id] = set(mine)
                    rest -= mine
            members[root] = rest
            if parent is not None:
                members.setdefault(parent.group.id, set())
                self.relayout_groups([parent], members=members)
            else:
                self.settle(last=[("g", root)], members=members)
            self._finish_anim()
        self._notes_changed()
        self.set_selection(set())
        self.select_group(root)
        self.view.ensure_note_visible(g)
        name = g.group.name or "未命名群組"
        self.message.emit(f"已復原：取消封存群組「{name}」" if snapshot is not None else f"已取回群組「{name}」")

    def trash_archived_group(self, root: int) -> int:
        """把封存的群組刪除，裡面的便利貼移到垃圾桶。回傳便利貼張數。"""
        gids, ids = self.storage.unarchive_group(root)
        self.storage.soft_delete(ids)
        self.storage.set_group_deleted(gids, True)
        return len(ids)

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
        self.link_layer.reset_lanes()
        self.link_routes = {lid: r for lid, r in self.storage.link_routes().items() if lid in self.links}
        self.link_layer.setGeometry(0, 0, self.width(), self.height())
        self.link_layer.update()

    # 連線的端點：便利貼是 id（int），群組是 ("g", 群組 id)
    @staticmethod
    def link_key(w):
        return ("g", w.group.id) if hasattr(w, "group") else w.note.id

    def link_proxy(self, key):
        """連線實際接到的端點：收合群組裡藏起來的便利貼（或上層群組收合而藏起來的子群組）
        改接到看得到的收合群組，收合、展開時連線都看得到。"""
        if isinstance(key, tuple):
            g = self.groups.get(key[1])
            if g is not None and g.isHidden():
                p = self.parent_of(g)
                if p is not None and p.collapsed and not p.isHidden():
                    return ("g", p.group.id)
            return key
        w = self.notes.get(key)
        if w is None or not w.isHidden():
            return key
        for gid, ids in self._collapsed_hidden.items():
            if key in ids:
                g = self.groups.get(gid)
                if g is not None and not g.isHidden():
                    return ("g", gid)
        return key

    def link_end(self, key):
        """端點目前畫得出來的元件（收合群組裡的便利貼畫在收合的群組上；隱藏、不存在回傳 None）。"""
        key = self.link_proxy(key)
        w = self.groups.get(key[1]) if isinstance(key, tuple) else self.notes.get(key)
        return None if w is None or w.isHidden() else w

    def link_color(self, key) -> str:
        w = self.groups.get(key[1]) if isinstance(key, tuple) else self.notes.get(key)
        if w is None:
            return "gray"
        return w.group.color if isinstance(key, tuple) else w.note.color

    def link_name(self, key) -> str:
        if isinstance(key, tuple):
            g = self.groups.get(key[1])
            return f"群組「{(g.group.name or '群組')[:30]}」" if g else "群組"
        w = self.notes.get(key)
        if w is None:
            return "便利貼"
        o = w.note
        return "「" + (o.title or (o.body.split("\n")[0] if o.body else "") or "便利貼")[:30] + "」"

    def _link_exists(self, key) -> bool:
        return (key[1] in self.groups) if isinstance(key, tuple) else (key in self.notes)

    def start_link(self, w) -> None:
        self._link_from = self.link_key(w)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._link_timer.start()
        self.message.emit("點另一張便利貼或群組標題來建立連線（Esc 或點空白處取消）")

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
        """連線模式中按下便利貼或群組：建立連線。回傳 True 表示已處理（不要開始拖曳）。"""
        if self._link_from is None:
            return False
        src = self._link_from
        self.cancel_link()
        dst = self.link_key(w)
        if src == dst or not self._link_exists(src):
            self.message.emit("已取消連線")
            return True
        self.link_keys(src, dst)
        return True

    def link_notes(self, a, b) -> None:
        self.link_keys(self.link_key(a), self.link_key(b))

    def link_keys(self, a, b) -> None:
        lid = self.storage.add_link(a, b)
        if lid is None:
            self.message.emit("這兩個已經連線了")
            return
        self.links[lid] = (a, b)
        self.link_layer.update()
        self.link_layer.kick_gaps()
        self.message.emit("已建立連線（右鍵 →「連線」可移除）")

    # ------------------------------------------------------------ 拖曳調整連線路線
    def _link_tol(self) -> float:
        return 7.0 / max(self.zoom, 0.2)

    def link_hover(self, pos) -> bool:
        """滑鼠在空白處移動：停在連線上時顯示把手與上下／左右箭頭游標。回傳是否停在連線上。"""
        if self._link_from is not None or self._link_drag is not None or not self.links:
            return False
        lp = self.to_logical(pos)
        end = self.link_layer.hit_end(lp, self._link_tol() * 1.4)
        if end is not None:
            self.link_layer.set_hover(end[0])
            self.setCursor(Qt.CursorShape.SizeAllCursor)
            return True
        hit = self.link_layer.hit(lp, self._link_tol())
        if hit is None:
            if self.link_layer._hover is not None:
                self.link_layer.set_hover(None)
                self.unsetCursor()
            return False
        self.link_layer.set_hover(hit[0])
        self.setCursor(Qt.CursorShape.SizeVerCursor if hit[1] else Qt.CursorShape.SizeHorCursor)
        return True

    def link_press_at(self, gpos) -> bool:
        """便利貼或群組標題列上按下（連線端點在邊上，一半蓋在便利貼上）：按在端點上就開始拖曳端點。"""
        return self.link_press(_GlobalPos(gpos, self), ends_only=True)

    def link_end_at(self, gpos) -> bool:
        """滑鼠在便利貼上、停在連線端點附近：強調那條連線。回傳是否在端點上。"""
        if not self.links or self._link_drag is not None:
            return False
        end = self.link_layer.hit_end(self.to_logical(QPointF(self.mapFromGlobal(QPointF(gpos)))), self._link_tol() * 1.4)
        self.link_layer.set_hover(end[0] if end is not None else None)
        return end is not None

    def link_move_at(self, gpos) -> None:
        if self._link_drag is not None:
            self.link_drag_move(_GlobalPos(gpos, self))

    def link_release_at(self, gpos) -> None:
        self.link_release(_GlobalPos(gpos, self))

    def link_press(self, e, ends_only: bool = False) -> bool:
        """在連線上按下左鍵：開始拖曳那一段（或端點）。"""
        if not self.links:
            return False
        lp = self.to_logical(e.position())
        end = self.link_layer.hit_end(lp, self._link_tol() * 1.4)
        if end is not None:
            lid = end[0]
            info = self.link_layer.route_info(lid)
            if info is not None:
                old = self.link_routes.get(lid)
                ends_pts = link_route.model_points(info[0], info[1], info[4], info[2], info[3])
                self._link_drag = {"lid": lid, "end": end[1], "model": info[4], "start": lp, "moved": False,
                                   "other": ends_pts[-1] if end[1] == 0 else ends_pts[0],
                                   "port": None, "old": None if old is None else dict(old, c=list(old["c"]))}
                self.link_layer.set_hover(lid)
                return True
        if ends_only:
            return False
        hit = self.link_layer.hit(lp, self._link_tol())
        if hit is None:
            return False
        lid = hit[0]
        info = self.link_layer.route_info(lid)
        if info is None:
            return False
        ra, rc, oa, oc, model = info
        pts = link_route.model_points(ra, rc, model, oa, oc)
        best = None
        for i, (a, c) in enumerate(zip(pts, pts[1:])):
            if math.hypot(c[0] - a[0], c[1] - a[1]) < 0.5:
                continue
            horiz = abs(a[1] - c[1]) < 1e-6
            if horiz and min(a[0], c[0]) - 8 <= lp.x() <= max(a[0], c[0]) + 8:
                dist = abs(lp.y() - a[1])
            elif not horiz and min(a[1], c[1]) - 8 <= lp.y() <= max(a[1], c[1]) + 8:
                dist = abs(lp.x() - a[0])
            else:
                continue
            if best is None or dist < best[0]:
                best = (dist, i, horiz)
        if best is None:
            return False
        old = self.link_routes.get(lid)
        self._link_drag = {"lid": lid, "model": model, "pts": pts, "idx": best[1], "horiz": best[2],
                           "start": lp, "moved": False,
                           "old": None if old is None else {"sa": old["sa"], "sb": old["sb"], "c": list(old["c"])}}
        self.link_layer.set_hover(lid)
        return True

    def _link_end_move(self, d: dict, lp: QPointF) -> None:
        """拖曳連線端點：吸到那一端便利貼（群組）最近的邊，重新找一條從那裡出去的路線。"""
        lid = d["lid"]
        pair = self.links.get(lid)
        if pair is None:
            return
        w = self.link_end(pair[d["end"]])
        if w is None:
            return
        r = w.logical_rect()
        side, off = link_route.nearest_port((r.left(), r.top(), r.right(), r.bottom()), (lp.x(), lp.y()))
        if off and self.snap_active():
            off = self._snap_port(r, side, off, d.get("other"))
        if d["port"] == (side, off):
            return
        d["port"] = (side, off)
        m = d["model"]
        if d["end"] == 0:
            other = m["sb"] if m.get("pb") is not None or d["old"] is not None else None
            pts = self.link_layer.route_ports(lid, side, off, other, m.get("pb"))
        else:
            other = m["sa"] if m.get("pa") is not None or d["old"] is not None else None
            pts = self.link_layer.route_ports(lid, other, m.get("pa"), side, off)
        new = link_route.to_model(pts) if pts else None
        if new is None:
            return
        for k in ("pa", "pb"):
            if m.get(k) is not None:
                new[k] = m[k]
        new["pa" if d["end"] == 0 else "pb"] = off
        new["c"] = [round(v, 1) for v in new["c"]]
        self.link_routes[lid] = new
        self.link_layer.route_changed(lid)

    # 拖曳連線時的吸附（開著「吸附格點」、沒按 Alt）：先對齊路線上其他段或另一端（拉成直線、消掉小彎），
    # 再對齊格點的點。
    LINK_SNAP_PX = 8        # 螢幕像素

    @staticmethod
    def _grid(v: float) -> float:
        return round((v - 11.0) / 22.0) * 22.0 + 11.0

    def _snap_seg(self, val: float, pts, i: int, horiz: bool) -> float:
        tol = self.LINK_SNAP_PX / self.zoom
        k = 1 if horiz else 0
        own = {i, i + 1}
        cands = [p[k] for j, p in enumerate(pts) if j not in own]
        near = min(cands, key=lambda v: abs(v - val), default=None)
        if near is not None and abs(near - val) <= tol:
            return round(near, 1)
        return self._grid(val)

    def _snap_port(self, r: QRectF, side: int, off: float, other) -> float:
        """出入口沿著邊的位置：對齊另一端（成一直線）或格點；不超出邊的範圍。"""
        if side in (0, 2):
            c, lim, k = r.center().y(), max(0.0, r.height() / 2 - 10), 1
        else:
            c, lim, k = r.center().x(), max(0.0, r.width() / 2 - 10), 0
        v = c + off
        tol = self.LINK_SNAP_PX / self.zoom
        if other is not None and abs(other[k] - v) <= tol:
            v = other[k]
        else:
            v = self._grid(v)
        return round(max(-lim, min(lim, v - c)), 3)

    def link_drag_move(self, e) -> None:
        d = self._link_drag
        lp = self.to_logical(e.position())
        if d.get("end") is not None:
            if not d["moved"] and (lp - d["start"]).manhattanLength() * self.zoom < 3:
                return
            d["moved"] = True
            self._link_end_move(d, lp)
            return
        delta = lp.y() - d["start"].y() if d["horiz"] else lp.x() - d["start"].x()
        if not d["moved"] and abs(delta) * self.zoom < 3:
            return
        d["moved"] = True
        m, pts, i = d["model"], d["pts"], d["idx"]
        c = list(m["c"])
        n = len(c)
        a = pts[i]
        val = round((a[1] if d["horiz"] else a[0]) + delta)
        if self.snap_active():
            val = self._snap_seg(val, pts, i, d["horiz"])
        straight = n == 1 and abs(pts[1][0] - pts[2][0]) < 1e-6 and abs(pts[1][1] - pts[2][1]) < 1e-6
        if straight and i in (0, 2):
            # 一直線：整條平移成ㄇ字形
            c = [link_route.stub_coord(pts[0], m["sa"]), val, link_route.stub_coord(pts[-1], m["sb"])]
        elif 1 <= i <= n:
            c[i - 1] = val
        elif i == 0:
            # 拖第一段：從起點先走一小段再轉彎，拖的是新的那一段
            c = [link_route.stub_coord(pts[0], m["sa"]), val] + c
        else:
            c = c + [val, link_route.stub_coord(pts[-1], m["sb"])]
        self.link_routes[d["lid"]] = dict(m, c=c)      # 保留使用者選的出入口（pa／pb）
        self.link_layer.route_changed(d["lid"])

    def link_release(self, e) -> bool:
        d, self._link_drag = self._link_drag, None
        if d is None:
            return False
        lid = d["lid"]
        if d["moved"] and lid in self.links:
            self.storage.set_link_route(lid, self.link_routes.get(lid))
            self._undo.append({"kind": "link_route", "lid": lid, "old": d["old"]})
            self.undoable.emit("已調整連線" + ("的出入口" if d.get("end") is not None else "路線")
                               + "（右鍵連線可「重設路線」）")
        self.link_hover(e.position())
        return True

    def reset_link_route(self, lid: int) -> None:
        old = self.link_routes.pop(lid, None)
        if old is None:
            return
        self.storage.set_link_route(lid, None)
        self._undo.append({"kind": "link_route", "lid": lid, "old": old})
        self.link_layer.route_changed(lid)
        self.undoable.emit("已重設連線路線（自動繞行）")

    def _undo_link_route(self, entry) -> None:
        lid = entry["lid"]
        if lid not in self.links:
            return
        if entry["old"] is None:
            self.link_routes.pop(lid, None)
        else:
            self.link_routes[lid] = entry["old"]
        self.storage.set_link_route(lid, entry["old"])
        self.link_layer.route_changed(lid)
        self.message.emit("已復原連線路線")

    def show_link_menu(self, lid: int, global_pos) -> None:
        dim = theme.TEXT_DIM
        menu = theme.dark_menu(self)
        s, d = self.links[lid]
        title = menu.addAction(f"{self.link_name(s)} → {self.link_name(d)}")
        title.setEnabled(False)
        menu.addSeparator()
        act_reset = menu.addAction(icons.icon("history", dim), "重設路線（自動繞行）")
        act_reset.setEnabled(lid in self.link_routes)
        act_remove = menu.addAction(icons.icon("x", dim), "移除連線")
        act = menu.exec(global_pos)
        if act is act_reset:
            self.reset_link_route(lid)
        elif act is act_remove:
            self.remove_link(lid)

    def links_of(self, key) -> list[tuple[int, object]]:
        """[(連線 id, 另一端)]；key 是便利貼 id 或 ("g", 群組 id)。"""
        out = []
        for lid, (s, d) in self.links.items():
            if s == key and self._link_exists(d):
                out.append((lid, d))
            elif d == key and self._link_exists(s):
                out.append((lid, s))
        return out

    def remove_link(self, lid: int) -> None:
        self.storage.remove_link(lid)
        self.links.pop(lid, None)
        self.link_routes.pop(lid, None)
        self.link_layer.forget(lid)
        self.link_layer.update()
        self.message.emit("已移除連線")

    def remove_links_of(self, ws) -> None:
        ids = {self.link_key(w) for w in ws}
        gone = [lid for lid, (s, d) in self.links.items() if s in ids or d in ids]
        for lid in gone:
            self.storage.remove_link(lid)
            self.links.pop(lid, None)
            self.link_routes.pop(lid, None)
            self.link_layer.forget(lid)
        self.link_layer.update()
        self.message.emit(f"已移除 {len(gone)} 條連線")

    # ------------------------------------------------------------ 備份
    def backup_keep(self) -> int:
        try:
            return max(1, int(self.storage.get_setting("backup_keep", 14)))
        except (TypeError, ValueError):
            return 14

    def backup_schedule(self) -> tuple[str, str]:
        """(模式, 時間)：模式 "startup" 每天第一次開啟、"time" 每天固定時間、"off" 關閉。"""
        mode = self.storage.get_setting("auto_backup", "startup")
        at = str(self.storage.get_setting("auto_backup_time", "18:00") or "18:00")
        return (mode if mode in ("startup", "time", "off") else "startup"), at

    def auto_backup_due(self) -> bool:
        mode, at = self.backup_schedule()
        if mode == "off":
            return False
        return self.storage.backup_due(24, at=at if mode == "time" else None)

    def backup_now(self, quiet: bool = False):
        try:
            path = self.storage.backup(keep=self.backup_keep())
        except Exception as ex:  # noqa: BLE001
            self.message.emit(f"備份失敗：{ex}")
            return None
        cloud = self.cloud_backup_enabled() and self.start_cloud_backup(path, quiet=quiet)
        if not quiet:
            self.message.emit(f"已備份到 backups\\{path.name}" + ("，正在複製到 OneDrive…" if cloud else ""))
        return path

    # ------------------------------------------------------------ OneDrive 備份
    def cloud_backup_enabled(self) -> bool:
        return bool(self.storage.get_setting("cloud_backup", False))

    def cloud_backup_busy(self) -> bool:
        return getattr(self, "_cloud_busy", False)

    def cloud_backup_due(self, hours: float = 24.0) -> bool:
        last = self.storage.get_setting("last_cloud_backup")
        try:
            return not last or datetime.now() - datetime.fromisoformat(last) >= timedelta(hours=hours)
        except (TypeError, ValueError):
            return True

    def start_cloud_backup(self, db_path=None, quiet: bool = True) -> bool:
        """把本機備份（預設最新一份）在背景複製到 OneDrive 資料夾。已在複製中或找不到資料夾時回傳 False。"""
        import threading
        from . import cloud_backup
        if self.cloud_backup_busy():
            return False
        if not getattr(self, "_cloud_connected", False):
            self.cloud_backup_done.connect(self._on_cloud_backup_done)
            self._cloud_connected = True
        dest = cloud_backup.target_dir(self.storage)
        if dest is None:
            self._cloud_failed("找不到 OneDrive 資料夾：請確認已安裝並登入 OneDrive，或在備份視窗選擇資料夾", quiet)
            return False
        if db_path is None:
            backups = self.storage.list_backups()
            db_path = backups[0] if backups else self.storage.backup(keep=self.backup_keep())
        self._cloud_busy = True
        keep, images = self.backup_keep(), self.storage.images_dir

        def work():
            try:
                res = cloud_backup.copy_backup(db_path, images, dest, keep)
            except Exception as ex:  # noqa: BLE001
                res = ex
            try:
                self.cloud_backup_done.emit((res, quiet))     # 跨執行緒：排進主執行緒處理
            except RuntimeError:
                pass                                        # 程式已關閉

        threading.Thread(target=work, daemon=True, name="onedrive-backup").start()
        self.cloud_backup_state.emit()
        return True

    def _cloud_failed(self, text: str, quiet: bool) -> None:
        prev = self.storage.get_setting("last_cloud_error")
        self.storage.set_setting("last_cloud_error", text)
        if not quiet or prev != text:       # 自動備份同樣的錯誤只提示一次
            self.message.emit(f"OneDrive 備份失敗：{text}")
        self.cloud_backup_state.emit()

    def _on_cloud_backup_done(self, payload) -> None:
        import sqlite3
        from .storage import now_iso
        res, quiet = payload
        self._cloud_busy = False
        try:
            if isinstance(res, Exception):
                self._cloud_failed(str(res), quiet)
                return
            self.storage.set_setting("last_cloud_backup", now_iso())
            self.storage.set_setting("last_cloud_error", None)
        except sqlite3.Error:
            return                          # 資料庫已關閉（程式結束中）
        if not quiet:
            self.message.emit("已備份到 OneDrive")
        self.cloud_backup_state.emit()

    # ------------------------------------------------------------ 同步（手機、其他電腦，見 sync.py）
    def sync_enabled(self) -> bool:
        return bool(self.storage.get_setting("sync", False))

    def sync_busy(self) -> bool:
        return getattr(self, "_sync_busy", False)

    def start_sync(self, quiet: bool = True) -> bool:
        """在背景執行緒同步（用另一條資料庫連線）。已在同步中或找不到資料夾時回傳 False。"""
        import sqlite3
        import threading
        from . import cloud_backup, sync
        if self.sync_busy():
            return False
        if not getattr(self, "_sync_connected", False):
            self.sync_done.connect(self._on_sync_done)
            self._sync_connected = True
        root = cloud_backup.sync_dir(self.storage)
        if root is None:
            self._sync_failed("找不到 OneDrive 資料夾：請確認已安裝並登入 OneDrive，或在備份視窗選擇資料夾", quiet)
            return False
        self._sync_busy = True
        db, images = self.storage.db_path, self.storage.images_dir

        def work():
            try:
                with sync.LOCK:
                    conn = sqlite3.connect(db, timeout=15)
                    try:
                        res = sync.SyncEngine(conn, images, root).sync()
                    finally:
                        conn.close()
            except Exception as ex:  # noqa: BLE001
                res = ex
            try:
                self.sync_done.emit((res, quiet))          # 跨執行緒：排進主執行緒處理
            except RuntimeError:
                pass                                        # 程式已關閉

        threading.Thread(target=work, daemon=True, name="onedrive-sync").start()
        self.sync_state.emit()
        return True

    def sync_on_close(self) -> None:
        """關閉程式時把最後的修改寫出去（同一條連線、在主執行緒）。"""
        from . import cloud_backup, sync
        if not self.sync_enabled() or self.sync_busy():
            return
        root = cloud_backup.sync_dir(self.storage)
        if root is None:
            return
        if not sync.LOCK.acquire(timeout=5):
            return                                      # 手機正在同步：下次開啟會再寫出
        try:
            engine = sync.SyncEngine(self.storage.conn, self.storage.images_dir, root)
            engine.export_changes(sync.SyncResult())
            self.storage.conn.commit()
        except Exception:  # noqa: BLE001 - 關閉時同步失敗不阻擋關閉，下次開啟會再寫出
            self.storage.conn.rollback()
        finally:
            sync.LOCK.release()

    def _sync_failed(self, text: str, quiet: bool) -> None:
        prev = self.storage.get_setting("last_sync_error")
        self.storage.set_setting("last_sync_error", text)
        if not quiet or prev != text:       # 自動同步同樣的錯誤只提示一次
            self.message.emit(f"同步失敗：{text}")
        self.sync_state.emit()

    def _on_sync_done(self, payload) -> None:
        import sqlite3
        from .storage import now_iso
        res, quiet = payload
        self._sync_busy = False
        try:
            if isinstance(res, Exception):
                self._sync_failed(str(res) or type(res).__name__, quiet)
                return
            self.storage.set_setting("last_sync", now_iso())
            self.storage.set_setting("last_sync_error", "；".join(res.errors) or None)
        except sqlite3.Error:
            return                          # 資料庫已關閉（程式結束中）
        if res.applied:
            pend = getattr(self, "_sync_changes", None) or {}
            for kind, ids in res.changed.items():
                pend.setdefault(kind, set()).update(ids)
            self._sync_changes = pend
            self._sync_reload()
        if getattr(self, "_sync_again", False):        # 同步期間手機又送來修改：再同步一次讀進來
            self._sync_again = False
            QTimer.singleShot(0, lambda: self.start_sync(quiet=True))
        if not quiet:
            parts = [f"收到 {res.applied} 筆", f"送出 {res.exported} 筆"]
            if res.pending or res.missing_images:
                parts.append("部分資料或圖片還沒傳到，稍後會再同步")
            self.message.emit("已同步：" + "，".join(parts))
        self.sync_state.emit()

    # ------------------------------------------------------------ 手機區網直連（見 lan_sync.py）
    def lan_enabled(self) -> bool:
        return bool(self.storage.get_setting("lan_sync", False))

    def lan_code(self) -> str:
        from . import lan_sync
        code = self.storage.get_setting("lan_code")
        if not code:
            code = lan_sync.new_code()
            self.storage.set_setting("lan_code", code)
        return code

    def lan_new_code(self) -> str:
        """重新產生配對碼：已配對的手機要重新輸入。"""
        from . import lan_sync
        self.storage.set_setting("lan_code", lan_sync.new_code())
        self.lan_refresh()
        return self.lan_code()

    def lan_server(self):
        return getattr(self, "_lan", None)

    def lan_refresh(self) -> None:
        """服務執行緒不能碰主執行緒的資料庫連線：把配對碼、資料夾、裝置代號先讀好給它。"""
        from . import cloud_backup, sync_schema
        self._lan_info = {"code": self.lan_code() if self.lan_enabled() else None,
                          "root": cloud_backup.sync_dir(self.storage),
                          "node": sync_schema.node(self.storage.conn)}

    def start_lan(self) -> bool:
        """依設定開啟或關閉區網服務。開啟失敗（連接埠被占用）時回傳 False。"""
        from . import lan_sync
        srv = self.lan_server()
        if not self.lan_enabled():
            if srv is not None:
                srv.stop()
                self._lan = None
            self.sync_state.emit()
            return True
        self.lan_refresh()
        if srv is None:
            if not getattr(self, "_lan_connected", False):
                self.lan_phone_done.connect(self._on_lan_phone_done)
                self._lan_connected = True
            port = int(self.storage.get_setting("lan_port", lan_sync.DEFAULT_PORT) or lan_sync.DEFAULT_PORT)
            srv = lan_sync.LanServer(
                get_code=lambda: self._lan_info["code"], get_root=lambda: self._lan_info["root"],
                my_node=lambda: self._lan_info["node"], export=self._lan_export,
                on_phone_done=lambda name: self.lan_phone_done.emit(name), port=port)
            self._lan = srv
        ok = srv.start()
        self.sync_state.emit()
        return ok

    def stop_lan(self) -> None:
        srv = self.lan_server()
        if srv is not None:
            srv.stop()
            self._lan = None

    def _lan_export(self, root) -> None:
        """（服務執行緒）手機開始同步：先把這台電腦的修改寫出，用自己的資料庫連線。"""
        import sqlite3
        from . import sync
        with sync.LOCK:
            conn = sqlite3.connect(self.storage.db_path, timeout=15)
            try:
                sync.SyncEngine(conn, self.storage.images_dir, root).export_changes(sync.SyncResult())
                conn.commit()
            finally:
                conn.close()

    def _on_lan_phone_done(self, name: str) -> None:
        """手機同步完：馬上讀入手機的修改（正在同步就等這次結束後再一次）。"""
        from .storage import now_iso
        self.storage.set_setting("lan_last", {"time": now_iso(), "device": name})
        if not self.sync_enabled():
            self.storage.set_setting("sync", True)
        if not self.start_sync(quiet=True) and self.sync_busy():
            self._sync_again = True
        self.sync_state.emit()

    def _user_busy(self) -> bool:
        from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QTextEdit
        if QApplication.activeModalWidget() is not None or QApplication.mouseButtons() != Qt.MouseButton.NoButton:
            return True
        if self._drag or self._gdrag or self._link_drag or self._band is not None or self._anims_running():
            return True
        return isinstance(QApplication.focusWidget(), (QLineEdit, QTextEdit, QPlainTextEdit))

    def _sync_reload(self) -> None:
        """套用了別台的變更：使用者沒在操作時更新畫面（正在拖曳、編輯時稍後再試）。
        只有便利貼變動時只更新那幾張；群組、連線、佈告欄有變動時整個重新載入。"""
        changes = getattr(self, "_sync_changes", None)
        if not changes:
            return
        if self._user_busy():
            if not getattr(self, "_sync_retry", False):
                self._sync_retry = True
                QTimer.singleShot(1000, self._sync_retry_reload)
            return
        self._sync_changes = {}
        if set(changes) <= {"note"}:
            self._sync_update_notes(changes["note"])
            return
        ids = [b.id for b in self.storage.all_boards()]
        if not ids:
            from .storage import now_iso
            self.storage.conn.execute("INSERT INTO boards (name, sort, created_at) VALUES ('佈告欄', 0, ?)",
                                      (now_iso(),))
            self.storage.conn.commit()
            ids = [b.id for b in self.storage.all_boards()]
        if self.storage.board_id not in ids:
            self.storage.set_current_board(ids[0])
        scroll = self.view.scroll_pos()
        self.reload_all()
        QTimer.singleShot(0, lambda: self.view.set_scroll_pos(*scroll))

    def _sync_retry_reload(self) -> None:
        self._sync_retry = False
        self._sync_reload()

    def _sync_update_notes(self, ids: set[int]) -> None:
        """只更新別台改過的便利貼（不重新排列：位置以別台為準，避免兩邊來回改位置）。"""
        board_id = self.storage.board_id
        gone = []
        for nid in ids:
            note = self.storage.get_note(nid)
            w = self.notes.get(nid)
            show = note is not None and not note.deleted and not note.archived and note.board_id == board_id
            if w is not None and not show:
                w.hide()
                w.deleteLater()
                self.notes.pop(nid, None)
                gone.append(nid)
            elif w is not None:
                w.note = note
                w.refresh()
                w.apply_geometry()
                self._apply_visibility(w)
            elif show:
                self._make_widget(note)
        if gone:
            self._forget_hidden(gone)
            self.selection -= set(gone)
        self._restack()
        self.refresh_group_counts()
        self.update_extent()
        self._emit_counts()
        self.load_links()
        self.boards_changed.emit()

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
        self.theme_changed.emit(theme.STYLE)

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
        return load_templates(self.storage)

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
            self.relayout_groups([g], grid=True)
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
