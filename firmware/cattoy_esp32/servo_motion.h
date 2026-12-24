// サーボを急に動かさないための計算（最高の速さと加速度を抑えて、目標へなめらかに近づける）。
//
// 目標の角度がいきなり飛ぶと、サーボは全力で動き出して大きな電流を引き、音も大きくなる。
// 途中の角度を 20 ms ごとに少しずつ送ることで、電流の山と音を抑える。
//
// Arduino の機能は使わない（tests/test_servo_motion.py が PC でコンパイルして確かめる）。
// 単位はパルス幅（us）。NAS の設定（500〜2500us = 180°）では 11.1us が 1°。
#pragma once

#include <math.h>

struct ServoAxis {
  float pos = 1500;    // いま送っているパルス幅
  float vel = 0;       // us/秒
  int target = 1500;   // NAS から指示されたパルス幅
  bool known = false;  // サーボが実際にどこを向いているか分かっているか（電源を入れた直後は分からない）

  // パルスを出し始める。位置が分からないときは目標から始めるしかない（この 1 回だけは、サーボの全速で動く）
  void start() {
    if (!known) pos = target;
    known = true;
    vel = 0;
  }

  // 目標の近く（tolerance us 以内）まで来ているか
  bool near(float tolerance) const { return fabsf((float)target - pos) <= tolerance; }

  bool moving() const { return vel != 0 || (int)lroundf(pos) != target; }

  // dt 秒だけ進める。目標の手前から減速して、行き過ぎずに止まる
  void step(float dt, float maxSpeed, float accel) {
    float err = (float)target - pos;
    float dvMax = accel * dt;
    // 残りの距離で止まりきれる速さ。速さは dt ごとに dvMax ずつしか落とせないので、v, v-dvMax, … と進む距離の合計から求める
    float e = fabsf(err) / (dvMax * dt);
    float n = floorf((sqrtf(1.0f + 8.0f * e) - 1.0f) / 2.0f);
    float stoppable = dvMax * (n + (e - n * (n + 1.0f) / 2.0f) / (n + 1.0f));
    float want = copysignf(fminf(maxSpeed, stoppable), err);
    vel += fmaxf(-dvMax, fminf(dvMax, want - vel));
    pos += vel * dt;
    if (fabsf((float)target - pos) < 0.5f && fabsf(vel) <= dvMax) {
      pos = (float)target;
      vel = 0;
    }
  }
};
