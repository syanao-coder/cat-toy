"""設定ファイル（TOML）の読み込み。

すべての項目に既定値があり、config.toml には変更したい項目だけを書けばよい。
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from . import schedule
from .geometry import crosses_itself

log = logging.getLogger(__name__)

@dataclass
class Esp32Config:
    """カメラ付き ESP32（firmware/cattoy_esp32）との接続。"""

    host: str = ""  # ESP32 の IP アドレス（ルーターで固定しておく）
    http_port: int = 80  # 静止画・状態
    stream_port: int = 81  # 映像（MJPEG）
    udp_port: int = 4210  # サーボ・レーザーの指令
    key: str = ""  # ファームウェアの CATTOY_KEY と同じ文字列（空なら照合しない）
    found_path: str = "esp32.json"  # LAN の中で見つけた ESP32 の場所の保存先（IP アドレスが変わっても続けるため）


@dataclass
class CameraConfig:
    backend: str = "esp32"  # "esp32" | "picamera2" | "opencv"
    device: str | int = 0  # opencv のときのデバイス番号 or 動画ファイル
    width: int = 640
    height: int = 480
    min_level: int = 24  # ESP32 が感度と露光を上限まで上げても、画面の明るさ（目標は約 60）がこれより低ければ「暗すぎる」とみなして遊ばない
    hflip: bool = False
    vflip: bool = False


@dataclass
class DetectorConfig:
    model_path: str = "models/yolo11n.onnx"
    input_size: int = 320
    conf_threshold: float = 0.35
    iou_threshold: float = 0.45
    threads: int = 4
    device: str = "auto"  # "auto"（GPU があれば GPU）| "cuda" | "cpu"
    # この家の猫を覚えさせた、猫専用のモデル。ファイルがあれば毎回これで猫を探し、
    # 重い model_path のほう（人と、ふつうの猫）は person_interval_s ごとに調べる。なければ今までどおり model_path だけを使う
    cat_model_path: str = "models/cat.onnx"
    cat_conf_threshold: float = 0.5  # 低いと、スリッパや人の足を猫と間違えることがある
    person_interval_s: float = 0.2
    still_after_s: float = 120.0  # この秒数まったく変わらない「人」「猫」は、見間違い（服や箱）とみなす。0 なら使わない


@dataclass
class ServoConfig:
    backend: str = "esp32"  # "esp32" | "pca9685" | "gpio" | "mock"
    pan_channel: int = 0  # PCA9685 のチャンネル
    tilt_channel: int = 1
    pan_gpio: int = 12  # backend="gpio" のときの GPIO 番号 (BCM)
    tilt_gpio: int = 13
    pan_min: float = 30.0  # 可動範囲（度）。ハードウェアテストで確認して狭める
    pan_max: float = 150.0
    tilt_min: float = 30.0
    tilt_max: float = 150.0
    pan_home: float = 90.0
    tilt_home: float = 90.0
    min_pulse_us: int = 500
    max_pulse_us: int = 2500
    actuation_range: float = 180.0
    release_after_s: float = 3.0  # レーザー消灯が続いたらサーボの保持を解除（ジッタ・発熱対策）


@dataclass
class LaserConfig:
    backend: str = "esp32"  # "esp32" | "gpio" | "mock"
    gpio: int = 17  # backend="gpio" のときの GPIO 番号 (BCM)
    active_high: bool = True
    max_on_s: float = 900.0  # 連続点灯の上限（安全装置）


@dataclass
class CalibrationConfig:
    path: str = "calibration.json"
    grid: int = 9  # パン・チルトそれぞれの格子点数（9×9=81 点で約 2 分）
    settle_s: float = 0.5  # サーボ移動後の待ち時間
    poly_degree: int = 5  # 点が少ないときは自動で下げる
    min_dot_intensity: int = 60  # レーザー点灯・消灯の差分の最小値（0〜1020）
    min_points: int = 12  # 見つかった点がこれより少なければ、結果を使わない
    max_rms_px: float = 25.0  # 誤差がこれより大きければ、結果を使わない（狙いと違う所を照らすため）


@dataclass
class PlayConfig:
    # --- セッション ---
    session_max_s: float = 600.0  # 1回の遊びの最大時間
    cooldown_s: float = 1800.0  # 遊んだ後の休憩時間（0 なら休憩せず、猫がいる限り続ける）
    start_delay_s: float = 0.6  # 猫がこの秒数見え続けて、
    start_hits: int = 4  # この回数以上見つかったら開始（誤検出対策）
    lost_timeout_s: float = 4.0  # 猫を見失ってこの秒数でレーザー停止
    reset_after_s: float = 300.0  # 猫がこの秒数いなければ遊んだ時間をリセット
    # 動作する時間帯。空文字なら常時。"月火水木金 18:00-22:00, 土日 10:00-22:00" のように、いくつでも曜日ごとに書ける
    active_hours: str = "07:00-23:00"
    hours_on: bool = True  # 時間帯の外では止める。False なら、active_hours を残したまま、いつでも動かす（操作画面で切り替えられる）
    # 間欠運転: interval_on_s 動かして interval_off_s 休む、をくり返す（光りっぱなしでも効く）。使う間は session_max_s と cooldown_s を使わない
    interval: bool = False
    interval_on_s: float = 600.0
    interval_off_s: float = 1200.0
    person_safety: bool = True  # 人を検出している間はレーザー消灯（操作画面で切り替えられる）
    dark_safety: bool = True  # 部屋が暗すぎて猫も人も見えない間はレーザー消灯（操作画面で切り替えられる）。False でも、見えないので光をよけられない
    idle_lure: bool = False  # 猫がいない間も、消さずに動き続けて誘う（カメラに写らない所にいる猫を呼ぶ）。操作画面で切り替えられる
    idle_lure_style: str = "sway"  # 誘うときの動き。"sway"（1 か所でゆらゆら。場所は変えない）| "roam"（広く動き回る）
    # 光りっぱなし: 猫や人の判定を使わず、点けたまま動かし続ける（遊ぶ範囲・禁止エリア・動作時間帯だけ守る）。操作画面で切り替えられる
    always_on: bool = False

    # --- 距離（猫の体長を 1 とした倍率）---
    keepout_margin: float = 0.35  # 猫の外接矩形をこれだけ広げた範囲には、レーザーから近づかない（飛びつかれたら、点けたまま逃げる）
    lead_distance: float = 1.5  # 走っている猫の前方どれだけ先に置くか
    lure_distance: float = 1.5  # 止まっている猫の前方どれだけ先で誘うか
    dart_distance: float = 2.0  # 素早く逃げるときの距離
    stray_distance: float = 2.4  # 猫からこれより離れたら、待つか近くへ戻る（猫を置いていかない）
    wiggle_amplitude: float = 0.25  # その場でちょろちょろ動く振幅

    # --- 速さ（体長/秒）---
    creep_speed: float = 0.8
    move_speed: float = 2.5
    dart_speed: float = 7.0
    chase_threshold: float = 0.8  # 猫がこれ以上の速さなら「追いかけ中」とみなす
    flee_probability: float = 0.7  # 猫が飛びかかってきたとき逃げる確率（残りはわざと捕まえさせる）

    # --- 領域（画像サイズで正規化した 0〜1 の座標）---
    # 遊ぶ範囲（多角形）。空なら位置合わせで届いた範囲の全体。操作画面の映像の上で囲んで設定できる
    play_area: list[list[float]] = field(default_factory=list)
    finish_point: list[float] = field(default_factory=list)  # 終了時にここへ誘導（おもちゃ・おやつの場所など）
    # 禁止エリア: レーザーを当てない四角 [左, 上, 右, 下] の並び（窓・テレビ・ソファなど）。操作画面の映像の上で設定できる
    no_go_zones: list[list[float]] = field(default_factory=list)
    no_go_margin: float = 0.02  # 禁止エリアを、画像の幅に対してこの割合だけ広げて避ける（サーボの遅れ・位置合わせの誤差の分）

    @property
    def hours(self) -> str:
        """いま効いている時間帯。時間帯で止めない設定なら ""（いつでも）。"""
        return self.active_hours if self.hours_on else ""


@dataclass
class RuntimeConfig:
    control_hz: float = 50.0
    web_port: int = 8080  # 操作画面（スマホ用）のポート。0 なら無効
    standby_interval_s: float = 1.0  # 猫がいない間は、この間隔でだけ認識する（負荷を下げる）
    standby_check_s: float = 0.2  # その合間も、この間隔で映像の変化だけを見て、動く物があればすぐ認識する（0 なら見ない）
    state_path: str = "state.json"  # ON/OFF と遊んだ記録の保存先
    settings_path: str = "settings.json"  # 操作画面で変えた設定（サーボの可動範囲など）の保存先


@dataclass
class Config:
    esp32: Esp32Config = field(default_factory=Esp32Config)
    camera: CameraConfig = field(default_factory=CameraConfig)
    detector: DetectorConfig = field(default_factory=DetectorConfig)
    servo: ServoConfig = field(default_factory=ServoConfig)
    laser: LaserConfig = field(default_factory=LaserConfig)
    calibration: CalibrationConfig = field(default_factory=CalibrationConfig)
    play: PlayConfig = field(default_factory=PlayConfig)
    runtime: RuntimeConfig = field(default_factory=RuntimeConfig)
    base_dir: Path = field(default_factory=Path.cwd)

    def resolve(self, path: str) -> Path:
        """設定ファイルからの相対パスを解決する。"""
        p = Path(path).expanduser()
        return p if p.is_absolute() else self.base_dir / p


_SECTIONS: dict[str, type] = {
    "esp32": Esp32Config,
    "camera": CameraConfig,
    "detector": DetectorConfig,
    "servo": ServoConfig,
    "laser": LaserConfig,
    "calibration": CalibrationConfig,
    "play": PlayConfig,
    "runtime": RuntimeConfig,
}


def _fill(cls: type, data: dict[str, Any], section: str) -> Any:
    names = {f.name for f in dataclasses.fields(cls)}
    unknown = set(data) - names
    if unknown:
        raise ValueError(f"[{section}] に不明な設定項目があります: {', '.join(sorted(unknown))}")
    return cls(**data)


def load_config(path: str | Path | None) -> Config:
    if path is None:
        return Config()
    path = Path(path)
    with path.open("rb") as f:
        raw = tomllib.load(f)
    kwargs: dict[str, Any] = {}
    for key, value in raw.items():
        if key not in _SECTIONS:
            raise ValueError(f"不明なセクションです: [{key}]")
        kwargs[key] = _fill(_SECTIONS[key], value, key)
    cfg = Config(**kwargs, base_dir=path.resolve().parent)
    schedule.parse(cfg.play.active_hours)  # 書式チェック
    lure_style(cfg.play.idle_lure_style)
    cfg.play.play_area = normalize_area(cfg.play.play_area)
    cfg.play.no_go_zones = normalize_zones(cfg.play.no_go_zones)
    return cfg


def _coerce(value: str, current: Any, name: str) -> Any:
    try:
        if isinstance(current, bool):
            v = value.strip().lower()
            if v in ("1", "true", "yes", "on"):
                return True
            if v in ("0", "false", "no", "off"):
                return False
            raise ValueError(value)
        if isinstance(current, int):
            return int(value)
        if isinstance(current, float):
            return float(value)
        if isinstance(current, list):
            return json.loads(value)
    except ValueError as e:
        raise ValueError(f"環境変数 {name} の値が不正です: {value!r}") from e
    return value


def apply_env(cfg: Config, environ: Mapping[str, str]) -> list[str]:
    """環境変数 CATTOY_<セクション>_<項目>（例: CATTOY_ESP32_HOST）で設定を上書きする。

    コンテナ（QNAP Container Station のアプリケーションの YAML など）から設定ファイルなしで動かすため。
    """
    applied = []
    for section, cls in _SECTIONS.items():
        obj = getattr(cfg, section)
        for f in dataclasses.fields(cls):
            name = f"CATTOY_{section}_{f.name}".upper()
            if name in environ:
                current = getattr(obj, f.name)
                if section == "camera" and f.name == "device":  # 数字ならデバイス番号、それ以外はファイル名・URL
                    value: Any = int(environ[name]) if environ[name].isdigit() else environ[name]
                else:
                    value = _coerce(environ[name], current, name)
                setattr(obj, f.name, value)
                applied.append(name)
    return applied


MAX_NO_GO_ZONES = 20
_MIN_ZONE_SIZE = 0.01


def normalize_zones(raw: Any) -> list[list[float]]:
    """禁止エリアの一覧を確かめて、[左, 上, 右, 下]（0〜1、左＜右・上＜下）にそろえる。おかしければ ValueError。"""
    if not isinstance(raw, list):
        raise ValueError("禁止エリアは [[左, 上, 右, 下], ...] の形で指定してください")
    if len(raw) > MAX_NO_GO_ZONES:
        raise ValueError(f"禁止エリアは {MAX_NO_GO_ZONES} 個までです")
    zones = []
    for i, z in enumerate(raw, 1):
        try:
            x1, y1, x2, y2 = (float(v) for v in z)
        except (TypeError, ValueError):
            raise ValueError(f"禁止エリア {i} は 4 つの数（左, 上, 右, 下）で指定してください") from None
        if not all(-1e-6 <= v <= 1 + 1e-6 for v in (x1, y1, x2, y2)):
            raise ValueError(f"禁止エリア {i} の座標は 0〜1 で指定してください")
        x1, x2 = sorted((min(max(x1, 0.0), 1.0), min(max(x2, 0.0), 1.0)))
        y1, y2 = sorted((min(max(y1, 0.0), 1.0), min(max(y2, 0.0), 1.0)))
        if x2 - x1 < _MIN_ZONE_SIZE or y2 - y1 < _MIN_ZONE_SIZE:
            raise ValueError(f"禁止エリア {i} が小さすぎます")
        zones.append([round(x1, 4), round(y1, 4), round(x2, 4), round(y2, 4)])
    return zones


MAX_AREA_POINTS = 40


def normalize_area(raw: Any) -> list[list[float]]:
    """遊ぶ範囲（0〜1 の座標の多角形）を確かめる。[] は自動（位置合わせで届いた範囲の全体）。おかしければ ValueError。"""
    if not isinstance(raw, list):
        raise ValueError("遊ぶ範囲は [[横, 縦], ...] の形で指定してください")
    if not raw:
        return []
    if not 3 <= len(raw) <= MAX_AREA_POINTS:
        raise ValueError(f"遊ぶ範囲は 3〜{MAX_AREA_POINTS} 個の点で囲んでください")
    area = []
    for p in raw:
        try:
            x, y = (float(v) for v in p)
        except (TypeError, ValueError):
            raise ValueError("遊ぶ範囲の点は 2 つの数（横, 縦）で指定してください") from None
        if not (-1e-6 <= x <= 1 + 1e-6 and -1e-6 <= y <= 1 + 1e-6):
            raise ValueError("遊ぶ範囲の座標は 0〜1 で指定してください")
        area.append([round(min(max(x, 0.0), 1.0), 4), round(min(max(y, 0.0), 1.0), 4)])
    if crosses_itself([(x, y) for x, y in area]):
        raise ValueError("線が交差しています。交差しないように囲んでください")
    size = abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(area, [*area[1:], area[0]]))) / 2
    if size < 0.002:
        raise ValueError("囲んだ範囲が小さすぎます")
    return area


# 操作画面から変えてよい設定（セクション → 項目）
UI_EDITABLE = {
    "servo": ("pan_min", "pan_max", "tilt_min", "tilt_max", "pan_home", "tilt_home"),
    "play": (
        "always_on", "idle_lure", "idle_lure_style", "person_safety", "dark_safety", "play_area", "no_go_zones",
        "active_hours", "hours_on", "interval", "interval_on_s", "interval_off_s", "session_max_s", "cooldown_s",
    ),
}


def _seconds_between(name: str, lo: float, hi: float, or_none: bool = False) -> Callable[[Any], float]:
    """or_none: 0（なし）も許す。"""
    def check(raw: Any) -> float:
        value = float(raw)
        if not (lo <= value <= hi or or_none and value == 0):
            raise ValueError(f"{name}は {'0（なし）か ' if or_none else ''}{lo / 60:g}〜{hi / 60:g} 分で指定してください")
        return value

    return check


def _yes_no(raw: Any) -> bool:
    if not isinstance(raw, bool):
        raise ValueError("true か false で指定してください")
    return raw


def lure_style(raw: Any) -> str:
    if raw not in ("sway", "roam"):
        raise ValueError("誘うときの動きは sway（ゆらゆら）か roam（広く動き回る）で指定してください")
    return raw


# 保存・読み込みのときに値を確かめる関数（ないものは今の値と同じ型に変えるだけ）
_UI_CHECK = {
    ("play", "always_on"): _yes_no,
    ("play", "idle_lure"): _yes_no,
    ("play", "idle_lure_style"): lure_style,
    ("play", "person_safety"): _yes_no,
    ("play", "dark_safety"): _yes_no,
    ("play", "hours_on"): _yes_no,
    ("play", "play_area"): normalize_area,
    ("play", "no_go_zones"): normalize_zones,
    ("play", "active_hours"): schedule.normalize,
    ("play", "interval"): _yes_no,
    ("play", "interval_on_s"): _seconds_between("動かす長さ", 60, 12 * 3600),
    ("play", "interval_off_s"): _seconds_between("休む長さ", 60, 12 * 3600),
    ("play", "session_max_s"): _seconds_between("1 回の長さ", 60, 3600),
    ("play", "cooldown_s"): _seconds_between("休憩", 60, 12 * 3600, or_none=True),
}


def _ui_value(cfg: Config, section: str, key: str, value: Any) -> Any:
    check = _UI_CHECK.get((section, key))
    return check(value) if check else type(getattr(getattr(cfg, section), key))(value)


def apply_ui_settings(cfg: Config) -> None:
    """操作画面で保存した設定（settings.json）を反映する。設定ファイル・環境変数より優先する。"""
    path = cfg.resolve(cfg.runtime.settings_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except (OSError, ValueError) as e:
        log.warning("%s を読めません（無視します）: %s", path, e)
        return
    for section, values in data.items():
        for key, value in values.items():
            if key in UI_EDITABLE.get(section, ()):
                try:
                    setattr(getattr(cfg, section), key, _ui_value(cfg, section, key, value))
                except (TypeError, ValueError) as e:
                    log.warning("%s の %s.%s が不正なので無視します: %s", path, section, key, e)


def save_ui_settings(cfg: Config, section: str, values: Mapping[str, Any]) -> None:
    """操作画面で変えた設定を settings.json に保存し、cfg にも反映する。"""
    allowed = UI_EDITABLE.get(section, ())
    bad = set(values) - set(allowed)
    if bad:
        raise ValueError(f"操作画面からは変えられない項目です: {', '.join(sorted(bad))}")
    values = {k: _ui_value(cfg, section, k, v) for k, v in values.items()}  # 1 つでも不正なら、何も変えない
    path = cfg.resolve(cfg.runtime.settings_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        data = {}
    obj = getattr(cfg, section)
    for key, value in values.items():
        setattr(obj, key, value)
        data.setdefault(section, {})[key] = value
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def load_full_config(path: str | Path, environ: Mapping[str, str] | None = None) -> Config:
    """設定ファイル（なければ既定値）→ 環境変数 → 操作画面の設定 の順に重ねて読み込む。"""
    path = Path(path)
    environ = os.environ if environ is None else environ
    if path.exists():
        cfg = load_config(path)
    else:
        cfg = Config(base_dir=path.resolve().parent)
    applied = apply_env(cfg, environ)
    if applied:
        log.info("環境変数で設定しました: %s", ", ".join(applied))
    apply_ui_settings(cfg)
    schedule.parse(cfg.play.active_hours)
    lure_style(cfg.play.idle_lure_style)
    cfg.play.play_area = normalize_area(cfg.play.play_area)
    cfg.play.no_go_zones = normalize_zones(cfg.play.no_go_zones)
    return cfg
