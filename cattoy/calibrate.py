"""自動キャリブレーション。

サーボを格子状に動かしながらレーザーを点滅させ、カメラに写った点の位置を記録する。
得られた「ピクセル座標 ⇔ サーボ角度」の組から写像を求めて保存する。
実行中はレーザーが部屋中を照らすので、猫と人がいない状態で行うこと。
"""

from __future__ import annotations

import logging
import time

import numpy as np

from .calibration import Calibration, dot_score, find_laser_dot, grid_angles
from typing import Callable

from .config import Config
from .hardware import Camera, Laser, PanTilt, make_camera, make_laser, make_pantilt

log = logging.getLogger(__name__)

CLEAR_HOLD_S = 8.0  # 猫や人が見えなくなってから、この秒数たったら再開する（部屋にいる人の検出は、最長 7 秒ほど途切れる）
CLEAR_TIMEOUT_S = 120.0  # 猫や人がこれだけ映り続けたら、位置合わせをやめる
FRAMES_OFF, FRAMES_ON = 2, 3  # 1 点ごとに撮る枚数（消灯は点灯の前と後にこの枚数ずつ。暗い映像のざらつきを点と間違えないため）
FIRST_LOOK_S = 1.0  # 映像の遅れがまだ分からないとき、点灯・消灯が映像に出るまで待つ時間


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
    angles: list[tuple[float, float]] | None = None,
) -> Calibration:
    """つながっている機器で測って calibration.json に保存する（操作画面からも使う）。

    watch: 消灯中の画像を渡すと、レーザーを点けてはいけない理由（"猫" など）を返す関数。いなくなるまで待つ。
           続けられないときは CalibrationAborted を送出する。
    angles: 測る角度（パン, チルト）の一覧。なければ、サーボの可動範囲を格子状に測る。
    """
    c, s = cfg.calibration, cfg.servo
    report = progress or (lambda msg: None)

    def clear_frame() -> np.ndarray:
        """猫や人が映っていない、消灯中の画像を撮る。"""
        return wait_until_clear(camera, watch, report)

    try:
        laser.off()
        camera.set_streaming(True)
        angles = angles or grid_angles((s.pan_min, s.pan_max), (s.tilt_min, s.tilt_max), c.grid)
        points: list[tuple[float, float, float, float]] = []
        report("映像の遅れを測っています")
        latency = None
        for k in (4, 2, 6, 1, 7):  # 範囲の真ん中から。家具の陰などで写らなければ、別の向きで試す
            pantilt.move(*angles[len(angles) * k // 8])
            time.sleep(1.0)
            latency = measure_latency(camera, laser, c.min_dot_intensity, clear=clear_frame)
            if latency is not None:
                break
        if latency is None:
            raise CalibrationAborted(
                "レーザーの点がカメラに写りません。レーザーが点くか、カメラに写る範囲に向いているか、部屋が明るすぎないかを確認してください"
            )
        log.info("映像の遅れ: %.0f ms", latency * 1000)
        settle = max(c.settle_s, latency + 0.2)  # 遅れがあると、前の点灯が次の「消灯」画像に写り込むため
        shown = max(0.15, latency + 0.1)  # 点灯・消灯が映像に出るまで
        last_frame = camera.read_fresh()
        for i, (pan, tilt) in enumerate(angles, 1):
            report(f"測定中 {i}/{len(angles)}（見つかった点 {len(points)}）")
            pantilt.move(pan, tilt)
            time.sleep(settle)
            off = [clear_frame(), *_grab(camera, FRAMES_OFF - 1)]
            laser.on()
            time.sleep(shown)
            on = [camera.read_fresh().copy(), *_grab(camera, FRAMES_ON - 1)]
            laser.off()
            time.sleep(shown)
            off += [camera.read_fresh().copy(), *_grab(camera, FRAMES_OFF - 1)]
            dot = find_laser_dot(off, on, c.min_dot_intensity)
            if dot is None:
                log.info("[%2d/%d] pan=%5.1f tilt=%5.1f → 見つかりません", i, len(angles), pan, tilt)
            else:
                points.append((dot[0], dot[1], pan, tilt))
                log.info("[%2d/%d] pan=%5.1f tilt=%5.1f → (%.1f, %.1f)", i, len(angles), pan, tilt, *dot)
            last_frame = off[0]
            if on_frame is not None:
                on_frame(_draw_points(on[-1], points, None))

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
        cal.latency_s = latency
        path = cfg.resolve(c.path)
        cal.save(path)
        log.info(
            "保存しました: %s（%d 点 / 誤差 %.1f px・%.2f 度）",
            path, len(cal.points), cal.rms_px, cal.rms_deg,
        )
        if cal.rms_px > 8:
            log.warning("誤差が大きめです。サーボのガタ・照明の変化・床以外（家具や壁）に当たった点がないか確認してください。")
        try:
            import cv2

            debug_path = path.with_suffix(".jpg")
            cv2.imwrite(str(debug_path), _draw_points(last_frame, points, cal))
            log.info("確認用画像: %s（緑=実測, 赤=近似式による推定, 水色=遊ぶ範囲の既定値）", debug_path)
        except ImportError:
            pass
        return cal
    finally:
        laser.off()
        pantilt.release()


def wait_until_clear(
    camera: Camera, watch: Callable[[np.ndarray], str | None] | None, report: Callable[[str], None]
) -> np.ndarray:
    """今の画像を返す。猫や人が映っていたら、いなくなって CLEAR_HOLD_S たつまで待つ（消灯中に呼ぶこと）。"""
    frame = camera.read_fresh().copy()
    if watch is None:
        return frame
    found = watch(frame)
    if not found:
        return frame
    log.info("位置合わせ: %sが映っているので待ちます", found)
    start = seen = time.monotonic()
    while True:
        now = time.monotonic()
        if found:
            seen = now
        elif now - seen >= CLEAR_HOLD_S:
            return frame
        if now - start > CLEAR_TIMEOUT_S:
            raise CalibrationAborted("猫や人が映り続けているので、中止しました。いないときにやり直してください")
        report(f"{found}が映っているので、待っています" if found else "まもなく再開します")
        time.sleep(0.3)
        frame = camera.read_fresh().copy()
        found = watch(frame)


def _grab(camera: Camera, n: int) -> list[np.ndarray]:
    return [camera.read().copy() for _ in range(n)]


def measure_latency(
    camera, laser, min_intensity: int, trials: int = 5, timeout: float = 3.0,
    clear: Callable[[], np.ndarray] | None = None,
) -> float | None:
    """レーザーを点けてから、その光がカメラ画像に写るまでの時間（中央値）を測る。

    映像がネットワーク経由で届く分の遅れを、追跡の先読みに使う。点が見つからなければ None。
    先に点の位置を確かめ、そこが明るくなるまでの時間を測る（映像のざらつきを点と間違えないため）。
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


def _draw_points(frame: np.ndarray, points: list[tuple[float, float, float, float]], cal: Calibration | None) -> np.ndarray:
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
