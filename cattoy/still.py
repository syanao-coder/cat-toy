"""動かない物の見分け。椅子の服や棚の箱を「人」「猫」と見間違え続けても、遊びが止まったり始まったりしないようにする。"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass

import numpy as np

from .motion import CELL
from .tracker import Detection


@dataclass
class _Seen:
    label: str
    box: tuple[float, float, float, float]
    ref: np.ndarray  # 初めて見たときの映像（ます目の明るさ。数枚の平均）
    since: float
    last: float


def _iou(a, b) -> float:
    w, h = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    area = lambda r: (r[2] - r[0]) * (r[3] - r[1])  # noqa: E731
    return w * h / (area(a) + area(b) - w * h)


class StillObjects:
    """同じ場所に after_s 秒以上あり、その間まったく映像が変わらない検出を「動かない物」とみなす。

    枠の中のどこか 1 ますでも明るさが変われば、すぐに生き物として扱い、数え直す（迷ったら生き物とみなす）。
    検出が途切れ途切れでも、映像が変わっていなければ数え続ける。

    大きな変化は 1 枚で、小さな変化は直前の数枚の平均で見つける（1 枚だけだと、映像のざらつきと区別できない）。
    """

    # (明るさの変化の下限, ざらつきの何倍か, 上限)。上限より大きな変化は、ざらつきが強くても「変わった」とみなす
    ONE = (8.0, 14.0, 14.0)
    MEAN = (3.2, 14.0, 6.0)

    def __init__(self, after_s: float = 120.0, frames: int = 5, keep: int = 20):
        self.after_s = after_s
        self.keep = keep
        self._recent: deque[np.ndarray] = deque(maxlen=frames)
        self._seen: list[_Seen] = []

    @staticmethod
    def _differs(box, ref: np.ndarray, now: np.ndarray, limits: tuple[float, float, float], lit: np.ndarray) -> bool:
        d = now - ref
        d -= np.median(d)  # 画面全体の明るさの変化は除く
        noise = 1.48 * float(np.median(np.abs(d)))
        d[lit] = 0.0
        limit = min(max(limits[0], limits[1] * noise), limits[2])
        h, w = now.shape
        x1, y1 = max(int(box[0] // CELL), 0), max(int(box[1] // CELL), 0)
        x2, y2 = min(int(np.ceil(box[2] / CELL)), w), min(int(np.ceil(box[3] / CELL)), h)
        part = np.abs(d[y1:y2, x1:x2])
        return part.size == 0 or bool((part > limit).any())

    def split(
        self, t: float, bgr: np.ndarray, detections: list[Detection], dots: Iterable[tuple[float, float]] = ()
    ) -> tuple[list[Detection], list[Detection]]:
        """検出を（生き物かもしれない物, 動かない物）に分ける。検出がないときも、映像の平均のために毎回呼ぶ。

        dots: レーザーが少し前から今までに照らした所。光が通っただけで「変わった」とみなさないように、そのまわりは比べない。
        """
        if self.after_s <= 0:
            return list(detections), []
        import cv2

        h, w = bgr.shape[:2]
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
        small = cv2.resize(gray, (max(w // CELL, 1), max(h // CELL, 1)), interpolation=cv2.INTER_AREA)
        if self._recent and self._recent[0].shape != small.shape:
            self._recent.clear()
            self._seen.clear()
        self._recent.append(small)
        mean = np.mean(self._recent, axis=0)
        lit = np.zeros(small.shape, bool)
        for x, y in dots:
            i, j = max(int(y // CELL), 0), max(int(x // CELL), 0)
            lit[max(i - 1, 0):i + 2, max(j - 1, 0):j + 2] = True
        live, still = [], []
        for d in detections:
            near = [s for s in self._seen if s.label == d.label and _iou(s.box, d.box) >= 0.5]
            if any(self._differs(s.box, s.ref, small, self.ONE, lit) or self._differs(s.box, s.ref, mean, self.MEAN, lit) for s in near):  # 1 つでも変わっていれば、そこには何かいる
                self._seen = [s for s in self._seen if not any(s is n for n in near)]
                near = []
            if not near:
                self._seen = self._seen[-(self.keep - 1):] + [_Seen(d.label, d.box, mean, t, t)]
                live.append(d)
                continue
            for s in near:
                s.last = t
            (still if t - min(s.since for s in near) >= self.after_s else live).append(d)
        self._seen.sort(key=lambda s: s.last)  # いっぱいになったら、長く見ていない物から忘れる
        return live, still
