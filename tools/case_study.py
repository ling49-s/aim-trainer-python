#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
对照案例：复现「准心停在两个球之间」的判定分歧

场景：三个球在 -4 / 0 / +4 度，半径 1.5 度。
玩家从左侧甩向 0 号球，但停在了不同位置，随后补枪命中 0 号。

  案例 A  停在 -2.6（偏左，离 -4 号更近）  → 最近目标法会判「打过 -4 号」
  案例 B  停在 -2.0（正中间，距离相等）    → 单帧无法判定
  案例 C  停在 +1.6（越过 0 号）           → 应判「打过 0 号」

跑法：python case_study.py
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze_shots as A

TARGETS = [(-4.0, 0.0, 1.5), (0.0, 0.0, 1.5), (4.0, 0.0, 1.5)]
R = 1.5


def smoothstep(x):
    x = max(0.0, min(1.0, x))
    return x * x * (3.0 - 2.0 * x)


def make_shot(t0, start, end, tid_list):
    """从 start 甩到 end，60fps 采样 0.18 秒。"""
    dur = 0.18
    n = 11
    trail = []
    for k in range(n + 1):
        f = k / n
        s = smoothstep(f)
        px = start + (end - start) * s
        trail.append([round(t0 + f * dur, 4), round(math.radians(-px), 5), 0.0])
    hit_tid = None
    for tid, (u, v, r) in zip(tid_list, TARGETS):
        if abs(end - u) <= r:
            hit_tid = tid
            break
    return {
        "t": round(t0 + dur, 4),
        "result": "hit" if hit_tid else "miss",
        "hit_tid": hit_tid,
        "aim": [round(math.radians(-end), 5), 0.0],
        "targets": [{"tid": tid, "u": round(u - end, 3), "v": round(v, 3),
                     "r": r, "num": None} for tid, (u, v, r) in zip(tid_list, TARGETS)],
        "trail": trail,
    }


def scenario(name, first_end):
    tids = [1, 2, 3]
    shots = [
        make_shot(0.0, -6.0, first_end, tids),      # 第一枪：从左边甩过来，停在 first_end
        make_shot(0.60, first_end, 0.0, tids),       # 第二枪：0.6 秒后补枪命中 0 号
    ]
    data = {"mode": "case", "mode_name": name, "targets": 3, "radius": R,
            "shots": shots}
    path = Path("records") / f"case_{name}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    results = A.analyze_round(shots)
    base = A.nearest_baseline(shots)

    first_new, first_base = results[0], base[0]
    mark = " ←第二枪修正" if first_new.get("corrected") else ""
    print(f"{name:<8} 停在 {first_end:>5.1f}°  "
          f"轨迹法: {A.CAT_CN[first_new['cat']]:<4} (目标 {first_new.get('tid')})"
          f"   最近目标法: {A.CAT_CN[first_base['cat']]:<4} (目标 {first_base.get('tid')}){mark}")
    return first_new, first_base


def main():
    print("三个球在 -4 / 0 / +4 度，玩家意图打 0 号球，补枪命中 0 号：\n")
    scenario("A", -2.2)
    scenario("B", -2.0)
    scenario("C", 1.6)
    print("\n说明：A 的落点离 -4 号更近，最近目标法会误判成「打过 -4 号」；")
    print("      补枪命中 0 号后，联合修正把它改回「不足 0 号」。")
    print("      B 落在正中，单帧本就无法判定，应标为无效击枪，再由补枪定型。")


if __name__ == "__main__":
    main()
