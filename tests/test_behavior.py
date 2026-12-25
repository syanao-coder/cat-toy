import math
import random

import pytest

from cattoy.behavior import Mode, Move, PlayBehavior
from cattoy.config import PlayConfig
from cattoy.geometry import dist, move_towards, point_in_polygon
from cattoy.tracker import CatState

W, H = 640, 480
AREA = [(40.0, 60.0), (600.0, 60.0), (620.0, 460.0), (20.0, 460.0)]
CAT = 60.0  # 体長（ピクセル）
DT = 0.02


def cat_at(c, v=(0.0, 0.0), visible_for=10.0, others=()):
    hw, hh = CAT / 2, CAT / 3
    return CatState(center=c, velocity=v, size=CAT, box=(c[0] - hw, c[1] - hh, c[0] + hw, c[1] + hh), visible_for=visible_for, age=0.0, others=others)


def in_keepout(p, cat, margin):
    m = margin * CAT
    x1, y1, x2, y2 = cat.box
    return x1 - m <= p[0] <= x2 + m and y1 - m <= p[1] <= y2 + m


def simulate(cfg, seconds, seed=0, person=lambda t: False, active=lambda t: True, present=lambda t: True):
    """レーザー点を追いかける猫のシミュレーション。各ステップの (時刻, 猫, 指令) を返す。"""
    rng = random.Random(seed)
    b = PlayBehavior(cfg, AREA, (W, H), rng=random.Random(seed))
    c = (320.0, 260.0)
    v = (0.0, 0.0)
    log = []
    t = 0.0
    while t < seconds:
        cat = cat_at(c, v) if present(t) else None
        cmd = b.step(t, cat, person(t), active(t))
        log.append((t, cat, cmd, b))
        # 猫: 点灯中の点を追う（ときどき休む）
        if cmd.laser_on and cmd.target is not None and rng.random() > 0.002:
            nc = move_towards(c, cmd.target, 4.0 * CAT * DT)
        else:
            nc = c
        v = ((nc[0] - c[0]) / DT, (nc[1] - c[1]) / DT)
        c = nc
        t += DT
    return log


def test_stays_lit_inside_the_area_and_runs_off_when_caught():
    """遊んでいる間は点けたまま。範囲の外は照らさず、飛びつかれても猫の体の上にとどまらない。"""
    cfg = PlayConfig(session_max_s=120, start_delay_s=0.5)
    for seed in range(5):
        log = [x for x in simulate(cfg, 119, seed=seed) if x[0] > 2]
        on_body = longest = total = 0.0
        for _, cat, cmd, _ in log:
            assert cmd.laser_on, cmd
            assert point_in_polygon(cmd.target, AREA)
            on = in_rect(cmd.target, cat.box)
            on_body = on_body + DT if on else 0.0
            longest, total = max(longest, on_body), total + on * DT
        assert longest < 1.0 and total < 0.25 * 117


@pytest.mark.parametrize("others", [(), ((420.0, 230.0, 480.0, 270.0),)])
def test_does_not_approach_a_sitting_cat(others):
    """座っている猫や、もう 1 匹の猫には、レーザーから近づかない（回り込む）。"""
    cfg = PlayConfig(session_max_s=1000)
    for seed in range(5):
        b = PlayBehavior(cfg, AREA, (W, H), rng=random.Random(seed))
        cat = cat_at((320.0, 260.0), others=others)
        for i in range(int(90 / DT)):
            cmd = b.step(i * DT, cat)
            if cmd.laser_on:
                assert not in_keepout(cmd.target, cat, cfg.keepout_margin * 0.9)
                assert not any(in_rect(cmd.target, r) for r in others)


def test_does_not_leave_a_slow_cat_behind():
    """のんびり歩く猫から離れすぎず、緩急がある。"""
    cfg = PlayConfig(session_max_s=1000, start_delay_s=0.5)
    far = still = fast = n = 0
    for seed in range(4):
        rng = random.Random(seed)
        b = PlayBehavior(cfg, AREA, (W, H), rng=random.Random(seed))
        c, v, prev, walk = (320.0, 260.0), (0.0, 0.0), None, True
        for i in range(int(90 / DT)):
            cmd = b.step(i * DT, cat_at(c, v))
            if i % 50 == 0:
                walk = rng.random() < 0.5
            nc = move_towards(c, cmd.target, 1.0 * CAT * DT) if cmd.laser_on and walk else c
            v, c = ((nc[0] - c[0]) / DT, (nc[1] - c[1]) / DT), nc
            if i * DT > 2:
                n += 1
                far += dist(cmd.target, c) > 2.6 * CAT
                speed = dist(cmd.target, prev) / DT / CAT
                still += speed < 0.1
                fast += speed > 2.0
            prev = cmd.target
    assert far < 0.01 * n
    assert 0.15 * n < still < 0.6 * n and fast > 0.03 * n


def test_uses_variety_of_moves():
    log = simulate(PlayConfig(session_max_s=300, start_delay_s=0.5), 300, seed=1)
    moves = {cmd.move for _, _, cmd, _ in log if cmd.mode is Mode.PLAY}
    b = PlayBehavior(PlayConfig(), AREA, (W, H), rng=random.Random(1))
    moves |= {b.step(i * DT, cat_at((320.0, 260.0))).move for i in range(3000)}  # 座ったままの猫
    assert {Move.LEAD, Move.LURE, Move.DART, Move.FREEZE, Move.ESCAPE} <= moves


def test_waits_start_delay():
    b = PlayBehavior(PlayConfig(start_delay_s=1.5), AREA, (W, H), rng=random.Random(0))
    assert b.step(0.0, cat_at((300, 300), visible_for=1.0)).mode is Mode.IDLE
    assert b.step(0.1, cat_at((300, 300), visible_for=1.6)).mode is Mode.PLAY


def test_session_limit_then_cooldown():
    cfg = PlayConfig(session_max_s=30, cooldown_s=60, start_delay_s=0.5)
    log = simulate(cfg, 120)
    start = next(t for t, _, cmd, _ in log if cmd.mode is Mode.PLAY)
    end = next(t for t, _, cmd, _ in log if cmd.mode is Mode.COOLDOWN)
    assert 29 <= end - start <= 31
    for t, _, cmd, _ in log:
        if end <= t < end + 59.9:
            assert cmd.mode is Mode.COOLDOWN and not cmd.laser_on
    assert any(cmd.mode is Mode.PLAY for t, _, cmd, _ in log if t > end + 61)


def test_finish_point_guides_then_cooldown():
    cfg = PlayConfig(session_max_s=20, start_delay_s=0.5)
    b = PlayBehavior(cfg, AREA, (W, H), finish_point=(500.0, 400.0), rng=random.Random(0))
    t, cmd = 0.0, None
    finish = []
    while t < 60:
        cmd = b.step(t, cat_at((150.0, 150.0)))
        if cmd.mode is Mode.FINISH and cmd.laser_on:
            finish.append(cmd.target)
        t += DT
    assert cmd.mode is Mode.COOLDOWN
    assert finish and dist(finish[-1], (500.0, 400.0)) < cfg.wiggle_amplitude * CAT * 1.5


def test_person_turns_laser_off():
    log = simulate(PlayConfig(start_delay_s=0.5), 60, person=lambda t: 20 < t < 40)
    for t, _, cmd, _ in log:
        if 20 < t < 40:
            assert not cmd.laser_on
    assert any(cmd.laser_on for t, _, cmd, _ in log if t > 41)


def test_person_does_not_matter_when_turned_off():
    log = simulate(PlayConfig(start_delay_s=0.5, person_safety=False), 60, person=lambda t: True)
    assert sum(cmd.laser_on for _, _, cmd, _ in log) > 0.6 * len(log)


@pytest.mark.parametrize("blocked", [{"person": True}, {"blocked": "映像が途切れたため消灯"}])
def test_servo_rests_while_blocked(blocked):
    """点けられない間は、サーボも止める。遊んだ時間にも数えず、戻ったら狙いを合わせてから点ける。"""
    b = PlayBehavior(PlayConfig(), AREA, (W, H), rng=random.Random(3))
    cat = cat_at((320.0, 260.0))
    for i in range(500):
        b.step(i * DT, cat)
    assert b.mode is Mode.PLAY
    played = b.played_s
    for i in range(500, 1500):
        cmd = b.step(i * DT, cat, **blocked)
        assert cmd.target is None and not cmd.laser_on and cmd.reason
    assert b.played_s == played and b.mode is Mode.PLAY
    aimed = lit = None
    for i in range(1500, 1800):
        cmd = b.step(i * DT, cat)
        if cmd.target is not None and aimed is None:
            aimed = i * DT
        if cmd.laser_on:
            lit = i * DT
            break
    assert aimed is not None and lit is not None and lit - aimed >= 0.65


@pytest.mark.parametrize("seed", range(6))
def test_servo_rests_while_the_cat_covers_everything(seed):
    """範囲が全部猫の体の下になったら、消してサーボも止める。どいたら、狙いを合わせてから点ける。"""
    rng = random.Random(seed)
    area = [(302, 247), (338, 247), (338, 273), (302, 273)]
    b = PlayBehavior(PlayConfig(session_max_s=1000), area, (W, H), rng=random.Random(seed))
    dark = longest = held = lit = 0.0
    last = None
    for i in range(int(120 / DT)):
        # 20 秒ごとに、猫が範囲の上に座る・範囲から離れる をくり返す
        near = int(i * DT / 20) % 2 == 0
        c = (320.0 + rng.uniform(-3, 3), 260.0) if near else (200.0, 260.0)
        cmd = b.step(i * DT, cat_at(c))
        dark = dark + DT if cmd.target is not None and not cmd.laser_on else 0.0
        longest = max(longest, dark)
        held += cmd.target is None
        lit += cmd.laser_on
        assert not (cmd.laser_on and last is None), "狙いを合わせずに点けた"
        last = cmd.target
    assert longest <= 2.0 + 0.7 + 2 * DT
    assert held * DT > 30 and lit * DT > 50


def test_inactive_hours_do_not_start():
    log = simulate(PlayConfig(start_delay_s=0.5), 30, active=lambda t: False)
    assert not any(cmd.laser_on for _, _, cmd, _ in log)


def test_cat_lost_stops():
    log = simulate(PlayConfig(start_delay_s=0.5), 40, present=lambda t: t < 20)
    for t, _, cmd, _ in log:
        if t >= 20:
            assert not cmd.laser_on and cmd.mode is Mode.IDLE


def test_lead_runs_ahead_of_running_cat():
    cfg = PlayConfig()
    b = PlayBehavior(cfg, AREA, (W, H), rng=random.Random(0))
    b.mode = Mode.PLAY
    b.dot = (260.0, 300.0)
    b.move, b.move_until = Move.LEAD, math.inf
    c = (150.0, 300.0)
    v = (2.0 * CAT, 0.0)
    t = 0.0
    for _ in range(100):
        cmd = b.step(t, cat_at(c, v))
        c = (c[0] + v[0] * DT, c[1])
        t += DT
    assert cmd.move is Move.LEAD and cmd.laser_on
    assert cmd.target[0] - c[0] > CAT  # 猫の前方（進行方向）にいる


def in_rect(p, r, m=0.0):
    return r[0] - m <= p[0] <= r[2] + m and r[1] - m <= p[1] <= r[3] + m


def test_never_lights_inside_no_go_zones():
    """禁止エリア（と、その周りの余白）には、遊んでいる間に一度も照射しない。猫が禁止エリアのすぐ横にいても。"""
    cfg = PlayConfig(session_max_s=120, start_delay_s=0.5)
    zones = [(200.0, 180.0, 330.0, 300.0), (420.0, 60.0, 600.0, 200.0)]
    margin = cfg.no_go_margin * W
    for seed in range(5):
        rng = random.Random(seed)
        b = PlayBehavior(cfg, AREA, (W, H), rng=random.Random(seed), no_go=zones)
        c, v, t, lit, prev = (360.0, 260.0), (0.0, 0.0), 0.0, 0, None
        while t < 120:
            cmd = b.step(t, cat_at(c, v))
            if cmd.laser_on:
                lit += 1
                assert not any(in_rect(cmd.target, z, margin) for z in zones), cmd
                assert point_in_polygon(cmd.target, AREA)
                if prev is not None:  # 点いたまま禁止エリアを飛び越えない（サーボが動く途中で横切らない）
                    for k in range(1, 10):
                        q = (prev[0] + (cmd.target[0] - prev[0]) * k / 10, prev[1] + (cmd.target[1] - prev[1]) * k / 10)
                        assert not any(in_rect(q, z) for z in zones), (prev, cmd.target)
            prev = cmd.target if cmd.laser_on else None
            nc = move_towards(c, cmd.target, 4.0 * CAT * DT) if cmd.laser_on and rng.random() > 0.002 else c
            v, c = ((nc[0] - c[0]) / DT, (nc[1] - c[1]) / DT), nc
            t += DT
        assert lit > 1000  # 禁止エリアがあってもちゃんと遊ぶ


def test_no_go_zones_change_while_playing():
    cfg = PlayConfig(start_delay_s=0.0)
    b = PlayBehavior(cfg, AREA, (W, H), rng=random.Random(1))
    cat = cat_at((320.0, 260.0))
    for i in range(200):
        b.step(i * DT, cat)
    whole = (0.0, 0.0, float(W), float(H))
    b.set_no_go_zones([whole])  # 画面全体を禁止にすると、すぐに消灯する
    for i in range(200, 400):
        cmd = b.step(i * DT, cat)
        assert not cmd.laser_on
    assert cmd.reason == "禁止エリアのため消灯"
    b.set_no_go_zones([])
    assert any(b.step(i * DT, cat).laser_on for i in range(400, 700))


def test_shorter_cooldown_applies_to_current_break():
    """休憩を短くしたら今の休憩も短くなり、長くしても今の休憩は延びない。"""
    cfg = PlayConfig(session_max_s=2, start_delay_s=0, cooldown_s=1800)
    b = PlayBehavior(cfg, AREA, (W, H), rng=random.Random(0))
    cat, t = cat_at((320.0, 260.0)), 0.0
    while b.mode is not Mode.COOLDOWN:
        t += DT
        b.step(t, cat)
        assert t < 60
    end = b.cooldown_until
    cfg.cooldown_s = 7200
    b.shorten_cooldown(t)
    assert b.cooldown_until == end
    cfg.cooldown_s = 600
    b.shorten_cooldown(t)
    assert b.cooldown_until == t + 600
    b.step(t + 599, cat)
    assert b.mode is Mode.COOLDOWN
    b.step(t + 601, cat)
    assert b.mode is not Mode.COOLDOWN

    fresh = PlayBehavior(cfg, AREA, (W, H))
    fresh.shorten_cooldown(100.0)  # 休憩中でなければ何も起きない
    fresh.step(100.0, None)
    assert fresh.mode is Mode.IDLE


def play_with_two_cats(seed, tell):
    """1 匹が光を追い、もう 1 匹が部屋を歩き回る。点灯中に、もう 1 匹のそばを照らした回数と、点灯した回数を返す。"""
    cfg = PlayConfig(session_max_s=60, start_delay_s=0.5)
    b, rng = PlayBehavior(cfg, AREA, (W, H), rng=random.Random(seed)), random.Random(seed + 100)
    c, q, goal, near, lit = (320.0, 260.0), (150.0, 150.0), (500.0, 400.0), 0, 0
    for k in range(3000):
        hw, hh = CAT / 2, CAT / 3
        box = (q[0] - hw, q[1] - hh, q[0] + hw, q[1] + hh)
        cmd = b.step(k * DT, cat_at(c, others=(box,) if tell else ()), False, True)
        if cmd.laser_on:
            lit += 1
            near += in_keepout(cmd.target, cat_at(q), cfg.keepout_margin)
            c = move_towards(c, cmd.target, 4.0 * CAT * DT)
        q = move_towards(q, goal, 1.5 * CAT * DT)
        if dist(q, goal) < 5:
            goal = (rng.uniform(80, 560), rng.uniform(100, 420))
    return near, lit


def test_keeps_away_from_the_other_cat():
    """もう 1 匹が光のほうへ歩いてきたら、すぐよける。"""
    told = [play_with_two_cats(seed, tell=True) for seed in range(5)]
    untold = [play_with_two_cats(seed, tell=False) for seed in range(5)]
    assert all(near < 0.01 * lit and lit > 2900 for near, lit in told), told
    assert sum(n for n, _ in told) < 0.2 * sum(n for n, _ in untold)


def test_aims_while_confirming_the_cat_and_lights_soon():
    """猫を確かめている間に消灯したまま向けておき、確かめ終わったらすぐ点ける。"""
    cfg = PlayConfig(start_delay_s=0.6, start_hits=4)
    b = PlayBehavior(cfg, AREA, (W, H), rng=random.Random(2))
    first_aim = lit = None
    for i in range(200):
        t = i * DT
        cat = cat_at((320.0, 260.0), visible_for=t)
        cat.hits = 1 + int(t / 0.04)
        cmd = b.step(t, cat)
        if t < cfg.start_delay_s - 1e-6:
            assert not cmd.laser_on
        if cmd.target is not None and first_aim is None:
            first_aim, aimed = t, cmd.target
        if cmd.laser_on:
            lit = t
            break
    assert first_aim < 0.1
    assert first_aim + 0.65 <= lit <= 0.95  # サーボが着くのを待ってから、すぐ
    assert dist(aimed, cmd.target) < CAT  # 確かめている間に向けた所から始める


def test_single_false_detection_does_not_move_servos():
    b = PlayBehavior(PlayConfig(), AREA, (W, H), rng=random.Random(0))
    cat = cat_at((320.0, 260.0), visible_for=0.0)
    cat.hits = 1
    for i in range(100):
        cmd = b.step(i * DT, cat)
        assert cmd.target is None and not cmd.laser_on


def test_few_hits_do_not_start_even_after_the_delay():
    b = PlayBehavior(PlayConfig(start_delay_s=0.6, start_hits=4), AREA, (W, H), rng=random.Random(0))
    cat = cat_at((320.0, 260.0), visible_for=5.0)
    cat.hits = 3
    assert not any(b.step(i * DT, cat).laser_on for i in range(100))


def test_does_not_aim_while_a_person_is_seen():
    b = PlayBehavior(PlayConfig(), AREA, (W, H), rng=random.Random(0))
    cat = cat_at((320.0, 260.0), visible_for=0.1)
    cat.hits = 3
    assert all(b.step(i * DT, cat, person=True).target is None for i in range(50))
