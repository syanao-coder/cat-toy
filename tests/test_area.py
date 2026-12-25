"""操作画面で囲んだ「遊ぶ範囲」が、届く範囲・遊びの動き・位置合わせに正しく反映されるか。"""

import json
import random
import time
import urllib.error

import numpy as np
import pytest

from cattoy.area import AROUND, COVERED, GROW, GROW_MIN, REACH_SHRINK, Target
from cattoy.area import usable_area as usable
from cattoy.behavior import Mode, PlayBehavior
from cattoy.calibration import Calibration, grid_angles, reach_polygon
from cattoy.config import PlayConfig, load_full_config
from cattoy.geometry import move_towards, point_in_polygon, rect_near_polygon
from test_app_setup import get, post, running  # noqa: F401
from test_calibrate_routine import quick_dot  # noqa: F401
from test_behavior import CAT, DT, cat_at
from test_calibration import H, W, floor_point, project

SIZE = (W, H)
SMALL = ((70, 110), (42, 62))  # はじめに位置合わせをしてある角度


def measure(angles):
    """その角度で測ったときの位置合わせの結果（写らない角度は飛ばす）。"""
    pts = [(*project(*floor_point(p, t)), p, t) for p, t in angles]
    return Calibration.fit([q for q in pts if 0 <= q[0] < W and 0 <= q[1] < H], SIZE)


def usable_area(poly, cal, size, no_go=()):
    return usable(poly, reach_polygon(cal.points, REACH_SHRINK), size, no_go)


def plan_angles(shape, points, no_go=()):
    return Target(shape, SIZE, 180.0, no_go=no_go).angles(points)


@pytest.fixture(scope="module")
def cal():
    return measure(grid_angles(*SMALL, 9))


def box(x1, y1, x2, y2):
    return [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]


def reach_box(cal):
    r = np.array(cal.default_play_area(0.0))
    return (*r.min(axis=0), *r.max(axis=0))


def test_only_reachable_part_is_used(cal):
    x1, y1, x2, y2 = reach_box(cal)
    inside = box(x1 + 50, y1 + 30, x2 - 50, y2 - 30)
    area, covered = usable_area(inside, cal, SIZE)
    assert covered > 0.99
    assert np.allclose(sorted(area), sorted(inside), atol=2)

    area, covered = usable_area(box(0, 0, W, H), cal, SIZE)  # 映像全体を囲んでも、届く所だけになる
    assert 0.05 < covered < 0.9
    assert all(x1 <= x <= x2 and y1 <= y <= y2 for x, y in area)

    assert usable_area(box(0, 0, 20, 20), cal, SIZE) == ([], 0.0)


def test_split_shape_keeps_only_the_largest_part(cal):
    x1, y1, x2, y2 = reach_box(cal)
    # 届く範囲の下でつながっているコの字。届く所は左右 2 つに分かれ、左のほうが広い
    m = x1 + 0.6 * (x2 - x1)
    shape = [(x1, y1 + 20), (m, y1 + 20), (m, H - 2), (m + 20, H - 2), (m + 20, y1 + 20), (x2, y1 + 20), (x2, H), (x1, H)]
    if y2 > H - 10:
        pytest.skip("届く範囲が画面の下まである")
    area, covered = usable_area(shape, cal, SIZE)
    assert max(x for x, _ in area) <= m + 1
    assert 0 < covered < 1


def test_plan_stays_near_the_drawn_shape_and_reaches_it(cal):
    x1, y1, x2, y2 = reach_box(cal)
    shape = box(x1 + 20, y1 + 20, min(x2 + 70, W - 5), y2 - 10)
    assert usable_area(shape, cal, SIZE)[1] < COVERED
    target = Target(shape, SIZE, 180.0)
    angles = target.angles(cal.points)
    assert 60 <= len(angles) <= 160
    lo, hi = np.min(angles, axis=0), np.max(angles, axis=0)
    for k, (a, b) in enumerate(SMALL):
        grow = max(GROW * (b - a), GROW_MIN)
        assert a - grow - 1e-6 <= lo[k] and hi[k] <= b + grow + 1e-6
    slack = AROUND * W + 25  # 見積もりのずれの分
    for p, t in angles:
        x, y = project(*floor_point(p, t))
        assert rect_near_polygon((x, y, x, y), target.lit, 25)  # 光を当てる見込みの所
        assert shape[0][0] - slack <= x <= shape[2][0] + slack and shape[0][1] - slack <= y <= shape[2][1] + slack
    assert usable_area(shape, measure(angles), SIZE)[1] >= COVERED


def test_wide_shape_is_reached_step_by_step(cal):
    shape = box(60, 160, 580, 430)
    got = [usable_area(shape, cal, SIZE)[1]]
    c = cal
    for _ in range(4):
        c = measure(plan_angles(shape, c.points))
        got.append(usable_area(shape, c, SIZE)[1])
        if got[-1] >= COVERED:
            break
    assert got == sorted(got) and got[-1] >= COVERED, got


def test_plan_avoids_no_go_zones(cal):
    x1, y1, x2, y2 = reach_box(cal)
    zone = (x1 + 60, y1 + 40, x1 + 140, y1 + 100)
    for p, t in plan_angles(box(x1, y1, x2, y2), cal.points, no_go=[zone]):
        x, y = project(*floor_point(p, t))
        assert not (zone[0] <= x <= zone[2] and zone[1] <= y <= zone[3])
    # 囲んだ所のうち、禁止エリアを除いて届いていれば、足りている
    shape = box(x1 + 20, y1 + 20, x2 + 60, y2 - 10)
    assert usable_area(shape, cal, SIZE)[1] < COVERED
    assert usable_area(shape, cal, SIZE, [(x2 - 15, 0, W, H)])[1] >= COVERED
    with pytest.raises(ValueError, match="禁止エリア"):
        plan_angles(shape, cal.points, no_go=[(0, 0, W, H)])


def test_far_shape_is_approached_step_by_step():
    """今届く所から離れた所を囲んでも、少しずつ近づいて測れる。"""
    points = measure(grid_angles((95, 105), (52, 60), 3)).points
    shape = box(60, 90, 150, 170)
    for n in range(8):
        before = usable(shape, reach_polygon(points, REACH_SHRINK), SIZE)[1]
        if before >= COVERED:
            break
        points = points + measure(plan_angles(shape, points)).points
    assert before >= COVERED and n > 1, (n, before)


HOOK = [(80, 80), (560, 80), (560, 420), (380, 420), (380, 220), (260, 220), (260, 420), (80, 420)]  # へこみのある形
LEFT = [(80, 80), (300, 80), (300, 420), (80, 420)]


@pytest.mark.parametrize("seed", range(4))
def test_play_stays_inside_drawn_shape_and_follows_changes(seed):
    b = PlayBehavior(PlayConfig(session_max_s=100, start_delay_s=0.5), HOOK, SIZE, rng=random.Random(seed))
    c, v, lit, area = (320.0, 150.0), (0.0, 0.0), [0, 0], HOOK
    for k in range(int(80 / DT)):
        if k == int(40 / DT):  # 遊んでいる最中に、範囲を左だけに変える
            assert b.mode is Mode.PLAY
            area = LEFT
            b.set_area(area)
            dark = [b.step(k * DT + i * DT / 10, cat_at(c, v)).laser_on for i in range(3)]
            assert not any(dark)  # 消灯してから新しい範囲へ移る
        cmd = b.step((k + 1) * DT, cat_at(c, v), False, True)
        if cmd.laser_on:
            lit[area is LEFT] += 1
            assert point_in_polygon(cmd.target, area), cmd.target
        n = move_towards(c, cmd.target, 4.0 * CAT * DT) if cmd.laser_on else c
        v, c = ((n[0] - c[0]) / DT, (n[1] - c[1]) / DT), n
    assert min(lit) > 0.25 * 40 / DT, lit


def finished(base):
    for _ in range(600):  # PC が混んでいると時間がかかる
        st = get(base, "/api/status")
        if st["maintenance"]["mode"] is None and st["maintenance"]["result"]:
            return st
        time.sleep(0.1)
    raise AssertionError("位置合わせが終わらない")


def test_draw_and_grow_from_web(running, quick_dot, tmp_path):  # noqa: F811
    cfg, base, laser, pantilt = running
    cfg.calibration.grid = 6
    st = get(base, "/api/status")
    assert st["play_area"] == {"drawn": [], "used": [], "reach": [], "covered": 0.0, "enough": False}
    with pytest.raises(urllib.error.HTTPError):  # まだ囲んでいない
        post(base, "/api/calibrate", {"area": True})

    (p1, p2), (t1, t2) = SMALL
    post(base, "/api/servo-limits", {"pan_min": p1, "pan_max": p2, "tilt_min": t1, "tilt_max": t2})
    post(base, "/api/calibrate")
    st = finished(base)
    reach = np.array(st["play_area"]["reach"])
    assert st["play_area"]["enough"] and len(st["play_area"]["used"]) >= 3
    (x1, y1), (x2, y2) = reach.min(axis=0), reach.max(axis=0)

    # 届かない所だけを囲んだら、遊ばない
    r = post(base, "/api/play-area", {"area": [[0, 0], [0.1, 0], [0.1, 0.1]]})
    assert r["covered"] == 0 and not r["enough"]
    st = get(base, "/api/status")
    assert st["label"] == "囲んだ範囲にレーザーが届きません" and not st["needs_calibration"]

    # 右へはみ出す形: 届く所だけで遊び、位置合わせをやり直すと全部に届く
    shape = [[x1 + 0.03, y1 + 0.04], [min(x2 + 0.1, 0.99), y1 + 0.04], [min(x2 + 0.1, 0.99), y2 - 0.03], [x1 + 0.03, y2 - 0.03]]
    r = post(base, "/api/play-area", {"area": shape})
    assert 0.3 < r["covered"] < COVERED and not r["enough"]
    assert get(base, "/api/status")["label"] == "猫を待っています"
    with pytest.raises(urllib.error.HTTPError) as e:
        post(base, "/api/play-area", {"area": [[0, 0], [1, 1], [1, 0], [0, 1]]})
    assert e.value.code == 400
    assert get(base, "/api/status")["play_area"]["drawn"] == r["drawn"]  # 断られたら、前のまま

    post(base, "/api/calibrate", {"area": True})
    st = finished(base)
    assert st["maintenance"]["result"]["ok"], st["maintenance"]["result"]
    assert st["play_area"]["enough"], st["play_area"]
    saved = json.loads((tmp_path / "settings.json").read_text())
    assert saved["play"]["play_area"] == r["drawn"]
    again = load_full_config(tmp_path / "config.toml", environ={})
    assert again.servo.pan_max > p2 + 1 or again.servo.pan_min < p1 - 1
    assert again.servo.pan_min < again.servo.pan_home < again.servo.pan_max
    assert again.play.play_area == r["drawn"]

    # 自動に戻す
    r = post(base, "/api/play-area", {"area": []})
    assert r["enough"] and get(base, "/api/status")["play_area"]["drawn"] == []


def test_failed_growth_keeps_servo_limits(running, quick_dot, monkeypatch):  # noqa: F811
    cfg, base, laser, pantilt = running
    cfg.calibration.grid = 6
    (cfg.servo.pan_min, cfg.servo.pan_max), (cfg.servo.tilt_min, cfg.servo.tilt_max) = SMALL
    post(base, "/api/calibrate")
    st = finished(base)
    reach = np.array(st["play_area"]["reach"])
    (x1, y1), (x2, y2) = reach.min(axis=0), reach.max(axis=0)
    post(base, "/api/play-area", {"area": [[x1, y1], [1, y1], [1, y2], [x1, y2]]})
    before = get(base, "/api/status")
    monkeypatch.setattr("cattoy.calibrate.find_laser_dot", lambda *a, **k: None)
    post(base, "/api/calibrate", {"area": True})
    st = finished(base)
    assert st["maintenance"]["result"]["ok"] is False
    for k in ("pan_min", "pan_max", "tilt_min", "tilt_max", "pan_home", "tilt_home"):
        assert st["servo"][k] == before["servo"][k]
    assert st["play_area"] == before["play_area"]
