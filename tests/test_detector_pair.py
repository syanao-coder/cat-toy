"""猫専用のモデルと、人も見つけるモデルの組み合わせ。"""

import pytest

from cattoy import detector
from cattoy.config import DetectorConfig
from cattoy.tracker import Detection


class Fake:
    provider = "GPU"

    def __init__(self, dets):
        self.dets = dets
        self.calls = 0

    def detect(self, frame):
        self.calls += 1
        return list(self.dets)


CAT = Detection("cat", 0.8, (100, 100, 160, 150))
SAME_CAT = Detection("cat", 0.5, (105, 98, 170, 155))
OTHER_CAT = Detection("cat", 0.6, (400, 100, 460, 150))
PERSON = Detection("person", 0.7, (90, 60, 300, 400))


def test_person_is_checked_at_intervals_and_cat_every_time(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(detector.time, "monotonic", lambda: now[0])
    cat, general = Fake([CAT]), Fake([PERSON])
    pair = detector.PairDetector(cat, general, 0.2)
    labels = []
    for _ in range(25):  # 1 秒分（毎秒 25 枚）
        labels.append({d.label for d in pair.detect_fast(None)})
        now[0] += 0.04
    assert cat.calls == 25
    assert 4 <= general.calls <= 6
    assert labels[0] == {"cat", "person"}  # 初めの 1 枚では必ず人も調べる
    assert all("cat" in x for x in labels)


def test_full_detect_always_checks_person():
    general = Fake([PERSON])
    pair = detector.PairDetector(Fake([]), general, 1000)
    for _ in range(3):
        assert [d.label for d in pair.detect(None)] == ["person"]
    assert general.calls == 3


def test_same_cat_is_not_counted_twice():
    pair = detector.PairDetector(Fake([CAT]), Fake([SAME_CAT, OTHER_CAT, PERSON]), 0.2)
    assert pair.detect(None) == [CAT, OTHER_CAT, PERSON]  # 人と重なっていても、人は残す


@pytest.fixture
def loads(monkeypatch):
    made = []

    class Fake2:
        def __init__(self, path, size, conf, iou, threads, device, labels=detector.COCO_LABELS):
            if path.read_bytes() == b"broken":
                raise RuntimeError("読めない")
            made.append((path.name, conf, labels))

    monkeypatch.setattr(detector, "YoloOnnxDetector", Fake2)
    return made


def test_without_cat_model_uses_the_general_one(loads, tmp_path):
    (tmp_path / "g.onnx").write_bytes(b"x")
    d = detector.load_detector(DetectorConfig(), tmp_path / "g.onnx", tmp_path / "cat.onnx")
    assert not isinstance(d, detector.PairDetector) and len(loads) == 1


def test_cat_model_is_used_when_the_file_exists(loads, tmp_path):
    (tmp_path / "g.onnx").write_bytes(b"x")
    (tmp_path / "cat.onnx").write_bytes(b"x")
    cfg = DetectorConfig()
    assert isinstance(detector.load_detector(cfg, tmp_path / "g.onnx", tmp_path / "cat.onnx"), detector.PairDetector)
    assert loads[1] == ("cat.onnx", cfg.cat_conf_threshold, {0: "cat"})


def test_broken_cat_model_does_not_stop_the_app(loads, tmp_path):
    (tmp_path / "g.onnx").write_bytes(b"x")
    (tmp_path / "cat.onnx").write_bytes(b"broken")
    d = detector.load_detector(DetectorConfig(), tmp_path / "g.onnx", tmp_path / "cat.onnx")
    assert not isinstance(d, detector.PairDetector)
