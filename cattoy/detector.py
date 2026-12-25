"""YOLO（ONNX 形式）による猫・人の検出。

Ultralytics の YOLOv8 / YOLO11 を ONNX に書き出したモデルを onnxruntime で動かす。
onnxruntime-gpu が入っていて GPU（CUDA）が使えれば GPU で、そうでなければ CPU で実行する。
COCO データセットで学習済みのモデルがそのまま使える（cat = 15, person = 0）。
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

import numpy as np

from .config import DetectorConfig
from .tracker import Detection

log = logging.getLogger(__name__)

COCO_LABELS = {0: "person", 15: "cat"}
CAT_LABELS = {0: "cat"}  # 猫だけを覚えさせたモデル


def letterbox(img: np.ndarray, size: int) -> tuple[np.ndarray, float, tuple[int, int]]:
    """縦横比を保って size×size に縮小し、余白をグレーで埋める。"""
    import cv2

    h, w = img.shape[:2]
    scale = min(size / w, size / h)
    nw, nh = round(w * scale), round(h * scale)
    resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
    out = np.full((size, size, 3), 114, dtype=np.uint8)
    px, py = (size - nw) // 2, (size - nh) // 2
    out[py : py + nh, px : px + nw] = resized
    return out, scale, (px, py)


def nms(boxes: np.ndarray, scores: np.ndarray, iou_threshold: float) -> list[int]:
    order = scores.argsort()[::-1]
    keep: list[int] = []
    areas = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
    while order.size > 0:
        i = int(order[0])
        keep.append(i)
        rest = order[1:]
        xx1 = np.maximum(boxes[i, 0], boxes[rest, 0])
        yy1 = np.maximum(boxes[i, 1], boxes[rest, 1])
        xx2 = np.minimum(boxes[i, 2], boxes[rest, 2])
        yy2 = np.minimum(boxes[i, 3], boxes[rest, 3])
        inter = np.clip(xx2 - xx1, 0, None) * np.clip(yy2 - yy1, 0, None)
        iou = inter / (areas[i] + areas[rest] - inter + 1e-9)
        order = rest[iou <= iou_threshold]
    return keep


def decode_yolo(
    output: np.ndarray,
    conf_threshold: float,
    iou_threshold: float,
    scale: float,
    pad: tuple[int, int],
    labels: dict[int, str] = COCO_LABELS,
) -> list[Detection]:
    """YOLOv8/11 の出力 (1, 4+クラス数, N) を元画像座標の検出結果に変換する。"""
    pred = np.asarray(output)[0]
    if pred.shape[0] < pred.shape[1]:
        pred = pred.T  # → (N, 4+クラス数)
    cls_scores = pred[:, 4:]
    cls = cls_scores.argmax(axis=1)
    conf = cls_scores[np.arange(len(cls)), cls]
    wanted = np.isin(cls, list(labels)) & (conf >= conf_threshold)
    if not wanted.any():
        return []
    xywh, cls, conf = pred[wanted, :4], cls[wanted], conf[wanted]
    boxes = np.empty_like(xywh)
    boxes[:, 0] = xywh[:, 0] - xywh[:, 2] / 2
    boxes[:, 1] = xywh[:, 1] - xywh[:, 3] / 2
    boxes[:, 2] = xywh[:, 0] + xywh[:, 2] / 2
    boxes[:, 3] = xywh[:, 1] + xywh[:, 3] / 2
    boxes[:, [0, 2]] = (boxes[:, [0, 2]] - pad[0]) / scale
    boxes[:, [1, 3]] = (boxes[:, [1, 3]] - pad[1]) / scale
    out: list[Detection] = []
    for c in np.unique(cls):
        idx = np.where(cls == c)[0]
        for k in nms(boxes[idx], conf[idx], iou_threshold):
            i = idx[k]
            out.append(Detection(labels[int(c)], float(conf[i]), tuple(float(v) for v in boxes[i])))
    return out


def choose_providers(available: list[str], device: str) -> list[str]:
    """onnxruntime の実行先を選ぶ。GPU が使えなければ CPU にする。"""
    if device not in ("auto", "cuda", "cpu"):
        raise ValueError(f"detector.device が不正です: {device}（auto / cuda / cpu）")
    if device != "cpu" and "CUDAExecutionProvider" in available:
        return ["CUDAExecutionProvider", "CPUExecutionProvider"]
    if device == "cuda":
        log.warning("GPU（CUDA）が使えないため CPU で認識します。コンテナに GPU が割り当てられているか確認してください")
    return ["CPUExecutionProvider"]


class YoloOnnxDetector:
    def __init__(
        self,
        model_path: str | Path,
        input_size: int = 320,
        conf_threshold: float = 0.35,
        iou_threshold: float = 0.45,
        threads: int = 4,
        device: str = "auto",
        labels: dict[int, str] = COCO_LABELS,
    ):
        import onnxruntime as ort

        if not Path(model_path).exists():
            raise FileNotFoundError(
                f"モデルファイルがありません: {model_path}\n"
                "README の「検出モデルの準備」に従って ONNX モデルを用意してください。"
            )
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        providers = choose_providers(ort.get_available_providers(), device)
        self.session = ort.InferenceSession(str(model_path), opts, providers=providers)
        # GPU の読み込みに失敗すると onnxruntime は黙って CPU に切り替えるので、実際に使われた方を記録する
        self.provider = "GPU" if self.session.get_providers()[0] == "CUDAExecutionProvider" else "CPU"
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        shape = inp.shape
        self.input_size = shape[2] if isinstance(shape[2], int) else input_size
        self.conf_threshold = conf_threshold
        self.iou_threshold = iou_threshold
        self.labels = labels
        self.detect(np.zeros((self.input_size, self.input_size, 3), np.uint8))  # 初回は準備に時間がかかるので先に済ませる
        log.info("検出モデルを読み込みました（%s で実行）", self.provider)

    def detect(self, bgr: np.ndarray) -> list[Detection]:
        img, scale, pad = letterbox(bgr, self.input_size)
        blob = np.ascontiguousarray(img[:, :, ::-1].transpose(2, 0, 1)[None], dtype=np.float32) / 255.0
        output = self.session.run(None, {self.input_name: blob})[0]
        return decode_yolo(output, self.conf_threshold, self.iou_threshold, scale, pad, self.labels)


def _same(a: Detection, b: Detection) -> bool:
    """同じ猫を指しているとみなせるほど重なっているか（小さいほうの半分以上）。"""
    w = min(a.box[2], b.box[2]) - max(a.box[0], b.box[0])
    h = min(a.box[3], b.box[3]) - max(a.box[1], b.box[1])
    if w <= 0 or h <= 0:
        return False
    area = min((d.box[2] - d.box[0]) * (d.box[3] - d.box[1]) for d in (a, b))
    return w * h >= 0.5 * area


class PairDetector:
    """猫専用の軽いモデルと、人も見つける重いモデルを組み合わせる。

    速く動く猫は毎回、人は interval_s ごとに調べる（人は 1 度見つければ、しばらく消灯が続くので間が空いてもよい）。
    """

    def __init__(self, cat: YoloOnnxDetector, general: YoloOnnxDetector, interval_s: float):
        self.cat = cat
        self.general = general
        self.interval_s = interval_s
        self._checked_at = -1e9

    @property
    def provider(self) -> str:
        return self.cat.provider

    def detect(self, bgr: np.ndarray) -> list[Detection]:
        """猫も人も調べる。"""
        self._checked_at = time.monotonic()
        cats = self.cat.detect(bgr)
        return cats + [d for d in self.general.detect(bgr) if d.label != "cat" or not any(_same(d, c) for c in cats)]

    def detect_fast(self, bgr: np.ndarray) -> list[Detection]:
        """続けて調べるとき用。猫だけを調べ、interval_s ごとに人も調べる。"""
        if time.monotonic() - self._checked_at >= self.interval_s:
            return self.detect(bgr)
        return self.cat.detect(bgr)


def load_detector(cfg: DetectorConfig, model_path: Path, cat_model_path: Path) -> YoloOnnxDetector | PairDetector:
    """設定に合わせて検出器を作る。猫専用のモデルのファイルがなければ、model_path だけを使う。"""
    general = YoloOnnxDetector(model_path, cfg.input_size, cfg.conf_threshold, cfg.iou_threshold, cfg.threads, cfg.device)
    if not (cfg.cat_model_path and cat_model_path.is_file()):
        return general
    try:
        cat = YoloOnnxDetector(
            cat_model_path, cfg.input_size, cfg.cat_conf_threshold, cfg.iou_threshold, cfg.threads, cfg.device, CAT_LABELS
        )
    except Exception as e:  # 壊れたファイルを置いても、今までのモデルで動き続ける
        log.warning("猫専用のモデルを読めないので、使わずに続けます（%s）: %s", cat_model_path, e)
        return general
    log.info("猫専用のモデルを使います: %s（人は %.1f 秒ごとに調べます）", cat_model_path, cfg.person_interval_s)
    return PairDetector(cat, general, cfg.person_interval_s)
