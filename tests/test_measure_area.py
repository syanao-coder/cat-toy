"""映像の上で囲むだけで、サーボの角度が自動で決まるか（スライダーを使わない位置合わせ）。"""

import json
import math
import random
import urllib.error

import numpy as np
import pytest

from cattoy import calibrate
from cattoy.area import COVERED, REACH_SHRINK, Target, usable_area
from cattoy.calibration import grid_angles, reach_polygon
from cattoy.config import load_full_config
from cattoy.geometry import dist, point_in_rect
from cattoy.tracker import Detection
from test_app_setup import NoCat, get, post, running  # noqa: F401
from test_area import SIZE, box, finished, measure
from test_calibrate_routine import quick_dot, small_room  # noqa: F401
from test_calibration import H, W, floor_point, project

SHAPE = box(150, 150, 500, 400)
pytestmark = pytest.mark.usefixtures("quick_dot")


def covered(points, shape=SHAPE, no_go=()):
    return usable_area(shape, reach_polygon(points, REACH_SHRINK), SIZE, no_go)[1]


def measure_area(room, known, shape=SHAPE, no_go=(), **k):
    cfg, camera, laser, pantilt, clock = room
    cfg.servo.pan_min = cfg.servo.tilt_min = 0.0
    cfg.servo.pan_max = cfg.servo.tilt_max = 180.0
    lit = []
    turn_on = laser.on

    def on():
        lit.append((pantilt.pan, pantilt.tilt))
        turn_on()

    laser.on = on
    cal = calibrate.calibrate_with(
        cfg, camera, laser, pantilt, known=known,
        target=Target(shape, SIZE, 180.0, 6, no_go), **k,
    )
    assert not laser.is_on
    return cal, lit


@pytest.mark.parametrize("home", [(90, 50), (120, 80), (55, 30)])
def test_from_nothing(small_room, home):  # noqa: F811
    """位置合わせの結果がなくても、光が写る向きを探して、囲んだ所の全部に届く。"""
    cfg = small_room[0]
    cfg.servo.pan_home, cfg.servo.tilt_home = home
    messages = []
    cal, lit = measure_area(small_room, [], progress=messages.append)
    assert covered(cal.points) >= COVERED and cal.rms_px < 3
    assert any("探しています" in m for m in messages)
    for x, y, pan, tilt in cal.points:  # 角度と映像の対応が正しい
        assert dist((x, y), project(*floor_point(pan, tilt))) < 2


def test_known_result_is_extended_without_search(small_room):  # noqa: F811
    known = measure(grid_angles((80, 100), (48, 58), 6)).points
    assert covered(known) < 0.5
    messages = []
    cal, lit = measure_area(small_room, known, progress=messages.append)
    assert covered(cal.points) >= COVERED
    assert not any("探しています" in m for m in messages)
    for p, t in lit:  # 囲んだ所から大きく外れた所は照らさない
        x, y = project(*floor_point(p, t))
        assert 150 - 80 < x < 500 + 80 and 150 - 80 < y < 400 + 80, (x, y)
    assert cal.latency_s > 0


def test_no_go_zone_is_not_lit(small_room):  # noqa: F811
    zone = (100, 100, 250, 480)  # 囲んだ所の左側をふさぐ
    known = measure(grid_angles((80, 100), (48, 58), 6)).points
    cal, lit = measure_area(small_room, known, no_go=[zone])
    assert covered(cal.points, no_go=[zone]) >= COVERED
    assert not any(point_in_rect(project(*floor_point(p, t)), zone) for p, t in lit)


class WalkingCat:
    """囲んだ所にいる猫。そばを照らそうとしたら名前を返す。照らした所と猫との距離も調べられる。"""

    def __init__(self, clock, path):
        self.clock, self.path = clock, path

    def box(self):
        x, y = self.path(self.clock.t)
        return (x - 45, y - 40, x + 45, y + 40)

    def __call__(self, frame, spot):
        x1, y1, x2, y2 = self.box()
        return "猫" if point_in_rect(spot, (x1 - 50, y1 - 50, x2 + 50, y2 + 50)) else None


@pytest.mark.parametrize("path,share", [
    (lambda t: (325 + 120 * math.sin(t / 9), 275 + 60 * math.cos(t / 7)), COVERED),  # 歩き回る
    (lambda t: (200, 330) if t < 60 else (420, 220), 0.85),  # 途中で場所を変える
    (lambda t: (200, 350), 0.75),  # ずっと同じ所で寝ている
])
def test_measures_around_a_cat(small_room, path, share):  # noqa: F811
    """囲んだ所に猫がいても、空いている所から測って終わる。猫のそばは照らさない。"""
    known = measure(grid_angles((80, 100), (48, 58), 6)).points
    cat, laser, pantilt = WalkingCat(small_room[4], path), small_room[2], small_room[3]
    hits, turn_on = [], laser.on

    def on():
        hits.append(point_in_rect(project(*floor_point(pantilt.pan, pantilt.tilt)), cat.box()))
        turn_on()

    laser.on = on
    cal, _ = measure_area(small_room, known, watch_spot=cat)
    assert len(hits) > 40 and not any(hits)
    assert covered(cal.points) >= share and cal.rms_px < 3
    assert small_room[4].t < 600


def test_missed_dots_are_tried_again(small_room, monkeypatch):  # noqa: F811
    """猫が動いた瞬間などに光を見落としても、もう一度測って埋める。"""
    known = measure(grid_angles((80, 100), (48, 58), 6)).points
    find, rng, seen = calibrate.find_laser_dot, random.Random(1), {}
    pantilt = small_room[3]

    def sometimes(*a, **k):
        key = (pantilt.pan, pantilt.tilt)
        seen[key] = seen.get(key, 0) + 1
        return None if seen[key] == 1 and rng.random() < 0.4 else find(*a, **k)

    monkeypatch.setattr(calibrate, "find_laser_dot", sometimes)
    messages = []
    cal, _ = measure_area(small_room, known, progress=messages.append)
    assert covered(cal.points) >= COVERED and any("もう一度" in m for m in messages)


def test_sleeping_cat_keeps_the_old_reach(small_room):  # noqa: F811
    """猫がどかない所は、前の位置合わせの点で補い、届く範囲を狭めない。"""
    known = measure(grid_angles((62, 118), (38, 68), 8)).points
    before = covered(known)
    cal, _ = measure_area(small_room, known, watch_spot=WalkingCat(small_room[4], lambda t: (325, 275)))
    assert covered(cal.points) >= max(before, 0.65)
    assert any(tuple(p) in {tuple(map(float, q)) for q in known} for p in cal.points)


def test_old_points_are_not_reused_after_a_move(small_room):  # noqa: F811
    """前の位置合わせからずれていたら、測れなかった所を前の点で補わない。"""
    known = [(x + 25, y, p, t) for x, y, p, t in measure(grid_angles((62, 118), (38, 68), 8)).points]
    cal, _ = measure_area(small_room, known, watch_spot=WalkingCat(small_room[4], lambda t: (325, 275)))
    assert not any(tuple(p) in {tuple(map(float, q)) for q in known} for p in cal.points)


def test_gives_up_when_the_cat_covers_everything(small_room):  # noqa: F811
    known = measure(grid_angles((80, 100), (48, 58), 6)).points
    with pytest.raises(calibrate.CalibrationAborted, match="いなくならない"):
        measure_area(small_room, known, watch_spot=lambda frame, spot: "猫")
    assert not small_room[2].is_on


def test_moved_device_is_noticed(small_room):  # noqa: F811
    """カメラやサーボの向きが変わっていたら、前の結果を使わずに探し直す。"""
    known = [(x, y, p + 25, t + 8) for x, y, p, t in measure(grid_angles((70, 110), (42, 62), 6)).points]
    cal, _ = measure_area(small_room, known)
    assert covered(cal.points) >= COVERED and cal.rms_px < 3
    for x, y, pan, tilt in cal.points:
        assert dist((x, y), project(*floor_point(pan, tilt))) < 2


def test_dark_room_gives_up(small_room, monkeypatch):  # noqa: F811
    monkeypatch.setattr(calibrate, "find_laser_dot", lambda *a, **k: None)
    with pytest.raises(calibrate.CalibrationAborted, match="写りません"):
        measure_area(small_room, [])
    assert not (small_room[0].base_dir / "calibration.json").exists()


def ratio(b):
    return [[x / W, y / H] for x, y in b]


def test_first_setup_by_drawing(running, monkeypatch, tmp_path):  # noqa: F811
    """初めての設置: 囲む → 測る だけで遊べるようになる。スライダーも可動範囲の保存も使わない。"""
    cfg, base, laser, pantilt = running
    cfg.calibration.grid = 6
    r = post(base, "/api/play-area", {"area": ratio(SHAPE)})
    assert r["covered"] == 0 and not r["enough"]
    assert get(base, "/api/status")["needs_calibration"]
    post(base, "/api/calibrate", {"area": True})
    st = finished(base)
    assert st["maintenance"]["result"]["ok"], st["maintenance"]["result"]
    assert st["play_area"]["enough"] and st["label"] == "猫を待っています"
    saved = json.loads((tmp_path / "settings.json").read_text())["servo"]
    pts = np.array(json.loads((tmp_path / "calibration.json").read_text())["points"])
    assert abs(saved["pan_min"] - pts[:, 2].min()) < 0.1 and abs(saved["tilt_max"] - pts[:, 3].max()) < 0.1


@pytest.mark.parametrize("person", [(560, 20, 630, 120), (420, 150, 560, 330)])
def test_people_are_measured_around(running, monkeypatch, person):  # noqa: F811
    """離れた所にいる人では止まらない。囲んだ所にいる人のそばは照らさず、空いている所だけを測る。"""
    cfg, base, laser, pantilt = running
    cfg.calibration.grid = 6
    (cfg.servo.pan_min, cfg.servo.pan_max), (cfg.servo.tilt_min, cfg.servo.tilt_max) = (80, 100), (48, 58)
    post(base, "/api/calibrate")
    assert finished(base)["maintenance"]["result"]["ok"]
    post(base, "/api/play-area", {"area": ratio(box(180, 180, 460, 380))})
    monkeypatch.setattr(NoCat, "detect", lambda self, frame: [Detection("person", 0.9, person)])
    monkeypatch.setattr(calibrate, "BLOCKED_S", 0.3)
    spots, turn_on = [], laser.on
    laser.on = lambda: (spots.append(project(*floor_point(pantilt.pan, pantilt.tilt))), turn_on())
    post(base, "/api/calibrate", {"area": True})
    st = finished(base)
    assert st["maintenance"]["result"]["ok"], st["maintenance"]["result"]
    assert len(spots) > 20 and not any(point_in_rect(p, person) for p in spots)
    assert st["play_area"]["enough"] or person[0] < 460


def test_people_do_not_stop_it_when_turned_off(running, monkeypatch):  # noqa: F811
    """「人がいる間は消す」を切っていれば、囲んだ所に人がいても測る。光を探す間だけは、必ず待つ。"""
    cfg, base, laser, pantilt = running
    cfg.calibration.grid = 6
    assert get(base, "/api/status")["person_safety"] is True
    assert post(base, "/api/person-safety", {"on": False}) == {"ok": True, "person_safety": False}
    with pytest.raises(urllib.error.HTTPError):
        post(base, "/api/person-safety", {"on": "no"})
    monkeypatch.setattr(NoCat, "detect", lambda self, frame: [Detection("person", 0.9, (300, 150, 460, 330))])
    monkeypatch.setattr(calibrate, "CLEAR_TIMEOUT_S", 0.5)
    post(base, "/api/play-area", {"area": ratio(box(180, 180, 460, 380))})
    post(base, "/api/calibrate", {"area": True})  # 位置合わせの結果がまだないので、光を探すところから
    assert "いなくならない" in finished(base)["maintenance"]["result"]["error"]
    (cfg.servo.pan_min, cfg.servo.pan_max), (cfg.servo.tilt_min, cfg.servo.tilt_max) = (80, 100), (48, 58)
    post(base, "/api/calibrate")
    assert finished(base)["maintenance"]["result"]["ok"]
    post(base, "/api/calibrate", {"area": True})
    assert finished(base)["maintenance"]["result"]["ok"]
    assert load_full_config(cfg.base_dir / "config.toml", environ={}).play.person_safety is False


def test_still_lookalike_does_not_block(running, monkeypatch):  # noqa: F811
    """囲んだ所の近くの毛布などを「人」と見間違え続けていても、動かなければ全部測れる。"""
    cfg, base, laser, pantilt = running
    cfg.calibration.grid = 6
    (cfg.servo.pan_min, cfg.servo.pan_max), (cfg.servo.tilt_min, cfg.servo.tilt_max) = (80, 100), (48, 58)
    post(base, "/api/calibrate")
    assert finished(base)["maintenance"]["result"]["ok"]
    post(base, "/api/play-area", {"area": ratio(box(180, 180, 460, 380))})
    monkeypatch.setattr("cattoy.still.StillObjects.split", lambda self, t, frame, dets, dots=(): ([], list(dets)))
    monkeypatch.setattr(calibrate, "BLOCKED_S", 0.3)
    monkeypatch.setattr(NoCat, "detect", lambda self, frame: [Detection("person", 0.9, (520, 200, 600, 300))])
    post(base, "/api/calibrate", {"area": True})
    st = finished(base)
    assert st["maintenance"]["result"]["ok"] and st["play_area"]["enough"]


def test_narrowed_servo_limits_shrink_the_reach(running):  # noqa: F811
    """位置合わせの後で可動範囲を狭めたら、向けられなくなった所では遊ばない。"""
    cfg, base, laser, pantilt = running
    cfg.calibration.grid = 6
    limits = {"pan_min": 70, "pan_max": 110, "tilt_min": 42, "tilt_max": 62}
    post(base, "/api/servo-limits", limits)
    post(base, "/api/calibrate")
    wide = np.array(finished(base)["play_area"]["used"])
    post(base, "/api/servo-limits", {**limits, "pan_max": 94})
    st = get(base, "/api/status")
    narrow = np.array(st["play_area"]["used"])
    edge = max(project(*floor_point(94, t))[0] for t in range(42, 63)) / W
    assert wide[:, 0].max() > edge + 0.05 and narrow[:, 0].max() <= edge + 0.01
    assert np.array(st["play_area"]["reach"])[:, 0].max() <= edge + 0.01


def test_area_must_be_drawn_first(running):  # noqa: F811
    cfg, base, laser, pantilt = running
    with pytest.raises(urllib.error.HTTPError) as e:
        post(base, "/api/calibrate", {"area": True})
    assert e.value.code == 400
