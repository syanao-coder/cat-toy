import numpy as np

from cattoy.motion import MotionGate


def frame(level=40.0, noise=0.0, box=None, seed=0):
    img = np.full((480, 640, 3), level, np.float32)
    if box:
        x, y, w, h = box
        img[y : y + h, x : x + w] -= 0.5 * level
    img += np.random.default_rng(seed).normal(0, noise, img.shape)
    return np.clip(img, 0, 255).astype(np.uint8)


def test_first_frame_is_not_motion():
    assert not MotionGate().moved(frame())


def test_noise_of_a_dark_room_is_not_motion():
    gate = MotionGate()
    assert not any(gate.moved(frame(30, noise=25, seed=i)) for i in range(20))


def test_cat_walking_is_motion_even_in_a_dark_room():
    gate = MotionGate()
    gate.moved(frame(30, noise=25, seed=1, box=(300, 200, 40, 80)))
    assert gate.moved(frame(30, noise=25, seed=2, box=(320, 200, 40, 80)))  # 0.2 秒で 20 px 動いた


def test_exposure_change_is_not_motion():
    gate = MotionGate()
    gate.moved(frame(40))
    assert not gate.moved(frame(55))


def test_reset_forgets_the_last_frame():
    gate = MotionGate()
    gate.moved(frame())
    gate.reset()
    assert not gate.moved(frame(box=(300, 200, 40, 80)))
