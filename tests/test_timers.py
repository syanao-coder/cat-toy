"""止める・始めるタイマーと間欠運転が、時刻どおりに働くか。"""

import datetime as dt
import json
import threading
import time
import urllib.error
import urllib.request

import pytest

from cattoy.app import StateStore, clock_text, timer_time
from cattoy import app, hardware
from test_app import FakeDetector, StopSim, free_port, sim  # noqa: F401

NOW = dt.datetime(2026, 12, 27, 20, 0)  # 日曜


def store(tmp_path, on=True):
    s = StateStore(tmp_path / "state.json")
    s.set_enabled(on)
    return s


def test_stop_then_start(tmp_path):
    s = store(tmp_path)
    s.set_timer("stop", 1000.0)
    s.set_timer("start", 2000.0)
    s.tick(999.9)
    assert s.enabled and s.stop_at == 1000.0
    s = StateStore(tmp_path / "state.json")  # 作り直しても残る
    s.tick(1000.0)
    assert not s.enabled and (s.stop_at, s.start_at) == (None, 2000.0)
    s.tick(2000.1)
    assert s.enabled and s.start_at is None
    assert StateStore(tmp_path / "state.json").enabled


def test_order_follows_the_current_state(tmp_path):
    s = store(tmp_path, on=False)
    with pytest.raises(ValueError, match="OFF です。先に「始める」"):
        s.set_timer("stop", 2000.0)
    s.set_timer("start", 1000.0)
    with pytest.raises(ValueError, match="より後"):
        s.set_timer("stop", 900.0)
    s.set_timer("stop", 2000.0)
    with pytest.raises(ValueError, match="より前"):
        s.set_timer("start", 2500.0)
    assert (s.start_at, s.stop_at) == (1000.0, 2000.0)  # 断ったときは、変えない
    s.set_timer("start", None)  # 始めるのをやめたら、その後の「止める」もいらない
    assert (s.start_at, s.stop_at) == (None, None)
    s.set_enabled(True)
    with pytest.raises(ValueError, match="ON です。先に「止める」"):
        s.set_timer("start", 2000.0)


def test_pressing_the_button_wins(tmp_path):
    s = store(tmp_path, on=False)
    s.set_timer("start", 1000.0)
    s.set_timer("stop", 2000.0)
    s.set_enabled(True)  # 早めに始めた: 「止める」は残す
    assert (s.start_at, s.stop_at) == (None, 2000.0)
    s.set_timer("start", 3000.0)
    s.toggle()  # 手で止めた（本体のボタンも同じ）: ひとりでに光り出さない
    assert (s.start_at, s.stop_at) == (None, None)


def test_late_after_downtime(tmp_path):
    """アプリが止まっていた間に時刻が過ぎたとき。止めるほうは必ず効かせ、始めるほうは大きく遅れたらやめる。"""
    s = store(tmp_path)
    s.set_timer("stop", 1000.0)
    s.set_timer("start", 2000.0)
    s.tick(2300.0)
    assert s.enabled
    s.set_timer("stop", 3000.0)
    s.set_timer("start", 4000.0)
    s.tick(9000.0)
    assert not s.enabled and (s.stop_at, s.start_at) == (None, None)
    s.set_timer("start", 10000.0)
    s.set_timer("stop", 20000.0)
    s.tick(15000.0)
    assert not s.enabled and s.stop_at is None


def test_broken_or_old_state_file(tmp_path):
    p = tmp_path / "state.json"
    p.write_text(json.dumps({"enabled": False, "play_log": {}}))  # 前の版の記録
    s = StateStore(p)
    s.tick(1e12)
    assert not s.enabled and (s.stop_at, s.start_at) == (None, None)


def test_timer_time():
    assert timer_time({"in_min": 30}, NOW) == dt.datetime(2026, 12, 27, 20, 30)
    assert timer_time({"at": "21:30"}, NOW) == dt.datetime(2026, 12, 27, 21, 30)
    assert timer_time({"at": "07:00"}, NOW) == dt.datetime(2026, 12, 28, 7, 0)
    assert timer_time({"at": "20:00"}, NOW) == dt.datetime(2026, 12, 28, 20, 0)
    for bad in ({}, {"in_min": 0}, {"in_min": 1441}, {"in_min": "nan"}, {"in_min": None}, {"at": "25:00"}, {"at": 7}):
        with pytest.raises(ValueError):
            timer_time(bad, NOW)
    assert clock_text(dt.datetime(2026, 12, 27, 21, 5), NOW) == "21:05"
    assert clock_text(dt.datetime(2026, 12, 28, 7, 0), NOW) == "明日 7:00"
    assert clock_text(dt.datetime(2026, 12, 30, 7, 0), NOW) == "水曜 7:00"


@pytest.mark.parametrize("always", [False, True])
def test_from_web(sim, monkeypatch, always):  # noqa: F811
    """間欠の休みと「止める」タイマーで本当に消え、次の番・ON でまた点く。どちらのモードでも同じ。"""
    cfg, rec = sim
    cfg.play.always_on, cfg.play.idle_lure = always, not always
    monkeypatch.setattr(FakeDetector, "detect", lambda self, frame: [])
    monkeypatch.setattr(app, "make_laser", lambda c, *a: hardware.MockLaser(c))
    port = free_port()
    rec["seconds"] = 11.0
    th = threading.Thread(target=lambda: pytest.raises(StopSim, app.run, cfg, port), daemon=True)
    th.start()

    def call(path, body=None):
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode() if body is not None else None)
        return json.loads(urllib.request.urlopen(req, timeout=1).read())

    def wait(cond, timeout=4.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                st = call("/api/status")
                if cond(st):
                    return st
            except OSError:
                pass
            time.sleep(0.05)
        raise AssertionError("時間切れ")

    st = wait(lambda s: s["laser"])
    assert st["interval"]["moving"] is None and st["timer"] == {"stop": None, "start": None} and st["schedule"] == []

    cfg.play.interval_on_s, cfg.play.interval_off_s, cfg.play.interval = 1.5, 1.0, True  # 短くして確かめる（画面からは 1 分から）
    assert wait(lambda s: s["interval"]["moving"])["laser"]
    st = wait(lambda s: s["interval"]["moving"] is False)
    assert st["label"].startswith("間欠運転の休み（あと ")
    wait(lambda s: not s["laser"] and s["interval"]["moving"] is False)
    st = wait(lambda s: s["laser"])
    assert st["interval"]["moving"] is True
    r = call("/api/play-settings", {"interval": False, "interval_on_s": 600, "interval_off_s": 1200})
    assert (r["interval"], r["interval_on_s"], r["interval_off_s"]) == (False, 600.0, 1200.0)

    r = call("/api/timer", {"kind": "stop", "in_min": 30})
    assert 1790 < r["timer"]["stop"]["left_s"] <= 1800
    r = call("/api/timer", {"kind": "start", "in_min": 60})
    assert r["timer"]["start"] and "lit_from" not in r["timer"]["start"]
    for bad in ({"kind": "stop", "in_min": 90}, {"kind": "stop"}, {"kind": "x", "in_min": 5}, {"in_min": 5}):
        with pytest.raises(urllib.error.HTTPError) as e:
            call("/api/timer", bad)
        assert e.value.code == 400
    assert call("/api/timer", {"kind": "stop", "cancel": True})["timer"] == {"stop": None, "start": None}

    wait(lambda s: s["laser"])
    call("/api/timer", {"kind": "stop", "in_min": 1})
    real = time.time
    monkeypatch.setattr(app.time, "time", lambda: real() + 61)  # 1 分たったことにする
    st = wait(lambda s: not s["enabled"])
    assert st["timer"]["stop"] is None
    wait(lambda s: not s["laser"] and s["label"] == "停止中")
    th.join(timeout=12.0)


@pytest.mark.parametrize("always", [False, True])
def test_night_stops_can_be_released(sim, monkeypatch, always):  # noqa: F811
    """時間帯の外と暗すぎる部屋では消える。操作画面で解除するとすぐ点き、戻すとまた消える。"""
    cfg, rec = sim
    day = dt.datetime.now()
    cfg.play.active_hours = f"{day + dt.timedelta(hours=3):%H:%M}-{day + dt.timedelta(hours=4):%H:%M}"  # 今は時間帯の外
    cfg.play.always_on, cfg.play.idle_lure = always, not always
    monkeypatch.setattr(app, "too_dark", lambda *a: True)
    monkeypatch.setattr(FakeDetector, "detect", lambda self, frame: [])
    monkeypatch.setattr(app, "make_laser", lambda c, *a: hardware.MockLaser(c))
    port = free_port()
    rec["seconds"] = 11.0
    th = threading.Thread(target=lambda: pytest.raises(StopSim, app.run, cfg, port), daemon=True)
    th.start()

    def call(path, body=None):
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode() if body is not None else None)
        return json.loads(urllib.request.urlopen(req, timeout=1).read())

    def wait(cond, timeout=4.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                st = call("/api/status")
                if cond(st):
                    return st
            except OSError:
                pass
            time.sleep(0.05)
        raise AssertionError("時間切れ")

    def stays_dark(seconds=1.2):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            assert not call("/api/status")["laser"]
            time.sleep(0.03)

    st = wait(lambda s: s["label"].startswith("動作時間外"))
    assert st["hours_on"] and st["dark_safety"] and not st["in_active_hours"]
    stays_dark()
    r = call("/api/play-settings", {"hours_on": False})
    assert r["hours_on"] is False and r["active_hours"] == cfg.play.active_hours != ""  # 決めた時間帯は残る
    if not always:  # 光りっぱなしは、もともと暗さでは消えない
        wait(lambda s: s["label"] == "暗すぎて見えません")
        stays_dark()
        assert call("/api/dark-safety", {"on": False}) == {"ok": True, "dark_safety": False}
    st = wait(lambda s: s["laser"])
    assert st["too_dark"] and st["in_active_hours"] and st["schedule"]
    assert st["label"] == ("光りっぱなしで動いています" if always else "光って猫を誘っています")
    if not always:
        call("/api/dark-safety", {"on": True})
        wait(lambda s: not s["laser"] and s["label"] == "暗すぎて見えません")
        call("/api/dark-safety", {"on": False})
        wait(lambda s: s["laser"])
    for path, bad in (("/api/dark-safety", {}), ("/api/dark-safety", {"on": 1}), ("/api/play-settings", {"hours_on": "no"})):
        with pytest.raises(urllib.error.HTTPError) as e:
            call(path, bad)
        assert e.value.code == 400
    call("/api/play-settings", {"hours_on": True})
    wait(lambda s: not s["laser"] and s["label"].startswith("動作時間外"))
    th.join(timeout=12.0)
