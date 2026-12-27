"""SSH を使わず、操作画面だけで初期設定（可動範囲の調整 → 保存 → 位置合わせ）を終えられることを確かめる。"""

import json
import socket
import threading
import time
import types
import urllib.error
import urllib.request

import pytest

from cattoy import app, calibrate, hardware
from cattoy.config import Config, load_full_config
from test_calibrate_routine import VirtualRoom


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class NoCat:
    provider = "CPU"

    def __init__(self, *a, **k):
        pass

    def detect(self, frame):
        return []


@pytest.fixture
def running(monkeypatch, tmp_path):
    cfg = Config(base_dir=tmp_path)
    cfg.play.active_hours = ""
    laser = hardware.MockLaser(cfg.laser)
    pantilt = hardware.MockPanTilt(cfg.servo)  # 実機（esp32）の設定のまま、機器だけ差し替える
    monkeypatch.setattr(app, "make_laser", lambda *a: laser)
    monkeypatch.setattr(app, "make_pantilt", lambda *a: pantilt)
    monkeypatch.setattr(app, "make_camera", lambda *a: VirtualRoom(laser, pantilt))
    monkeypatch.setattr("cattoy.detector.YoloOnnxDetector", NoCat)
    monkeypatch.setattr(calibrate, "time", types.SimpleNamespace(sleep=lambda s: None, monotonic=time.monotonic))
    port = free_port()
    stop = threading.Event()
    th = threading.Thread(target=app.run, args=(cfg, port, stop), daemon=True)
    th.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            urllib.request.urlopen(base + "/api/status", timeout=1)
            break
        except OSError:
            time.sleep(0.1)
    yield cfg, base, laser, pantilt
    stop.set()
    th.join(timeout=5)
    assert not th.is_alive()
    assert not laser.is_on


def get(base, path):
    return json.loads(urllib.request.urlopen(base + path, timeout=2).read())


def post(base, path, body=None):
    req = urllib.request.Request(base + path, data=json.dumps(body or {}).encode(), headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=5).read())


def test_first_setup_from_web(running, tmp_path):
    cfg, base, laser, pantilt = running

    st = get(base, "/api/status")
    assert st["needs_calibration"] is True and st["label"] == "位置合わせが必要です"
    assert not laser.is_on

    # ① 可動範囲: 保存済みの範囲の外にも動かせる（範囲を広げるため）
    post(base, "/api/aim", {"pan": 20, "tilt": 50, "laser": True})
    assert (pantilt.pan, pantilt.tilt) == (20, 50) and laser.is_on
    assert get(base, "/api/status")["label"] == "可動範囲の調整中"
    post(base, "/api/aim/stop")
    assert not laser.is_on

    with pytest.raises(urllib.error.HTTPError) as e:
        post(base, "/api/servo-limits", {"pan_min": 120, "pan_max": 60})
    assert e.value.code == 400
    post(base, "/api/servo-limits", {"pan_min": 55, "pan_max": 125, "tilt_min": 32, "tilt_max": 75})
    saved = json.loads((tmp_path / "settings.json").read_text())
    assert saved["servo"]["pan_min"] == 55 and saved["servo"]["tilt_max"] == 75
    assert load_full_config(tmp_path / "config.toml", environ={}).servo.pan_max == 125  # 再起動しても残る

    # ② 位置合わせ
    post(base, "/api/calibrate")
    for _ in range(600):  # PC が混んでいると時間がかかる
        st = get(base, "/api/status")
        if st["maintenance"]["mode"] is None and st["maintenance"]["result"]:
            break
        time.sleep(0.1)
    assert st["maintenance"]["result"]["ok"], st["maintenance"]["result"]
    assert st["needs_calibration"] is False and st["calibration"]["points"] > 60
    assert st["label"] == "猫を待っています"
    assert (tmp_path / "calibration.json").exists()
    assert urllib.request.urlopen(base + "/calibration.jpg", timeout=2).headers["Content-Type"] == "image/jpeg"


def test_calibration_failure_keeps_running(running, monkeypatch):
    cfg, base, laser, pantilt = running
    cfg.servo.pan_min, cfg.servo.pan_max = 0, 5  # 映らない方向だけを測らせる
    cfg.servo.tilt_min, cfg.servo.tilt_max = 0, 5
    post(base, "/api/calibrate")
    for _ in range(600):  # PC が混んでいると時間がかかる
        st = get(base, "/api/status")
        if st["maintenance"]["mode"] is None and st["maintenance"]["result"]:
            break
        time.sleep(0.1)
    assert st["maintenance"]["result"]["ok"] is False
    assert st["needs_calibration"] is True  # 失敗してもアプリは動き続ける


class Esp32WithoutCamera:
    """通信はできるがカメラが動いていない ESP32 と、その映像を待つカメラ。"""

    size = (640, 480)

    def __init__(self, room, **status):
        self.room = room
        self.st = status
        self.reads = 0

    def status(self):
        return self.st

    def set_streaming(self, on):
        pass

    def read_with_time(self):
        self.reads += 1
        if self.st is None or self.st.get("camera", 1) == 0 or self.st.get("broken"):
            raise RuntimeError("ESP32 から映像が届きません")
        return self.room.read(), time.monotonic()

    def close(self):
        pass


def start_with(monkeypatch, tmp_path, **status):
    """操作画面のライブ映像を開いた状態で動かす（映像を取りに行かせるため）。"""
    cfg = Config(base_dir=tmp_path)
    laser, pantilt = hardware.MockLaser(cfg.laser), hardware.MockPanTilt(cfg.servo)
    esp = Esp32WithoutCamera(VirtualRoom(laser, pantilt), **status)
    pantilt.link = esp
    monkeypatch.setattr(app, "make_laser", lambda *a: laser)
    monkeypatch.setattr(app, "make_pantilt", lambda *a: pantilt)
    monkeypatch.setattr(app, "make_camera", lambda *a: esp)
    monkeypatch.setattr("cattoy.detector.YoloOnnxDetector", NoCat)
    monkeypatch.setattr("cattoy.preview.PreviewServer.has_viewers", lambda self: True)
    port, stop, errors = free_port(), threading.Event(), []

    def run():
        try:
            app.run(cfg, port, stop)
        except RuntimeError as e:
            errors.append(e)

    th = threading.Thread(target=run, daemon=True)
    th.start()
    return esp, f"http://127.0.0.1:{port}", th, stop, errors


def test_keeps_running_while_esp32_camera_is_down(monkeypatch, tmp_path):
    """カメラが動かなくても操作画面は落ちない（ここからファームウェアを書き換えて直せるように）。"""
    esp, base, th, stop, errors = start_with(monkeypatch, tmp_path, fw="0.4.0", camera=0)
    try:
        time.sleep(2.5)  # 状態の取得（1 秒ごと）が 2 回以上まわる
        assert th.is_alive() and not errors
        assert get(base, "/api/status")["esp32"]["camera"] == 0
        reads = esp.reads
        assert reads >= 1  # 最初は状態を聞く前に取りに行く（この失敗で落ちないこと）

        esp.st = None  # ESP32 が再起動している間（つながらない）も落ちない
        time.sleep(1.5)
        assert th.is_alive() and not errors
        assert get(base, "/api/status")["esp32"]["online"] is False
        assert esp.reads == reads  # 動いていないと分かったら、取りに行かない

        esp.st = {"fw": "0.4.0", "camera": 1}  # ケーブルを直したら、映像の取得に戻る
        time.sleep(2.0)
        assert th.is_alive() and not errors and esp.reads > reads
    finally:
        stop.set()
        th.join(timeout=5)
    assert not th.is_alive() and not errors


def wait_for(cond, timeout=6.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


@pytest.mark.parametrize("status", [{"fw": "0.3.0", "broken": True}, {"fw": "0.4.0", "camera": 1, "broken": True}])
def test_waits_and_recovers_when_video_is_lost(monkeypatch, tmp_path, status):
    """映像が来なくてもアプリは止まらず、戻ってきたら続ける（操作画面から原因を見て直せるように）。"""
    monkeypatch.setattr(app, "VIDEO_RETRY_S", 0.1)
    esp, base, th, stop, errors = start_with(monkeypatch, tmp_path, **status)
    try:
        assert wait_for(lambda: esp.reads >= 3)  # 試し続けている
        assert th.is_alive() and not errors
        assert get(base, "/api/status")["video_lost"] is True
        with monkeypatch.context() as m:  # 映像を取りに行くのをやめたら、「届かない」の表示も消える
            m.setattr("cattoy.preview.PreviewServer.has_viewers", lambda self: False)
            assert wait_for(lambda: get(base, "/api/status")["video_lost"] is False)
        assert wait_for(lambda: get(base, "/api/status")["video_lost"] is True)
        esp.st = {k: v for k, v in status.items() if k != "broken"}
        assert wait_for(lambda: get(base, "/api/status")["video_lost"] is False)
    finally:
        stop.set()
        th.join(timeout=5)
    assert not th.is_alive() and not errors


def test_records_esp32_reboots(monkeypatch, tmp_path):
    """ひとりでに再起動したら、理由と、サーボが動いていたかを操作画面に出す。"""
    esp, base, th, stop, errors = start_with(monkeypatch, tmp_path, fw="0.5.0", camera=1, boots=7, uptime_s=500, reset="poweron")
    try:
        time.sleep(1.3)
        assert get(base, "/api/status")["esp32_reboots"] == []  # 動き始めたときに読んだ分は数えない
        esp.st = {"fw": "0.5.0", "camera": 1, "boots": 8, "uptime_s": 900, "reset": "brownout", "last": {"known": 1, "moving": 1}}
        assert wait_for(lambda: get(base, "/api/status")["esp32_reboots"])
        (r,) = get(base, "/api/status")["esp32_reboots"]
        assert (r["reset"], r["moving"]) == ("brownout", True)
        time.sleep(1.3)
        assert len(get(base, "/api/status")["esp32_reboots"]) == 1  # 同じ再起動を 2 回数えない
    finally:
        stop.set()
        th.join(timeout=5)


def test_rebooted_with_old_firmware():
    """起動の回数を返さない版（0.4.x まで）では、起動からの時間が戻ったことで分かる。"""
    assert app.rebooted({"uptime_s": 100}, {"uptime_s": 3})
    assert not app.rebooted({"uptime_s": 100}, {"uptime_s": 101})
    assert not app.rebooted({"boots": 3, "uptime_s": 100}, {"boots": 3, "uptime_s": 101})
    assert app.reset_text({"reset": "", "moving": False}) == "理由は不明"


def test_finds_esp32_after_ip_change(monkeypatch, tmp_path):
    """IP アドレスが変わったら操作画面から探してつなぎ替え、次に起動したときも覚えている。"""
    from cattoy import discover

    found = [{"host": "192.0.2.43", "mac": "9A:C3:77:00:00:01", "fw": "0.5.0", "cmd_count": 1}]
    monkeypatch.setattr(discover, "scan", lambda near, port=80: list(found))
    cfg = Config(base_dir=tmp_path)
    cfg.esp32.host = "192.0.2.232"
    laser, pantilt = hardware.MockLaser(cfg.laser), hardware.MockPanTilt(cfg.servo)

    class Link(Esp32WithoutCamera):
        def status(self):  # 正しい場所につなぎ替えるまで返事がない
            return {"fw": "0.5.0", "camera": 1, "mac": "9A:C3:77:00:00:01"} if cfg.esp32.host == "192.0.2.43" else None

        def set_host(self, host):
            cfg.esp32.host = host

    pantilt.link = link = Link(VirtualRoom(laser, pantilt))
    monkeypatch.setattr(app, "make_laser", lambda *a: laser)
    monkeypatch.setattr(app, "make_pantilt", lambda *a: pantilt)
    monkeypatch.setattr(app, "make_camera", lambda *a: link)
    monkeypatch.setattr("cattoy.detector.YoloOnnxDetector", NoCat)
    port, stop = free_port(), threading.Event()
    th = threading.Thread(target=app.run, args=(cfg, port, stop), daemon=True)
    th.start()
    base = f"http://127.0.0.1:{port}"
    try:
        def online():
            try:
                return get(base, "/api/status")["esp32"]
            except OSError:
                return None
        assert wait_for(online) and get(base, "/api/status")["esp32"]["online"] is False
        assert post(base, "/api/esp32/find") == {"ok": True, "host": "192.0.2.43", "changed": True}
        assert get(base, "/api/status")["esp32"]["online"] is True
        found.clear()
        with pytest.raises(urllib.error.HTTPError) as e:  # 見つからなければ、そう伝える
            post(base, "/api/esp32/find")
        assert e.value.code == 502
    finally:
        stop.set()
        th.join(timeout=5)
    path = tmp_path / "esp32.json"
    assert discover.HostBook(path, "192.0.2.232").host == "192.0.2.43"
    assert discover.HostBook(path, "192.0.2.99").host == "192.0.2.99"  # 設定を書き換えたら、そちらに従う
    assert discover.HostBook(path, "192.0.2.99").device  # 機器の見分けは残る


def test_hold_position_for_assembly(running, monkeypatch):
    """組み立て用: 90° に向けて、頼んだ時間だけ止めておく。"""
    cfg, base, laser, pantilt = running
    post(base, "/api/aim", {"pan": 90, "tilt": 90, "laser": False, "hold_s": 1.5})
    assert (pantilt.pan, pantilt.tilt) == (90, 90) and pantilt.attached and not laser.is_on
    time.sleep(0.8)
    assert pantilt.attached
    assert wait_for(lambda: not pantilt.attached, 3)  # 時間がたったら力を抜く


def test_cancel_calibration(running, monkeypatch):
    cfg, base, laser, pantilt = running
    monkeypatch.setattr(calibrate, "time", types.SimpleNamespace(sleep=lambda s: time.sleep(min(s, 0.05)), monotonic=time.monotonic))
    post(base, "/api/calibrate")
    assert wait_for(lambda: "測" in get(base, "/api/status")["maintenance"]["message"], 20)  # 測り始めてから中止する
    post(base, "/api/calibrate/cancel")
    assert wait_for(lambda: get(base, "/api/status")["maintenance"]["result"], 20)
    result = get(base, "/api/status")["maintenance"]["result"]
    assert result["ok"] is False and "中止" in result["error"]
    assert not laser.is_on


def test_play_settings_take_effect_at_once(running, tmp_path):
    """遊ぶ時間帯などを操作画面で変えると、作り直さなくてもすぐ効く。"""
    import datetime as dt

    cfg, base, laser, pantilt = running
    assert get(base, "/api/status")["in_active_hours"] is True
    now = dt.datetime.now()
    later = "-".join((now + dt.timedelta(hours=h)).strftime("%H:%M") for h in (2, 3))
    r = post(base, "/api/play-settings", {"active_hours": later, "session_max_s": 420, "cooldown_s": 900})
    assert r["ok"] and (r["active_hours"], r["session_max_s"], r["cooldown_s"]) == (later, 420.0, 900.0)
    st = get(base, "/api/status")
    assert (st["in_active_hours"], st["session_max_s"], st["cooldown_s"]) == (False, 420.0, 900.0)
    post(base, "/api/play-settings", {"active_hours": ""})  # 送った項目だけが変わる
    st = get(base, "/api/status")
    assert (st["in_active_hours"], st["session_max_s"]) == (True, 420.0)
    for bad in ({}, {"cooldown_s": None}, {"active_hours": "x"}, {"session_max_s": 999999}):
        with pytest.raises(urllib.error.HTTPError) as e:
            post(base, "/api/play-settings", bad)
        assert e.value.code == 400
    assert load_full_config(tmp_path / "config.toml", environ={}).play.session_max_s == 420.0
