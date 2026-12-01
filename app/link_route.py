"""連線的直角繞行：在兩張便利貼（或群組）之間找一條只有水平、垂直線段、不穿過其他便利貼的路線。

做法：用障礙物（放大一點）的邊、出入口與兩端之間的中線當格線，
在稀疏格線上用 A*（轉彎有額外成本）找最短、轉彎最少的路線。
只看兩端附近的範圍，便利貼再多也不會變慢太多。"""
from __future__ import annotations

import heapq
import math
from bisect import bisect_left, bisect_right

Rect = tuple[float, float, float, float]      # (左, 上, 右, 下)

MARGIN = 8.0       # 路線離便利貼至少這麼遠（群組裡便利貼間距 16，剛好可以從正中間穿過）
COMFORT = 22.0     # 比這更靠近便利貼的路段成本加重：有空間時離遠一點
NEAR_COST = 0.7    # 靠近便利貼的路段，每單位長度多算這麼多
STUB = 16.0        # 從邊緣先直直走出去這麼長再轉彎
BEND = 40.0        # 每轉一次彎的額外成本（等於多走這麼長）
AWAY = 60.0        # 從背對另一端的那一邊出去（或從背面進來）的額外成本：路線比較順
CHANNEL = 240.0    # 相鄰便利貼之間距離小於這個時，加一條走在正中間的格線
REACH = 120.0      # 只在兩端外圍這麼遠的範圍內找路
H_WEIGHT = 1.15   # A* 估計值放大倍數：越大越快，但路線可能多轉幾次彎
_DIRS = ((1, 0), (0, 1), (-1, 0), (0, -1))      # 右、下、左、上


def _ports(r: Rect, blockers: list[Rect], off: tuple[float, float] = (0.0, 0.0)):
    """四邊的出入口：[(邊上的點, 往外走一小段的點, 方向索引, 那一小段的長度)]。
    off = (左右兩邊沿著邊的偏移, 上下兩邊沿著邊的偏移)：同一張有好幾條連線時錯開，不會疊在一起。
    旁邊很擠時（例如群組裡間距 16）縮短那一小段，還是走得出去。"""
    x0, y0, x1, y1 = r
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    lim_y, lim_x = max(0.0, (y1 - y0) / 2 - 10), max(0.0, (x1 - x0) / 2 - 10)
    cy += max(-lim_y, min(lim_y, off[0]))
    cx += max(-lim_x, min(lim_x, off[1]))
    sides = (((x1, cy), 0), ((cx, y1), 1), ((x0, cy), 2), ((cx, y0), 3))
    out = []
    for p, d in sides:
        dx, dy = _DIRS[d]
        for stub in (STUB, 12.0, 10.0, MARGIN):
            q = (p[0] + dx * stub, p[1] + dy * stub)
            if not any(_inside(q, o) for o in blockers):
                out.append((p, q, d, stub))
                break
    return out


def _inside(p, r: Rect) -> bool:
    return r[0] < p[0] < r[2] and r[1] < p[1] < r[3]


def _inflate(r: Rect, m: float) -> Rect:
    return (r[0] - m, r[1] - m, r[2] + m, r[3] + m)


def _simplify(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for p in pts:
        if out and abs(out[-1][0] - p[0]) < 1e-6 and abs(out[-1][1] - p[1]) < 1e-6:
            continue
        if len(out) >= 2:
            a, b = out[-2], out[-1]
            if (abs(a[0] - b[0]) < 1e-6 and abs(b[0] - p[0]) < 1e-6) or \
               (abs(a[1] - b[1]) < 1e-6 and abs(b[1] - p[1]) < 1e-6):
                out[-1] = p
                continue
        out.append(p)
    return out


def region(a: Rect, b: Rect) -> Rect:
    """找路的範圍：兩端的聯集再往外 REACH。"""
    return (min(a[0], b[0]) - REACH, min(a[1], b[1]) - REACH,
            max(a[2], b[2]) + REACH, max(a[3], b[3]) + REACH)


def route(a: Rect, b: Rect, obstacles: list[Rect], off_a=(0.0, 0.0), off_b=(0.0, 0.0),
          side_a: int | None = None, side_b: int | None = None) -> list[tuple[float, float]] | None:
    """從 a 到 b 的直角路線（含兩端邊上的點）；找不到時回傳 None。
    obstacles 不要包含 a、b 本身；落在範圍外的會被忽略。
    side_a／side_b：只從指定的邊出去／進來（使用者選了出入口時）。"""
    reg = region(a, b)
    obs = [_inflate(o, MARGIN) for o in obstacles
           if o[2] > reg[0] and o[0] < reg[2] and o[3] > reg[1] and o[1] < reg[3]]
    blockers = obs + [_inflate(a, MARGIN), _inflate(b, MARGIN)]

    starts = _ports(a, blockers, off_a)
    goals = _ports(b, blockers, off_b)
    if side_a is not None:
        starts = [t for t in starts if t[2] == side_a] or _forced_port(a, side_a, off_a)
    if side_b is not None:
        goals = [t for t in goals if t[2] == side_b] or _forced_port(b, side_b, off_b)
    if not starts or not goals:
        return None
    acx, acy = (a[0] + a[2]) / 2, (a[1] + a[3]) / 2
    bcx, bcy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2

    def away(d, fx, fy, tx, ty):
        dx, dy = _DIRS[d]
        return AWAY if dx * (tx - fx) + dy * (ty - fy) <= 0 else 0.0

    xs = {reg[0], reg[2]}
    ys = {reg[1], reg[3]}
    comfort = [_inflate(o, COMFORT - MARGIN) for o in obs]
    for o in blockers + comfort:
        xs.update((o[0], o[2]))
        ys.update((o[1], o[3]))
    for _p, q, _d, _s in starts + goals:
        xs.add(q[0])
        ys.add(q[1])
    # 兩端之間空隙的中線：路線走在正中間比較好看
    if a[2] <= b[0] or b[2] <= a[0]:
        xs.add((max(a[0], b[0]) + min(a[2], b[2])) / 2)
    if a[3] <= b[1] or b[3] <= a[1]:
        ys.add((max(a[1], b[1]) + min(a[3], b[3])) / 2)
    # 相鄰便利貼之間通道的中線：穿過一排便利貼時走在縫隙正中間，不會一下貼左邊一下貼右邊
    core = (min(a[0], b[0]) - 40, min(a[1], b[1]) - 40, max(a[2], b[2]) + 40, max(a[3], b[3]) + 40)
    raw = [o for o in obstacles if o[2] > core[0] and o[0] < core[2] and o[3] > core[1] and o[1] < core[3]]
    if len(raw) > 24:
        raw = []            # 很密的時候不加通道中線（格線太多會變慢）
    raw += [a, b]
    for o in raw:
        right = min((q[0] for q in raw if q is not o and 0 < q[0] - o[2] < CHANNEL
                     and q[1] < o[3] and o[1] < q[3]), default=None)
        if right is not None:
            xs.add((o[2] + right) / 2)
        below = min((q[1] for q in raw if q is not o and 0 < q[1] - o[3] < CHANNEL
                     and q[0] < o[2] and o[0] < q[2]), default=None)
        if below is not None:
            ys.add((o[3] + below) / 2)
    xs = sorted(x for x in xs if reg[0] <= x <= reg[2])
    ys = sorted(y for y in ys if reg[1] <= y <= reg[3])
    nx, ny = len(xs), len(ys)

    # 格點與格線段是否被擋住：格線包含每個障礙物的邊，所以每一小段不是整段在裡面就是整段在外面。
    # 用一維 bytearray（索引 j * nx + i）存，比 set 快很多。
    n = nx * ny

    def mark(rects, nodes, hseg, vseg):
        for o in rects:
            i_in0, i_in1 = bisect_right(xs, o[0]), bisect_left(xs, o[2])     # 嚴格在內的 x 索引 [i_in0, i_in1)
            j_in0, j_in1 = bisect_right(ys, o[1]), bisect_left(ys, o[3])
            i_e0, j_e0 = bisect_left(xs, o[0]), bisect_left(ys, o[1])        # 從左邊／上邊那條線開始的線段
            if i_in1 > i_e0:
                ones = b"\x01" * (i_in1 - i_e0)
                for j in range(j_in0, j_in1):
                    hseg[j * nx + i_e0:j * nx + i_in1] = ones          # xs[i]→xs[i+1]、y=ys[j]
            if i_in1 > i_in0:
                ones = b"\x01" * (i_in1 - i_in0)
                for j in range(j_e0, j_in1):
                    vseg[j * nx + i_in0:j * nx + i_in1] = ones         # x=xs[i]、ys[j]→ys[j+1]
                if nodes is not None:
                    for j in range(j_in0, j_in1):
                        nodes[j * nx + i_in0:j * nx + i_in1] = ones

    blocked, hblock, vblock = bytearray(n), bytearray(n), bytearray(n)
    mark(blockers, blocked, hblock, vblock)
    hnear, vnear = bytearray(n), bytearray(n)
    mark(comfort, None, hnear, vnear)

    xi = {x: k for k, x in enumerate(xs)}
    yi = {y: k for k, y in enumerate(ys)}
    goal_at: dict[int, list] = {}
    for p, q, d, stub in goals:
        goal_at.setdefault(yi[q[1]] * nx + xi[q[0]], []).append((p, d, stub + away(d, p[0], p[1], acx, acy)))
    gxa = min(q[0] for _p, q, _d, _s in goals)
    gxb = max(q[0] for _p, q, _d, _s in goals)
    gya = min(q[1] for _p, q, _d, _s in goals)
    gyb = max(q[1] for _p, q, _d, _s in goals)
    # 到出入口範圍的距離。乘上 W：路線大多貼著便利貼走（成本較高），估計值放大一點搜尋快很多，
    # 找到的仍是很接近最短、轉彎最少的路線。
    w = H_WEIGHT
    hx = [w * (gxa - x if x < gxa else x - gxb if x > gxb else 0.0) for x in xs]
    hy = [w * (gya - y if y < gya else y - gyb if y > gyb else 0.0) for y in ys]
    near_w = 1 + NEAR_COST

    heap: list = []
    best_g: dict[int, float] = {}
    parent: dict[int, int] = {}
    first: dict[int, tuple] = {}
    for p, q, d, stub in starts:
        st = (yi[q[1]] * nx + xi[q[0]]) * 4 + d
        stub += away(d, p[0], p[1], bcx, bcy)
        if best_g.get(st, 1e18) > stub:
            best_g[st] = stub
            parent[st] = -1
            first[st] = p
            heapq.heappush(heap, (stub + hx[xi[q[0]]] + hy[yi[q[1]]], stub, st))

    push, pop = heapq.heappush, heapq.heappop
    best_total, best_end = 1e18, None
    while heap:
        f, g, st = pop(heap)
        if f >= best_total:
            break
        if g > best_g.get(st, 1e18):
            continue
        node, d = divmod(st, 4)
        j, i = divmod(node, nx)
        ga = goal_at.get(node)
        if ga:
            for gp, gd, gstub in ga:
                # 最後一段要垂直走進邊：方向應該是出口方向的反向
                total = g + gstub + (0 if d == (gd + 2) % 4 else BEND)
                if total < best_total:
                    best_total, best_end = total, (st, gp)
        back = (d + 2) % 4
        # 右
        if back != 0 and i + 1 < nx and not hblock[node] and not blocked[node + 1]:
            ng = g + (xs[i + 1] - xs[i]) * (near_w if hnear[node] else 1) + (0 if d == 0 else BEND)
            ns = (node + 1) * 4
            if ng < best_g.get(ns, 1e18):
                best_g[ns] = ng
                parent[ns] = st
                push(heap, (ng + hx[i + 1] + hy[j], ng, ns))
        # 下
        if back != 1 and j + 1 < ny and not vblock[node] and not blocked[node + nx]:
            ng = g + (ys[j + 1] - ys[j]) * (near_w if vnear[node] else 1) + (0 if d == 1 else BEND)
            ns = (node + nx) * 4 + 1
            if ng < best_g.get(ns, 1e18):
                best_g[ns] = ng
                parent[ns] = st
                push(heap, (ng + hx[i] + hy[j + 1], ng, ns))
        # 左
        if back != 2 and i > 0 and not hblock[node - 1] and not blocked[node - 1]:
            ng = g + (xs[i] - xs[i - 1]) * (near_w if hnear[node - 1] else 1) + (0 if d == 2 else BEND)
            ns = (node - 1) * 4 + 2
            if ng < best_g.get(ns, 1e18):
                best_g[ns] = ng
                parent[ns] = st
                push(heap, (ng + hx[i - 1] + hy[j], ng, ns))
        # 上
        if back != 3 and j > 0 and not vblock[node - nx] and not blocked[node - nx]:
            ng = g + (ys[j] - ys[j - 1]) * (near_w if vnear[node - nx] else 1) + (0 if d == 3 else BEND)
            ns = (node - nx) * 4 + 3
            if ng < best_g.get(ns, 1e18):
                best_g[ns] = ng
                parent[ns] = st
                push(heap, (ng + hx[i] + hy[j - 1], ng, ns))

    if best_end is None:
        return None
    st, gp = best_end
    chain = []
    cur = st
    start_p = None
    while cur != -1:
        chain.append(cur // 4)
        if parent[cur] == -1:
            start_p = first[cur]
        cur = parent[cur]
    chain.reverse()
    pts = [start_p] + [(xs[c % nx], ys[c // nx]) for c in chain] + [gp]
    if side_b is not None:
        return _simplify(pts)           # 終點位置是使用者選的：不要滑動
    return _straighten(_simplify(pts), b)


def _forced_port(r: Rect, side: int, off):
    """指定的邊外面太擠（出入口被擋住）：還是從那一邊出去，只走最短的一小段。"""
    p = side_point(r, side, off)
    dx, dy = _DIRS[side]
    return [(p, (p[0] + dx * MARGIN, p[1] + dy * MARGIN), side, MARGIN)]


def _straighten(pts: list[tuple[float, float]], b: Rect) -> list[tuple[float, float]]:
    """出入口錯開造成的小折（直線中間只差幾像素）：把終點沿著邊滑過去，拉成一直線。"""
    if len(pts) != 4:
        return pts
    p0, m1, m2, p1 = pts
    if abs(p0[1] - m1[1]) < 1e-6 and abs(m1[0] - m2[0]) < 1e-6 and abs(m2[1] - p1[1]) < 1e-6             and abs(m2[1] - m1[1]) <= 2 * MARGIN + 4 and b[1] + 6 < p0[1] < b[3] - 6:
        return [p0, (p1[0], p0[1])]
    if abs(p0[0] - m1[0]) < 1e-6 and abs(m1[1] - m2[1]) < 1e-6 and abs(m2[0] - p1[0]) < 1e-6             and abs(m2[0] - m1[0]) <= 2 * MARGIN + 4 and b[0] + 6 < p0[0] < b[2] - 6:
        return [p0, (p0[0], p1[1])]
    return pts


# ================================================================== 使用者調整的路線
# 路線記成 {"sa": 起點從哪一邊出去, "sb": 終點從哪一邊進來, "c": [中間各段的位置]}。
# 邊：0 右、1 下、2 左、3 上。第一段從起點的邊直直出去（左右邊是水平段），之後水平、垂直交替，
# c 依序是中間每一段的位置（垂直段記 x、水平段記 y），最後一段直直進入終點的邊。
# 端點移動時只有第一段與最後一段跟著伸縮，中間的形狀不變。

def side_point(r: Rect, side: int, off: tuple[float, float] = (0.0, 0.0)) -> tuple[float, float]:
    """邊上的出入口（與自動路線相同的錯開方式）。"""
    x0, y0, x1, y1 = r
    lim_y, lim_x = max(0.0, (y1 - y0) / 2 - 10), max(0.0, (x1 - x0) / 2 - 10)
    cy = (y0 + y1) / 2 + max(-lim_y, min(lim_y, off[0]))
    cx = (x0 + x1) / 2 + max(-lim_x, min(lim_x, off[1]))
    return ((x1, cy), (cx, y1), (x0, cy), (cx, y0))[side]


def model_points(a: Rect, b: Rect, model: dict, off_a=(0.0, 0.0), off_b=(0.0, 0.0)) -> list[tuple[float, float]]:
    """依使用者路線算出完整的點（不合併：第 i 段就是 points[i]→points[i+1]）。
    第 0 段與最後一段是接到端點的固定段，第 1..len(c) 段對應 c。
    路線裡有 pa／pb（使用者選的出入口位置）時，取代自動錯開的偏移。"""
    if model.get("pa") is not None:
        off_a = (model["pa"], model["pa"])
    if model.get("pb") is not None:
        off_b = (model["pb"], model["pb"])
    p0 = side_point(a, model["sa"], off_a)
    p1 = side_point(b, model["sb"], off_b)
    pts = [p0]
    cur = p0
    horiz = model["sa"] in (0, 2)
    for v in model["c"]:
        cur = (v, cur[1]) if horiz else (cur[0], v)
        pts.append(cur)
        horiz = not horiz
    # 最後一段的方向由終點的邊決定；接上去之前的那一段對齊終點
    pts.append((p1[0], cur[1]) if horiz else (cur[0], p1[1]))
    pts.append(p1)
    return pts


def shift_model(model: dict, dx: float, dy: float) -> dict:
    """整條路線平移（兩端一起移動時，中間各段跟著走）。c 依序是 x、y 交替（第一段方向由起點的邊決定）。"""
    horiz = model["sa"] in (0, 2)
    c = []
    for v in model["c"]:
        c.append(v + (dx if horiz else dy))
        horiz = not horiz
    return dict(model, c=c)


def to_model(pts: list[tuple[float, float]]) -> dict | None:
    """把自動路線（合併過的直角折線）轉成可以調整的路線；不是直角折線時回傳 None。"""
    if len(pts) < 2:
        return None
    segs = []
    for p, q in zip(pts, pts[1:]):
        dx, dy = q[0] - p[0], q[1] - p[1]
        if abs(dx) > 1e-6 and abs(dy) > 1e-6:
            return None
        if abs(dx) < 1e-6 and abs(dy) < 1e-6:
            continue
        segs.append((p, q, abs(dy) < 1e-6))
    if not segs:
        return None

    def out_side(dx, dy):           # 往這個方向走出去 = 從哪一邊出去
        return 0 if dx > 0 else 2 if dx < 0 else 1 if dy > 0 else 3

    f0, f1, _h = segs[0]
    l0, l1, _h = segs[-1]
    sa = out_side(f1[0] - f0[0], f1[1] - f0[1])
    sb = (out_side(l1[0] - l0[0], l1[1] - l0[1]) + 2) % 4      # 往右走進來 = 從左邊進來
    if len(segs) == 1:
        # 一直線：中間放一段長度為 0 的垂直段，拖曳時才有東西可以調
        p, q, h = segs[0]
        c = [(p[0] + q[0]) / 2] if h else [(p[1] + q[1]) / 2]
    else:
        c = [(p[0] if not h else p[1]) for p, q, h in segs[1:-1]]
    return {"sa": sa, "sb": sb, "c": c}


def stub_coord(p: tuple[float, float], side: int) -> float:
    """從 p 沿著邊的方向走出去 STUB 的位置（拖曳第一段或最後一段時新增的轉角用）。"""
    dx, dy = _DIRS[side]
    return p[0] + dx * STUB if dx else p[1] + dy * STUB


def simplify(pts):
    return _simplify(pts)


def nearest_port(r: Rect, p: tuple[float, float]) -> tuple[int, float]:
    """r 的四邊上離 p 最近的位置：(邊, 相對邊中點的偏移)。靠近中點時吸到正中間。"""
    x0, y0, x1, y1 = r
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    px, py = min(max(p[0], x0), x1), min(max(p[1], y0), y1)
    cands = ((math.hypot(p[0] - x1, p[1] - py), 0), (math.hypot(p[0] - px, p[1] - y1), 1),
             (math.hypot(p[0] - x0, p[1] - py), 2), (math.hypot(p[0] - px, p[1] - y0), 3))
    side = min(cands)[1]
    if side in (0, 2):
        lim = max(0.0, (y1 - y0) / 2 - 10)
        off = py - cy
    else:
        lim = max(0.0, (x1 - x0) / 2 - 10)
        off = px - cx
    off = max(-lim, min(lim, off))
    if abs(off) < 8:
        off = 0.0
    return side, round(off, 1)
