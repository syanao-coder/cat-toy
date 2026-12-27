"""いつ動かすか: 曜日と時刻のスケジュールと、動かす・休むの繰り返し（間欠運転）。

スケジュールは 1 行の文字で表す。いくつでも並べられる。
    ""                                      いつでも
    "07:00-23:00"                           毎日 7 時から 23 時まで
    "22:00-02:00"                           夜をまたいで翌日の 2 時まで
    "月火水木金 18:00-22:00, 土日 10:00-22:00"  曜日ごと（夜をまたぐときは、始まる日の曜日）
    "土日 00:00-00:00"                      その日は一日中
"""

from __future__ import annotations

import datetime as dt
import functools
import re
from dataclasses import dataclass

WEEKDAYS = "月火水木金土日"  # 並びは date.weekday() と同じ
MAX_WINDOWS = 14
_WINDOW = re.compile(rf"([{WEEKDAYS}]*)\s*(\d\d:\d\d)\s*-\s*(\d\d:\d\d)")


@dataclass(frozen=True)
class Window:
    days: tuple[int, ...]  # 始まる日の曜日（0 = 月曜）
    start: dt.time
    end: dt.time

    def on(self, day: dt.date) -> tuple[dt.datetime, dt.datetime] | None:
        """その日に始まる分の、始まりと終わり。その曜日には動かさないなら None。"""
        if day.weekday() not in self.days:
            return None
        begin = dt.datetime.combine(day, self.start)
        end = dt.datetime.combine(day, self.end)
        return begin, end if end > begin else end + dt.timedelta(days=1)

    def __str__(self) -> str:
        days = "" if len(self.days) == 7 else "".join(WEEKDAYS[d] for d in self.days) + " "
        return f"{days}{self.start:%H:%M}-{self.end:%H:%M}"


@functools.lru_cache(maxsize=32)
def parse(spec: str) -> tuple[Window, ...]:
    """スケジュールの文字を読む。空なら ()（いつでも）。おかしければ ValueError。"""
    windows = []
    for part in re.split(r"[,、]", spec) if spec.strip() else []:
        m = _WINDOW.fullmatch(part.strip())
        try:
            if m is None:
                raise ValueError
            start, end = dt.time.fromisoformat(m[2]), dt.time.fromisoformat(m[3])
        except ValueError:
            raise ValueError(f"時間帯は 07:00-23:00 や「土日 10:00-22:00」の形で指定してください: {part.strip()!r}") from None
        if start == end != dt.time(0):
            raise ValueError("始まりと終わりが同じ時刻です。一日中にするときは、両方を 00:00 にしてください")
        windows.append(Window(tuple(sorted({WEEKDAYS.index(c) for c in m[1]} or range(7))), start, end))
    if len(windows) > MAX_WINDOWS:
        raise ValueError(f"時間帯は {MAX_WINDOWS} 個までです")
    return tuple(windows)


def normalize(spec: object) -> str:
    """スケジュールの文字を確かめて、書き方をそろえる。"""
    if not isinstance(spec, str):
        raise ValueError("時間帯は 07:00-23:00 の形で指定してください")
    return ", ".join(str(w) for w in parse(spec))


def is_active(spec: str, now: dt.datetime) -> bool:
    windows = parse(spec)
    days = (now.date(), now.date() - dt.timedelta(days=1))  # 前の日から夜をまたいでいる分も見る
    return not windows or any(s[0] <= now < s[1] for w in windows for d in days if (s := w.on(d)) is not None)


def next_change(spec: str, now: dt.datetime) -> dt.datetime | None:
    """次に、動く・動かないが切り替わる時刻。ずっと変わらなければ None。"""
    spans = [s for w in parse(spec) for k in range(-1, 9) if (s := w.on(now.date() + dt.timedelta(days=k))) is not None]
    active = is_active(spec, now)
    return next((t for t in sorted({t for s in spans for t in s}) if t > now and is_active(spec, t) is not active), None)


class Interval:
    """間欠運転。動かし始めた時から数え、動かすほうから始める（制御ループが update し、ほかは phase を見る）。"""

    def __init__(self) -> None:
        self._run: tuple[float, float, float] | None = None  # (始めた時刻, 動かす秒数, 休む秒数)

    def update(self, now: float, on: bool, on_s: float, off_s: float) -> None:
        """on: 間欠運転を使い、本体が ON で、時間帯の中か。長さを変えたときは、動かすほうから数え直す。"""
        if not on:
            self._run = None
        elif self._run is None or self._run[1:] != (on_s, off_s):
            self._run = (now, on_s, off_s)

    def phase(self, now: float) -> tuple[bool, float] | None:
        """(動かす番か, 切り替わるまでの秒数)。間欠運転をしていなければ None。"""
        run = self._run
        if run is None:
            return None
        since, on_s, off_s = run
        t = max(now - since, 0.0) % (on_s + off_s)
        return (True, on_s - t) if t < on_s else (False, on_s + off_s - t)
