"""操作画面の映像の上で囲んだ「遊ぶ範囲」を、レーザーが届く範囲と合わせる。

レーザーを正しく狙えるのは、位置合わせで実際に光が写った範囲（届く範囲）の中だけ。
囲んだ形のうち届く範囲と重なる所だけを使い、足りない所は、囲んだ形から角度を見積もって測り足す（calibrate.py）。
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np

from .calibration import PolyMap, grid_angles, reach_polygon
from .geometry import Point, Rect, convex_hull, dist, expand_rect, point_in_polygon, point_in_rect

Points = Sequence[tuple[float, float, float, float]]  # 光が写った点（x, y, パン, チルト）

REACH_SHRINK = 0.02  # 届く範囲の端は、測った点の凸包をこれだけ縮めた所とする
GROW = 0.5  # 1 回の位置合わせで広げる角度の上限（今測ってある幅に対する、片側の割合）。遠いほど見積もりが外れるため
GROW_MIN = 8.0  # 測ってある幅が狭くても、片側にこの角度（度）までは広げてよい
STEP = 4.0  # 囲んだ所がまだ遠いとき、そちらへ向けて測る小さな格子の間隔（度）
AROUND = 0.05  # 囲んだ線の外側も、画像の幅に対してこの割合までは測る（線のきわまで届くように）
COVERED = 0.95  # 囲んだ所のうち、これだけ届けば「全部届く」とみなす


def _mask(poly: Sequence[Point], size: tuple[int, int]) -> np.ndarray:
    import cv2

    m = np.zeros((size[1], size[0]), np.uint8)
    if len(poly) >= 3:
        cv2.fillPoly(m, [np.round(np.asarray(poly, dtype=np.float64)).astype(np.int32)], 1)
    return m


def _without(mask: np.ndarray, rects: Sequence[Rect]) -> np.ndarray:
    out = mask.copy()
    for x1, y1, x2, y2 in rects:
        out[max(int(y1), 0) : max(int(y2) + 1, 0), max(int(x1), 0) : max(int(x2) + 1, 0)] = 0
    return out


def usable_area(
    poly: Sequence[Point], reach: Sequence[Point], size: tuple[int, int], no_go: Sequence[Rect] = ()
) -> tuple[list[Point], float]:
    """囲んだ形のうちレーザーが届く所（reach）に入る部分（多角形）と、届く割合（0〜1）。届く所がなければ ([], 0.0)。

    割合は、禁止エリア（no_go）を除いた所で数える。

    へこんだ形で届く所がいくつかに分かれるときは、いちばん広い所だけを使う（離れた所へは、線の外を通らないと行けない）。
    """
    import cv2

    want = _mask(poly, size)
    both = want & _mask(reach, size)
    parts, _ = cv2.findContours(both, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not parts:
        return [], 0.0
    part = max(parts, key=cv2.contourArea)
    out = [(float(x), float(y)) for x, y in cv2.approxPolyDP(part, 1.0, True)[:, 0]]
    if len(out) < 3 or cv2.contourArea(part) < 1e-3 * size[0] * size[1]:
        return [], 0.0
    want = _without(want, no_go)
    if not want.any():
        return out, 1.0
    got = _mask(out, size) & want
    return out, float(got.sum()) / max(float(want.sum()), 1.0)


def _distance(p: Point, poly: Sequence[Point]) -> float:
    """多角形までの距離（中なら 0）。"""
    if point_in_polygon(p, poly):
        return 0.0
    best = math.inf
    for a, b in zip(poly, [*poly[1:], poly[0]]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / max(dx * dx + dy * dy, 1e-12)
        t = min(max(t, 0.0), 1.0)
        best = min(best, dist(p, (a[0] + t * dx, a[1] + t * dy)))
    return best


def outside_model(ang: np.ndarray, pix: np.ndarray) -> PolyMap:
    """まだ測っていない角度で、光が映像のどこに写るかを見積もる式（1 次か 2 次）。

    次数が高いほど、カメラのゆがみには合うが、測定のばらつきで外側が大きく外れやすい。
    真ん中寄りの点だけから外側の点を当てさせて、よく当たったほうを使う。
    """
    lo, hi = ang.min(axis=0), ang.max(axis=0)
    r = np.abs((ang - (lo + hi) / 2) / np.maximum((hi - lo) / 2, 1e-9)).max(axis=1)
    inner, outer = r <= 0.6, r > 0.6
    degree = 1
    if inner.sum() >= 9 and outer.any():
        miss = {
            d: np.linalg.norm(PolyMap.fit(ang[inner], pix[inner], d).apply(ang[outer]) - pix[outer], axis=1).mean() for d in (1, 2)
        }
        degree = min(miss, key=lambda d: miss[d])
    return PolyMap.fit(ang, pix, degree)


class Target:
    """囲んだ形に光を当てるために測る角度を、測れている点（x, y, パン, チルト）から見積もる。

    見積もりは遠いほど外れるので、1 回で広げる幅に上限を付ける（実機の測定では、幅を 2 倍にしてもずれは最大 20 ピクセルほど）。
    それでも足りなければ、広がった結果からもう一度見積もる。
    """

    def __init__(self, poly: Sequence[Point], size: tuple[int, int], max_angle: float, grid: int = 9, no_go: Sequence[Rect] = ()):
        """no_go: 光を当てない所（禁止エリアに、遊びの間によける幅を足したもの）。"""
        self.poly, self.size, self.max_angle, self.grid, self.no_go = list(poly), size, max_angle, grid, list(no_go)
        self.near = AROUND * size[0]
        self._avoid: list[Rect] = []
        self.expect(False)
        self._spots: dict[tuple[float, float], Point] = {}
        self.lit: list[Point] = []  # 今から光を当てる所の見込み（ピクセル座標の多角形）。まだ分からなければ空

    def expect(self, sure: bool) -> None:
        """見積もりが確かか。今の向きで測った点がまだないうちは、外れても禁止エリアを照らさないよう、広めによける。"""
        self._avoid = [expand_rect(z, 0.0 if sure else self.near) for z in self.no_go]

    def enough(self, points: Points) -> bool:
        return usable_area(self.poly, reach_polygon(points, REACH_SHRINK), self.size, self.no_go)[1] >= COVERED

    def angles(self, points: Points) -> list[tuple[float, float]]:
        """囲んだ形の中とすぐ外側を、格子状に測る角度。まだ遠ければ、そちらへ少し近づいた所。"""
        found = np.asarray(self._near_shape(points)[0])
        if len(found) < 4:
            angles, spots = self._towards(points)
            if not angles:
                raise ValueError("囲んだ所までの間が禁止エリアでふさがっているか、映像の外を通るので、測れません。囲む所か禁止エリアを変えてください")
        else:
            a, b = found.min(axis=0), found.max(axis=0)
            for n in range(self.grid, 3 * self.grid + 1):  # 囲んだ形が細長くても、いつもと同じくらいの数の点を測る
                angles, spots = self._seen(points, grid_angles((a[0], b[0]), (a[1], b[1]), n))
                if len(angles) >= 0.8 * self.grid * self.grid:
                    break
        self._spots.update(zip(angles, spots))
        self.lit = convex_hull([*spots, *self.poly])
        return angles

    def corners(self, points: Points) -> list[tuple[float, float]]:
        """囲んだ形（禁止エリアを除く）の角の、すぐ外側を照らす角度。格子の間に角が落ちて、届かないまま残るのを防ぐ。"""
        import cv2

        angles, spots = self._near_shape(points)
        want = _without(_mask(self.poly, self.size), self.no_go)
        if not angles or not want.any():
            return []
        hull = cv2.approxPolyDP(cv2.convexHull(cv2.findNonZero(want)), 4.0, True)[:, 0]
        at, (cx, cy), out = np.asarray(spots), hull.mean(axis=0), []
        for x, y in hull:
            d = max(dist((x, y), (cx, cy)), 1e-9)
            k = 1 + 0.6 * self.near / d
            goal = np.clip((cx + k * (x - cx), cy + k * (y - cy)), 3, np.asarray(self.size) - 4)
            i = int(np.linalg.norm(at - goal, axis=1).argmin())
            out.append(angles[i])
            self._spots[angles[i]] = spots[i]
        return list(dict.fromkeys(out))

    def spot(self, angle: tuple[float, float]) -> Point | None:
        """angles() や corners() が返した角度で、光が写る見込みの所。"""
        return self._spots.get(angle)

    def near_points(self, points: Points) -> list[tuple[float, float, float, float]]:
        """測った点のうち、囲んだ形の中とすぐ外側のもの。"""
        return [tuple(map(float, p)) for p in points if _distance((p[0], p[1]), self.poly) <= self.near]

    def may_light(self, points: Points) -> list[tuple[float, float]]:
        """前に測った点のうち、禁止エリアの近くを除いて、もう一度照らしてよい角度。"""
        ok = [p for p in points if not any(point_in_rect((p[0], p[1]), expand_rect(z, self.near)) for z in self.no_go)]
        self._spots.update({(p[2], p[3]): (p[0], p[1]) for p in ok})
        return [(p[2], p[3]) for p in ok]

    # ------------------------------------------------------------------ 内部

    def _bounds(self, points: Points) -> tuple[np.ndarray, np.ndarray]:
        """1 回で測ってよい角度の範囲。"""
        ang = np.asarray(points, dtype=np.float64)[:, 2:]
        lo, hi = ang.min(axis=0), ang.max(axis=0)
        grow = np.maximum(GROW * (hi - lo), GROW_MIN)
        return np.maximum(lo - grow, 0.0), np.minimum(hi + grow, self.max_angle)

    def _near_shape(self, points: Points) -> tuple[list[tuple[float, float]], list[Point]]:
        lo, hi = self._bounds(points)
        return self._seen(points, grid_angles((lo[0], hi[0]), (lo[1], hi[1]), 61))

    def _seen(self, points: Points, angles, close: bool = True) -> tuple[list[tuple[float, float]], list[Point]]:
        """映像の中に写り、禁止エリアに入らない角度だけにする。close なら、囲んだ形の近くに写るものだけ。光が写る見込みの所も返す。"""
        pts = np.asarray(points, dtype=np.float64)
        out: list[tuple[float, float]] = []
        spots: list[Point] = []
        for a, (x, y) in zip(angles, outside_model(pts[:, 2:], pts[:, :2]).apply(np.asarray(angles))):
            p = (float(x), float(y))
            if not (0 <= p[0] < self.size[0] and 0 <= p[1] < self.size[1]) or any(point_in_rect(p, z) for z in self._avoid):
                continue
            if not close or _distance(p, self.poly) <= self.near:
                out.append(a)
                spots.append(p)
        return out, spots

    def _towards(self, points: Points) -> tuple[list[tuple[float, float]], list[Point]]:
        """囲んだ形がまだ遠いとき、1 回で広げてよい幅の中で、いちばん近づける所のまわりの角度。"""
        pts = np.asarray(points, dtype=np.float64)
        lo, hi = self._bounds(points)
        every = np.asarray(grid_angles((0.0, self.max_angle), (0.0, self.max_angle), 61))
        goal = np.mean(np.asarray(self.poly, dtype=np.float64), axis=0)
        best = every[np.linalg.norm(PolyMap.fit(pts[:, 2:], pts[:, :2], 1).apply(every) - goal, axis=1).argmin()]
        mid = np.clip(best, np.minimum(lo + STEP, hi), np.maximum(hi - STEP, lo))
        return self._seen(points, grid_angles((mid[0] - STEP, mid[0] + STEP), (mid[1] - STEP, mid[1] + STEP), 3), close=False)
