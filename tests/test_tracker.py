import pytest

from cattoy.tracker import CatTracker, Detection


def det(cx, cy, w=60, h=40, conf=0.8, label="cat"):
    return Detection(label, conf, (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2))


def test_estimates_velocity_and_extrapolates():
    tr = CatTracker()
    for k in range(30):  # 10 fps で右へ 100 px/s
        t = k * 0.1
        tr.update(t, [det(100 + 100 * t, 200)])
    st = tr.state_at(2.9)
    assert st.velocity[0] == pytest.approx(100, rel=0.1)
    assert abs(st.velocity[1]) < 5
    ahead = tr.state_at(3.1)
    assert ahead.center[0] == pytest.approx(st.center[0] + 20, abs=3)
    assert st.visible_for == pytest.approx(2.9)
    assert st.size == pytest.approx(60, rel=0.05)


def test_lost_after_timeout():
    tr = CatTracker(lost_timeout_s=2.0)
    tr.update(0.0, [det(100, 100)])
    assert tr.state_at(1.9) is not None
    assert tr.state_at(2.1) is None
    tr.update(2.5, [])
    assert tr.state_at(2.5) is None


def test_prefers_nearest_cat_when_two():
    tr = CatTracker()
    tr.update(0.0, [det(100, 100)])
    tr.update(0.1, [det(400, 300, conf=0.95), det(105, 100, conf=0.5)])
    assert tr.state_at(0.1).center[0] < 150


def test_jump_resets_track():
    tr = CatTracker()
    for k in range(5):
        tr.update(k * 0.1, [det(100, 100)])
    tr.update(0.5, [det(500, 400)])
    st = tr.state_at(0.5)
    assert st.center == pytest.approx((500, 400))
    assert st.visible_for == 0


def test_reports_the_other_cat():
    """追っていない猫の位置も知らせる。検出が途切れても、少しの間は覚えておく。"""
    tr = CatTracker()
    for k in range(5):
        tr.update(k * 0.1, [det(100 + 5 * k, 100), det(400, 300)])
    s = tr.state_at(0.4)
    assert s.center[0] < 200 and s.others == (det(400, 300).box,)  # 同じ猫を二重に数えない
    tr.update(0.5, [det(125, 100)])  # もう 1 匹が一瞬見えなくなった
    assert tr.state_at(0.5).others == (det(400, 300).box,)
    for k in range(6, 25):
        tr.update(k * 0.1, [det(125, 100)])
    assert tr.state_at(2.4).others == ()  # いなくなった


def test_remembers_the_first_cat_when_switching():
    """追う猫が替わっても、それまで追っていた猫はまだそこにいるものとして避ける。"""
    tr = CatTracker()
    tr.update(0.0, [det(100, 100)])
    tr.update(0.1, [det(500, 400)])
    s = tr.state_at(0.1)
    assert s.center == (500, 400) and s.others == (det(100, 100).box,)


def test_counts_hits_and_starts_over_after_a_gap():
    tr = CatTracker(lost_timeout_s=4.0)
    box = (100.0, 100.0, 160.0, 140.0)
    for i in range(5):
        tr.update(i * 0.04, [Detection("cat", 0.9, box)])
        assert tr.state_at(i * 0.04).hits == i + 1
    tr.update(3.0, [Detection("cat", 0.9, box)])  # 途切れたあとは、確かめ直す
    assert tr.state_at(3.0).hits == 1
