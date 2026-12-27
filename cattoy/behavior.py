"""遊び方（レーザー点の動かし方）を決めるステートマシン。

ハードウェアには依存せず、「今どこを照らすか / 点灯するか」だけを返す。

全体の状態 (Mode)
    IDLE      猫を待つ（消灯。idle_lure なら、点けたまま動いて誘う）
    PLAY      遊ぶ
    FINISH    終了の演出（finish_point へ誘導して消灯）
    COOLDOWN  休憩（消灯）

遊び中の動き (Move) ― 獲物（虫やネズミ）らしさを意識している。遊んでいる間は、点けたまま動く
    LEAD      走っている猫の少し前方を逃げる。間を詰めたり離したりして、離れすぎたら待つ
    LURE      止まっている猫の近くでちょろちょろ動いて誘う。離れすぎたときも、これで近くへ戻る
    DART      素早く別の場所へ逃げる（到着したら FREEZE）
    FREEZE    ぴたっと止まる（飛びかかりを誘う）
    ESCAPE    捕まりそうになった・捕まったとき、できるだけ猫の体の上を通らずに逃げる
    HIDE      消灯したまま、最初の位置へ向ける（遊び始めと、遊ぶ範囲が変わったときだけ）

猫の外接矩形を広げた範囲（keep-out）には、レーザーのほうからは近づかない（回り込む）。猫が飛びついてきたら
「捕まえた」とみなし、たいていはすぐ、ときどき少し捕まえさせてから逃がす。逃げ道がなく、猫の体の上に居続けるときは消灯する。
禁止エリア（窓・テレビなど）には、レーザー点が入らないよう外へ押し出しながら動かす。
人を検出している間は、消灯してサーボも止める（person_safety。操作画面で切れる）。
点けられない間は、サーボだけを動かし続けない。
"""

from __future__ import annotations

import logging
import math
import random

from .command import Command, Mode, Move
from .config import PlayConfig
from .geometry import (
    Point, Rect, centroid, clamp_to_polygon, dist, expand_rect, move_towards, point_in_polygon, point_in_rect,
    push_out_of_rect, unit,
)
from .roam import Roamer, Swayer
from .tracker import CatState

log = logging.getLogger(__name__)


# 各動きの継続時間（秒）の範囲
_DURATIONS: dict[Move, tuple[float, float]] = {
    Move.LEAD: (3.0, 7.0),
    Move.LURE: (2.0, 4.5),
    Move.DART: (1.5, 1.5),  # 到着しなかったときの打ち切り時間
    Move.FREEZE: (0.5, 1.6),
    Move.ESCAPE: (1.5, 1.5),
    Move.HIDE: (0.7, 0.7),
}

# 止まっている猫を誘うとき、次の動きを選ぶ重み（追いかけてきたら LEAD に変わる）
_WEIGHTS_STILL = {Move.LURE: 0.5, Move.DART: 0.3, Move.FREEZE: 0.2}

_PULSE_HZ = 0.45  # 逃げながら、猫との間を詰めたり離したりする速さ
_CAUGHT_S = (0.25, 0.6)  # 捕まえさせておく時間
_ON_CAT_S = 1.5  # 猫の体の上から逃げられないとき、点けておく時間の上限
_FIRST_AIM_S = 0.7  # 遊び始めに、サーボが最初の位置へ着くのを待つ時間（ESP32 も、動かし始めの 0.7 秒は点けない）
_DARK_MOVE_S = 2.0  # 消灯したままサーボを動かしてよい時間（別の場所へ移るとき）。これより長く消えるなら、サーボも止める
_LURE_HOLD_AGE_S = 1.0  # 誘っている間に猫らしい物を見つけたら、確認できるまで止まって待つ。これだけ見えなければ、また動く
_FINISH_WIGGLE_S = 3.0
_FINISH_TIMEOUT_S = 20.0


class PlayBehavior:
    def __init__(
        self,
        cfg: PlayConfig,
        area: list[Point],
        image_size: tuple[int, int],
        finish_point: Point | None = None,
        rng: random.Random | None = None,
        latency_s: float = 0.0,
        no_go: list[Rect] | None = None,
    ):
        """no_go: 禁止エリア（画像ピクセル座標の四角）。cfg.no_go_margin の分だけ広げて避ける。"""
        w, h = image_size
        if len(area) < 3:
            area = [(0.0, 0.0), (float(w), 0.0), (float(w), float(h)), (0.0, float(h))]
        self.cfg = cfg
        self.area = list(area)
        self.image_size = image_size
        self.finish_point = finish_point
        self.rng = rng or random.Random()
        self.latency_s = latency_s
        self._size_lo, self._size_hi = 0.02 * w, 0.5 * w

        self.mode = Mode.IDLE
        self.mode_since = 0.0
        self.move: Move | None = None
        self.move_until = 0.0
        self.anchor: Point | None = None
        self.dot: Point = centroid(self.area)
        self.heading: Point = (1.0, 0.0)
        self.size = 0.1 * w
        self.played_s = 0.0
        self.last_cat_seen = -math.inf
        self.cooldown_until = -math.inf
        self._finish_reached_at: float | None = None
        self._last_t: float | None = None
        self._phase = 0.0
        self._reacted = False
        self._aimed_at: float | None = None  # 猫を確認している間に、最初の位置へ向け始めた時刻
        self._new_area: list[Point] | None = None
        self._dark_since: float | None = None  # 消灯したまま動かし始めた時刻
        self._held = False  # 消灯が続くので、サーボも止めているか
        self._via: Point | None = None  # 猫や禁止エリアを回り込むときに、次に目指す角
        self._caught_until: float | None = None  # 捕まえさせておく時刻
        self._cat_still_s = 0.0  # 猫が止まっている秒数
        self._on_cat_since: float | None = None  # 光が猫の体の上に乗った時刻
        self._aim_until = -math.inf  # 止めた後、点ける前に狙いを合わせ終わる時刻
        self._lures: dict[str, Roamer] = {"sway": Swayer(image_size, self.rng), "roam": Roamer(image_size, self.rng)}
        self.roamer = self._lures[cfg.idle_lure_style]  # 猫がいない間に、光って誘う動き
        self._lured_at = -math.inf  # 最後に、誘うために点いていた時刻
        self._break_s = 0.0  # 今の遊びが終わった後の休憩の長さ
        self.no_go: list[Rect] = []
        self.set_no_go_zones(no_go or [])

    def set_no_go_zones(self, zones: list[Rect]) -> None:
        """禁止エリアを入れ替える（操作画面で保存したとき、遊んでいる最中でもすぐ反映する）。"""
        m = self.cfg.no_go_margin * self.image_size[0]
        self.no_go = [expand_rect(z, m) for z in zones]

    def set_area(self, area: list[Point]) -> None:
        """遊ぶ範囲を入れ替える（操作画面から別のスレッドで呼ばれるので、次の step で反映する）。"""
        self._new_area = list(area)

    def _apply_area(self, now: float) -> None:
        area, self._new_area = self._new_area, None
        if area is None:
            return
        self.area = area
        self._aimed_at = None
        if self.mode is Mode.PLAY:  # 光が線の外を通らないように、消灯してから新しい範囲の中へ移る
            self.move, self.move_until, self.anchor = Move.HIDE, now + _FIRST_AIM_S, self._move_dot(self.dot)
        else:
            self.dot = self._move_dot(self.dot)
            if self.mode is Mode.FINISH:
                self._enter_cooldown(now)

    def shorten_cooldown(self, now: float) -> None:
        """休憩の長さの設定を短くしたとき、今の休憩にも反映する（長くした分は次の休憩から）。"""
        self.cooldown_until = min(self.cooldown_until, now + (self.cfg.cooldown_s if self.takes_breaks else 0.0))

    @property
    def takes_breaks(self) -> bool:
        """1 回の長さまで遊んだら休憩するか。間欠運転では、動かす・休むの繰り返しがその代わりになる。"""
        return self.cfg.cooldown_s > 0 and not self.cfg.interval

    # ------------------------------------------------------------------ 外部 API

    def step(
        self, now: float, cat: CatState | None, person: bool = False, active_time: bool = True, blocked: str | None = None,
        rest: str = "動作時間外",
    ) -> Command:
        """1 刻み進める。

        blocked: 遊びとは別の事情（映像が途切れたなど）で点けられない理由。rest: active_time でないときの、その理由。
        """
        if blocked is None and person and self.cfg.person_safety:
            blocked = "人を検出したため消灯"
        return self._still_while_dark(now, self._step(now, cat, active_time, blocked, rest))

    def _still_while_dark(self, now: float, cmd: Command) -> Command:
        """光っていないのにサーボだけが動き続けないようにする。止めた後は、狙いを合わせてから点ける。"""
        if cmd.laser_on:
            self._dark_since = None
            if self._held:
                self._held, self._aim_until = False, now + _FIRST_AIM_S
            if now < self._aim_until:
                cmd.laser_on, cmd.reason = False, "狙いを合わせています"
        elif cmd.target is None:
            self._dark_since = None
            self._held = cmd.mode in (Mode.PLAY, Mode.FINISH)  # 遊び始めは、もともと狙いを合わせてから点ける
        else:
            if self._dark_since is None:
                self._dark_since = now
            if now - self._dark_since > _DARK_MOVE_S:
                self._held, cmd.target = True, None
        return cmd

    def _step(self, now: float, cat: CatState | None, active_time: bool, blocked: str | None, rest: str) -> Command:
        cfg = self.cfg
        dt = 0.0 if self._last_t is None else min(max(now - self._last_t, 0.0), 0.2)
        self._last_t = now
        self._phase += dt
        if self._new_area is not None:
            self._apply_area(now)

        if cat is not None:
            self.last_cat_seen = now
            self.size = min(max(cat.size, self._size_lo), self._size_hi)
            if cat.speed > 0.3 * self.size:
                self.heading = unit(cat.velocity)
        elif now - self.last_cat_seen > cfg.reset_after_s:
            self.played_s = 0.0

        if self.mode is Mode.COOLDOWN:
            if now < self.cooldown_until:
                return self._off("休憩中")
            self._set_mode(Mode.IDLE, now)

        if self.mode is Mode.IDLE:
            reason = rest if not active_time else blocked
            if reason is None and cfg.idle_lure and (cat is None or not self._confirmed(cat)):
                return self._lure_idle(now, cat)
            if cat is None or reason is not None:
                self._aimed_at = None
                return self._off("猫を待っています" if cat is None and active_time else reason or "")
            if not self._confirmed(cat):
                if cat.hits < 2:  # 1 回だけの見間違いでは、サーボを動かさない
                    return self._off("猫を確認中")
                return self._aim_ahead(now, cat)
            waited = now - self._aimed_at if self._aimed_at is not None else 0.0
            aimed = self.dot if self._aimed_at is not None and not self._in_keepout(self.dot, cat) else None
            self._aimed_at = None
            self._set_mode(Mode.PLAY, now)
            if now - self._lured_at > 0.2:  # 光って誘っていたときは、消さずにそのまま始める
                self._begin(Move.HIDE, now, cat, duration=max(_FIRST_AIM_S - waited, 0.0) if aimed else _FIRST_AIM_S)  # 消灯したまま最初の位置へ移動
                if aimed is not None:
                    self.anchor = aimed

        if self.mode is Mode.PLAY:
            if cat is None:
                lit = self.move is not Move.HIDE
                self._set_mode(Mode.IDLE, now)
                if cfg.idle_lure and active_time and not blocked:
                    if lit:
                        self.roamer.take_over(now, self.dot)
                    return self._lure_idle(now, None)
                return self._off("猫を見失いました")
            if blocked and active_time:  # 点けられない間は、サーボも止めて待つ。遊んだ時間にも数えない
                return self._off(blocked)
            self.played_s += dt
            tired = self.takes_breaks and self.played_s >= cfg.session_max_s
            if tired or not active_time:
                self._break_s = cfg.cooldown_s if tired else 0.0  # 時間帯や間欠の区切りで終わるときは、休憩を足さない
                self._set_mode(Mode.FINISH, now)
            else:
                return self._safety(now, self._play(now, dt, cat), cat)

        # Mode.FINISH
        cmd = self._safety(now, self._finish(now, dt, cat), cat)
        return self._off(blocked) if blocked and cmd.target is not None else cmd

    # ------------------------------------------------------------------ 内部

    def _confirmed(self, cat: CatState) -> bool:
        return cat.visible_for >= self.cfg.start_delay_s and cat.hits >= self.cfg.start_hits

    def _lure_idle(self, now: float, cat: CatState | None) -> Command:
        """猫がいない間、点けたまま範囲の中を動いて誘う。猫らしい物が見えたら、確認できるまでその場で止まって待つ。"""
        self._aimed_at = None
        style = self._lures[self.cfg.idle_lure_style]
        if style is not self.roamer:  # 誘い方を変えた: 今の所から続ける
            self.roamer = style
            if now - self._lured_at < 0.2:
                style.take_over(now, self.dot)
        hold = cat is not None and cat.hits >= 2 and cat.age < _LURE_HOLD_AGE_S
        cmd = self.roamer.step(now, self.area, self.no_go, hold)
        if cmd.target is None:
            return self._off(cmd.reason)
        self.dot = cmd.target
        if cmd.laser_on:
            self._lured_at = now
        return self._safety(now, Command(cmd.laser_on, self.dot, self.mode, None, "猫を確認中" if hold else "光って誘っています"), cat)

    def _aim_ahead(self, now: float, cat: CatState) -> Command:
        """猫を確認している間に、消灯したまま最初の位置へ向けておく（確認できたらすぐ始められるように）。"""
        if self._aimed_at is None or self._in_keepout(self.dot, cat):
            self._aimed_at = now
            self.dot = self._move_dot(self._pick_point(cat, self.cfg.lure_distance, spread_deg=120))
        return Command(False, self.dot, self.mode, None, "猫を確認中")

    def _off(self, reason: str) -> Command:
        return Command(False, None, self.mode, None, reason)

    def _set_mode(self, mode: Mode, now: float) -> None:
        if mode is not self.mode:
            log.info("mode: %s -> %s (遊んだ時間 %.0f 秒)", self.mode.value, mode.value, self.played_s)
        self.mode = mode
        self.mode_since = now
        self.move = None
        self._finish_reached_at = None

    def _enter_cooldown(self, now: float) -> Command:
        self._set_mode(Mode.COOLDOWN if self._break_s > 0 else Mode.IDLE, now)
        self.cooldown_until = now + self._break_s
        self.played_s = 0.0
        return self._off("セッション終了")

    def _in_keepout(self, p: Point, cat: CatState) -> bool:
        return any(point_in_rect(p, r) for r in self._keepouts(cat))

    def _in_no_go(self, p: Point) -> bool:
        return any(point_in_rect(p, z) for z in self.no_go)

    def _avoid_no_go(self, p: Point) -> Point:
        """禁止エリアの中なら外へ押し出す（重なった禁止エリアから押し出された先がまた中なら、もう一度）。"""
        for _ in range(len(self.no_go) + 1):
            inside = [z for z in self.no_go if point_in_rect(p, z)]
            if not inside:
                break
            p = push_out_of_rect(p, inside[0])
        return p

    def _move_dot(self, p: Point) -> Point:
        """レーザー点を遊ぶ範囲の中・禁止エリアの外に置く（両方を満たせないときは _safety が消灯する）。"""
        p = clamp_to_polygon(p, self.area)
        if self.no_go:
            p = clamp_to_polygon(self._avoid_no_go(p), self.area)
        return p

    def _safety(self, now: float, cmd: Command, cat: CatState | None) -> Command:
        if not cmd.laser_on or cmd.target is None:
            return cmd
        # 捕まえられた光は、点けたまま逃がす。逃げ道がなくて猫の体の上に居続けるときだけ、消して待つ
        if cat is None or not self._on_cat(cmd.target, cat):
            self._on_cat_since = None
        elif self._on_cat_since is None:
            self._on_cat_since = now
        if self._on_cat_since is not None and now - self._on_cat_since > _ON_CAT_S:
            cmd.laser_on, cmd.reason = False, "猫の体の上から動けないため消灯"
        elif self._in_no_go(cmd.target):
            cmd.laser_on, cmd.reason = False, "禁止エリアのため消灯"
        return cmd

    def _pick_point(self, cat: CatState, distance: float, spread_deg: float = 70.0, min_from_dot: float = 0.0) -> Point:
        """猫の前方（向いている方向）を中心に、距離 distance（体長倍）の点を選ぶ。"""
        base = math.atan2(self.heading[1], self.heading[0])
        best: Point | None = None
        best_score = -math.inf
        for i in range(40):
            spread = math.radians(spread_deg) * (1 + i / 10)  # 見つからなければ徐々に広げる
            ang = base + self.rng.uniform(-spread, spread)
            r = distance * self.size * self.rng.uniform(0.8, 1.2)
            p = (cat.center[0] + r * math.cos(ang), cat.center[1] + r * math.sin(ang))
            q = clamp_to_polygon(p, self.area, inset=2.0)
            if self._in_keepout(q, cat) or self._in_no_go(q):
                continue
            too_close = dist(q, self.dot) < min_from_dot
            if point_in_polygon(p, self.area) and not too_close:
                return q
            score = -dist(p, q) - (1e6 if too_close else 0.0)
            if score > best_score:
                best, best_score = q, score
        if best is not None:
            return best
        return self._far_corner(cat)  # どこも猫に近い（狭い領域いっぱいに猫がいる）

    def _far_corner(self, cat: CatState) -> Point:
        """遊ぶ範囲の角のうち、禁止エリアの外で、猫から最も遠い所。"""
        corners = [v for v in self.area if not self._in_no_go(v)] or self.area
        cats = [cat.center, *(((b[0] + b[2]) / 2, (b[1] + b[3]) / 2) for b in cat.others)]
        return max(corners, key=lambda v: min(dist(v, c) for c in cats))

    def _begin(self, move: Move, now: float, cat: CatState, duration: float | None = None) -> None:
        cfg = self.cfg
        lo, hi = _DURATIONS[move]
        self.move = move
        self.move_until = now + (duration if duration is not None else self.rng.uniform(lo, hi))
        self.anchor = self._via = None
        self._reacted = False
        if move is Move.LURE:
            self.anchor = self._pick_point(cat, cfg.lure_distance)
        elif move is Move.DART:
            self.anchor = self._pick_point(cat, cfg.dart_distance, spread_deg=110, min_from_dot=self.size)
        elif move is Move.HIDE:
            self.anchor = self._pick_point(cat, cfg.lure_distance, spread_deg=120)

    def _next_move(self, now: float, cat: CatState) -> None:
        prev = self.move
        if self._chasing(cat):
            # 走っている間はずっと先を行く。ときどき、さっと離れて止まる
            self._begin(Move.DART if prev is Move.LEAD and self.rng.random() < 0.4 else Move.LEAD, now, cat)
        elif prev is Move.LEAD:
            self._begin(Move.FREEZE, now, cat)  # 猫が止まったら、こちらも止まって待つ
        elif self._gap(cat) > self.cfg.stray_distance:
            self._begin(Move.LURE, now, cat)  # 離れすぎ: 猫の近くへ戻る
        else:
            weights = {m: w for m, w in _WEIGHTS_STILL.items() if m is not prev or m is Move.LURE}
            self._begin(self.rng.choices(list(weights), weights=list(weights.values()))[0], now, cat)

    def _gap(self, cat: CatState) -> float:
        """猫との間（体長の何倍か）。"""
        return dist(self.dot, cat.center) / self.size

    def _chasing(self, cat: CatState) -> bool:
        return cat.speed > self.cfg.chase_threshold * self.size

    def _pouncing(self, cat: CatState) -> bool:
        """猫がレーザー点に向かって近づいてきているか。"""
        to_dot = (self.dot[0] - cat.center[0], self.dot[1] - cat.center[1])
        u = unit(to_dot)
        approach = cat.velocity[0] * u[0] + cat.velocity[1] * u[1]
        return approach > self.cfg.chase_threshold * self.size and dist(self.dot, cat.center) < 1.8 * self.size

    def _on_cat(self, p: Point, cat: CatState) -> bool:
        return any(point_in_rect(p, b) for b in (cat.box, *cat.others))

    def _keepouts(self, cat: CatState) -> list[Rect]:
        """レーザーを近づけない所（猫の枠を広げた四角）。"""
        # 映像が遅れて届く分、猫の位置は先読み（外挿）しているが、その誤差を見込んで広げる
        m = self.cfg.keepout_margin * self.size + 0.5 * cat.speed * self.latency_s
        # 追っていない猫は速さが分からないので、その分広めに避ける
        others = [expand_rect(b, 2 * self.cfg.keepout_margin * max(b[2] - b[0], b[3] - b[1])) for b in cat.others]
        return [expand_rect(cat.box, m), *others]

    def _crosses(self, a: Point, b: Point, rects: list[Rect]) -> bool:
        n = max(int(dist(a, b) / 4.0), 1)
        return any(point_in_rect((a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n), r) for r in rects for k in range(1, n + 1))

    def _route(self, target: Point, cat: CatState) -> Point:
        """target へ向かう途中に猫や禁止エリアがあれば、その角を回る。次に目指す所を返す。"""
        walls = [r for r in (*self._keepouts(cat), *self.no_go) if not point_in_rect(self.dot, r)]
        if not self._crosses(self.dot, target, walls):
            self._via = None
            return target
        if self._via is not None and dist(self.dot, self._via) > 2.0 and not self._crosses(self.dot, self._via, walls):
            return self._via
        best, self._via = math.inf, None
        for x1, y1, x2, y2 in (expand_rect(r, 5.0) for r in walls):
            for p in ((x1, y1), (x2, y1), (x2, y2), (x1, y2)):
                if dist(p, self.dot) < 2.0 or not point_in_polygon(p, self.area) or self._crosses(self.dot, p, walls):
                    continue
                far = dist(self.dot, p) + dist(p, target) + (3 * self.size if self._crosses(p, target, walls) else 0.0)
                if far < best:
                    best, self._via = far, p
        return self._via or target

    def _exit_point(self, cat: CatState) -> Point | None:
        """猫に近すぎるとき、点いたまま逃げる先。できるだけ猫の体の上を通らない所を選ぶ。なければ None。"""
        base = math.atan2(self.dot[1] - cat.center[1], self.dot[0] - cat.center[0])
        near, best, best_cost = self._keepouts(cat), None, math.inf
        bodies = [cat.box, *cat.others]
        for k in range(24):
            ang = base + 2 * math.pi * k / 24
            for r in (1.3, 1.6, 2.0):
                p = (cat.center[0] + r * self.size * math.cos(ang), cat.center[1] + r * self.size * math.sin(ang))
                if not point_in_polygon(p, self.area) or any(point_in_rect(p, z) for z in near) or self._crosses(self.dot, p, self.no_go):
                    continue
                n = 12
                over = sum(
                    any(point_in_rect((self.dot[0] + (p[0] - self.dot[0]) * i / n, self.dot[1] + (p[1] - self.dot[1]) * i / n), b) for b in bodies)
                    for i in range(1, n + 1)
                )
                cost = dist(self.dot, p) * (1 + 3 * over / n) * self.rng.uniform(0.9, 1.1)
                if cost < best_cost:
                    best, best_cost = p, cost
        return best

    def _play(self, now: float, dt: float, cat: CatState) -> Command:
        cfg, s = self.cfg, self.size
        close = self._in_keepout(self.dot, cat)
        if self.move in (Move.ESCAPE, Move.HIDE) and self.move is not None and now < self.move_until:
            pass
        elif close:
            if self._caught_until is None:  # 捕まりそう: たいていはすぐ逃げるが、ときどき捕まえさせてから逃げる（達成感のため）
                self._caught_until = now + (0.0 if self.rng.random() < cfg.flee_probability else self.rng.uniform(*_CAUGHT_S))
            if now >= self._caught_until:
                self._begin(Move.ESCAPE, now, cat)
        elif self.move is None or now >= self.move_until:
            self._next_move(now, cat)
        elif self.move in (Move.LURE, Move.FREEZE):
            if not self._reacted and self._pouncing(cat):
                # 飛びかかってきた: たいていは逃げるが、ときどきわざと捕まえさせる
                self._reacted = True
                if self.rng.random() < cfg.flee_probability:
                    self._begin(self.rng.choice([Move.LEAD, Move.DART]), now, cat)
            elif self.move is Move.LURE and self._chasing(cat):
                self._begin(Move.LEAD, now, cat)
        elif self.move is Move.LEAD and self._cat_still_s > 0.6:
            self._begin(Move.FREEZE, now, cat)
        if not close:
            self._caught_until = None
        self._cat_still_s = 0.0 if self._chasing(cat) else self._cat_still_s + dt

        move, gap = self.move, self._gap(cat)
        visible = True
        if close and move is not Move.HIDE and move is not Move.ESCAPE:
            target, speed = self.dot, 0.0  # 捕まえさせている間
        elif move is Move.LEAD:
            d = unit(cat.velocity, self.heading)
            perp = (-d[1], d[0])
            z = cfg.wiggle_amplitude * s * math.sin(2 * math.pi * 1.2 * self._phase)  # 小さくジグザグ
            lead = cfg.lead_distance * s * (1 + 0.3 * math.sin(2 * math.pi * _PULSE_HZ * self._phase))  # 詰めたり離したり
            target = (cat.center[0] + d[0] * lead + perp[0] * z, cat.center[1] + d[1] * lead + perp[1] * z)
            speed = max(cfg.move_speed * s, cat.speed * 1.5)
            if gap > cfg.stray_distance and dist(target, self.dot) < dist(cat.center, self.dot):
                speed = 0.0  # 離れすぎ: 追いつくのを待つ
        elif move is Move.LURE:
            assert self.anchor is not None
            # ちょろちょろ動いては止まる
            a = cfg.wiggle_amplitude * s * (1.0 if math.sin(2 * math.pi * 0.7 * self._phase) > -0.3 else 0.0)
            w = 2 * math.pi * 1.5 * self._phase
            target = (self.anchor[0] + a * math.sin(w), self.anchor[1] + a * math.sin(1.7 * w))
            away = dist(self.dot, self.anchor)
            speed = (cfg.move_speed if away <= 2 * cfg.wiggle_amplitude * s or gap > cfg.stray_distance else cfg.creep_speed) * s
        elif move is Move.DART:
            assert self.anchor is not None
            target = self.anchor
            speed = max(cfg.move_speed * s, min(cfg.dart_speed * s, 6.0 * dist(self.dot, target)))  # 着く手前でゆるめる
        elif move is Move.ESCAPE:
            if self.anchor is None or self._in_keepout(self.anchor, cat):
                self.anchor = self._exit_point(cat)
            # 逃げ道がない（狭い所いっぱいに猫がいる）ときは、猫からいちばん遠い角へ
            target, speed = self.anchor or self._far_corner(cat), cfg.dart_speed * s
        elif move is Move.FREEZE or move is None:
            target, speed = self.dot, 0.0
        else:  # HIDE: 遊び始めと範囲が変わったときだけ。消灯中にサーボを最初の位置へ動かしておく
            assert self.anchor is not None
            target, speed, visible = self.anchor, math.inf, False

        target = self._move_dot(target)
        if move in (Move.LEAD, Move.LURE, Move.DART) and speed > 0:
            target = self._route(target, cat)
        nxt = target if math.isinf(speed) else move_towards(self.dot, target, speed * dt)
        self.dot = self._move_dot(nxt)
        if move in (Move.DART, Move.ESCAPE) and self.anchor is not None and dist(self.dot, self.anchor) < 1.0:
            if not self._chasing(cat):
                self._begin(Move.FREEZE, now, cat)
            elif move is Move.DART:
                self._begin(Move.FREEZE, now, cat, duration=self.rng.uniform(0.2, 0.6))  # 追われているときは、一息だけ
            else:
                self._begin(Move.LEAD, now, cat)
        return Command(visible, self.dot, self.mode, move)

    def _finish(self, now: float, dt: float, cat: CatState | None) -> Command:
        if self.finish_point is None or cat is None or now - self.mode_since > _FINISH_TIMEOUT_S:
            return self._enter_cooldown(now)
        fp = self._move_dot(self.finish_point)
        s = self.size
        if self._finish_reached_at is None:
            self.dot = self._move_dot(move_towards(self.dot, fp, self.cfg.move_speed * s * dt))
            if dist(self.dot, fp) < 1.0:
                self._finish_reached_at = now
        elif now - self._finish_reached_at > _FINISH_WIGGLE_S:
            return self._enter_cooldown(now)
        else:
            a = self.cfg.wiggle_amplitude * s
            w = 2 * math.pi * 1.5 * self._phase
            self.dot = self._move_dot((fp[0] + a * math.sin(w), fp[1] + a * math.sin(1.7 * w)))
        return Command(True, self.dot, self.mode, None, "終了の誘導中")
