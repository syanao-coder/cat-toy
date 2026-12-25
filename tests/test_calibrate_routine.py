"""レーザー点を描く仮想カメラで、自動キャリブレーションの手順を通しで動かす。"""

import math
import time
import types

import numpy as np
import pytest

from cattoy import app, calibrate, hardware
from cattoy.calibration import Calibration
from cattoy.config import Config
from test_calibration import floor_point, project


class VirtualRoom(hardware.Camera):
    def __init__(self, laser, pantilt):
        self.size = (640, 480)
        self.laser, self.pantilt = laser, pantilt
        self.bg = np.random.default_rng(0).integers(40, 120, size=(480, 640, 3), dtype=np.uint8)

    def read(self):
        img = self.bg.copy()
        if self.laser.is_on:
            x, y = project(*floor_point(self.pantilt.pan, self.pantilt.tilt))
            if 0 <= x < 640 and 0 <= y < 480:
                x0, y0 = max(int(x) - 12, 0), max(int(y) - 12, 0)  # これより遠くは 1 未満なので、計算しない
                spot = img[y0 : y0 + 25, x0 : x0 + 25, 2]
                ys, xs = np.mgrid[y0 : y0 + spot.shape[0], x0 : x0 + spot.shape[1]]
                g = np.exp(-((xs - x) ** 2 + (ys - y) ** 2) / 8.0) * 150
                spot[:] = np.clip(spot + g, 0, 255).astype(np.uint8)
        return img


def test_calibration_routine(monkeypatch, tmp_path):
    cfg = Config(base_dir=tmp_path)
    cfg.servo.backend = cfg.laser.backend = "mock"
    cfg.servo.pan_min, cfg.servo.pan_max = 55, 125
    cfg.servo.tilt_min, cfg.servo.tilt_max = 32, 75
    cfg.calibration.settle_s = 0
    laser = hardware.MockLaser(cfg.laser)
    pantilt = hardware.MockPanTilt(cfg.servo)
    monkeypatch.setattr(calibrate, "make_laser", lambda *a: laser)
    monkeypatch.setattr(calibrate, "make_pantilt", lambda *a: pantilt)
    monkeypatch.setattr(calibrate, "make_camera", lambda *a: VirtualRoom(laser, pantilt))
    # time.sleep を全体で差し替えると他のテストのスレッドが空回りするので、calibrate の中だけ差し替える
    monkeypatch.setattr(calibrate, "time", types.SimpleNamespace(sleep=lambda s: None, monotonic=time.monotonic))

    cal = calibrate.run_calibration(cfg)

    assert (tmp_path / "calibration.json").exists()
    assert (tmp_path / "calibration.jpg").exists()
    assert len(cal.points) > 60
    assert cal.rms_px < 1.0
    loaded = Calibration.load(tmp_path / "calibration.json")
    x, y = project(*floor_point(90, 50))
    pan, tilt = loaded.pixel_to_angles(x, y)
    assert math.hypot(pan - 90, tilt - 50) < 0.5
    assert not laser.is_on


class DelayedRoom(VirtualRoom):
    """点灯から 0.2 秒経たないとレーザーが写らない（ネットワーク越しの映像の遅れを模擬）。"""

    def __init__(self, laser, pantilt):
        super().__init__(laser, pantilt)
        self.on_since = 0.0
        turn_on = laser.on

        def on():
            self.on_since = time.monotonic()
            turn_on()

        laser.on = on

    def read(self):
        time.sleep(0.03)
        visible = self.laser.is_on and time.monotonic() - self.on_since >= 0.2
        if not visible:
            return self.bg.copy()
        return super().read()


def test_measure_latency():
    cfg = Config()
    laser = hardware.MockLaser(cfg.laser)
    pantilt = hardware.MockPanTilt(cfg.servo)
    pantilt.move(90, 50)
    latency = calibrate.measure_latency(DelayedRoom(laser, pantilt), laser, 60, trials=3)
    assert 0.18 <= latency <= 0.32
    assert not laser.is_on


def quick_latency(*a, seen=None, **k):
    """映像の遅れを測ったことにする。"""
    if seen is not None:
        seen.append((320.0, 240.0))
    return 0.1


@pytest.fixture
def quick_dot(monkeypatch):
    """光の点の検出を軽いものに替える（本物の検出は、このファイルと test_app_setup.py で確かめている）。"""

    def find(off, on, min_intensity=60, **k):
        d = np.asarray(on[0], np.int16)[:, :, 2] - np.asarray(off[0], np.int16)[:, :, 2]
        if d.max() < 60:
            return None
        ys, xs = np.nonzero(d > 5)
        w = d[ys, xs].astype(float)
        return float((xs * w).sum() / w.sum()), float((ys * w).sum() / w.sum())

    monkeypatch.setattr(calibrate, "find_laser_dot", find)


class Visitor:
    """seen 回目の確認から left 回目の手前まで、猫が映っている。映っている間に点灯していないかも見る。"""

    def __init__(self, laser, seen, left):
        self.laser, self.seen, self.left = laser, seen, left
        self.n = 0
        self.lit = 0

    def __call__(self, frame):
        self.n += 1
        here = self.seen <= self.n < self.left
        self.lit += here and self.laser.is_on
        return "猫" if here else None


@pytest.fixture
def small_room(monkeypatch, tmp_path):
    cfg = Config(base_dir=tmp_path)
    cfg.servo.pan_min, cfg.servo.pan_max, cfg.servo.tilt_min, cfg.servo.tilt_max = 55, 125, 32, 75
    cfg.calibration.grid, cfg.calibration.settle_s = 4, 0
    laser, pantilt = hardware.MockLaser(cfg.laser), hardware.MockPanTilt(cfg.servo)
    clock = types.SimpleNamespace(t=0.0)

    def sleep(s):
        clock.t += s

    # 待ち時間が本当にかからないよう、時計ごと差し替える（呼ぶたびに少し進める）
    def monotonic():
        clock.t += 0.001
        return clock.t

    room = VirtualRoom(laser, pantilt)
    room.read_with_time = lambda: (room.read(), monotonic())
    monkeypatch.setattr(calibrate, "time", types.SimpleNamespace(sleep=sleep, monotonic=monotonic))
    return cfg, room, laser, pantilt, clock


def test_waits_while_cat_is_visible(small_room):
    cfg, room, laser, pantilt, clock = small_room
    messages = []
    visitor = Visitor(laser, 12, 30)
    cal = calibrate.calibrate_with(cfg, room, laser, pantilt, progress=messages.append, watch=visitor)
    assert len(cal.points) == 16  # 待ったあと、残りの点もすべて測る
    assert visitor.n > 30 and visitor.lit == 0
    assert any("猫がいるので" in m for m in messages)


def test_gives_up_when_cat_stays(small_room):
    cfg, room, laser, pantilt, clock = small_room
    with pytest.raises(calibrate.CalibrationAborted, match="いなくならない"):
        calibrate.calibrate_with(cfg, room, laser, pantilt, watch=Visitor(laser, 12, 10**9))
    assert not laser.is_on and not pantilt.attached
    assert not (cfg.base_dir / "calibration.json").exists()


class NoisyRoom(VirtualRoom):
    """暗い部屋の映像。画素ごとのざらつきが大きい（実機の夜の映像では、1 枚どうしの差が必ず 60 を超えた）。"""

    def __init__(self, laser, pantilt, visible=True):
        super().__init__(laser, pantilt)
        self.rng, self.visible = np.random.default_rng(1), visible

    def read(self):
        img = super().read() if self.visible else self.bg
        noise = self.rng.standard_normal((480, 640, 1), dtype=np.float32) * 14
        return np.clip(img + noise, 0, 255).astype(np.uint8)


def noisy(small_room, visible):
    cfg, _, laser, pantilt, clock = small_room
    room = NoisyRoom(laser, pantilt, visible)
    room.read_with_time = lambda: (room.read(), calibrate.time.monotonic())
    return cfg, room, laser, pantilt


def test_dark_noisy_room(small_room):
    cfg, room, laser, pantilt = noisy(small_room, visible=True)
    a, b = room.read(), room.read()
    assert (np.clip(b.astype(int) - a, 0, None) * [1, 1, 2]).sum(axis=2).max() > 60  # 1 枚どうしの差では、点がなくても見つかってしまう
    cal = calibrate.calibrate_with(cfg, room, laser, pantilt)
    assert len(cal.points) == 16 and cal.rms_px < 2.0


def test_noise_is_not_taken_for_the_dot(small_room):
    """レーザーがカメラに写らないときは、ざらつきを点と間違えず、やめて前の結果を残す。"""
    cfg, room, laser, pantilt = noisy(small_room, visible=False)
    path = cfg.base_dir / "calibration.json"
    path.write_text("前の結果", encoding="utf-8")
    with pytest.raises(calibrate.CalibrationAborted, match="カメラに写りません"):
        calibrate.calibrate_with(cfg, room, laser, pantilt)
    assert path.read_text(encoding="utf-8") == "前の結果"
    assert not laser.is_on and not pantilt.attached


def test_bad_result_is_not_used(small_room, monkeypatch):
    """狙いと違う所を照らさないよう、誤差の大きい結果は保存も読み込みもしない。"""
    cfg, room, laser, pantilt, clock = small_room
    rng = np.random.default_rng(3)
    monkeypatch.setattr(calibrate, "measure_latency", quick_latency)
    monkeypatch.setattr(calibrate, "find_laser_dot", lambda *a, **k: tuple(rng.uniform((0, 0), (640, 480))))
    with pytest.raises(calibrate.CalibrationAborted, match="誤差が大きすぎる"):
        calibrate.calibrate_with(cfg, room, laser, pantilt)
    path = cfg.base_dir / "calibration.json"
    assert not path.exists()
    bad = Calibration.fit([(*rng.uniform((0, 0), (640, 480)), p, t) for p in range(60, 121, 10) for t in range(35, 76, 8)], (640, 480), 5)
    assert bad.rms_px > cfg.calibration.max_rms_px
    bad.save(path)  # 前の版が保存していたもの
    assert app.try_load_calibration(cfg, (640, 480)) is None
    cfg.calibration.max_rms_px = 1000
    assert app.try_load_calibration(cfg, (640, 480)) is not None


def test_too_few_points(small_room, monkeypatch):
    cfg, room, laser, pantilt, clock = small_room
    found = iter([(100.0 + k, 100.0) for k in range(5)])
    monkeypatch.setattr(calibrate, "measure_latency", quick_latency)
    monkeypatch.setattr(calibrate, "find_laser_dot", lambda *a, **k: next(found, None))
    with pytest.raises(calibrate.CalibrationAborted, match="5 か所でしか"):
        calibrate.calibrate_with(cfg, room, laser, pantilt)
