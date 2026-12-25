"""カメラと検出器を差し替えて、本体ループ（app.run）を通しで動かすスモークテスト。"""

import json
import socket
import threading
import time
import urllib.error
import urllib.request

import numpy as np
import pytest

from cattoy import app, hardware
from cattoy.config import Config
from cattoy.tracker import Detection


class StopSim(Exception):
    pass


class FakeCamera(hardware.Camera):
    def __init__(self, seconds):
        self.size = (640, 480)
        self.t0 = time.monotonic()
        self.seconds = seconds
        self.streaming_calls = []

    def set_streaming(self, on):
        self.streaming_calls.append(on)

    def read(self):
        time.sleep(0.05)
        if time.monotonic() - self.t0 > self.seconds:
            raise StopSim
        return np.zeros((480, 640, 3), np.uint8)


class FakeDetector:
    """cat_after 秒後から、画面を左右に歩く猫を 1 匹返す。"""

    provider = "CPU"
    calls = 0

    def __init__(self, *a, cat_after=0.0, **kw):
        self.t0 = time.monotonic()
        self.cat_after = cat_after
        FakeDetector.calls = 0

    def detect(self, frame):
        FakeDetector.calls += 1
        el = time.monotonic() - self.t0
        if el < self.cat_after:
            return []
        x = 200 + 40 * el
        return [Detection("cat", 0.9, (x - 30, 220, x + 30, 260))]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def sim(monkeypatch, tmp_path):
    cfg = Config(base_dir=tmp_path)
    cfg.servo.backend = "mock"
    cfg.laser.backend = "mock"
    cfg.play.active_hours = ""
    cfg.play.start_delay_s = 0.2
    cfg.runtime.web_port = 0
    cfg.calibration.path = "/nonexistent/calibration.json"  # mock なので仮の対応付けになる

    rec = {"laser": [], "pantilts": [], "camera": None}
    orig_set = hardware.MockLaser.set

    def record_set(self, on):
        orig_set(self, on)
        rec["laser"].append(self.is_on)

    def make_pantilt(c, *a):
        pt = hardware.MockPanTilt(c)
        rec["pantilts"].append(pt)
        return pt

    def make_camera(c, *a):
        rec["camera"] = FakeCamera(rec.get("seconds", 3.0))
        return rec["camera"]

    monkeypatch.setattr(hardware.MockLaser, "set", record_set)
    monkeypatch.setattr(app, "make_camera", make_camera)
    monkeypatch.setattr(app, "make_pantilt", make_pantilt)
    monkeypatch.setattr("cattoy.detector.YoloOnnxDetector", FakeDetector)
    return cfg, rec


def test_run_loop_with_mocks(sim):
    cfg, rec = sim
    with pytest.raises(StopSim):
        app.run(cfg)
    assert any(rec["laser"]), "猫がいるのにレーザーが点灯しなかった"
    assert rec["laser"][-1] is False, "終了時にレーザーが消えていない"
    pt = rec["pantilts"][0]
    assert (pt.pan, pt.tilt) != (cfg.servo.pan_home, cfg.servo.tilt_home)
    log = json.loads((cfg.base_dir / "state.json").read_text())
    assert sum(log["play_log"].values()) > 1.0  # 遊んだ時間が記録されている


def test_off_never_lights_and_skips_detection(sim):
    cfg, rec = sim
    (cfg.base_dir / "state.json").write_text(json.dumps({"enabled": False}))
    rec["seconds"] = 1.5
    th = threading.Thread(target=lambda: pytest.raises(StopSim, app.run, cfg), daemon=True)
    th.start()
    th.join(timeout=3.0)
    assert not any(rec["laser"])
    assert FakeDetector.calls == 0
    assert rec["camera"].streaming_calls and rec["camera"].streaming_calls[-1] is False


def test_standby_detects_slowly_until_cat_appears(sim, monkeypatch):
    cfg, rec = sim
    cfg.runtime.standby_interval_s = 0.5
    monkeypatch.setattr("cattoy.detector.YoloOnnxDetector", lambda *a, **k: FakeDetector(cat_after=1.6))
    rec["seconds"] = 1.5
    with pytest.raises(StopSim):
        app.run(cfg)
    assert FakeDetector.calls <= 4  # 1.5 秒間、0.5 秒ごと（連続なら 20 回以上）
    assert rec["camera"].streaming_calls[0] is False


def test_motion_wakes_detection_between_checks(sim, monkeypatch):
    """待機中でも、映像に動く物が現れたら、次の確認の時刻を待たずに認識する。"""
    cfg, rec = sim
    cfg.runtime.standby_interval_s = 60.0
    cfg.runtime.standby_check_s = 0.1
    calls = []

    class Det(FakeDetector):
        def detect(self, frame):
            calls.append(time.monotonic())
            return []

    class Cam(FakeCamera):
        def read(self):
            img = super().read()
            if time.monotonic() - self.t0 > 1.0:
                x = 100 + int(200 * (time.monotonic() - self.t0 - 1.0))
                img[200:260, x : x + 60] = 120
            return img

    monkeypatch.setattr("cattoy.detector.YoloOnnxDetector", Det)
    cam = Cam(1.6)
    monkeypatch.setattr(app, "make_camera", lambda *a: cam)
    with pytest.raises(StopSim):
        app.run(cfg)
    assert len([t for t in calls if t < cam.t0 + 1.0]) == 1  # 初めの 1 回だけ
    assert min(t for t in calls if t > cam.t0 + 1.0) < cam.t0 + 1.35


@pytest.mark.parametrize(
    ("cam", "dark"),
    [
        ({"gain": 31, "night": 1, "level": 19, "gain_max": 32, "night_max": 1}, True),  # 明かりのない部屋での実測
        ({"gain": 31, "night": 0, "level": 19, "gain_max": 32, "night_max": 1}, False),  # まだ露光を延ばせる
        ({"gain": 31, "night": 1, "level": 45, "gain_max": 32, "night_max": 1}, False),
        ({"gain": 8, "night": 0, "level": 20, "gain_max": 32, "night_max": 1}, False),
        (None, False),  # 0.5.x までは分からない
    ],
)
def test_too_dark(cam, dark):
    assert app.too_dark({"online": True, **({"cam": cam} if cam else {})}, Config().camera.min_level) is dark


def test_too_dark_never_lights(sim, monkeypatch):
    """暗すぎて人も猫も見分けられないときは、検出の結果にかかわらず点けない。"""
    cfg, rec = sim
    monkeypatch.setattr(app, "too_dark", lambda *a: True)
    rec["seconds"] = 1.5
    with pytest.raises(StopSim):
        app.run(cfg)
    assert not any(rec["laser"])
    assert FakeDetector.calls == 0


def test_web_api_toggles(sim):
    cfg, rec = sim
    port = free_port()
    rec["seconds"] = 4.0
    th = threading.Thread(target=lambda: pytest.raises(StopSim, app.run, cfg, port), daemon=True)
    th.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            st = json.loads(urllib.request.urlopen(base + "/api/status", timeout=1).read())
            break
        except OSError:
            time.sleep(0.1)
    assert st["enabled"] is True and st["detector"] == "CPU"
    page = urllib.request.urlopen(base + "/", timeout=1).read().decode()
    assert "ねこレーザー" in page
    req = urllib.request.Request(base + "/api/enabled", data=b'{"enabled": false}', headers={"Content-Type": "application/json"})
    st = json.loads(urllib.request.urlopen(req, timeout=1).read())
    assert st["enabled"] is False and st["label"] == "停止中"
    n = len(rec["laser"])
    time.sleep(0.5)
    assert not any(rec["laser"][n:])  # OFF にした後は点灯しない
    th.join(timeout=6.0)
    assert json.loads((cfg.base_dir / "state.json").read_text())["enabled"] is False


def test_web_api_saves_no_go_zones(sim):
    cfg, rec = sim
    port = free_port()
    rec["seconds"] = 4.0
    th = threading.Thread(target=lambda: pytest.raises(StopSim, app.run, cfg, port), daemon=True)
    th.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            st = json.loads(urllib.request.urlopen(base + "/api/status", timeout=1).read())
            break
        except OSError:
            time.sleep(0.1)
    assert st["no_go_zones"] == []

    def post(zones):
        body = json.dumps({"zones": zones}).encode()
        req = urllib.request.Request(base + "/api/no-go-zones", data=body, headers={"Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req, timeout=1).read())

    assert post([[0.7, 0.1, 0.4, 0.3]])["zones"] == [[0.4, 0.1, 0.7, 0.3]]
    st = json.loads(urllib.request.urlopen(base + "/api/status", timeout=1).read())
    assert st["no_go_zones"] == [[0.4, 0.1, 0.7, 0.3]]
    saved = json.loads((cfg.base_dir / "settings.json").read_text())
    assert saved["play"]["no_go_zones"] == [[0.4, 0.1, 0.7, 0.3]]
    with pytest.raises(urllib.error.HTTPError) as e:
        post([[0, 0, 3, 3]])
    assert e.value.code == 400
    th.join(timeout=6.0)


def test_laser_goes_off_when_video_stalls(sim, monkeypatch):
    """遊んでいる最中に映像が途切れたら、猫を見失ったと判断する前でも消灯する。"""
    cfg, rec = sim
    cfg.play.lost_timeout_s = 30.0  # 追跡はずっと続いているとみなす
    monkeypatch.setattr(app, "VIDEO_STALE_S", 0.4)
    stalled_at = []

    class RecordingLaser(hardware.MockLaser):  # ほかのテストのアプリがまだ動いていても混ざらないよう、専用に記録する
        log = []

        def set(self, on):
            super().set(on)
            self.log.append((time.monotonic(), self.is_on))

    monkeypatch.setattr(app, "make_laser", lambda c, *a: RecordingLaser(c))

    class StallingCamera(FakeCamera):
        def read(self):
            if time.monotonic() - self.t0 > 2.0:
                stalled_at.append(time.monotonic())
                time.sleep(1.5)
                raise StopSim
            return super().read()

    monkeypatch.setattr(app, "make_camera", lambda *a: StallingCamera(99))
    with pytest.raises(StopSim):
        app.run(cfg)
    log, t = RecordingLaser.log, stalled_at[0]
    assert any(on for at, on in log if at < t), "途切れる前に点灯していない（確かめになっていない）"
    after = [on for at, on in log if at > t + 0.5]
    assert len(after) > 20 and not any(after), "映像が途切れても点灯し続けた"


def test_local_camera_failure_still_stops(sim, monkeypatch):
    """つないであるカメラの故障は、今までどおり止まって再起動に任せる。"""
    cfg, rec = sim

    class Broken(FakeCamera):
        def read(self):
            raise RuntimeError("カメラから画像を取得できません")

    monkeypatch.setattr(app, "make_camera", lambda *a: Broken(99))
    with pytest.raises(RuntimeError, match="カメラから"):
        app.run(cfg)


def test_person_watch():
    """一瞬の見間違いは短く、続けて見つけた人は、見失っても長めに「いる」とみなす。"""
    w = app.PersonWatch()
    assert not w.present(0.0)
    for t in (100.0, 100.2, 100.4):  # 隣り合うコマだけの見間違い（毛布など）
        w.seen(t)
    assert w.present(101.8) and not w.present(102.0)
    w.seen(140.0)  # 40 秒後にまた一瞬
    assert not w.present(141.6)

    w.seen(200.0)
    w.seen(206.0)  # 部屋にいる人の検出が 6 秒途切れた
    assert w.present(215.9) and not w.present(216.1)
    w.seen(214.0)
    assert w.present(223.9)


def test_laser_stays_off_while_person_detection_flickers(sim, monkeypatch):
    cfg, rec = sim
    detect, lit_at = FakeDetector.detect, []

    def flicker(self, frame):
        out = detect(self, frame)
        el = time.monotonic() - self.t0
        if el < 0.3 or 1.4 < el < 1.7 or 4.2 < el < 4.5:  # いるはずの人が、2 秒以上も見えなくなる
            out = [*out, Detection("person", 0.5, (400, 100, 500, 400))]
        elif 1.7 < el and rec["laser"] and rec["laser"][-1]:
            lit_at.append(round(el, 1))
        return out

    monkeypatch.setattr(FakeDetector, "detect", flicker)
    rec["seconds"] = 6.0
    with pytest.raises(StopSim):
        app.run(cfg)
    assert not lit_at
