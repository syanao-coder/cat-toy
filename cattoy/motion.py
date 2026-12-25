"""映像の変化の見張り。猫がいない間、重い認識をせずに「何か動いた」だけをすばやく調べる。"""

from __future__ import annotations

import numpy as np

CELL = 16  # 画像をこの大きさのます目に分け、明るさの平均で比べる（暗い部屋のざらつきは平均すると消える）


class MotionGate:
    """前の映像と比べて、どこかのます目の明るさが変わっていれば True を返す。"""

    def __init__(self, min_change: float = 4.0, noise_ratio: float = 6.0):
        self.min_change = min_change
        self.noise_ratio = noise_ratio
        self._prev: np.ndarray | None = None

    def reset(self) -> None:
        self._prev = None

    def moved(self, bgr: np.ndarray) -> bool:
        import cv2

        h, w = bgr.shape[:2]
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)  # 整数のまま平均すると、丸めでざらつきを小さく見誤る
        small = cv2.resize(gray, (max(w // CELL, 1), max(h // CELL, 1)), interpolation=cv2.INTER_AREA)
        prev, self._prev = self._prev, small
        if prev is None or prev.shape != small.shape:
            return False
        d = small - prev
        d -= np.median(d)  # 画面全体の明るさの変化（露光の調整など）は除く
        noise = 1.48 * float(np.median(np.abs(d)))
        return bool((np.abs(d) > max(self.min_change, self.noise_ratio * noise)).any())
