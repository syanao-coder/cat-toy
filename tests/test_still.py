import numpy as np

from cattoy.app import PERSON_NEAR
from cattoy.geometry import rect_near_polygon
from cattoy.still import StillObjects
from cattoy.tracker import CatTracker, Detection

COAT = (0, 0, 140, 440)
AREA = [(430, 200), (570, 220), (540, 390), (480, 440), (400, 430)]


def frame(seed=0, level=60.0, noise=8.0, box=None):
    img = np.full((480, 640, 3), level, np.float32)
    img[:440, :140] = 0.3 * level
    if box:
        x, y, w, h = box
        img[y : y + h, x : x + w] += 25
    img += np.random.default_rng(seed).normal(0, noise, img.shape)
    return np.clip(img, 0, 255).astype(np.uint8)


def person(box=COAT, conf=0.4, label="person"):
    return Detection(label, conf, box)


def seen_for(still, seconds, step=10.0, start=0.0):
    out = ([], [])
    for i in range(int(seconds / step) + 1):
        out = still.split(start + i * step, frame(i), [person((0, 0, 116 + 26 * (i % 2), 440))])  # 枠の大きさは揺れる
    return out


def test_unchanged_box_becomes_still_after_a_while():
    still = StillObjects(after_s=120)
    live, st = seen_for(still, 110)
    assert len(live) == 1 and not st
    live, st = still.split(125, frame(99), [person()])
    assert not live and len(st) == 1


def test_any_movement_inside_the_box_makes_it_alive_again():
    still = StillObjects(after_s=120)
    seen_for(still, 200)
    moved = frame(50, box=(60, 200, 30, 40))  # 枠の中の一部だけが変わった
    live, st = still.split(210, moved, [person()])
    assert len(live) == 1 and not st
    live, _ = still.split(300, frame(51, box=(60, 200, 30, 40)), [person()])
    assert len(live) == 1  # 数え直し


def test_slight_movement_is_noticed_within_a_few_frames():
    still = StillObjects(after_s=120)
    seen_for(still, 200)

    def slight(seed):  # 明るさ 5 だけの、小さな変化
        img = frame(seed, noise=0).astype(np.float32)
        img[208:256, 48:96] += 5
        return np.clip(img + np.random.default_rng(seed).normal(0, 8, img.shape), 0, 255).astype(np.uint8)

    got = [bool(still.split(201 + 0.04 * i, slight(100 + i), [person()])[0]) for i in range(5)]
    assert any(got)


def test_someone_elsewhere_is_alive():
    still = StillObjects(after_s=120)
    seen_for(still, 200)
    live, st = still.split(210, frame(7), [person(), person((300, 100, 420, 400))])
    assert [d.box[0] for d in live] == [300] and [d.box[0] for d in st] == [0]


def test_small_change_of_brightness_keeps_it_still_and_big_noise_is_alive():
    still = StillObjects(after_s=120)
    seen_for(still, 200)
    assert still.split(210, frame(8, level=62), [person()])[1]
    assert still.split(220, frame(9, noise=90), [person()])[0]  # 暗くて何も分からないときは、いるとみなす


def test_zero_turns_it_off():
    still = StillObjects(after_s=0)
    live, st = seen_for(still, 600)
    assert live and not st


def test_label_is_kept_apart_and_memory_is_limited():
    still = StillObjects(after_s=60, keep=5)
    seen_for(still, 100)
    assert still.split(105, frame(3), [person(label="cat")])[0]
    for i in range(12):
        still.split(110 + i, frame(i), [person((150 + 30 * i, 100, 175 + 30 * i, 130))])
    assert len(still._seen) <= 5


def test_person_near_the_play_area():
    margin = PERSON_NEAR * 640
    assert margin > 16  # 狙いのずれ（実機で最大 15.8 ピクセル）より広い
    assert not rect_near_polygon(COAT, AREA, margin)
    assert not rect_near_polygon((318, 1, 401, 190), AREA, margin)  # 範囲の角の近くの、ベッドの端の毛布
    assert rect_near_polygon((300, 100, 390, 480), AREA, margin)
    assert rect_near_polygon((0, 0, 640, 480), AREA)  # 範囲をまるごと含む
    assert rect_near_polygon((470, 300, 480, 310), AREA)  # 範囲の中にすっぽり入る


def test_still_cat_is_not_chased_but_stays_protected():
    tr = CatTracker()
    asleep = person((500, 40, 560, 90), label="cat")
    tr.update(0.0, [], [asleep])
    assert tr.state_at(0.0) is None
    tr.update(0.1, [person((440, 300, 480, 340), label="cat")], [asleep])
    assert tr.state_at(0.1).others == (asleep.box,)
