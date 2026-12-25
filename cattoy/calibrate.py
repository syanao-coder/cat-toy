"""自動キャリブレーション。

サーボを格子状に動かしながらレーザーを点滅させ、カメラに写った点の位置を記録する。
得られた「ピクセル座標 ⇔ サーボ角度」の組から写像を求めて保存する。
実行中はレーザーが部屋中を照らすので、猫と人がいない状態で行うこと。
"""

from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Callable, Sequence

import numpy as np

from .area import Points, Target
from .calibration import Calibration, PolyMap, dot_score, find_laser_dot, grid_angles
from .config import Config
from .geometry import Point, dist
from .hardware import Camera, Laser, PanTilt, make_camera, make_laser, make_pantilt

log = logging.getLogger(__name__)

CLEAR_HOLD_S = 8.0  # 猫や人が見えなくなってから、この秒数たったら再開する（部屋にいる人の検出は、最長 7 秒ほど途切れる）
CLEAR_TIMEOUT_S = 150.0  # 猫や人がこれだけいなくならなければ、位置合わせをやめる（動かない見間違いは 120 秒で除かれるので、それより長く）
SPOT_HOLD_S = 1.0  # 光が当たる所のすぐそばだけを見張るときは、これだけ空いていれば点ける
BLOCKED_S = 40.0  # 残りの点が全部、猫や人のそばになったとき、どくのを待つ時間。過ぎたら、その点は測らずに進む
FRAMES_OFF, FRAMES_ON = 2, 3  # 1 点ごとに撮る枚数（消灯は点灯の前と後にこの枚数ずつ。暗い映像のざらつきを点と間違えないため）
FIRST_LOOK_S = 1.0  # 映像の遅れがまだ分からないとき、点灯・消灯が映像に出るまで待つ時間

# 映像の上で囲んだ範囲に届くように測るとき
ROUNDS = 8  # 測り足す回数の上限（1 回ごとに、測れた所から外側の角度を見積もり直す）
MOVED = 0.12  # 前の位置合わせから見積もった所と、画像の幅に対してこれ以上ずれて写ったら、前の結果は使わない（台やカメラが動いた）
RECHECK, RECHECK_TRIES = 4, 12  # 前の点が今も合うかを確かめるために、写るまで照らす点の数と、試す回数の上限
SAME = 0.02  # 前の位置合わせとのずれが、画像の幅に対してこれ以下なら、測れなかった所を前の点で補ってよい
SEARCH_STEP, SEARCH_REACH = 15.0, 45.0  # 光が写る向きを探すとき、待機の向きからこの間隔（度）で、ここまで離れた所を照らす
AROUND_STEP = 5.0  # 光が見つかったら、そのまわりをこの間隔（度）で測って、角度と映像の対応の見当を付ける


class CalibrationAborted(RuntimeError):
    """位置合わせを途中でやめた（中止のボタン・猫や人が映り続けた・ESP32 が再起動した）。"""


def run_calibration(cfg: Config, web_port: int | None = None) -> Calibration:
    """コマンド（cattoy calibrate）から実行する。機器をつないで測り、終わったら閉じる。"""
    camera = make_camera(cfg.camera, cfg.esp32)
    laser = make_laser(cfg.laser, cfg.esp32)
    pantilt = make_pantilt(cfg.servo, cfg.esp32)
    preview = None
    try:
        if web_port:
            from .preview import PreviewServer

            preview = PreviewServer(web_port)
        return calibrate_with(cfg, camera, laser, pantilt, on_frame=preview.update if preview else None)
    finally:
        laser.close()
        pantilt.close()
        camera.close()
        if preview is not None:
            preview.close()


def calibrate_with(
    cfg: Config,
    camera: Camera,
    laser: Laser,
    pantilt: PanTilt,
    progress: Callable[[str], None] | None = None,
    on_frame: Callable[[np.ndarray], None] | None = None,
    watch: Callable[[np.ndarray], str | None] | None = None,
    target: Target | None = None,
    known: Points | None = None,
    watch_search: Callable[[np.ndarray], str | None] | None = None,
    watch_spot: Callable[[np.ndarray, Point], str | None] | None = None,
) -> Calibration:
    """つながっている機器で測って calibration.json に保存する（操作画面からも使う）。

    watch: 消灯中の画像を渡すと、レーザーを点けてはいけない理由（"猫" など）を返す関数。いなくなるまで待つ。
           続けられないときは CalibrationAborted を送出する。
    target: 映像の上で囲んだ所。届くまで、角度を見積もっては測り足す。なければ、サーボの可動範囲を格子状に 1 回測る。
    known: 前の位置合わせの点。なければ（または今と合わなければ）、光が写る向きを探すところから始める。
    watch_search: 光がどこに写るか分からない間の watch（なければ watch と同じ）。
    watch_spot: target があるときの watch。画像と、これから光を当てる所（ピクセル座標）を渡すと、そのそばにいる猫や人の名前を返す。
                いれば、そこは後回しにして、空いている所から測る。
    """
    probe = _Probe(cfg, camera, laser, pantilt, progress or (lambda msg: None), on_frame, watch)
    s = cfg.servo
    try:
        laser.off()
        camera.set_streaming(True)
        if target is None:
            angles = grid_angles((s.pan_min, s.pan_max), (s.tilt_min, s.tilt_max), cfg.calibration.grid)
            if not probe.start(angles):
                raise CalibrationAborted(NOT_SEEN)
            probe.sweep(angles)
        else:
            probe.watch_spot, probe.spot_of = watch_spot, target.spot
            _measure_target(probe, target, known or [], watch_search or watch)
        return _finish(cfg, camera, probe)
    finally:
        laser.off()
        pantilt.release()


NOT_SEEN = (
    "レーザーの点がカメラに写りません。レーザーが点くか、カメラに写る範囲に向いているか、部屋が明るすぎないかを確認してください"
)


STAYING = "猫や人がいなくならないので、中止しました。いないときにやり直してください"


def _measure_target(
    probe: "_Probe", target: Target, known: Points, watch_search: Callable[[np.ndarray], str | None] | None
) -> None:
    """囲んだ所に届くまで、測っては角度を見積もり直す。"""
    if not (known and probe.start(target.angles(known)) and probe.agrees_with(known)):
        if known:
            log.info("前の位置合わせと合わないので、光が写る向きを探します")
        (watch, probe.watch), (watch_spot, probe.watch_spot) = (probe.watch, watch_search), (probe.watch_spot, None)
        known = probe.search()
        probe.watch, probe.watch_spot = watch, watch_spot
        probe.points, probe.tried = [], []  # 見当を付けるための点。囲んだ所の外にもあるので、結果には入れない
    corners = 0
    for n in range(ROUNDS):
        if n > 0 and target.enough(probe.points):
            break
        # 今回測った点が増えるまでは、前の結果（または見当）も使って見積もる
        sure = len(probe.points) >= 9
        target.expect(sure)
        model = probe.points if sure else [*known, *probe.points]
        todo = probe.untried(target.angles(model))
        if len(todo) < 3:  # 中は測り終わった。残っていれば、囲んだ形の角
            todo = probe.untried(target.corners(model), 1.0)
            corners += 1
            if not todo or corners > 3:
                break
        found = len(probe.points)
        probe.sweep(todo, f"（{n + 1} 回目）" if n else "")
        if n == 0 and probe.missed:  # 猫が動いた瞬間などに見落とすことがあるので、写らなかった所はもう一度だけ測る
            again, probe.missed = probe.missed, []
            probe.sweep(again, "（写らなかった所をもう一度）")
        if len(probe.points) == found and not corners and not probe.skipped:  # 広げた先には写らなかった
            break
    if probe.skipped:  # 猫や人のそばで飛ばした所を、最後にもう一度だけ試す
        again, probe.skipped = probe.skipped, []
        probe.sweep(again, "（残り）")
    if probe.skipped:
        probe.points += _still_valid(probe, target, known)


def _still_valid(probe: "_Probe", target: Target, known: Points) -> Points:
    """猫のそばで測れなかった所を補う、前の位置合わせの点。

    猫から離れた前の点をいくつか照らし、同じ所に写ることを確かめてから使う。写る所が違えば（台が動いたなど）使わない。
    """
    probe.skipped = []
    old = target.near_points(known)
    angles = target.may_light(old)
    was = {(p[2], p[3]): p[:2] for p in old}
    offs: list[float] = []
    tries = 0
    for angle in [q for i in range(RECHECK) for q in angles[i::RECHECK]]:  # 片寄らないよう、飛び飛びに
        if len(offs) >= RECHECK or tries >= RECHECK_TRIES:
            break
        spot = target.spot(angle)
        if probe.near_spot(probe.camera.read_fresh().copy(), spot):
            continue
        probe.report("前の位置合わせが今も合うか、確かめています")
        dot = probe.look(*angle, spot)
        tries += 1
        if dot is not None:
            offs.append(dist(dot, was[angle]))
    if len(offs) < RECHECK:
        log.info("前の位置合わせが今も合うか確かめられないので、使いません（写った点 %d）", len(offs))
        return []
    off = float(np.median(offs))
    log.info("前の位置合わせの点とのずれ: %.0f px", off)
    if off > SAME * probe.camera.size[0]:
        return []
    fresh = set(probe.untried([(p[2], p[3]) for p in old], 1.5))
    return [p for p in old if (p[2], p[3]) in fresh]


class _Probe:
    """レーザーを点滅させて、角度ごとに光が写った所を調べる。"""

    def __init__(self, cfg: Config, camera: Camera, laser: Laser, pantilt: PanTilt, report, on_frame, watch):
        self.cfg, self.camera, self.laser, self.pantilt = cfg, camera, laser, pantilt
        self.report, self.on_frame, self.watch = report, on_frame, watch
        self.watch_spot: Callable[[np.ndarray, Point], str | None] | None = None
        self.spot_of: Callable[[tuple[float, float]], Point | None] = lambda angle: None  # 光が写る見込みの所
        self.missed: list[tuple[float, float]] = []  # 照らしたが、光が写らなかった角度
        self.skipped: list[tuple[float, float]] = []  # 猫や人がどかないので、飛ばした角度
        self.points: list[tuple[float, float, float, float]] = []
        self.tried: list[tuple[float, float]] = []
        self.latency: float | None = None
        self.first: tuple[float, float, float, float] | None = None  # 映像の遅れを測ったときに写った点
        self.last_frame: np.ndarray | None = None
        self.blocked_by: str | None = None  # look() で、そばにいて点けなかった猫や人

    def clear_frame(self) -> np.ndarray:
        """猫や人が映っていない、消灯中の画像を撮る。"""
        return wait_until_clear(self.camera, self.watch, self.report)

    def near_spot(self, frame: np.ndarray, spot: Point | None) -> str | None:
        """これから光を当てる所のそばに、猫や人がいるか。"""
        return self.watch_spot(frame, spot) if self.watch_spot is not None and spot is not None else None

    def _measure_latency(self, spot: Point | None = None) -> tuple[float, float] | None:
        """今の向きで映像の遅れを測る。光が写った所を返す（写らなければ None）。"""
        seen: list[tuple[float, float]] = []

        def clear() -> np.ndarray:
            if self.watch_spot is None or spot is None:
                return self.clear_frame()
            return wait_until_clear(self.camera, lambda f: self.near_spot(f, spot), self.report, SPOT_HOLD_S)

        self.latency = measure_latency(self.camera, self.laser, self.cfg.calibration.min_dot_intensity, clear=clear, seen=seen)
        if self.latency is None:
            return None
        log.info("映像の遅れ: %.0f ms", self.latency * 1000)
        return seen[0]

    def start(self, angles: Sequence[tuple[float, float]]) -> bool:
        """映像の遅れを測る。光が写らなければ False。"""
        self.report("映像の遅れを測っています")
        waiting = None
        # 範囲の真ん中から。家具の陰などで写らなければ、別の向きで 5 回まで試す
        left = deque(dict.fromkeys([angles[len(angles) * k // 8] for k in (4, 2, 6, 1, 7)] + list(angles)))
        blocked = tries = 0
        while left and tries < 5:
            pan, tilt = left.popleft()
            spot = self.spot_of((pan, tilt))
            who = self.near_spot(self.camera.read_fresh().copy(), spot)
            if who:  # 猫のそばは後回し
                left.append((pan, tilt))
                blocked += 1
                if blocked >= len(left):
                    waiting = waiting or time.monotonic()
                    if not self._wait_for(who, len(left), waiting, CLEAR_TIMEOUT_S):
                        raise CalibrationAborted(STAYING)
                continue
            blocked = 0
            tries += 1
            self.pantilt.move(pan, tilt)
            time.sleep(1.0)
            at = self._measure_latency(spot)
            if at is not None:
                self.first = (*at, pan, tilt)
                return True
        return False

    def _wait_for(self, who: str, left: int, since: float, limit: float) -> bool:
        """残りが全部、猫や人のそばなので、少し待つ。limit 秒を超えたら False を返す。"""
        if time.monotonic() - since > limit:
            return False
        self.report(f"残り {left} か所のそばに{who}がいるので、どくのを待っています")
        time.sleep(0.3)
        return True

    def agrees_with(self, known: Points) -> bool:
        """最初に写った所が、前の位置合わせから見積もった所と合うか。"""
        x, y, pan, tilt = self.first
        pts = np.asarray(known, dtype=np.float64)
        near = pts[np.argsort(np.linalg.norm(pts[:, 2:] - (pan, tilt), axis=1))[:12]]  # 近い角度の点だけで見積もる
        ex, ey = PolyMap.fit(near[:, 2:], near[:, :2], 1)(pan, tilt)
        off = float(np.hypot(ex - x, ey - y))
        log.info("前の位置合わせとのずれ: %.0f px", off)
        return off <= MOVED * self.camera.size[0]

    def search(self) -> list[tuple[float, float, float, float]]:
        """光が写る向きを、待機の向きに近いほうから探し、そのまわりを測って返す。"""
        s = self.cfg.servo
        n = int(SEARCH_REACH / SEARCH_STEP)
        steps = sorted(((i, j) for i in range(-n, n + 1) for j in range(-n, n + 1)), key=lambda q: (max(map(abs, q)), q))
        aims = [(s.pan_home + i * SEARCH_STEP, s.tilt_home + j * SEARCH_STEP) for i, j in steps]
        if self.first is not None:  # さっき写った向きが分かっていれば、そこから
            aims.insert(0, self.first[2:])
        aims = [a for a in aims if all(0 <= v <= s.actuation_range for v in a)]
        for k, (pan, tilt) in enumerate(aims, 1):
            self.report(f"光が写る向きを探しています {k}/{len(aims)}")
            if self.look(pan, tilt) is None:
                continue
            self.points.clear()
            self.tried.clear()
            if self._measure_latency() is None:
                continue
            for step in (AROUND_STEP, AROUND_STEP / 2):
                around = grid_angles((pan - step, pan + step), (tilt - step, tilt + step), 3)
                self.sweep([a for a in around if all(0 <= v <= s.actuation_range for v in a)], "（見当を付けています）")
                if self._makes_sense():
                    return list(self.points)
        raise CalibrationAborted(NOT_SEEN)

    def _makes_sense(self) -> bool:
        """角度を変えた分だけ光も動いているか（動く物を光と間違えたときや、映像の端で足りないときは False）。"""
        if len(self.points) < 5:
            return False
        p = np.asarray(self.points)
        if min(np.ptp(p[:, 2]), np.ptp(p[:, 3])) < 1.0:
            return False
        miss = np.linalg.norm(PolyMap.fit(p[:, 2:], p[:, :2], 1).apply(p[:, 2:]) - p[:, :2], axis=1)
        return float(miss.max()) < 0.05 * self.camera.size[0] and float(np.ptp(p[:, :2], axis=0).max()) > 10

    def look(self, pan: float, tilt: float, spot: Point | None = None) -> tuple[float, float] | None:
        """この角度で照らして、光が写った所を返す（写らなければ None）。

        spot（光が写る見込みの所）のそばに猫や人がいれば、点けずに blocked_by へ名前を入れて None を返す。
        """
        c = self.cfg.calibration
        if self.latency is None:
            settle = shown = FIRST_LOOK_S
        else:
            settle = max(c.settle_s, self.latency + 0.2)  # 遅れがあると、前の点灯が次の「消灯」画像に写り込むため
            shown = max(0.15, self.latency + 0.1)  # 点灯・消灯が映像に出るまで
        self.pantilt.move(pan, tilt)
        time.sleep(settle)
        self.blocked_by = None
        if self.watch_spot is not None and spot is not None:
            clear = self.camera.read_fresh().copy()
            self.blocked_by = self.near_spot(clear, spot)
            if self.blocked_by:
                return None
        else:
            clear = self.clear_frame()
        self.tried.append((pan, tilt))
        off = [clear, *_grab(self.camera, FRAMES_OFF - 1)]
        self.laser.on()
        time.sleep(shown)
        on = [self.camera.read_fresh().copy(), *_grab(self.camera, FRAMES_ON - 1)]
        self.laser.off()
        time.sleep(shown)
        off += [self.camera.read_fresh().copy(), *_grab(self.camera, FRAMES_OFF - 1)]
        dot = find_laser_dot(off, on, c.min_dot_intensity)
        if dot is not None and spot is not None and dist(dot, spot) > MOVED * self.camera.size[0]:
            dot = None  # 見込みと離れすぎ: 猫など、ほかの動いた物を光と間違えた
        if dot is not None:
            self.points.append((dot[0], dot[1], pan, tilt))
        self.last_frame = off[0]
        if self.on_frame is not None:
            self.on_frame(_draw_points(on[-1], self.points, None))
        return dot

    def sweep(self, angles: Sequence[tuple[float, float]], note: str = "") -> None:
        """角度を順に測る。猫や人のそばは後回しにして、空いている所から測る。"""
        todo, total, blocked, waiting = deque(angles), len(angles), 0, None
        while todo:
            pan, tilt = todo.popleft()
            spot = self.spot_of((pan, tilt))
            who = self.near_spot(self.camera.read_fresh().copy(), spot)  # サーボを動かす前に確かめる
            if not who:
                self.report(f"測定中 {total - len(todo)}/{total}{note}（見つかった点 {len(self.points)}）")
                dot = self.look(pan, tilt, spot)
                who = self.blocked_by
            if who:
                todo.append((pan, tilt))
                blocked += 1
                if blocked >= len(todo):  # 残りは全部、猫や人のそば
                    waiting = waiting or time.monotonic()
                    if not self._wait_for(who, len(todo), waiting, BLOCKED_S):
                        log.info("%sがどかないので、%d か所は測らずに進みます", who, len(todo))
                        self.skipped += todo
                        return
                continue
            blocked, waiting = 0, None
            if dot is None:
                self.missed.append((pan, tilt))
            where = "見つかりません" if dot is None else "(%.1f, %.1f)" % dot
            log.info("[%2d/%d] pan=%5.1f tilt=%5.1f → %s", total - len(todo), total, pan, tilt, where)

    def untried(self, angles: Sequence[tuple[float, float]], gap: float | None = None) -> list[tuple[float, float]]:
        """まだ近く（gap 度。なければ格子の間隔の 6 割）を照らしていない角度だけにする。飛ばした所も除く。"""
        done = self.tried + self.skipped
        if not done or not angles:
            return list(angles)
        a, t = np.asarray(angles), np.asarray(done)
        steps = [np.diff(np.unique(a[:, k].round(3))) for k in (0, 1)]
        half = np.array([gap or (0.6 * s.min() if len(s) else 1.0) for s in steps])
        near = (np.abs(a[:, None] - t[None]) <= half).all(axis=2).any(axis=1)
        return [q for q, skip in zip(angles, near) if not skip]


def _finish(cfg: Config, camera: Camera, probe: _Probe) -> Calibration:
    """測れた点から対応付けを求めて、保存する。"""
    c, points = cfg.calibration, probe.points
    if len(points) < c.min_points:
        raise CalibrationAborted(
            f"レーザーの点が {len(points)} か所でしか見つかりませんでした（{c.min_points} か所以上必要）。"
            "動く範囲がカメラに写っているか、部屋が明るすぎないかを確認してください"
        )
    cal = Calibration.fit(points, camera.size, c.poly_degree)
    if cal.rms_px > c.max_rms_px:  # 狙いと違う所を照らすので、使わない
        raise CalibrationAborted(
            f"誤差が大きすぎるので、この結果は使いません（{cal.rms_px:.0f} px。{c.max_rms_px:.0f} px 以下が必要）。"
            "人や猫がいないこと、鏡など光を反射する物がないことを確認して、やり直してください"
        )
    cal.latency_s = probe.latency or 0.0
    path = cfg.resolve(c.path)
    cal.save(path)
    log.info("保存しました: %s（%d 点 / 誤差 %.1f px・%.2f 度）", path, len(cal.points), cal.rms_px, cal.rms_deg)
    if cal.rms_px > 8:
        log.warning("誤差が大きめです。サーボのガタ・照明の変化・床以外（家具や壁）に当たった点がないか確認してください。")
    try:
        import cv2

        debug_path = path.with_suffix(".jpg")
        cv2.imwrite(str(debug_path), _draw_points(probe.last_frame, points, cal))
        log.info("確認用画像: %s（緑=実測, 赤=近似式による推定, 水色=遊ぶ範囲の既定値）", debug_path)
    except ImportError:
        pass
    return cal


def wait_until_clear(
    camera: Camera, watch: Callable[[np.ndarray], str | None] | None, report: Callable[[str], None], hold: float | None = None
) -> np.ndarray:
    """今の画像を返す。猫や人が映っていたら、いなくなって hold 秒（なければ CLEAR_HOLD_S）たつまで待つ（消灯中に呼ぶこと）。"""
    frame = camera.read_fresh().copy()
    if watch is None:
        return frame
    found = watch(frame)
    if not found:
        return frame
    log.info("位置合わせ: %sがいるので待ちます", found)
    start = seen = time.monotonic()
    while True:
        now = time.monotonic()
        if found:
            seen = now
        elif now - seen >= (CLEAR_HOLD_S if hold is None else hold):
            return frame
        if now - start > CLEAR_TIMEOUT_S:
            raise CalibrationAborted(STAYING)
        report(f"{found}がいるので、待っています" if found else "まもなく再開します")
        time.sleep(0.3)
        frame = camera.read_fresh().copy()
        found = watch(frame)


def _grab(camera: Camera, n: int) -> list[np.ndarray]:
    return [camera.read().copy() for _ in range(n)]


def measure_latency(
    camera, laser, min_intensity: int, trials: int = 5, timeout: float = 3.0,
    clear: Callable[[], np.ndarray] | None = None, seen: list[tuple[float, float]] | None = None,
) -> float | None:
    """レーザーを点けてから、その光がカメラ画像に写るまでの時間（中央値）を測る。

    映像がネットワーク経由で届く分の遅れを、追跡の先読みに使う。点が見つからなければ None。
    先に点の位置を確かめ、そこが明るくなるまでの時間を測る（映像のざらつきを点と間違えないため）。
    seen を渡すと、点の位置を入れて返す。
    """
    def dark() -> list[np.ndarray]:
        return [clear() if clear is not None else camera.read_fresh().copy(), *_grab(camera, FRAMES_ON - 1)]

    try:
        laser.off()
        time.sleep(FIRST_LOOK_S)
        off = dark()
        laser.on()
        time.sleep(FIRST_LOOK_S)
        on = [camera.read_fresh().copy(), *_grab(camera, FRAMES_ON - 1)]
        laser.off()
        time.sleep(FIRST_LOOK_S)
        off += [camera.read_fresh().copy(), *_grab(camera, FRAMES_ON - 1)]
        dot = find_laser_dot(off, on, min_intensity)
        if dot is None:
            return None
        if seen is not None:
            seen.append(dot)
        x, y = int(round(dot[0])), int(round(dot[1]))
        spot = (slice(max(y - 6, 0), y + 7), slice(max(x - 6, 0), x + 7))
        # 点のまわりだけを見る。はっきり写ったときの半分の明るさになったら「写った」とみなす
        half = float(dot_score([f[spot] for f in off], [f[spot] for f in on]).max()) / 2
        results = []
        for _ in range(trials):
            before = [f[spot] for f in dark()]
            t0 = time.monotonic()
            laser.on()
            while time.monotonic() - t0 < timeout:
                frame, t = camera.read_with_time()
                if t > t0 and float(dot_score(before, [frame[spot]]).max()) >= half:
                    results.append(t - t0)
                    break
            laser.off()
            time.sleep(0.5 if not results else max(0.5, results[-1] + 0.2))
        return float(np.median(results)) if results else None
    finally:
        laser.off()


def _draw_points(frame: np.ndarray, points: Points, cal: Calibration | None) -> np.ndarray:
    import cv2

    img = frame.copy()
    for x, y, pan, tilt in points:
        cv2.circle(img, (int(x), int(y)), 4, (0, 255, 0), 1)
        if cal is not None:
            ex, ey = cal.angles_to_pixel(pan, tilt)
            cv2.drawMarker(img, (int(ex), int(ey)), (0, 0, 255), cv2.MARKER_CROSS, 6)
    if cal is not None:
        area = np.array([[int(x), int(y)] for x, y in cal.default_play_area()], dtype=np.int32)
        cv2.polylines(img, [area], True, (255, 200, 0), 1)
    return img
