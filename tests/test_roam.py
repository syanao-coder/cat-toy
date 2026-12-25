"""光りっぱなしのモード: 点けたまま動き続け、遊ぶ範囲の外と禁止エリアは照らさないか。"""

import json
import random
import threading
import time
import urllib.error
import urllib.request

import pytest

from cattoy import app, hardware
from cattoy.config import LaserConfig, load_full_config
from cattoy.geometry import dist, point_in_polygon, point_in_rect
from cattoy.roam import START_DARK_S, Roamer
from cattoy.tracker import Detection
from test_app import FakeDetector, StopSim, free_port, sim  # noqa: F401

DT = 0.02
BOX = [(100, 80), (560, 80), (560, 420), (100, 420)]
HOOK = [(80, 80), (560, 80), (560, 420), (380, 420), (380, 220), (260, 220), (260, 420), (80, 420)]  # へこみのある形
THIN = [(100, 200), (500, 240), (500, 252), (100, 212)]
ZONES = [(200, 150, 300, 300), (380, 60, 420, 330)]


def run(roamer, seconds, area, zones, t0=0.0):
    return [(t0 + k * DT, roamer.step(t0 + k * DT, area, zones)) for k in range(int(seconds / DT))]


@pytest.mark.parametrize("area,zones", [(BOX, []), (BOX, ZONES), (HOOK, [(300, 60, 340, 120)]), (THIN, [])])
@pytest.mark.parametrize("seed", range(3))
def test_always_lit_and_moving_inside(area, zones, seed):
    log = run(Roamer((640, 480), random.Random(seed)), 120, area, zones)
    assert not any(c.laser_on for t, c in log if t < START_DARK_S)
    lit = [c.target for t, c in log if t >= START_DARK_S + DT]
    assert all(c.laser_on for t, c in log if t >= START_DARK_S + DT)  # 一度も消えない
    for a, b in zip(lit, lit[1:]):
        assert dist(a, b) <= 0.75 * 640 * DT + 1e-6, "飛んだ"
        for k in range(1, 5):  # 刻みの途中も
            p = (a[0] + (b[0] - a[0]) * k / 4, a[1] + (b[1] - a[1]) * k / 4)
            assert not any(point_in_rect(p, (z[0] + 1, z[1] + 1, z[2] - 1, z[3] - 1)) for z in zones)
        assert point_in_polygon(b, area)
    # どの 0.2 秒をとっても動いている（折り返しの瞬間だけは、となりの刻みと近くなる）
    assert all(max(dist(lit[i], q) for q in lit[i + 1 : i + 11]) > 3 for i in range(0, len(lit) - 11, 3))
    # 1 か所にとどまらず、広く動く
    xs = [p[0] for p in lit]
    assert max(xs) - min(xs) > 0.7 * (area[1][0] - area[0][0]) or zones


def test_goes_dark_only_to_leave_a_new_no_go_zone():
    r = Roamer((640, 480), random.Random(1))
    log = run(r, 5, BOX, [])
    t, x, y = log[-1][0] + DT, *r.dot
    zone = [(x - 40, y - 40, x + 40, y + 40)]  # 今いる所を禁止エリアにする
    after = run(r, 5, BOX, zone, t0=t)
    assert not any(c.laser_on for s, c in after if s < t + START_DARK_S)
    assert all(c.laser_on for s, c in after if s > t + START_DARK_S + DT)
    assert not any(point_in_rect(c.target, zone[0]) for _, c in after)

    far = [(100, 80, 101, 81)]  # 今いる所に関係なければ、消えない
    assert all(c.laser_on for _, c in run(r, 2, BOX, far, t0=after[-1][0] + DT)) or point_in_rect(r.dot, far[0])


def test_nowhere_to_go_stays_dark():
    r = Roamer((640, 480), random.Random(0))
    assert all(not c.laser_on and c.target is None for _, c in run(r, 2, BOX, [(0, 0, 640, 480)]))


def test_starts_dark_again_after_a_pause():
    r = Roamer((640, 480), random.Random(0))
    run(r, 3, BOX, [])
    r.stop()
    log = run(r, 2, BOX, [], t0=100.0)
    assert not log[0][1].laser_on and log[-1][1].laser_on


def test_no_time_limit_only_while_always_on(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(hardware.time, "monotonic", lambda: clock[0])
    laser = hardware.MockLaser(LaserConfig(max_on_s=10))
    laser.limited = False
    for clock[0] in range(0, 100):
        laser.set(True)
        assert laser.is_on
    laser.limited = True  # 猫に合わせるモードへ戻しても、すぐには消えず、上限はそこから数える
    for clock[0] in range(100, 109):
        laser.set(True)
        assert laser.is_on
    clock[0] = 120
    laser.set(True)
    assert not laser.is_on


def test_switch_from_web(sim, monkeypatch):  # noqa: F811
    """人が写っていて猫がいなくても点き続け、戻すとすぐ消える。設定は再起動しても残る。"""
    cfg, rec = sim
    monkeypatch.setattr(FakeDetector, "detect", lambda self, frame: [Detection("person", 0.9, (0, 0, 640, 480))])
    lit: list[bool] = []  # このテストのアプリのレーザーだけを記録する（前のテストのアプリがまだ動いていることがある）

    class Laser(hardware.MockLaser):
        def set(self, on):
            super().set(on)
            lit.append(self.is_on)

    monkeypatch.setattr(app, "make_laser", lambda c, *a: Laser(c))
    port = free_port()
    rec["seconds"] = 7.0
    th = threading.Thread(target=lambda: pytest.raises(StopSim, app.run, cfg, port), daemon=True)
    th.start()
    base = f"http://127.0.0.1:{port}"

    def status():
        return json.loads(urllib.request.urlopen(base + "/api/status", timeout=1).read())

    def post(on):
        req = urllib.request.Request(base + "/api/always-on", data=json.dumps({"on": on}).encode())
        return json.loads(urllib.request.urlopen(req, timeout=1).read())

    for _ in range(50):
        try:
            st = status()
            break
        except OSError:
            time.sleep(0.1)
    assert st["always_on"] is False
    assert post(True) == {"ok": True, "always_on": True}
    time.sleep(1.2)
    start = len(lit)
    time.sleep(1.5)
    st = status()
    assert st["label"] == "光りっぱなしで動いています" and st["laser"] and st["vision"] == "off"
    got = lit[start:]
    assert len(got) > 40 and all(got)
    with pytest.raises(urllib.error.HTTPError) as e:
        post("yes")
    assert e.value.code == 400
    assert load_full_config(cfg.base_dir / "config.toml", environ={}).play.always_on is True
    post(False)
    time.sleep(0.3)
    st = status()
    assert not st["laser"] and st["label"] != "光りっぱなしで動いています"
    th.join(timeout=8.0)
