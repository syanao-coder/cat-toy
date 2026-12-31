"""本体の実行ループ。

  映像スレッド:   カメラ → YOLO 検出 → 追跡器の更新（数〜十数 fps）
  制御ループ:     追跡器から猫の位置を外挿 → 遊び方の決定 → サーボ・レーザー（50 Hz）

検出は遅いので、制御を別ループにして外挿することでレーザーの動きを滑らかにしている。

ESP32 とのやりとりが切れても（再起動・LAN の抜けなど）、アプリは止まらずに待ち、戻ってきたら続ける。
その間はレーザーを消す。IP アドレスが変わったときは、覚えている MAC アドレスを手がかりに探し直す。

負荷を下げるため、映像スレッドは状況に応じて 3 段階で動く。
  off      OFF・動作時間外・間欠の休み・休憩中  映像も認識も止める（プレビューを見ている間だけ映像を取る）
  standby  ON で猫がいない                  standby_interval_s ごとに 1 枚だけ認識する
  active   猫がいる・遊んでいる              連続で認識する
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import signal
import threading
import time
from collections import deque
from pathlib import Path

from . import __version__
from .behavior import PlayBehavior
from .calibration import Calibration, reach_polygon
from .config import Config
from .area import COVERED, REACH_SHRINK, Target, usable_area
from .command import Command, Mode
from .geometry import Point, Rect, expand_rect, point_in_rect, rect_near_polygon
from .hardware import make_camera, make_laser, make_pantilt
from .motion import MotionGate
from .roam import Roamer
from .schedule import WEEKDAYS, Interval, is_active, next_change, parse
from .still import StillObjects
from .tracker import CatTracker, Detection

log = logging.getLogger(__name__)

PERSON_HOLD_S = 1.5  # 人を 1 回だけ検出したとき、この秒数は消灯を続ける（毛布などの一瞬の見間違いで、遊びが長く止まらないように）
PERSON_STEADY_S = 10.0  # この秒数の間に続けて検出したら、本当に人がいるとみなして、最後の検出からこの秒数は消灯を続ける
PERSON_AGAIN_S = 1.0  # 「続けて」とみなす、検出どうしの間隔（1 枚の見間違いが隣のコマに続いただけのものは数えない）
# 動かない「人」でも、遊ぶ範囲からこれ（画像の幅に対する割合。640 なら 20 ピクセル）より近ければ、人として扱う。
# 狙いのずれ（実機で最大 16 ピクセル）より広く取る
PERSON_NEAR = 1 / 32
VIDEO_STALE_S = 1.5  # 新しい映像がこれだけ届かなければ消灯する（猫や人の今の位置が分からないため）
VIDEO_RETRY_S = 1.0  # ESP32 の映像が取れなかったとき、次に試すまでの時間
NORMAL_INTERVAL_S = 0.04  # 明るいときの、映像が届く間隔（位置合わせで測る遅れは、このときの値とみなす）
SEARCH_AFTER_S = 20.0  # ESP32 とこれだけつながらなければ、LAN の中を探し直す
SEARCH_EVERY_S = 120.0  # 見つからないとき、次に探すまでの時間
START_LATE_S = 600.0  # 「始める」タイマーの時刻にアプリが止まっていて、これより遅れたら、始めずに取り消す（忘れたころに光り出さないように）
TIMER_MAX_MIN = 24 * 60
PLAY_TIMES = ("active_hours", "hours_on", "interval", "interval_on_s", "interval_off_s", "session_max_s", "cooldown_s")
DOT_TRAIL_S = 2.5  # 動かない物の見分けで、光が通った跡とみなす時間（映像の遅れと、平均に使う数枚の分を含む）


def load_calibration(cfg: Config, image_size: tuple[int, int]) -> Calibration:
    path = cfg.resolve(cfg.calibration.path)
    if path.exists():
        cal = Calibration.load(path)
        if tuple(cal.image_size) != tuple(image_size):
            raise SystemExit(
                f"キャリブレーション時の画像サイズ {cal.image_size} と現在の設定 {image_size} が違います。"
                " calibrate をやり直してください。"
            )
        if cal.rms_px > cfg.calibration.max_rms_px:
            raise SystemExit(f"保存されている位置合わせの誤差が大きすぎるので使いません（{cal.rms_px:.0f} px）。")
        return cal
    if cfg.servo.backend == "mock":
        log.warning("キャリブレーションファイルがないため、仮の対応付けで動かします（mock 用）")
        s = cfg.servo
        return Calibration.linear_fallback(image_size, (s.pan_min, s.pan_max), (s.tilt_min, s.tilt_max))
    raise SystemExit(f"{path} がありません。先に `cattoy calibrate` を実行してください。")


def model_path(cfg: Config) -> Path:
    """検出モデルの場所。設定の場所になければ、コンテナに同梱したモデル（CATTOY_BUNDLED_MODEL）を使う。"""
    path = cfg.resolve(cfg.detector.model_path)
    bundled = os.environ.get("CATTOY_BUNDLED_MODEL")
    if not path.exists() and bundled and Path(bundled).exists():
        log.info("同梱の検出モデルを使います: %s", bundled)
        return Path(bundled)
    return path


def try_load_calibration(cfg: Config, image_size: tuple[int, int]) -> Calibration | None:
    """キャリブレーションを読む。まだない（または画像サイズが違う）なら None。"""
    try:
        return load_calibration(cfg, image_size)
    except SystemExit as e:
        log.warning("%s 操作画面の「位置合わせ」から実行できます。", e)
        return None


def play_area(cfg: Config, cal: Calibration, image_size: tuple[int, int]) -> tuple[list[Point], float]:
    """遊ぶ範囲（ピクセル座標の多角形）と、囲んだ所のうちレーザーが届く割合。まったく届かなければ ([], 0.0)。"""
    if not cfg.play.play_area:
        return reach_polygon(usable_points(cfg, cal), AUTO_SHRINK), 1.0
    return usable_area(drawn_area(cfg, image_size), reach_of(cfg, cal), image_size, never_lit(cfg, image_size))


def usable_points(cfg: Config, cal: Calibration) -> list[tuple[float, float, float, float]]:
    """位置合わせで測った点のうち、サーボの可動範囲に入る点。

    可動範囲を位置合わせの後で狭めると、その外の点へは向けられず、狙いと違う所（可動範囲の端）を照らしてしまう。
    """
    s = cfg.servo
    return [p for p in cal.points if s.pan_min - 0.5 <= p[2] <= s.pan_max + 0.5 and s.tilt_min - 0.5 <= p[3] <= s.tilt_max + 0.5]


def reach_of(cfg: Config, cal: Calibration) -> list[Point]:
    """レーザーを正しく向けられる範囲（ピクセル座標の多角形）。"""
    return reach_polygon(usable_points(cfg, cal), REACH_SHRINK)


def drawn_area(cfg: Config, image_size: tuple[int, int]) -> list[Point]:
    """操作画面で囲んだ範囲（0〜1 の座標）を、画像のピクセル座標にする。"""
    w, h = image_size
    return [(x * w, y * h) for x, y in cfg.play.play_area]


def no_go_rects(cfg: Config, image_size: tuple[int, int]) -> list[Rect]:
    """禁止エリア（0〜1 の座標）を画像のピクセル座標にする。"""
    w, h = image_size
    return [(x1 * w, y1 * h, x2 * w, y2 * h) for x1, y1, x2, y2 in cfg.play.no_go_zones]


def never_lit(cfg: Config, image_size: tuple[int, int]) -> list[Rect]:
    """遊びの間に光を当てない所（禁止エリアと、そのまわりのよける幅）。"""
    return [expand_rect(z, cfg.play.no_go_margin * image_size[0]) for z in no_go_rects(cfg, image_size)]


def finish_point(cfg: Config, image_size: tuple[int, int]) -> Point | None:
    if not cfg.play.finish_point:
        return None
    x, y = cfg.play.finish_point
    return (x * image_size[0], y * image_size[1])


class StateStore:
    """ON/OFF と、止める・始めるタイマー、日ごとの遊んだ時間を保存する（再起動しても引き継ぐ）。"""

    SAVE_INTERVAL_S = 30.0

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self.enabled = True
        self.stop_at: float | None = None  # 止める時刻（time.time() の値。タイマーを使っていなければ None）
        self.start_at: float | None = None  # 始める時刻
        self.play_log: dict[str, float] = {}
        self._dirty = False
        self._saved_at = time.monotonic()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.enabled = bool(data.get("enabled", True))
            self.play_log = {k: float(v) for k, v in data.get("play_log", {}).items()}
            self.stop_at, self.start_at = (float(v) if (v := data.get(k)) is not None else None for k in ("stop_at", "start_at"))
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            log.warning("%s を読めません（初期状態で始めます）: %s", path, e)

    def set_enabled(self, on: bool) -> None:
        """人が ON/OFF を押した。OFF ならタイマーは両方やめる（ひとりでに光り出さないように）。ON なら「始める」だけやめる。"""
        with self._lock:
            if on != self.enabled:
                log.info("%s にしました", "ON" if on else "OFF")
            self.enabled = on
            self.start_at = None
            if not on:
                self.stop_at = None
            self._dirty = True
        self.save()

    def set_timer(self, kind: str, at: float | None) -> None:
        """止める（"stop"）・始める（"start"）時刻を決める。None なら取り消す。

        今が ON なら「止める → 始める」、OFF なら「始める → 止める」の順にだけ決められる。
        """
        with self._lock:
            times = {"stop": self.stop_at, "start": self.start_at, kind: at}
            first, second = ("stop", "start") if self.enabled else ("start", "stop")
            name = {"stop": "「止める」", "start": "「始める」"}
            if times[first] is None:
                if kind == second and at is not None:
                    raise ValueError(f"今は {'ON' if self.enabled else 'OFF'} です。先に{name[first]}タイマーを入れてください")
                times[second] = None  # 先のほうを取り消したら、後のほうも意味がなくなる
            elif times[second] is not None and times[second] <= times[first]:
                other = first if kind == second else second
                order = "後" if kind == second else "前"
                raise ValueError(f"{name[kind]}時刻は、{name[other]}時刻（{dt.datetime.fromtimestamp(times[other]):%H:%M}）より{order}にしてください")
            self.stop_at, self.start_at = times["stop"], times["start"]
            self._dirty = True
        log.info("タイマー: %s", "・".join(f"{dt.datetime.fromtimestamp(t):%m/%d %H:%M} に{'止める' if k == 'stop' else '始める'}" for k, t in times.items() if t) or "なし")
        self.save()

    def tick(self, now: float) -> None:
        """時刻が来たタイマーを働かせる（制御ループが毎回呼ぶ）。"""
        if min(self.stop_at or now + 1, self.start_at or now + 1) > now:
            return
        with self._lock:
            for at, kind in sorted((t, k) for k, t in (("stop", self.stop_at), ("start", self.start_at)) if t is not None and t <= now):
                if kind == "stop":
                    self.enabled, self.stop_at = False, None
                    log.info("タイマーで OFF にしました")
                else:
                    self.start_at = None
                    if now - at > START_LATE_S:
                        log.warning("「始める」時刻を %.0f 分過ぎていたので、始めずに取り消しました", (now - at) / 60)
                        self.stop_at = self.stop_at if self.enabled else None
                    else:
                        self.enabled = True
                        log.info("タイマーで ON にしました")
            self._dirty = True
        self.save()

    def toggle(self) -> None:
        self.set_enabled(not self.enabled)

    def add_play(self, seconds: float, today: str | None = None) -> None:
        today = today or dt.date.today().isoformat()
        with self._lock:
            self.play_log[today] = self.play_log.get(today, 0.0) + seconds
            self._dirty = True
            due = time.monotonic() - self._saved_at > self.SAVE_INTERVAL_S
        if due:
            self.save()

    def today_play_s(self) -> float:
        with self._lock:
            return self.play_log.get(dt.date.today().isoformat(), 0.0)

    def recent(self, days: int = 7) -> list[tuple[str, float]]:
        today = dt.date.today()
        with self._lock:
            return [
                (d, self.play_log.get(d, 0.0))
                for d in ((today - dt.timedelta(days=k)).isoformat() for k in range(days - 1, -1, -1))
            ]

    def save(self) -> None:
        with self._lock:
            if not self._dirty:
                return
            cutoff = (dt.date.today() - dt.timedelta(days=90)).isoformat()
            self.play_log = {k: v for k, v in self.play_log.items() if k >= cutoff}
            data = {"enabled": self.enabled, "stop_at": self.stop_at, "start_at": self.start_at, "play_log": {k: round(v, 1) for k, v in self.play_log.items()}}
            self._dirty = False
            self._saved_at = time.monotonic()
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self.path)
        except OSError as e:
            log.warning("%s に保存できません: %s", self.path, e)


def too_dark(esp32: dict | None, min_level: int) -> bool:
    """感度と露光を上限まで上げても暗いか（ESP32 のファームウェア 0.6.0 から分かる）。

    明かりがないと映るのはざらつきだけで、猫も人も見分けられない。
    """
    cam = (esp32 or {}).get("cam")
    if not cam:
        return False
    full = cam["gain"] >= 0.9 * min(cam["gain_max"], 32) and cam["night"] >= cam["night_max"]
    return full and cam["level"] < min_level


class PersonWatch:
    """人がいるとみなす時間を決める。

    部屋にいる人でも、姿勢や明るさで検出が数秒ごとに途切れる（実機で最長 7 秒ほど）。
    途切れるたびにレーザーが点かないように、続けて検出した人は、見失っても長めに「いる」とみなす。
    """

    def __init__(self) -> None:
        self._seen: deque[float] = deque()
        self._until = -1e9

    def seen(self, t: float) -> None:
        self._seen.append(t)
        while t - self._seen[0] > PERSON_STEADY_S:
            self._seen.popleft()
        steady = t - self._seen[0] >= PERSON_AGAIN_S
        self._until = max(self._until, t + (PERSON_STEADY_S if steady else PERSON_HOLD_S))

    def present(self, now: float) -> bool:
        return now < self._until


class _Shared:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.cmd: Command | None = None
        self.person = PersonWatch()
        self.ignored_at: dict[str, float] = {}  # 動かない物とみなして除いた種類 → 最後に見た時刻
        self.dots: deque[tuple[float, Point]] = deque(maxlen=300)  # 照らした所の跡（時刻, 位置）
        self.fps = 0.0
        self.detect_ms = 0.0  # 1 枚の認識にかかる時間（ならした値）
        self.vision = "off"
        self.esp32: dict | None = None
        self.camera_down = False  # ESP32 とは通信できるが、カメラが動いていない
        self.frame_at = -1e9  # 認識に使った映像のうち、いちばん新しいものが届いた時刻
        self.video_lost = False  # ESP32 の映像が取れない（待って試し続けている）
        self.reboots: deque[dict] = deque(maxlen=20)  # 動いている間に気づいた ESP32 の再起動
        self.reboot_count = 0
        self.last_status: dict | None = None  # 最後につながったときの状態
        self.error: BaseException | None = None


class AreaOutOfReach(ValueError):
    """囲んだ遊ぶ範囲が、レーザーの届く範囲とまったく重なっていない。"""


class PlaySetup:
    """キャリブレーションから決まる、遊びの一式（位置合わせをやり直すと作り直す）。"""

    def __init__(self, cfg: Config, cal: Calibration, size: tuple[int, int]):
        self.cal = cal
        self.size = size
        self.latency = cal.latency_s
        self.area, self.covered = play_area(cfg, cal, size)
        if not self.area:
            raise AreaOutOfReach("囲んだ遊ぶ範囲に、レーザーが届きません")
        self.goal = finish_point(cfg, size)
        self.tracker = CatTracker(lost_timeout_s=cfg.play.lost_timeout_s, max_extrapolate_s=0.5 + self.latency)
        self.behavior = PlayBehavior(
            cfg.play, self.area, size, finish_point=self.goal, latency_s=self.latency, no_go=no_go_rects(cfg, size)
        )


SERVO_LIMITS = ("pan_min", "pan_max", "tilt_min", "tilt_max", "pan_home", "tilt_home")


def limits_of(angles: list[tuple[float, float]]) -> dict[str, float]:
    """測る角度がちょうど入る、サーボの可動範囲と待機の向き。"""
    pans, tilts = [a[0] for a in angles], [a[1] for a in angles]
    p1, p2, t1, t2 = min(pans), max(pans), min(tilts), max(tilts)
    return dict(zip(SERVO_LIMITS, (round(v, 1) for v in (p1, p2, t1, t2, (p1 + p2) / 2, (t1 + t2) / 2))))


SPOT_NEAR = 0.08  # 位置合わせで光を当てる所から、画像の幅に対してこの割合より近くに猫や人がいたら、そこは後回しにする
AUTO_SHRINK = 0.08  # 遊ぶ範囲を囲んでいないときは、届く範囲をこれだけ縮めた所で遊ぶ
AIM_IDLE_S = 60.0  # 可動範囲の調整で、操作がこれだけないと終了する
AIM_LASER_S = 20.0  # 調整中のレーザーは、操作がこれだけないと消す
AIM_HOLD_MAX_S = 900.0  # 向きを止めておける最長の時間
APP_BUILD = " ".join(x for x in (__version__, os.environ.get("CATTOY_BUILD", "")) if x)  # CATTOY_BUILD はイメージを作るときに入る

RESET_TEXT = {
    "brownout": "電圧の低下", "glitch": "電源の乱れ", "poweron": "電源が入った（瞬断の可能性）",
    "panic": "プログラムの異常", "watchdog": "プログラムの停止", "software": "自分から再起動",
}


def reset_text(reboot: dict) -> str:
    text = RESET_TEXT.get(reboot.get("reset", ""), "理由は不明")
    return text + ("・サーボが動いている最中" if reboot.get("moving") else "")


def rebooted(prev: dict, st: dict) -> bool:
    """2 回の状態の間に ESP32 が再起動したか。"""
    if "boots" in prev and "boots" in st:  # 0.5.0 から
        return st["boots"] != prev["boots"]
    return st.get("uptime_s", 0) < prev.get("uptime_s", 0)


class Maintenance:
    """操作画面から行う調整（位置合わせ・可動範囲の確認）。行っている間は遊びを止め、機器を調整側に渡す。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.mode: str | None = None  # None / "calibrating" / "aim"
        self.message = ""
        self.result: dict | None = None
        self.last_aim = 0.0
        self.aim_laser = False
        self.aim_hold = AIM_IDLE_S
        self.cancel = threading.Event()  # 位置合わせの中止

    def snapshot(self) -> dict:
        with self.lock:
            return {"mode": self.mode, "message": self.message, "result": self.result}

    def set_message(self, msg: str) -> None:
        with self.lock:
            self.message = msg


def state_label(enabled: bool, rest: str | None, mode: Mode, cooldown_left: float) -> str:
    """rest: ON でも、いま動かさない理由（時間帯の外・間欠の休み）。"""
    if not enabled:
        return "停止中"
    if rest:
        return rest
    if mode is Mode.COOLDOWN:
        return f"休憩中（あと {_minutes(cooldown_left)} 分）"
    if mode is Mode.PLAY:
        return "遊んでいます"
    if mode is Mode.FINISH:
        return "おしまいの合図中"
    return "猫を待っています"


def _minutes(seconds: float) -> int:
    return max(1, round(seconds / 60))


def clock_text(at: dt.datetime, now: dt.datetime) -> str:
    """「18:00」「明日 7:00」「土曜 10:00」のような書き方。"""
    days = (at.date() - now.date()).days
    day = "" if days == 0 else "明日 " if days == 1 else f"{WEEKDAYS[at.weekday()]}曜 "
    return f"{day}{at.hour}:{at:%M}"


def timer_time(data: dict, now: dt.datetime) -> dt.datetime:
    """操作画面から送られた「何分後（in_min）」か「何時何分（at。過ぎていれば明日）」を、時刻にする。"""
    if data.get("at") is not None:
        try:
            at = dt.datetime.combine(now.date(), dt.time.fromisoformat(str(data["at"])))
        except ValueError:
            raise ValueError("時刻は 21:30 の形で指定してください") from None
        return at if at > now else at + dt.timedelta(days=1)
    try:
        minutes = float(data["in_min"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("何分後か、時刻を指定してください") from None
    if not 1 <= minutes <= TIMER_MAX_MIN:
        raise ValueError(f"1〜{TIMER_MAX_MIN} 分後（24 時間後まで）で指定してください")
    return now + dt.timedelta(minutes=minutes)


def _json_body(body: bytes) -> dict:
    try:
        data = json.loads(body or b"{}")
    except ValueError as e:
        raise ValueError("JSON を送ってください") from e
    if not isinstance(data, dict):
        raise ValueError("JSON のオブジェクトを送ってください")
    return data


def run(cfg: Config, web_port: int | None = None, stop: threading.Event | None = None) -> None:
    from .calibrate import CLEAR_HOLD_S, CalibrationAborted, calibrate_with
    from .config import normalize_zones, save_ui_settings
    from .detector import load_detector
    from .discover import HostBook, device_id, scan

    stop = stop or threading.Event()
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: stop.set())

    book: HostBook | None = None
    if cfg.esp32.host:
        book = HostBook(cfg.resolve(cfg.esp32.found_path), cfg.esp32.host)
        if book.host != cfg.esp32.host:
            log.info("ESP32 は、前に見つけた %s を使います（設定では %s）", book.host, cfg.esp32.host)
            cfg.esp32.host = book.host
    camera = make_camera(cfg.camera, cfg.esp32)
    laser = make_laser(cfg.laser, cfg.esp32)
    pantilt = make_pantilt(cfg.servo, cfg.esp32)
    store = StateStore(cfg.resolve(cfg.runtime.state_path))
    preview = None
    threads: list[threading.Thread] = []
    try:
        size = camera.size
        detector = load_detector(cfg.detector, model_path(cfg), cfg.resolve(cfg.detector.cat_model_path))
        detect_fast = getattr(detector, "detect_fast", detector.detect)
        shared = _Shared()
        maint = Maintenance()
        cal = try_load_calibration(cfg, size)
        play: PlaySetup | None = None

        def set_up_play() -> None:
            """位置合わせの結果と遊ぶ範囲から、遊びの一式を作り直す。範囲に届かなければ遊ばない。"""
            nonlocal play
            try:
                play = PlaySetup(cfg, cal, size) if cal is not None else None
            except AreaOutOfReach as e:
                log.warning("%s", e)
                play = None

        set_up_play()

        roamer = Roamer(size)
        still, still_lock = StillObjects(cfg.detector.still_after_s), threading.Lock()  # 遊びの見張りと位置合わせの見張りで使う

        def split_still(t: float, frame, found: list[Detection], poly: list[Point] | None) -> tuple[list[Detection], list[Detection]]:
            """検出を（生き物かもしれない物, 動かない物）に分ける。poly（光を当てる所。なければ全体）のすぐ近くの「人」は、必ず人とみなす。"""
            with still_lock:
                live, stills = still.split(t, frame, found, [p for at, p in list(shared.dots) if t - at < DOT_TRAIL_S])
            near = [x for x in stills if x.label == "person" and (poly is None or rect_near_polygon(x.box, poly, PERSON_NEAR * size[0]))]
            return live + near, [x for x in stills if x not in near]

        def to_ratio(poly: list[Point]) -> list[list[float]]:
            return [[round(x / size[0], 4), round(y / size[1], 4)] for x, y in poly]

        interval = Interval()

        def resting(now: float) -> str | None:
            """ON でも、いま動かさない理由（時間帯の外・間欠の休み）。動かすときは None。"""
            if not is_active(cfg.play.hours, dt.datetime.now()):
                return "動作時間外"
            phase = interval.phase(now)
            return "間欠運転の休み" if phase and not phase[0] else None

        def until_when(now: float) -> str:
            """動かさない間の表示に付ける、いつまで休むか。"""
            today = dt.datetime.now()
            if not is_active(cfg.play.hours, today):
                begin = next_change(cfg.play.hours, today)
                return f"（次は {clock_text(begin, today)} から）" if begin else ""
            phase = interval.phase(now)
            return f"（あと {_minutes(phase[1])} 分）" if phase else ""

        def timer_status() -> dict:
            now = dt.datetime.now()
            out: dict = {}
            for kind, at in (("stop", store.stop_at), ("start", store.start_at)):
                when = dt.datetime.fromtimestamp(at) if at is not None else None
                out[kind] = {"at": clock_text(when, now), "left_s": max(0, round((when - now).total_seconds()))} if when else None
                if kind == "start" and when and not is_active(cfg.play.hours, when):  # 始めても、時間帯の中に入るまでは光らない
                    begin = next_change(cfg.play.hours, when)
                    out[kind]["lit_from"] = clock_text(begin, now) if begin else None
            return out

        def status() -> dict:
            now = time.monotonic()
            with shared.lock:
                cmd, fps, vision, esp, person = shared.cmd, shared.fps, shared.vision, shared.esp32, shared.person.present(now)
                video_lost, reboots = shared.video_lost, list(shared.reboots)
            p = play
            rest = resting(now)
            by_cat = p is not None and not cfg.play.always_on  # 遊びの進み具合を持つのは、猫に合わせるモードだけ
            mode = p.behavior.mode if by_cat else Mode.IDLE
            cooldown_left = max(0.0, p.behavior.cooldown_until - now) if by_cat else 0.0
            dark = too_dark(esp, cfg.camera.min_level)
            m = maint.snapshot()
            if m["mode"] == "calibrating":
                label = "位置合わせ中"
            elif m["mode"] == "aim":
                label = "可動範囲の調整中"
            elif p is None:
                label = "位置合わせが必要です" if cal is None else "囲んだ範囲にレーザーが届きません"
            elif video_lost and vision != "off":
                label = "映像が届くのを待っています"
            elif dark and cfg.play.dark_safety and vision != "off":
                label = "暗すぎて見えません"
            elif cfg.play.always_on and store.enabled and not rest:
                label = "光りっぱなしで動いています"
            elif store.enabled and not rest and mode is Mode.IDLE and cmd and cmd.laser_on:
                label = "光って猫を誘っています"
            else:
                label = state_label(store.enabled, rest and rest + until_when(now), mode, cooldown_left)
            s = cfg.servo
            phase = interval.phase(now)
            return {
                "enabled": store.enabled,
                "always_on": cfg.play.always_on,
                "idle_lure": cfg.play.idle_lure,
                "idle_lure_style": cfg.play.idle_lure_style,
                "person_safety": cfg.play.person_safety,
                "dark_safety": cfg.play.dark_safety,
                "label": label,
                "mode": mode.value,
                "move": cmd.move.value if cmd and cmd.move else None,
                "reason": cmd.reason if cmd else "",
                "laser": bool(cmd and cmd.laser_on),
                "cat": bool(p and p.tracker.state_at(now) is not None),
                "person": person,
                "ignored": sorted(k for k, at in dict(shared.ignored_at).items() if now - at < 10.0),
                "active_hours": cfg.play.active_hours,
                "hours_on": cfg.play.hours_on,
                "schedule": [{"days": w.days, "from": f"{w.start:%H:%M}", "to": f"{w.end:%H:%M}"} for w in parse(cfg.play.active_hours)],
                "in_active_hours": is_active(cfg.play.hours, dt.datetime.now()),
                "interval": {
                    "on": cfg.play.interval, "on_s": cfg.play.interval_on_s, "off_s": cfg.play.interval_off_s,
                    "moving": phase[0] if phase else None, "left_s": round(phase[1]) if phase else None,
                },
                "timer": timer_status(),
                "vision": vision,
                "fps": round(fps, 1),
                "detector": detector.provider,
                "cat_model": hasattr(detector, "detect_fast"),
                "detect_ms": round(shared.detect_ms, 1),
                "too_dark": dark,
                "needs_calibration": cal is None,
                "calibration": (
                    {"points": len(cal.points), "rms_px": round(cal.rms_px, 1), "latency_ms": round(cal.latency_s * 1000)}
                    if cal is not None else None
                ),
                "latency_ms": round(p.latency * 1000) if p else 0,
                "session_played_s": round(p.behavior.played_s) if p else 0,
                "session_max_s": cfg.play.session_max_s,
                "takes_breaks": bool(p and p.behavior.takes_breaks),
                "cooldown_s": cfg.play.cooldown_s,
                "cooldown_left_s": round(cooldown_left),
                "today_play_s": round(store.today_play_s()),
                "recent": store.recent(),
                "esp32": esp,
                "esp32_host": cfg.esp32.host,
                "esp32_reboots": reboots,
                "video_lost": video_lost,
                "app": APP_BUILD,
                "maintenance": m,
                "play_area": {
                    "drawn": cfg.play.play_area,  # 空なら自動
                    "used": to_ratio(p.area) if p else [],
                    "reach": to_ratio(reach_of(cfg, cal)) if cal is not None else [],
                    "covered": round(p.covered, 3) if p else 0.0,
                    "enough": bool(p and p.covered >= COVERED),
                },
                "no_go_zones": cfg.play.no_go_zones,
                "servo": {
                    "pan_min": s.pan_min, "pan_max": s.pan_max, "tilt_min": s.tilt_min, "tilt_max": s.tilt_max,
                    "pan_home": s.pan_home, "tilt_home": s.tilt_home, "range": s.actuation_range,
                    "pan": round(pantilt.pan, 1), "tilt": round(pantilt.tilt, 1),
                },
            }

        # ---------------------------------------------------------------- 操作画面からの調整

        def start_calibration(body: bytes) -> dict:
            """位置合わせ。{"area": true} なら、囲んだ遊ぶ範囲に届くように、測る角度を自動で決めて行う。"""
            by_area = bool(_json_body(body).get("area"))
            known = list(cal.points) if cal is not None else []
            target: Target | None = None
            if by_area:
                if not cfg.play.play_area:
                    raise ValueError("先に、映像の上で遊ぶ範囲を囲んで保存してください")
                target = Target(drawn_area(cfg, size), size, cfg.servo.actuation_range, cfg.calibration.grid, never_lit(cfg, size))
                if known:
                    target.angles(known)  # 測れない囲み方なら、始める前に断る
            with maint.lock:
                if maint.mode == "calibrating":
                    raise ValueError("位置合わせはすでに実行中です")
                maint.mode, maint.message, maint.result = "calibrating", "準備しています", None
                maint.cancel.clear()
            reboots_before = shared.reboot_count

            def check_abort() -> None:
                if stop.is_set() or maint.cancel.is_set():
                    raise CalibrationAborted("中止しました。前の位置合わせの結果はそのまま残っています")
                if shared.reboot_count != reboots_before:
                    why = reset_text(shared.reboots[-1]) if shared.reboots else ""
                    raise CalibrationAborted(f"途中で ESP32 が再起動したので、中止しました（{why}）。電源を確認してください")

            def watch(frame, people: bool = False) -> str | None:
                """光がどこに写るか分からないときの見張り。映像のどこかに猫や人がいれば、その名前を返す。

                people: 「人がいる間は消す」を切っていても、人がいれば待つか（光を探して部屋のあちこちを照らすとき）。
                """
                check_abort()
                live, _ = split_still(time.monotonic(), frame, detector.detect(frame), None)
                labels = {x.label for x in live}
                return "猫" if "cat" in labels else "人" if "person" in labels and (people or cfg.play.person_safety) else None

            seen: list[tuple[float, str, Rect]] = []  # 最近見つけた猫と人（いつまで「いる」とみなすか, 名前, 枠）

            def watch_spot(frame, spot: Point) -> str | None:
                """これから光を当てる所のそばに猫や人がいれば、その名前を返す。「人がいる間は消す」を切っていれば、人では止めない。

                カメラとレーザーは隣にあるので、映像の上で離れていれば、光の通り道からも離れている。
                """
                check_abort()
                now = time.monotonic()
                live, _ = split_still(now, frame, detector.detect(frame), target.lit)
                seen[:] = [x for x in seen if x[0] > now]
                seen.extend((now + 1.0, "猫", x.box) for x in live if x.label == "cat")
                if cfg.play.person_safety:  # 人の検出は途切れやすいので、長めに覚えておく
                    seen.extend((now + CLEAR_HOLD_S, "人", x.box) for x in live if x.label == "person")
                near = SPOT_NEAR * size[0]
                return next((who for _, who, box in seen if point_in_rect(spot, expand_rect(box, near))), None)

            def worker() -> None:
                nonlocal cal
                s = cfg.servo
                before = {k: getattr(s, k) for k in SERVO_LIMITS}
                try:
                    if by_area:  # 測っている間だけ可動範囲を広げる（どこまで動かすかは target が決める）
                        s.pan_min = s.tilt_min = 0.0
                        s.pan_max = s.tilt_max = s.actuation_range
                    try:
                        new_cal = calibrate_with(
                            cfg, camera, laser, pantilt, progress=maint.set_message,
                            on_frame=preview.update if preview is not None else None, watch=watch,
                            target=target, known=known, watch_spot=watch_spot,
                            watch_search=lambda frame: watch(frame, people=True),
                        )
                    finally:
                        for k, v in before.items():
                            setattr(s, k, v)
                    if by_area:  # 光が写った角度を、そのまま可動範囲にする
                        save_ui_settings(cfg, "servo", limits_of([p[2:] for p in new_cal.points]))
                    cal = new_cal
                    set_up_play()
                    result = {
                        "ok": True, "points": len(new_cal.points), "rms_px": round(new_cal.rms_px, 1),
                        "latency_ms": round(new_cal.latency_s * 1000),
                    }
                    log.info("操作画面からの位置合わせが終わりました: %s", result)
                except CalibrationAborted as e:
                    log.warning("位置合わせを中止しました: %s", e)
                    result = {"ok": False, "error": str(e)}
                except Exception as e:  # 失敗しても遊びは前の状態のまま続ける
                    log.exception("位置合わせに失敗しました")
                    result = {"ok": False, "error": str(e)}
                finally:
                    laser.off()
                with maint.lock:
                    maint.mode, maint.message, maint.result = None, "", result

            threading.Thread(target=worker, name="calibrate", daemon=True).start()
            return {"ok": True}

        def cancel_calibration(_: bytes) -> dict:
            maint.cancel.set()
            return {"ok": True}

        def aim(body: bytes) -> dict:
            data = _json_body(body)
            s = cfg.servo
            pan = float(data.get("pan", pantilt.pan))
            tilt = float(data.get("tilt", pantilt.tilt))
            want_laser = bool(data.get("laser", False))
            # サーボの羽根を付けるときなど、しばらく同じ向きで止めておきたいときは hold_s で延ばせる
            hold = min(max(float(data.get("hold_s", AIM_IDLE_S)), 1.0), AIM_HOLD_MAX_S)
            with maint.lock:
                if maint.mode == "calibrating":
                    raise ValueError("位置合わせ中です")
                maint.mode = "aim"
                maint.last_aim = time.monotonic()
                maint.aim_laser = want_laser
                maint.aim_hold = hold
            # 調整中は保存済みの可動範囲を超えて動かせる（範囲を広げるため）。サーボの物理的な範囲には収める
            pan = min(max(pan, 0.0), s.actuation_range)
            tilt = min(max(tilt, 0.0), s.actuation_range)
            saved = (s.pan_min, s.pan_max, s.tilt_min, s.tilt_max)
            s.pan_min, s.pan_max, s.tilt_min, s.tilt_max = 0.0, s.actuation_range, 0.0, s.actuation_range
            try:
                pantilt.move(pan, tilt)
            finally:
                s.pan_min, s.pan_max, s.tilt_min, s.tilt_max = saved
            laser.set(want_laser)
            return {"ok": True, "pan": pantilt.pan, "tilt": pantilt.tilt}

        def stop_aim(_: bytes = b"") -> dict:
            with maint.lock:
                if maint.mode == "aim":
                    maint.mode = None
            laser.off()
            pantilt.release()
            return {"ok": True}

        def refresh_area() -> float:
            """範囲・禁止エリア・可動範囲を変えた後に、遊ぶ範囲を求め直す。囲んだ所のうち届く割合を返す。"""
            p = play
            area, covered = play_area(cfg, cal, size) if cal is not None else ([], 0.0)
            if p is None or not area:
                set_up_play()
            else:  # 遊んでいる最中・休憩中でも、続きのまま入れ替える
                p.covered = covered
                if area != p.area:
                    p.area = area
                    p.behavior.set_area(area)
            return covered

        def save_servo_limits(body: bytes) -> dict:
            data = _json_body(body)
            s = cfg.servo
            values = {k: float(data[k]) for k in ("pan_min", "pan_max", "tilt_min", "tilt_max") if k in data}
            merged = {k: values.get(k, getattr(s, k)) for k in ("pan_min", "pan_max", "tilt_min", "tilt_max")}
            for axis in ("pan", "tilt"):
                lo, hi = merged[f"{axis}_min"], merged[f"{axis}_max"]
                if not 0 <= lo < hi <= s.actuation_range:
                    raise ValueError(f"{axis} の範囲が不正です（0 ≦ 最小 ＜ 最大 ≦ {s.actuation_range:g}）")
            merged["pan_home"] = (merged["pan_min"] + merged["pan_max"]) / 2
            merged["tilt_home"] = (merged["tilt_min"] + merged["tilt_max"]) / 2
            save_ui_settings(cfg, "servo", merged)
            refresh_area()
            log.info("操作画面から可動範囲を保存しました: %s", merged)
            return {"ok": True, **merged}

        def save_play_area(body: bytes) -> dict:
            """映像の上で囲んだ遊ぶ範囲を保存する。[] なら自動（レーザーが届く範囲の全体）に戻す。"""
            save_ui_settings(cfg, "play", {"play_area": _json_body(body).get("area")})
            covered = refresh_area()
            log.info("操作画面から遊ぶ範囲を保存しました（%d 点・届く割合 %.0f%%）", len(cfg.play.play_area), 100 * covered)
            return {"ok": True, "drawn": cfg.play.play_area, "covered": round(covered, 3), "enough": covered >= COVERED}

        def set_always_on(body: bytes) -> dict:
            """光りっぱなしのモードと、猫に合わせるモードを切り替える。"""
            save_ui_settings(cfg, "play", {"always_on": _json_body(body).get("on")})
            log.info("%sモードにしました", "光りっぱなしの" if cfg.play.always_on else "猫に合わせる")
            return {"ok": True, "always_on": cfg.play.always_on}

        def set_idle_lure(body: bytes) -> dict:
            """「猫に合わせる」で、猫がいない間も光って誘うか（on）と、そのときの動き（style）。送られた項目だけを変える。"""
            data = _json_body(body)
            values = {key: data[k] for k, key in (("on", "idle_lure"), ("style", "idle_lure_style")) if k in data}
            if not values:
                raise ValueError("変える項目がありません")
            save_ui_settings(cfg, "play", values)
            log.info("猫がいない間は%sようにしました（動き: %s）", "光って誘う" if cfg.play.idle_lure else "消して待つ", cfg.play.idle_lure_style)
            return {"ok": True, "idle_lure": cfg.play.idle_lure, "idle_lure_style": cfg.play.idle_lure_style}

        def set_timer(body: bytes) -> dict:
            """止める・始めるタイマー。{"kind": "stop", "in_min": 30}・{"kind": "start", "at": "18:00"}・{"kind": "stop", "cancel": true}。"""
            data = _json_body(body)
            if data.get("kind") not in ("stop", "start"):
                raise ValueError("kind は stop か start で指定してください")
            store.set_timer(data["kind"], None if data.get("cancel") else timer_time(data, dt.datetime.now()).timestamp())
            return {"ok": True, "timer": timer_status()}

        def set_person_safety(body: bytes) -> dict:
            """「猫に合わせる」で、人が写っている間は消すか。"""
            save_ui_settings(cfg, "play", {"person_safety": _json_body(body).get("on")})
            log.info("人がいる間は%sようにしました", "消す" if cfg.play.person_safety else "消さない")
            return {"ok": True, "person_safety": cfg.play.person_safety}

        def set_dark_safety(body: bytes) -> dict:
            """「猫に合わせる」で、部屋が暗すぎて見えない間は消すか。"""
            save_ui_settings(cfg, "play", {"dark_safety": _json_body(body).get("on")})
            log.info("部屋が暗すぎる間は%sようにしました", "消す" if cfg.play.dark_safety else "消さない")
            return {"ok": True, "dark_safety": cfg.play.dark_safety}

        def save_no_go_zones(body: bytes) -> dict:
            zones = normalize_zones(_json_body(body).get("zones"))
            save_ui_settings(cfg, "play", {"no_go_zones": zones})
            p = play
            if p is not None:  # 遊んでいる最中でもすぐ反映する
                p.behavior.set_no_go_zones(no_go_rects(cfg, size))
                refresh_area()  # 届く割合は、禁止エリアを除いて数える
            log.info("操作画面から禁止エリアを保存しました（%d 個）: %s", len(zones), zones)
            return {"ok": True, "zones": zones}

        def save_play_settings(body: bytes) -> dict:
            """動く時間帯・間欠運転・1 回の長さ・休憩。送られた項目だけを変える。"""
            data = _json_body(body)
            values = {k: data[k] for k in PLAY_TIMES if k in data}
            if not values:
                raise ValueError("変える項目がありません")
            try:
                save_ui_settings(cfg, "play", values)
            except TypeError as e:
                raise ValueError("数字で指定してください") from e
            p = play
            if p is not None:
                p.behavior.shorten_cooldown(time.monotonic())
            saved = {k: getattr(cfg.play, k) for k in PLAY_TIMES}
            log.info("操作画面から遊ぶ時間の設定を保存しました: %s", saved)
            return {"ok": True, **saved}

        def maintenance_actions() -> dict:
            actions = {
                "/api/calibrate": start_calibration,
                "/api/calibrate/cancel": cancel_calibration,
                "/api/aim": aim,
                "/api/aim/stop": stop_aim,
                "/api/servo-limits": save_servo_limits,
                "/api/always-on": set_always_on,
                "/api/idle-lure": set_idle_lure,
                "/api/person-safety": set_person_safety,
                "/api/dark-safety": set_dark_safety,
                "/api/timer": set_timer,
                "/api/play-area": save_play_area,
                "/api/no-go-zones": save_no_go_zones,
                "/api/play-settings": save_play_settings,
            }
            if getattr(pantilt, "link", None) is not None:
                from . import firmware

                def update(body: bytes) -> dict:
                    log.info("操作画面からファームウェアの書き換えを受け付けました（%d バイト）", len(body))
                    return {"ok": True, **firmware.upload_firmware(cfg.esp32, body)}

                def reboot(_: bytes) -> dict:
                    firmware.reboot(cfg.esp32)
                    return {"ok": True}

                def motion(body: bytes) -> dict:
                    data = _json_body(body)
                    try:
                        speed, accel = int(data["speed"]), int(data["accel"])
                    except (KeyError, TypeError) as e:
                        raise ValueError("speed と accel を数字で送ってください") from e
                    firmware.set_motion(cfg.esp32, speed, accel)
                    return {"ok": True}

                def find(_: bytes) -> dict:
                    return {"ok": True, **search_esp32(any_device=True)}

                actions.update({
                    "/api/esp32/firmware": update, "/api/esp32/reboot": reboot,
                    "/api/esp32/motion": motion, "/api/esp32/find": find,
                })
            return actions

        link = getattr(pantilt, "link", None)
        port = web_port if web_port is not None else cfg.runtime.web_port
        if port:
            from .preview import PreviewServer

            preview = PreviewServer(
                port, status=status, set_enabled=store.set_enabled, actions=maintenance_actions(),
                files={"/calibration.jpg": lambda: cfg.resolve(cfg.calibration.path).with_suffix(".jpg")},
            )

        # ---------------------------------------------------------------- 映像

        def poll_esp32() -> dict | None:
            """ESP32 の状態を取得して覚える。"""
            st = link.status() if link is not None else None
            reboot = None
            with shared.lock:
                prev = shared.last_status
                shared.esp32 = {"online": st is not None, **(st or {})}
                if st is not None:  # つながらない間（再起動中など）は、前に分かったことを保つ
                    shared.camera_down = st.get("camera", 1) == 0  # 0.3.x までは camera の項目がない
                    if prev is not None and rebooted(prev, st):
                        last = st.get("last") or {}
                        reboot = {
                            "at": dt.datetime.now().isoformat(timespec="seconds"),
                            "reset": st.get("reset", ""),  # 0.4.x までは理由が分からない
                            "moving": bool(last.get("known") and last.get("moving")),
                        }
                        shared.reboots.append(reboot)
                        shared.reboot_count += 1
                    shared.last_status = st
            if reboot is not None:
                log.warning("ESP32 が再起動しました（%s）", reset_text(reboot))
            if st is not None and book is not None:
                book.remember(cfg.esp32.host, str(st.get("mac", "")))
            return st

        def search_esp32(any_device: bool = False) -> dict:
            """LAN の中で ESP32 を探し、見つかったらそこへつなぎ替える。

            any_device: まだ一度もつながったことがなくても、1 台だけ見つかればそれを使う（操作画面のボタンを押したとき）。
            """
            assert book is not None and link is not None
            before = cfg.esp32.host
            found = scan(book.configured, cfg.esp32.http_port)
            if not found and before != book.configured:
                found = scan(before, cfg.esp32.http_port)
            same = [d for d in found if book.device and device_id(d["mac"]) == book.device]
            pick = same or (found if any_device else [])
            if not pick:
                raise RuntimeError("見つかりませんでした。ESP32 の電源と LAN・Wi-Fi を確認してください")
            if len(pick) > 1 and before not in [d["host"] for d in pick] and not same:
                raise RuntimeError("cat-toy の ESP32 が複数見つかりました: " + "、".join(d["host"] for d in pick))
            host = before if before in [d["host"] for d in pick] else pick[0]["host"]
            if host != before:
                log.info("ESP32 の場所が変わりました: %s → %s", before, host)
                cfg.esp32.host = host
                link.set_host(host)
            poll_esp32()
            return {"host": host, "changed": host != before}

        def vision_mode(now: float, p: PlaySetup | None) -> str:
            if p is None or not store.enabled or resting(now):
                return "off"
            if cfg.play.always_on or p.behavior.mode is Mode.COOLDOWN:  # 光りっぱなしでは、猫や人の判定を使わない
                return "off"
            if p.behavior.mode in (Mode.PLAY, Mode.FINISH) or p.tracker.state_at(now) is not None:
                return "active"
            return "standby"

        def vision_loop() -> None:
            from .preview import draw_overlay

            last = time.monotonic()
            gate = MotionGate()
            checked_at = -1e9  # 待機中に、最後に認識した時刻
            try:
                while not stop.is_set():
                    if maint.mode == "calibrating":  # カメラは位置合わせ側が使う
                        stop.wait(0.2)
                        continue
                    started = time.monotonic()
                    p = play
                    mode = vision_mode(started, p)
                    viewing = preview is not None and preview.has_viewers()
                    if shared.camera_down:  # 映像は来ない。操作画面（ファームウェアの書き換えなど）は動かし続ける
                        mode, viewing = "off", False
                    with shared.lock:
                        shared.vision = mode
                    if mode == "off" and not viewing:
                        shared.video_lost = False  # 映像を取りに行っていない間は「届かない」と言わない
                        camera.set_streaming(False)
                        stop.wait(0.5)
                        continue
                    camera.set_streaming(mode == "active" or viewing)
                    try:
                        frame, arrived = camera.read_with_time()
                    except (OSError, RuntimeError) as e:
                        if link is None:  # つないであるカメラ: 開き直しが要るので、止めて再起動に任せる
                            raise
                        poll_esp32()
                        if shared.camera_down:
                            log.warning("ESP32 のカメラが動いていません。カメラのケーブルを確認してください")
                        elif not shared.video_lost:
                            log.warning("ESP32 の映像が取れません。届くまで待ちます: %s", e)
                        with shared.lock:
                            shared.video_lost = not shared.camera_down
                        stop.wait(VIDEO_RETRY_S)
                        continue
                    if shared.video_lost:
                        log.info("ESP32 の映像が戻りました")
                    if maint.mode == "calibrating":
                        continue
                    dark = cfg.play.dark_safety and too_dark(shared.esp32, cfg.camera.min_level)  # 暗くても止めないなら、見えるかもしれないので調べ続ける
                    look = mode != "off" and not dark
                    if mode == "standby":
                        moved = gate.moved(frame)
                        # 光って誘っている間は、来た猫に光が当たる前に気づけるように、毎回調べる
                        look = look and (moved or cfg.play.idle_lure or started - checked_at >= cfg.runtime.standby_interval_s)
                    else:
                        gate.reset()
                    dets: list[Detection] = []
                    stills: list[Detection] = []
                    if look:
                        t0 = time.monotonic()
                        found = detector.detect(frame) if mode == "standby" else detect_fast(frame)
                        dets, stills = split_still(started, frame, found, p.area if p else None)
                        ms = (time.monotonic() - t0) * 1000
                        shared.detect_ms = 0.9 * shared.detect_ms + 0.1 * ms if shared.detect_ms else ms
                        checked_at = started
                    now = time.monotonic()
                    if p is not None and (look or dark):
                        # 実際に撮影されたおおよその時刻。暗くて露光を延ばしている間は、その分だけ前になる
                        t = arrived - p.latency - max(0.0, camera.frame_interval_s - NORMAL_INTERVAL_S) / 2
                        p.tracker.update(t, [x for x in dets if x.label == "cat"], [x for x in stills if x.label == "cat"])
                    with shared.lock:
                        shared.video_lost = False
                        if mode != "off":
                            shared.frame_at = arrived
                        if any(x.label == "person" for x in dets):
                            shared.person.seen(arrived)
                        for x in stills:
                            shared.ignored_at[x.label] = arrived
                        shared.fps = 0.8 * shared.fps + 0.2 / max(now - last, 1e-3)
                        cmd, fps = shared.cmd, shared.fps
                    last = now
                    if viewing:
                        img = draw_overlay(
                            frame, p.area if p else None, dets, p.tracker.state_at(now) if p else None, cmd,
                            p.goal if p else None, cfg.play.keepout_margin,
                            f"{mode} {fps:.1f}fps {detector.provider}" + (f" played {p.behavior.played_s:.0f}s" if p else ""),
                        )
                        preview.update(img)
                    if mode == "standby":
                        r = cfg.runtime
                        every = min(r.standby_check_s, r.standby_interval_s) if r.standby_check_s > 0 else r.standby_interval_s
                        stop.wait(max(0.0, every - (time.monotonic() - started)))
            except BaseException as e:  # 制御ループ側で検知して安全に止める
                shared.error = e
                stop.set()

        threads.append(threading.Thread(target=vision_loop, name="vision", daemon=True))

        if link is not None:

            def esp32_poll_loop() -> None:
                """ESP32 の状態を 1 秒ごとに取得する。本体のボタンが押されたら ON/OFF を切り替える。"""
                last_button: int | None = None
                online_at, searched_at = time.monotonic(), -1e9
                while not stop.wait(1.0):
                    st = poll_esp32()
                    now = time.monotonic()
                    if st is None:
                        if book is not None and book.device and now - online_at > SEARCH_AFTER_S and now - searched_at > SEARCH_EVERY_S:
                            log.info("ESP32 とつながらないので、LAN の中を探します")
                            try:
                                search_esp32()
                            except (RuntimeError, ValueError) as e:
                                log.info("%s", e)
                            searched_at = time.monotonic()
                        continue
                    online_at = now
                    button = int(st.get("button", 0))
                    if last_button is not None and button > last_button:
                        store.toggle()
                    last_button = button

            threads.append(threading.Thread(target=esp32_poll_loop, name="esp32-poll", daemon=True))

        for th in threads:
            th.start()

        log.info(
            "開始しました（画像 %dx%d, 認識 %s, %s, %s）",
            size[0], size[1], detector.provider,
            f"映像の遅れ {play.latency * 1000:.0f} ms" if play else "位置合わせ未実施",
            "ON" if store.enabled else "OFF",
        )

        # ---------------------------------------------------------------- 制御
        period = 1.0 / cfg.runtime.control_hz
        last_aim = time.monotonic()
        last_t = time.monotonic()
        next_tick = time.monotonic()
        while not stop.is_set():
            now = time.monotonic()
            dt_s, last_t = now - last_t, now
            p = play
            store.tick(time.time())
            interval.update(
                now, cfg.play.interval and store.enabled and is_active(cfg.play.hours, dt.datetime.now()),
                cfg.play.interval_on_s, cfg.play.interval_off_s,
            )
            with maint.lock:
                m_mode, idle, hold = maint.mode, now - maint.last_aim, maint.aim_hold
            if m_mode == "aim":
                # 可動範囲の調整中: サーボとレーザーは調整側が動かす。放っておかれたら安全側に戻す
                if idle > AIM_LASER_S:
                    laser.off()
                if idle > hold:
                    stop_aim()
                cmd = Command(laser.is_on, None, Mode.IDLE, None, "可動範囲の調整中")
            elif m_mode == "calibrating":
                cmd = Command(False, None, Mode.IDLE, None, "位置合わせ中")
            elif p is None:
                cmd = Command(False, None, Mode.IDLE, None, "位置合わせが必要です" if cal is None else "囲んだ範囲にレーザーが届きません")
                laser.set(False)
            else:
                always, rest = cfg.play.always_on, resting(now)
                if not always or not store.enabled or rest:
                    roamer.stop()
                if always and store.enabled:
                    cmd = Command(False, None, Mode.IDLE, None, rest) if rest else roamer.step(now, p.area, p.behavior.no_go)
                elif store.enabled:
                    cat = p.tracker.state_at(now)
                    with shared.lock:
                        person = shared.person.present(now)
                        stale = now - shared.frame_at > VIDEO_STALE_S
                        dark = cfg.play.dark_safety and too_dark(shared.esp32, cfg.camera.min_level)
                    blocked = "映像が途切れたため消灯" if stale else "暗すぎて見えないため消灯" if dark else None
                    cmd = p.behavior.step(now, cat, person, rest is None, blocked, rest or "")
                    if cmd.mode is Mode.PLAY and cmd.target is not None:  # 点けられずに待っている間は数えない
                        store.add_play(dt_s)
                else:
                    cmd = Command(False, None, p.behavior.mode, None, "OFF")
                if cmd.target is not None:
                    pantilt.move(*p.cal.pixel_to_angles(*cmd.target))
                    last_aim = now
                laser.limited = not always and not cfg.play.idle_lure  # 光り続ける設定では、連続点灯の上限を使わない
                laser.set(cmd.laser_on)
                if cmd.laser_on and cmd.target is not None:
                    shared.dots.append((now, cmd.target))
            if m_mode is None and cmd.target is None and now - last_aim > cfg.servo.release_after_s:
                pantilt.release()
            with shared.lock:
                shared.cmd = cmd
            next_tick += period
            delay = next_tick - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            else:
                next_tick = time.monotonic()
        if shared.error is not None:
            raise shared.error
    finally:
        laser.close()  # 何があってもまずレーザーを消す
        stop.set()
        for th in threads:
            if th.is_alive():
                th.join(timeout=3.0)
        pantilt.close()
        camera.close()
        store.save()
        if preview is not None:
            preview.close()
        log.info("停止しました")
