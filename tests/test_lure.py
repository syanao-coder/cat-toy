"""猫がいない間も光って誘う設定（idle_lure）: 消えずに動き、猫が来たらそのまま遊びに入るか。"""

import json
import random
import threading
import time
import urllib.error
import urllib.request

import numpy as np
import pytest

from cattoy import app, hardware
from cattoy.behavior import Mode, Move, PlayBehavior
from cattoy.config import PlayConfig, load_full_config
from cattoy.geometry import dist, point_in_polygon, point_in_rect
from cattoy.motion import CELL
from cattoy.roam import Swayer
from cattoy.still import StillObjects
from cattoy.tracker import CatState, Detection
from test_app import FakeDetector, StopSim, free_port, sim  # noqa: F401

DT = 0.02
W, H = 640, 480
AREA = [(60.0, 60.0), (580.0, 60.0), (580.0, 440.0), (60.0, 440.0)]
CAT = 80.0


def cat_at(c, visible_for=10.0, hits=99, age=0.0):
    return CatState(c, (0.0, 0.0), CAT, (c[0] - CAT / 2, c[1] - 25, c[0] + CAT / 2, c[1] + 25), visible_for, age, hits)


def make(seed=0, **kw):
    kw = {"idle_lure": True, "idle_lure_style": "roam", "start_delay_s": 0.5, "session_max_s": 1e9, **kw}
    return PlayBehavior(PlayConfig(**kw), AREA, (W, H), rng=random.Random(seed), no_go=[(200.0, 150.0, 300.0, 250.0)])


def drive(b, t0, seconds, cat=lambda t: None, **kw):
    log = []
    for i in range(int(seconds / DT)):
        t = t0 + i * DT
        log.append((t, b.step(t, cat(t), **{k: v(t) for k, v in kw.items()})))
    return log


@pytest.mark.parametrize("seed", range(4))
def test_stays_lit_and_moving_without_a_cat(seed):
    log = drive(make(seed), 0.0, 120)
    assert all(c.laser_on for t, c in log if t >= 0.75), "待っている間に消えた"
    assert not any(c.laser_on for t, c in log if t < 0.65)  # 点けるのは、最初の位置へ向けてから
    dots = [c.target for t, c in log if t >= 0.75]
    assert all(point_in_polygon(p, AREA) and not point_in_rect(p, (200, 150, 300, 250)) for p in dots)
    assert max(p[0] for p in dots) - min(p[0] for p in dots) > 350  # 広く動く（画面の外の猫の目にも入るように）
    assert all(max(dist(dots[i], q) for q in dots[i : i + 11]) > 3 for i in range(0, len(dots) - 11, 7))
    assert all(c.mode is Mode.IDLE for _, c in log)


def test_off_by_default():
    assert PlayConfig().idle_lure is False
    assert not any(c.laser_on or c.target for _, c in drive(make(idle_lure=False), 0.0, 20))


@pytest.mark.parametrize("seed", range(8))
def test_sways_in_one_place(seed):
    """ゆらゆら: 消えずに、ずっと同じ 1 か所で揺れ続ける。"""
    log = [c for t, c in drive(make(seed, idle_lure_style="sway"), 0.0, 600) if t >= 0.75]
    dots = [c.target for c in log]
    assert all(c.laser_on for c in log)
    assert all(point_in_polygon(p, AREA) and not point_in_rect(p, (200, 150, 300, 250)) for p in dots)
    assert max(dist(a, b) for a, b in zip(dots, dots[1:])) / DT < 0.3 * W  # 飛ばず、速すぎない
    assert all(max(dist(dots[i], q) for q in dots[i : i + 100]) > 4 for i in range(0, len(dots) - 100, 20))  # 2 秒と止まらない
    dots = dots[100:]  # 始めた所が狭いときは、初めの 2 秒までに近くの広い所へずれる
    size = [max(p[0] for p in w) - min(p[0] for p in w) for w in (dots[i : i + 500] for i in range(0, len(dots) - 500, 500))]
    assert 30 < np.median(size) < 80  # 10 秒の間に動く幅
    assert np.ptp([p[0] for p in dots]) < 80 and np.ptp([p[1] for p in dots]) < 80  # 10 分たっても、場所は変わらない


def test_sway_stays_where_the_play_ended():
    """遊び終わったら、その場で揺れる。壁ぎわで狭ければ、近くへ少しだけずれる。消して点け直しても同じ所。"""
    for at in ((400.0, 300.0), (62.0, 300.0), (578.0, 438.0)):
        s = Swayer((W, H), random.Random(0))
        s.take_over(0.0, at)
        area, no_go = list(AREA), []
        dots = [s.step(i * DT, area, no_go).target for i in range(1, 3000)]
        assert max(dist(at, p) for p in dots) < 0.2 * W
        spot = np.mean(dots[500:], axis=0)
        s.stop()
        again = [s.step(100 + i * DT, area, no_go).target for i in range(3000)]
        assert dist(np.mean(again, axis=0), spot) < 10


def test_sway_shrinks_in_a_narrow_area():
    area = [(100.0, 200.0), (500.0, 200.0), (500.0, 216.0), (100.0, 216.0)]  # どこも狭い: 場所を探し回らずに、小さく揺れる
    b = PlayBehavior(PlayConfig(idle_lure=True), area, (W, H), rng=random.Random(0))
    log = [c for t, c in drive(b, 0.0, 200) if t >= 0.75]
    assert all(c.laser_on and point_in_polygon(c.target, area) for c in log)
    xs = [c.target[0] for c in log[250:]]
    assert 2 < max(xs) - min(xs) < 40


def test_style_can_change_while_lit():
    b = make(5)
    log = drive(b, 0.0, 10)
    for k, style in enumerate(("sway", "roam", "sway")):
        b.cfg.idle_lure_style = style
        log += drive(b, 10.0 + 10 * k, 10)
    lit = [c for t, c in log if t >= 0.75]
    assert all(c.laser_on for c in lit)
    assert max(dist(a.target, c.target) for a, c in zip(lit, lit[1:])) < 0.76 * W * DT


@pytest.mark.parametrize("style", ["sway", "roam"])
@pytest.mark.parametrize("seed", range(6))
def test_cat_comes_and_goes_without_going_dark(seed, style):
    """猫が来たら消さずに遊びに入り、いなくなったら消さずに誘いへ戻る。光は飛ばない。"""
    c = (420.0, 330.0)

    def cat(t):
        if 20 <= t < 50 or 70 <= t < 90:
            seen = (t - 20 if t < 50 else t - 70)
            return cat_at(c, visible_for=seen, hits=int(seen / 0.1) + 1)
        return None

    log = drive(make(seed, idle_lure_style=style), 0.0, 110, cat)
    dark = [t for t, cmd in log if t > 0.75 and not cmd.laser_on]
    assert not dark, f"{len(dark) * DT:.2f} 秒消えた（{dark[0]:.2f} 秒から）"
    assert {cmd.mode for t, cmd in log if 21 < t < 50} == {Mode.PLAY}
    assert {cmd.mode for t, cmd in log if 51 < t < 70} == {Mode.IDLE}
    assert not any(cmd.move is Move.HIDE for _, cmd in log)
    steps = [dist(a[1].target, b[1].target) for a, b in zip(log[40:], log[41:])]
    assert max(steps) < 7.0 * CAT * DT + 5, "光が飛んだ"
    near = [dist(cmd.target, c) for t, cmd in log if 28 < t < 50]
    assert np.median(near) < 3.0 * CAT  # 離れた所で誘っていても、来た猫の近くへ寄る


def test_waits_still_while_confirming_the_cat():
    b = make(1)
    drive(b, 0.0, 10)
    at = b.dot
    log = drive(b, 10.0, 0.4, lambda t: cat_at((500.0, 400.0) if at[0] < 300 else (120.0, 400.0), visible_for=0.3, hits=3))
    assert all(c.laser_on and c.target == at for _, c in log)
    # 確認できないまま見えなくなったら、また動く
    log = drive(b, 10.4, 3.0, lambda t: cat_at((500.0, 400.0), visible_for=0.3, hits=3, age=2.0))
    assert all(c.laser_on for _, c in log) and max(dist(at, c.target) for _, c in log) > 30


def test_dark_while_a_person_is_seen_or_out_of_hours():
    b = make(2)
    log = drive(b, 0.0, 60, person=lambda t: 10 <= t < 20, active_time=lambda t: not 30 <= t < 40)
    for t, c in log:
        if 10 <= t < 20 or 30 <= t < 40:
            assert not c.laser_on and c.target is None
        elif t % 20 > 1 and t % 10 > 1:
            assert c.laser_on
    log = drive(make(2, person_safety=False), 0.0, 20, person=lambda t: True)
    assert all(c.laser_on for t, c in log if t > 0.75)


def test_break_after_a_session_is_kept_unless_set_to_none():
    cat = lambda t: cat_at((420.0, 330.0))  # noqa: E731
    log = drive(make(3, session_max_s=10, cooldown_s=20), 0.0, 60, cat)
    end = next(t for t, c in log if c.mode is Mode.COOLDOWN)
    assert not any(c.laser_on for t, c in log if end <= t < end + 19.9)
    log = drive(make(3, session_max_s=10, cooldown_s=0), 0.0, 60, cat)
    assert all(c.laser_on for t, c in log if t > 0.75)
    log = drive(make(3, session_max_s=10, cooldown_s=20, interval=True), 0.0, 60, cat)  # 間欠運転では、休みはそちらに任せる
    assert all(c.laser_on for t, c in log if t > 0.75)


@pytest.mark.parametrize("lure", [False, True])
def test_interval_rest_adds_no_extra_break(lure):
    """間欠の休みで遊びが終わったとき、続けて 30 分の休憩に入らない。"""
    b = make(4, idle_lure=lure, cooldown_s=1800, interval=True)
    cat = lambda t: cat_at((420.0, 330.0))  # noqa: E731
    log = drive(b, 0.0, 60, cat, active_time=lambda t: not 20 <= t < 40, rest=lambda t: "間欠運転の休み")
    assert any(c.laser_on for t, c in log if 5 < t < 20)
    assert not any(c.laser_on for t, c in log if 20.1 <= t < 40)
    assert {c.reason for t, c in log if 21 <= t < 40} == {"間欠運転の休み"}
    assert all(c.laser_on for t, c in log if t > 42)


def test_dot_passing_over_a_still_object_is_ignored():
    """光が通っただけでは「動かない物」の数え直しをしない。同じ所が光と関係なく変わったら、生き物として扱う。"""
    det = [Detection("cat", 0.9, (200, 200, 280, 260))]
    rng = np.random.default_rng(0)

    def frame(dot=None, moved=False):
        img = np.full((480, 640, 3), 90, np.uint8) + rng.integers(0, 3, (480, 640, 3), np.uint8)
        if dot:
            x, y = dot
            img[y - 4 : y + 5, x - 4 : x + 5] = 255
        if moved:
            img[205:235, 205:235] = 150
        return img

    def feed(tell):
        s, got = StillObjects(after_s=10), []
        for i in range(100):
            dot = (240, 230) if i % 25 in (20, 21) else None  # 5 秒ごとに、光が物の上を通る
            trail = [(240, 230)] if tell and i >= 20 and (i - 20) % 25 < 12 else []  # 本体と同じく、通ってから 2.5 秒ほど
            got.append(s.split(i * 0.2, frame(dot), det, trail)[1] == det)
        return s, got

    assert not any(feed(tell=False)[1])  # 教えなければ、いつまでも生き物に見える
    s, got = feed(tell=True)
    assert all(got[55:])
    assert s.split(20.0, frame(moved=True), det, [(500, 100)])[0] == det
    assert CELL == 16


def test_switch_from_web(sim, monkeypatch):  # noqa: F811
    cfg, rec = sim
    monkeypatch.setattr(FakeDetector, "detect", lambda self, frame: [])
    lit: list[bool] = []

    class Laser(hardware.MockLaser):
        def set(self, on):
            super().set(on)
            lit.append(self.is_on)

    lasers = []
    monkeypatch.setattr(app, "make_laser", lambda c, *a: lasers.append(Laser(c)) or lasers[-1])
    port = free_port()
    rec["seconds"] = 6.0
    th = threading.Thread(target=lambda: pytest.raises(StopSim, app.run, cfg, port), daemon=True)
    th.start()
    base = f"http://127.0.0.1:{port}"

    def call(path, body=None):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None)
        return json.loads(urllib.request.urlopen(req, timeout=1).read())

    for _ in range(50):
        try:
            st = call("/api/status")
            break
        except OSError:
            time.sleep(0.1)
    assert st["idle_lure"] is False and st["label"] == "猫を待っています" and not st["laser"]
    assert call("/api/idle-lure", {"on": True}) == {"ok": True, "idle_lure": True, "idle_lure_style": "sway"}
    time.sleep(1.5)
    start = len(lit)
    time.sleep(1.0)
    st = call("/api/status")
    assert st["label"] == "光って猫を誘っています" and st["laser"] and st["mode"] == "idle" and st["today_play_s"] == 0
    assert len(lit) - start > 30 and all(lit[start:])
    assert lasers[0].limited is False  # 15 分の連続点灯の上限で消えない
    assert load_full_config(cfg.base_dir / "config.toml", environ={}).play.idle_lure is True
    assert call("/api/idle-lure", {"style": "roam"}) == {"ok": True, "idle_lure": True, "idle_lure_style": "roam"}
    assert call("/api/status")["idle_lure_style"] == "roam"
    for bad in ({}, {"style": "fast"}, {"style": ["sway"]}, {"on": 1}):
        with pytest.raises(urllib.error.HTTPError) as e:
            call("/api/idle-lure", bad)
        assert e.value.code == 400
    call("/api/idle-lure", {"on": False})
    time.sleep(0.3)
    st = call("/api/status")
    assert not st["laser"] and st["label"] == "猫を待っています" and lasers[0].limited is True
    th.join(timeout=8.0)
