"""操作画面の映像の上で囲んだ「遊ぶ範囲」を、レーザーが届く範囲と合わせる。

レーザーを正しく狙えるのは、位置合わせで実際に光が写った範囲（届く範囲）の中だけ。
囲んだ形のうち届く範囲と重なる所だけを使い、足りない所は測る角度を広げて位置合わせをやり直す。
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np

from .calibration import Calibration, PolyMap, grid_angles
from .geometry import Point, Rect, dist, expand_rect, point_in_polygon, point_in_rect

REACH_SHRINK = 0.02  # 届く範囲の端は、測った点の凸包をこれだけ縮めた所とする
GROW = 0.5  # 1 回の位置合わせで広げる角度の上限（今測ってある幅に対する、片側の割合）。遠いほど見積もりが外れるため
GROW_MIN = 8.0  # 測ってある幅が狭くても、片側にこの角度（度）までは広げてよい
AROUND = 0.05  # 囲んだ線の外側も、画像の幅に対してこの割合までは測る（線のきわまで届くように）
COVERED = 0.95  # 囲んだ所のうち、これだけ届けば「全部届く」とみなす


def _mask(poly: Sequence[Point], size: tuple[int, int]) -> np.ndarray:
    import cv2

    m = np.zeros((size[1], size[0]), np.uint8)
    if len(poly) >= 3:
        cv2.fillPoly(m, [np.round(np.asarray(poly, dtype=np.float64)).astype(np.int32)], 1)
    return m


def usable_area(poly: Sequence[Point], cal: Calibration, size: tuple[int, int]) -> tuple[list[Point], float]:
    """囲んだ形のうちレーザーが届く所（多角形）と、届く割合（0〜1）。届く所がなければ ([], 0.0)。

    へこんだ形で届く所がいくつかに分かれるときは、いちばん広い所だけを使う（離れた所へは、線の外を通らないと行けない）。
    """
    import cv2

    want = _mask(poly, size)
    both = want & _mask(cal.default_play_area(REACH_SHRINK), size)
    parts, _ = cv2.findContours(both, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not parts:
        return [], 0.0
    part = max(parts, key=cv2.contourArea)
    out = [(float(x), float(y)) for x, y in cv2.approxPolyDP(part, 1.0, True)[:, 0]]
    if len(out) < 3 or cv2.contourArea(part) < 1e-3 * size[0] * size[1]:
        return [], 0.0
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


def plan_angles(
    poly: Sequence[Point],
    cal: Calibration,
    size: tuple[int, int],
    max_angle: float,
    grid: int = 9,
    no_go: Sequence[Rect] = (),
) -> list[tuple[float, float]]:
    """囲んだ形に光を当てるために測る角度の一覧。今の位置合わせの結果から見積もる。

    見積もりは遠いほど外れるので、1 回で広げる幅に上限を付ける（実機の測定では、幅を 2 倍にしてもずれは最大 20 ピクセルほど）。
    それでも足りなければ、広がった結果からもう一度広げる。
    """
    pts = np.asarray(cal.points, dtype=np.float64)
    if len(pts) < 4:
        raise ValueError("位置合わせの結果がないので、範囲を広げられません。先に「調整」の ① と ② をしてください")
    ang = pts[:, 2:]
    where = outside_model(ang, pts[:, :2])
    lo, hi = ang.min(axis=0), ang.max(axis=0)
    grow = np.maximum(GROW * (hi - lo), GROW_MIN)
    lo, hi = np.maximum(lo - grow, 0.0), np.minimum(hi + grow, max_angle)
    near = AROUND * size[0]
    avoid = [expand_rect(z, near) for z in no_go]

    def wanted(angles: list[tuple[float, float]]) -> list[tuple[float, float]]:
        out = []
        for a, (x, y) in zip(angles, where.apply(np.asarray(angles))):
            p = (float(x), float(y))
            if 0 <= p[0] < size[0] and 0 <= p[1] < size[1] and _distance(p, poly) <= near and not any(point_in_rect(p, z) for z in avoid):
                out.append(a)
        return out

    found = np.asarray(wanted(grid_angles((lo[0], hi[0]), (lo[1], hi[1]), 41)))
    if len(found) < 4:
        raise ValueError("囲んだ所が、今レーザーが届く範囲から遠すぎます。届く範囲（点線）に重なるように囲んでください")
    a, b = found.min(axis=0), found.max(axis=0)
    angles: list[tuple[float, float]] = []
    for n in range(grid, 3 * grid + 1):  # 囲んだ形が細長くても、いつもと同じくらいの数の点を測る
        angles = wanted(grid_angles((a[0], b[0]), (a[1], b[1]), n))
        if len(angles) >= 0.8 * grid * grid:
            break
    return angles
