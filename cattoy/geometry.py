"""2次元の幾何ユーティリティ（numpy / OpenCV に依存しない純 Python 実装）。

座標はすべてカメラ画像のピクセル座標 (x, y) を想定する。
"""

from __future__ import annotations

import math
from typing import Sequence

Point = tuple[float, float]
Polygon = Sequence[Point]
Rect = tuple[float, float, float, float]  # 左, 上, 右, 下


def dist(a: Point, b: Point) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def norm(v: Point) -> float:
    return math.hypot(v[0], v[1])


def unit(v: Point, fallback: Point = (1.0, 0.0)) -> Point:
    n = norm(v)
    if n < 1e-9:
        return fallback
    return (v[0] / n, v[1] / n)


def move_towards(p: Point, target: Point, max_step: float) -> Point:
    """p から target へ最大 max_step だけ近づけた点を返す。"""
    d = dist(p, target)
    if d <= max_step or d < 1e-9:
        return target
    r = max_step / d
    return (p[0] + (target[0] - p[0]) * r, p[1] + (target[1] - p[1]) * r)


def point_in_polygon(p: Point, poly: Polygon) -> bool:
    """レイキャスティング法による内外判定（境界上は不定）。"""
    x, y = p
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y):
            x_cross = (xj - xi) * (y - yi) / (yj - yi) + xi
            if x < x_cross:
                inside = not inside
        j = i
    return inside


def _closest_on_segment(p: Point, a: Point, b: Point) -> Point:
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    l2 = dx * dx + dy * dy
    if l2 < 1e-12:
        return a
    t = ((p[0] - ax) * dx + (p[1] - ay) * dy) / l2
    t = max(0.0, min(1.0, t))
    return (ax + t * dx, ay + t * dy)


def centroid(poly: Polygon) -> Point:
    n = len(poly)
    return (sum(p[0] for p in poly) / n, sum(p[1] for p in poly) / n)


def clamp_to_polygon(p: Point, poly: Polygon, inset: float = 1.0) -> Point:
    """p が多角形の外なら、境界上の最近点を inset ピクセルだけ内側へ寄せて返す。"""
    if len(poly) < 3 or point_in_polygon(p, poly):
        return p
    best = None
    best_d = math.inf
    n = len(poly)
    for i in range(n):
        q = _closest_on_segment(p, poly[i], poly[(i + 1) % n])
        d = dist(p, q)
        if d < best_d:
            best, best_d = q, d
    assert best is not None
    c = centroid(poly)
    q = move_towards(best, c, inset)
    if point_in_polygon(q, poly):
        return q
    # へこんだ形では、重心の向きが内側とは限らない。まわりから内側の点を探す
    for r in (inset, 2 * inset, 4 * inset):
        for k in range(16):
            a = math.pi * k / 8
            q = (best[0] + r * math.cos(a), best[1] + r * math.sin(a))
            if point_in_polygon(q, poly):
                return q
    return best


def crosses_itself(poly: Polygon) -> bool:
    """多角形の辺どうしが交差しているか（となり合う辺は除く）。"""

    def side(a: Point, b: Point, p: Point) -> float:
        return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])

    n = len(poly)
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        for j in range(i + 2, n):
            if (j + 1) % n == i:
                continue
            c, d = poly[j], poly[(j + 1) % n]
            if side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0:
                return True
    return False


def convex_hull(points: Sequence[Point]) -> list[Point]:
    """Andrew の monotone chain 法。反時計回り（画像座標では時計回りに見える）で返す。"""
    pts = sorted(set((float(x), float(y)) for x, y in points))
    if len(pts) <= 2:
        return pts

    def cross(o: Point, a: Point, b: Point) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list[Point] = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: list[Point] = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def shrink_polygon(poly: Polygon, ratio: float) -> list[Point]:
    """重心に向かって ratio（0〜1）だけ縮める。凸多角形向けの簡易版。"""
    c = centroid(poly)
    return [(c[0] + (x - c[0]) * (1 - ratio), c[1] + (y - c[1]) * (1 - ratio)) for x, y in poly]


def point_in_rect(p: Point, r: Rect) -> bool:
    return r[0] <= p[0] <= r[2] and r[1] <= p[1] <= r[3]


def expand_rect(r: Rect, m: float) -> Rect:
    return (r[0] - m, r[1] - m, r[2] + m, r[3] + m)


def rect_near_polygon(r: Rect, poly: Polygon, margin: float = 0.0) -> bool:
    """四角を margin だけ広げた範囲が、多角形と重なるか（辺は細かく区切って調べる）。"""
    r = expand_rect(r, margin)
    corners = [(r[0], r[1]), (r[2], r[1]), (r[2], r[3]), (r[0], r[3])]
    if any(point_in_polygon(c, poly) for c in corners):
        return True
    for a, b in zip(poly, [*poly[1:], poly[0]]):
        n = max(int(dist(a, b) // 4), 1)
        if any(point_in_rect((a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n), r) for k in range(n + 1)):
            return True
    return False


def push_out_of_rect(p: Point, r: Rect, gap: float = 1.0) -> Point:
    """p が四角の中なら、いちばん近い辺の gap ピクセル外へ出した点を返す（外ならそのまま）。"""
    if not point_in_rect(p, r):
        return p
    x, y = p
    x1, y1, x2, y2 = r
    exits = [(x - x1, (x1 - gap, y)), (x2 - x, (x2 + gap, y)), (y - y1, (x, y1 - gap)), (y2 - y, (x, y2 + gap))]
    return min(exits, key=lambda e: e[0])[1]
