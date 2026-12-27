"""遊び方の判断（behavior・roam）から、サーボとレーザーへ渡す指令。"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .geometry import Point


class Mode(str, Enum):
    IDLE = "idle"
    PLAY = "play"
    FINISH = "finish"
    COOLDOWN = "cooldown"


class Move(str, Enum):
    LEAD = "lead"
    LURE = "lure"
    DART = "dart"
    FREEZE = "freeze"
    ESCAPE = "escape"
    HIDE = "hide"


@dataclass
class Command:
    laser_on: bool
    target: Point | None  # 照準（画像ピクセル座標）。None ならサーボを動かさない
    mode: Mode
    move: Move | None = None
    reason: str = ""
