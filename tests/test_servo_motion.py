"""ファームウェアのサーボの動かし方（servo_motion.h）を、PC でコンパイルして確かめる。"""

import shutil
import subprocess
from pathlib import Path

import pytest

HEADER = Path(__file__).resolve().parent.parent / "firmware" / "cattoy_esp32" / "servo_motion.h"
DT, SPEED, ACCEL = 0.02, 4000.0, 60000.0  # ファームウェアの既定値（test_defaults_match_firmware で確かめる）

# 標準入力の「目標」を 20 ms ごとに 1 つずつ与え、そのたびの位置と速さを書き出す
MAIN = """
#include <cstdio>
#include "servo_motion.h"
int main(int argc, char **argv) {
  float start, dt, speed, accel;
  if (scanf("%f %f %f %f", &start, &dt, &speed, &accel) != 4) return 1;
  ServoAxis a;
  a.pos = start; a.known = start > 0;
  int target; bool first = true;
  while (scanf("%d", &target) == 1) {
    a.target = target;
    if (first) { a.start(); first = false; }
    a.step(dt, speed, accel);
    printf("%f %f %d %d\\n", a.pos, a.vel, a.moving() ? 1 : 0, a.near(45) ? 1 : 0);
  }
}
"""


@pytest.fixture(scope="module")
def simulate(tmp_path_factory):
    gxx = shutil.which("g++")
    if gxx is None:
        pytest.skip("g++ がない")
    d = tmp_path_factory.mktemp("motion")
    (d / "main.cpp").write_text(MAIN)
    subprocess.run([gxx, "-Wall", "-Werror", f"-I{HEADER.parent}", "-o", d / "sim", d / "main.cpp"], check=True)

    def run(start, targets, speed=SPEED, accel=ACCEL):
        text = f"{start} {DT} {speed} {accel}\n" + "\n".join(map(str, targets))
        out = subprocess.run([d / "sim"], input=text, capture_output=True, text=True, check=True).stdout
        rows = [line.split() for line in out.splitlines()]
        run.near = [r[3] == "1" for r in rows]
        return [(float(p), float(v), m == "1") for p, v, m, _ in rows]

    return run


def check_limits(track, start, speed=SPEED, accel=ACCEL):
    """実際に進んだ距離から速さを求め、速さと加速度の上限を守っているか確かめる。"""
    prev_p, prev_v = start, 0.0
    for p, _, _ in track:
        v = (p - prev_p) / DT
        assert abs(v) <= speed + 30  # 30us/秒 = 1 回あたり 0.6us（目標の 0.5us 手前で止めるため）
        assert abs(v - prev_v) <= accel * DT + 30
        prev_p, prev_v = p, v


@pytest.mark.parametrize("start,target", [(1500, 1510), (1500, 1501), (1500, 1200), (600, 2400), (2400, 600)])
def test_reaches_target_without_overshoot(simulate, start, target):
    track = simulate(start, [target] * 100)
    check_limits(track, start)
    lo, hi = sorted((start, target))
    assert all(lo - 1 <= p <= hi + 1 for p, _, _ in track)  # 行き過ぎない
    assert track[-1] == (target, 0.0, False)  # 止まる


def test_fast_enough_to_hide_and_reappear(simulate):
    """消灯して別の場所へ移る動き（最短 0.5 秒）の間に、120° 動き終わる。"""
    track = simulate(1500 - 667, [1500 + 667] * 50)
    arrived = next(i for i, (_, _, moving) in enumerate(track) if not moving)
    assert arrived * DT < 0.5


def test_follows_moving_target_closely(simulate):
    """遊びの速い動き（毎秒 110°）を追うとき、遅れは 2° 以内。"""
    speed = 110 * 2000 / 180
    targets = [round(900 + speed * DT * i) for i in range(45)]
    track = simulate(900, targets)
    lag = [t - p for t, (p, _, _) in zip(targets[15:], track[15:])]
    assert max(abs(x) for x in lag) < 2 * 2000 / 180


def test_laser_gate(simulate):
    """レーザーを点けてよい範囲（狙いの 45us = 4° 以内）: 大きく移動する途中は外れ、遊びの速い動きでは外れない。"""
    track = simulate(833, [2167] * 50)
    assert simulate.near == [abs(2167 - p) <= 45 for p, _, _ in track]
    assert not any(simulate.near[:15]) and simulate.near[-1]
    speed = 110 * 2000 / 180
    simulate(900, [round(900 + speed * DT * i) for i in range(45)])
    assert all(simulate.near)
    simulate(833, [2167] * 50, speed=1500, accel=15000)  # 静かな設定では、着くまで長く消えている
    assert not any(simulate.near[:40])


def test_turns_back_smoothly(simulate):
    """動いている途中で逆向きに指示されても、急には止まらない（対照: 制限なしなら 1 回で飛ぶ）。"""
    targets = [2200] * 6 + [800] * 80
    track = simulate(1500, targets)
    check_limits(track, 1500)
    assert track[-1][0] == 800
    jump = simulate(1500, [2200], speed=1e6, accel=1e9)
    assert jump[0][0] > 2100
    with pytest.raises(AssertionError):
        check_limits(jump, 1500)


def test_unknown_position_starts_at_target(simulate):
    """電源を入れた直後は今の向きが分からないので、目標のパルスをそのまま出す。"""
    assert simulate(0, [1800])[0] == (1800, 0.0, False)


def test_defaults_match_firmware():
    ino = (HEADER.parent / "cattoy_esp32.ino").read_text(encoding="utf-8")
    assert f"#define SERVO_SPEED_US {SPEED:.0f}" in ino
    assert f"#define SERVO_ACCEL_US {ACCEL:.0f}" in ino
    assert f"#define SERVO_STEP_MS {DT * 1000:.0f}" in ino
