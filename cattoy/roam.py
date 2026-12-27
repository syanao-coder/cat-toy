"""点けたまま動かし続ける動き。光りっぱなしのモード（猫や人の判定を使わない）と、猫がいない間に光って誘うときに使う。

守るのは「遊ぶ範囲の中」と「禁止エリアの外」だけ。点けたまま動くので、行き先だけでなく、そこまでの道すじも
範囲の外や禁止エリアを通らない所を選ぶ。
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence

from .command import Command, Mode
from .geometry import Point, Rect, dist, move_towards, point_in_polygon, point_in_rect

START_DARK_S = 0.7  # 動かし始めと、範囲が変わって離れた所へ移るときに、サーボが着くまで消しておく時間
STEP_PX = 3.0  # 道すじを確かめる間隔
SHORTEST = 0.08  # 1 回に動く距離の目安の下限（画像の幅に対する割合）。小刻みに震えて見えないように
SPEEDS = ((0.15, 0.10, 0.17), (0.60, 0.20, 0.40), (0.25, 0.45, 0.75))  # (選ぶ割合, 遅いほう, 速いほう)。速さは 1 秒に画像の幅のどれだけ動くか


class Roamer:
    def __init__(self, image_size: tuple[int, int], rng: random.Random | None = None):
        self.width = float(image_size[0])
        self.rng = rng or random.Random()
        self.dot: Point | None = None
        self._goal: Point | None = None
        self._speed = 0.0
        self._last_t: float | None = None
        self._dark_until = 0.0
        self._map: tuple[object, object] | None = None  # 前回の範囲と禁止エリア（変わったかを見る）

    def stop(self) -> None:
        """ほかのモードに切り替わった・消された。次に始めるときは、消灯したまま最初の位置へ向ける。"""
        self._last_t = None

    def take_over(self, now: float, dot: Point) -> None:
        """ほかの動きが今照らしている所から、消さずに続ける。"""
        self.dot, self._goal, self._last_t, self._dark_until = dot, None, now, now

    def step(self, now: float, area: Sequence[Point], no_go: Sequence[Rect], hold: bool = False) -> Command:
        """hold: 点けたまま、その場で止まる。"""
        dt = min(now - self._last_t, 0.1) if self._last_t is not None else 0.0
        if self._last_t is None or now - self._last_t > 0.5:
            self._dark_until = now + START_DARK_S
        self._last_t = now
        if self._map is None or self._map[0] is not area or self._map[1] is not no_go:
            self._map, self._goal = (area, no_go), None
        if self.dot is None or not self._ok(self.dot, area, no_go):
            near = self._beside(self.dot, area, no_go) if self.dot is not None else None
            if near is not None:
                self.dot, self._goal = near, None
            else:
                self._jump(now, area, no_go)
        if self.dot is None:
            return Command(False, None, Mode.IDLE, None, "動かせる所がありません（禁止エリアが広すぎます）")
        left = 0.0 if hold else self._speed * dt
        for _ in range(0 if hold else 8):  # 着いたら、同じ刻みのうちに次の行き先へ向かう（止まって見えないように）
            if self._goal is None:
                self._choose(now, area, no_go)
            if self._goal is None or self.dot is None:
                break
            d = dist(self.dot, self._goal)
            if d > left:
                self.dot = move_towards(self.dot, self._goal, left)
                break
            self.dot, self._goal, left = self._goal, None, left - d
        return Command(now >= self._dark_until, self.dot, Mode.PLAY, None, "光りっぱなし")

    # ------------------------------------------------------------------ 内部

    @staticmethod
    def _ok(p: Point, area: Sequence[Point], no_go: Sequence[Rect]) -> bool:
        return point_in_polygon(p, area) and not any(point_in_rect(p, z) for z in no_go)

    def _clear(self, a: Point, b: Point, area: Sequence[Point], no_go: Sequence[Rect]) -> bool:
        n = max(int(dist(a, b) / STEP_PX), 1)
        return all(self._ok((a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n), area, no_go) for k in range(1, n + 1))

    def _random_point(self, area: Sequence[Point]) -> Point:
        xs, ys = [p[0] for p in area], [p[1] for p in area]
        return self.rng.uniform(min(xs), max(xs)), self.rng.uniform(min(ys), max(ys))

    def _beside(self, p: Point, area: Sequence[Point], no_go: Sequence[Rect]) -> Point | None:
        """線の上など、使える所のすぐ隣にいるとき、そこ（消さずにずらせるほど近い所だけを探す）。"""
        around = [(r * math.cos(k * math.pi / 6), r * math.sin(k * math.pi / 6)) for r in (1.0, 2.0, 4.0) for k in range(12)]
        return next((q for dx, dy in around if self._ok(q := (p[0] + dx, p[1] + dy), area, no_go)), None)

    def _jump(self, now: float, area: Sequence[Point], no_go: Sequence[Rect]) -> None:
        """今の位置が使えないので、消灯してから使える所へ移る。使える所がなければ dot は None。"""
        self.dot = self._goal = None
        for _ in range(400):
            p = self._random_point(area)
            if self._ok(p, area, no_go):
                self.dot, self._dark_until = p, now + START_DARK_S
                return

    def _choose(self, now: float, area: Sequence[Point], no_go: Sequence[Rect]) -> None:
        """まっすぐ行ける行き先と、そこまでの速さを選ぶ。"""
        assert self.dot is not None
        best: Point | None = None
        for _ in range(200):
            q = self._random_point(area)
            if self._ok(q, area, no_go) and self._clear(self.dot, q, area, no_go):
                if best is None or dist(self.dot, q) > dist(self.dot, best):
                    best = q
                if dist(self.dot, q) >= SHORTEST * self.width:
                    best = q
                    break
        if best is None:  # 角に入り込んで、まっすぐ行ける所が見つからない
            self._jump(now, area, no_go)
            return
        self._goal = best
        _, lo, hi = self.rng.choices(SPEEDS, weights=[s[0] for s in SPEEDS])[0]
        self._speed = self.rng.uniform(lo, hi) * self.width
