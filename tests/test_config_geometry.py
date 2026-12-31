import datetime as dt
from pathlib import Path

import pytest

from cattoy.config import load_config
from cattoy.geometry import clamp_to_polygon, convex_hull, point_in_polygon
from cattoy.schedule import Interval, is_active, next_change, normalize

ROOT = Path(__file__).resolve().parent.parent


def test_example_config_loads():
    cfg = load_config(ROOT / "config.example.toml")
    assert cfg.camera.width == 640
    assert cfg.base_dir == ROOT


def test_unknown_key_is_rejected(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text("[play]\nsesion_max_s = 10\n")
    with pytest.raises(ValueError, match="sesion_max_s"):
        load_config(p)


@pytest.mark.parametrize(
    "spec,time,expected",
    [
        ("07:00-23:00", "06:59", False),
        ("07:00-23:00", "12:00", True),
        ("07:00-23:00", "23:00", False),
        ("22:00-02:00", "23:30", True),
        ("22:00-02:00", "01:00", True),
        ("22:00-02:00", "12:00", False),
        ("", "03:00", True),
    ],
)
def test_active_hours(spec, time, expected):
    assert is_active(spec, dt.datetime.fromisoformat(f"2026-12-27 {time}")) is expected


SUN, MON, FRI, SAT = (f"2026-12-{d}" for d in (27, 28, 25, 26))


@pytest.mark.parametrize(
    "spec,now,active,change",
    [
        ("07:00-09:00, 18:00-22:00", f"{SUN} 08:00", True, f"{SUN} 09:00"),  # 1 日に 2 回
        ("07:00-09:00, 18:00-22:00", f"{SUN} 10:00", False, f"{SUN} 18:00"),
        ("07:00-09:00, 18:00-22:00", f"{SUN} 22:00", False, f"{MON} 07:00"),
        ("月火水木金 18:00-22:00", f"{FRI} 23:00", False, f"{MON} 18:00"),  # 土日は動かない
        ("金 22:00-02:00", f"{SAT} 01:00", True, f"{SAT} 02:00"),  # 金曜の夜から土曜の 2 時まで
        ("金 22:00-02:00", f"{FRI} 01:00", False, f"{FRI} 22:00"),
        ("土日 00:00-00:00", f"{SAT} 13:00", True, f"{MON} 00:00"),  # 続く 2 日は、切れ目なく動く
        ("09:00-12:00, 11:00-15:00", f"{SUN} 10:00", True, f"{SUN} 15:00"),  # 重なり
        ("", f"{SUN} 10:00", True, None),
        ("00:00-00:00", f"{SUN} 10:00", True, None),
    ],
)
def test_schedule(spec, now, active, change):
    now = dt.datetime.fromisoformat(now)
    assert is_active(spec, now) is active
    assert next_change(spec, now) == (dt.datetime.fromisoformat(change) if change else None)


def test_schedule_is_checked():
    assert normalize("日土 9:00".replace("9:00", "09:00 - 10:00") + "、22:00-01:00") == "土日 09:00-10:00, 22:00-01:00"
    assert normalize("月火水木金土日 07:00-23:00") == "07:00-23:00"
    assert normalize("  ") == ""
    for bad in ("7:00-9:00", "祝 07:00-09:00", "07:00-09:00,", "25:00-26:00", "10:00-10:00", ", ".join(["07:00-08:00"] * 15)):
        with pytest.raises(ValueError):
            normalize(bad)


def test_interval_repeats_from_moving():
    iv = Interval()
    assert iv.phase(0) is None
    iv.update(100, True, 600, 300)
    assert iv.phase(100) == (True, 600) and iv.phase(699) == (True, 1)
    assert iv.phase(700) == (False, 300) and iv.phase(999) == (False, 1) and iv.phase(1000) == (True, 600)
    iv.update(750, True, 600, 300)  # 休みの間も、数え直さない
    assert iv.phase(750) == (False, 250)
    iv.update(760, True, 120, 300)  # 長さを変えたら、動かすほうから
    assert iv.phase(760) == (True, 120)
    iv.update(770, False, 120, 300)
    assert iv.phase(770) is None


def test_polygon_helpers():
    sq = [(0, 0), (10, 0), (10, 10), (0, 10)]
    assert point_in_polygon((5, 5), sq)
    assert not point_in_polygon((15, 5), sq)
    q = clamp_to_polygon((15, 5), sq, inset=0.5)
    assert point_in_polygon(q, sq) and q[0] == pytest.approx(9.5, abs=0.1)
    hull = convex_hull([(0, 0), (10, 0), (5, 5), (10, 10), (0, 10), (3, 3)])
    assert sorted(hull) == sorted(sq)


def test_env_overrides(tmp_path):
    from cattoy.config import Config, apply_env

    cfg = Config(base_dir=tmp_path)
    env = {
        "CATTOY_ESP32_HOST": "192.168.1.77",
        "CATTOY_ESP32_KEY": "neko7Laser2026",
        "CATTOY_SERVO_PAN_MIN": "45",
        "CATTOY_PLAY_PERSON_SAFETY": "false",
        "CATTOY_PLAY_PLAY_AREA": "[[0, 0], [1, 0], [1, 1]]",
        "CATTOY_CAMERA_DEVICE": "/data/cat.mp4",
        "UNRELATED": "x",
    }
    applied = apply_env(cfg, env)
    assert len(applied) == 6
    assert cfg.esp32.host == "192.168.1.77" and cfg.esp32.key == "neko7Laser2026"
    assert cfg.servo.pan_min == 45.0 and isinstance(cfg.servo.pan_min, float)
    assert cfg.play.person_safety is False
    assert cfg.play.play_area == [[0, 0], [1, 0], [1, 1]]
    assert cfg.camera.device == "/data/cat.mp4"
    with pytest.raises(ValueError, match="CATTOY_RUNTIME_WEB_PORT"):
        apply_env(cfg, {"CATTOY_RUNTIME_WEB_PORT": "abc"})


def test_precedence_file_env_ui(tmp_path):
    from cattoy.config import load_full_config, save_ui_settings

    (tmp_path / "config.toml").write_text('[esp32]\nhost = "10.0.0.1"\n[servo]\npan_min = 30\ntilt_min = 30\n')
    env = {"CATTOY_ESP32_HOST": "10.0.0.2", "CATTOY_SERVO_PAN_MIN": "40"}
    cfg = load_full_config(tmp_path / "config.toml", env)
    assert cfg.esp32.host == "10.0.0.2" and cfg.servo.pan_min == 40  # 環境変数が設定ファイルより優先
    save_ui_settings(cfg, "servo", {"pan_min": 50})
    cfg = load_full_config(tmp_path / "config.toml", env)
    assert cfg.servo.pan_min == 50 and cfg.servo.tilt_min == 30  # 操作画面で保存した値が最優先
    with pytest.raises(ValueError):
        save_ui_settings(cfg, "esp32", {"host": "x"})  # 操作画面から変えてよい項目は限る
    # 設定ファイルがなくても動く（コンテナ用）
    cfg = load_full_config(tmp_path / "none" / "config.toml", {"CATTOY_ESP32_HOST": "10.0.0.3"})
    assert cfg.esp32.host == "10.0.0.3" and cfg.base_dir == tmp_path / "none"


def test_normalize_zones():
    from cattoy.config import normalize_zones

    assert normalize_zones([]) == []
    assert normalize_zones([[0.6, 0.5, 0.2, 0.1]]) == [[0.2, 0.1, 0.6, 0.5]]  # 向きはそろえる
    assert normalize_zones([[0, 0, 1.0000001, 0.3]]) == [[0.0, 0.0, 1.0, 0.3]]
    for bad, msg in [
        ("x", "形"), ([[0, 0, 0.5]], "4 つ"), ([[0, 0, 1.5, 0.5]], "0〜1"),
        ([[0.2, 0.2, 0.205, 0.5]], "小さすぎ"), ([[0, 0, 0.1, 0.1]] * 21, "20 個"),
    ]:
        with pytest.raises(ValueError, match=msg):
            normalize_zones(bad)


def test_no_go_zones_are_saved_from_the_ui(tmp_path):
    from cattoy.config import load_full_config, save_ui_settings

    cfg = load_full_config(tmp_path / "config.toml", {})
    save_ui_settings(cfg, "play", {"no_go_zones": [[0.5, 0.5, 0.1, 0.2]]})
    assert cfg.play.no_go_zones == [[0.1, 0.2, 0.5, 0.5]]
    assert load_full_config(tmp_path / "config.toml", {}).play.no_go_zones == [[0.1, 0.2, 0.5, 0.5]]
    with pytest.raises(ValueError):
        save_ui_settings(cfg, "play", {"no_go_zones": [[0, 0, 2, 2]]})
    # 壊れた保存内容は無視して起動する（禁止エリアなしになる）
    (tmp_path / "settings.json").write_text('{"play": {"no_go_zones": [[0, 0, 9, 9]]}}')
    assert load_full_config(tmp_path / "config.toml", {}).play.no_go_zones == []


def test_push_out_of_rect():
    from cattoy.geometry import point_in_rect, push_out_of_rect

    r = (100.0, 100.0, 200.0, 160.0)
    assert push_out_of_rect((50.0, 50.0), r) == (50.0, 50.0)
    assert push_out_of_rect((110.0, 130.0), r) == (99.0, 130.0)  # 左の辺がいちばん近い
    assert push_out_of_rect((150.0, 155.0), r) == (150.0, 161.0)  # 下の辺
    assert not point_in_rect(push_out_of_rect((150.0, 130.0), r), r)


def test_play_time_settings_from_web(tmp_path):
    from cattoy.config import load_full_config, save_ui_settings

    path = tmp_path / "config.toml"
    env = {"CATTOY_PLAY_ACTIVE_HOURS": "08:00-20:00"}
    cfg = load_full_config(path, environ=env)
    save_ui_settings(cfg, "play", {"active_hours": " 22:00 - 02:30 ", "session_max_s": 300, "cooldown_s": "3600"})
    again = load_full_config(path, environ=env).play  # 作り直しても残り、YAML より優先する
    assert (again.active_hours, again.session_max_s, again.cooldown_s) == ("22:00-02:30", 300.0, 3600.0)
    save_ui_settings(cfg, "play", {"active_hours": ""})
    assert load_full_config(path, environ=env).play.active_hours == ""  # 一日中

    for bad in ("7時から", "07:00", "09:00-09:00", 7, None):
        with pytest.raises(ValueError):
            save_ui_settings(cfg, "play", {"active_hours": bad})
    for bad in (0, 59, 3601, float("nan"), "長め"):
        with pytest.raises(ValueError):
            save_ui_settings(cfg, "play", {"session_max_s": bad})

    save_ui_settings(cfg, "play", {"cooldown_s": 0, "interval": True, "interval_on_s": 300, "idle_lure": True, "active_hours": "土日 10:00-20:00"})
    again = load_full_config(path, environ=env).play
    assert (again.cooldown_s, again.interval, again.interval_on_s, again.idle_lure) == (0.0, True, 300.0, True)  # 休憩は「なし」にできる
    assert again.active_hours == "土日 10:00-20:00"
    for bad in ({"interval": 1}, {"idle_lure": "on"}, {"interval_on_s": 0}, {"interval_off_s": 50000}):
        with pytest.raises(ValueError):
            save_ui_settings(cfg, "play", bad)
    save_ui_settings(cfg, "play", {"hours_on": False, "dark_safety": False})  # 時間帯は残したまま、いつでも動かす
    again = load_full_config(path, environ=env).play
    assert (again.active_hours, again.hours, again.dark_safety) == ("土日 10:00-20:00", "", False)
    save_ui_settings(cfg, "play", {"hours_on": True})
    assert load_full_config(path, environ=env).play.hours == "土日 10:00-20:00"
    for bad in ({"hours_on": 0}, {"dark_safety": "off"}):
        with pytest.raises(ValueError):
            save_ui_settings(cfg, "play", bad)
    save_ui_settings(cfg, "play", {"active_hours": ""})

    # 1 つでも不正なら、ほかの項目も変えない
    with pytest.raises(ValueError, match="休憩"):
        save_ui_settings(cfg, "play", {"active_hours": "10:00-11:00", "session_max_s": 600, "cooldown_s": 1})
    assert (cfg.play.active_hours, cfg.play.session_max_s) == ("", 300.0)
    assert load_full_config(path, environ=env).play.active_hours == ""


def test_play_area_is_checked():
    from cattoy.config import normalize_area

    assert normalize_area([]) == []
    assert normalize_area([[0, 0], [1, 0], [0.5, 1.0000001]]) == [[0, 0], [1, 0], [0.5, 1]]
    for bad in (
        None, [[0, 0], [1, 1]], [[0, 0], [1, 0], [0.5, 2]], [[0, 0], [1, 0], "ab"], [[0.1, 0.1], [0.11, 0.1], [0.1, 0.11]],
        [[0, 0], [1, 1], [1, 0], [0, 1]],  # 線が交差している
        [[k / 50, (k % 2) / 9] for k in range(41)],
    ):
        with pytest.raises(ValueError):
            normalize_area(bad)


def test_clamp_stays_inside_concave_shape():
    from cattoy.geometry import clamp_to_polygon, point_in_polygon

    shape = [(0, 0), (300, 0), (300, 200), (200, 200), (200, 60), (100, 60), (100, 200), (0, 200)]  # 下が開いたコの字
    for x in range(-40, 341, 7):
        for y in range(-40, 241, 7):
            assert point_in_polygon(clamp_to_polygon((x, y), shape), shape), (x, y)
