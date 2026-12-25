"""映像の上で囲むだけで、サーボの角度が自動で決まるか（スライダーを使わない位置合わせ）。"""

import json
import urllib.error

import numpy as np
import pytest

from cattoy import app, calibrate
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


@pytest.mark.parametrize("person,blocked", [((560, 20, 630, 120), False), ((420, 100, 560, 330), True)])
def test_only_people_near_the_light_stop_it(running, monkeypatch, person, blocked):  # noqa: F811
    """離れた所にいる人では止まらず、囲んだ所にいる人では点けずに待つ。"""
    cfg, base, laser, pantilt = running
    cfg.calibration.grid = 6
    (cfg.servo.pan_min, cfg.servo.pan_max), (cfg.servo.tilt_min, cfg.servo.tilt_max) = (80, 100), (48, 58)
    post(base, "/api/calibrate")
    assert finished(base)["maintenance"]["result"]["ok"]
    post(base, "/api/play-area", {"area": ratio(box(180, 180, 460, 380))})
    monkeypatch.setattr(NoCat, "detect", lambda self, frame: [Detection("person", 0.9, person)])
    monkeypatch.setattr(calibrate, "CLEAR_TIMEOUT_S", 0.5)
    post(base, "/api/calibrate", {"area": True})
    st = finished(base)
    assert st["maintenance"]["result"]["ok"] is not blocked, st["maintenance"]["result"]
    if blocked:
        assert "いなくならない" in st["maintenance"]["result"]["error"]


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
    """囲んだ所の近くの毛布などを「人」と見間違え続けていても、動かなければ測れる。すぐそばなら、人として待つ。"""
    cfg, base, laser, pantilt = running
    cfg.calibration.grid = 6
    (cfg.servo.pan_min, cfg.servo.pan_max), (cfg.servo.tilt_min, cfg.servo.tilt_max) = (80, 100), (48, 58)
    post(base, "/api/calibrate")
    assert finished(base)["maintenance"]["result"]["ok"]
    post(base, "/api/play-area", {"area": ratio(box(180, 180, 460, 380))})
    monkeypatch.setattr("cattoy.still.StillObjects.split", lambda self, t, frame, dets: ([], list(dets)))
    monkeypatch.setattr(calibrate, "CLEAR_TIMEOUT_S", 0.5)
    for gap, ok in ((60, True), (10, False)):
        monkeypatch.setattr(NoCat, "detect", lambda self, frame: [Detection("person", 0.9, (460 + gap, 200, 600, 300))])
        post(base, "/api/calibrate", {"area": True})
        assert finished(base)["maintenance"]["result"]["ok"] is ok, gap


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
    assert app.LIT_NEAR > 0
