#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
合成射击数据生成器（用于验证分析逻辑）

按「玩家模型」生成一局射击记录，格式与 aim_trainer3d.py --record 一致，
并额外写入 truth（真实意图与真实类别），用 analyze_shots.py --truth 对比准确率。

玩家模型：
  · 每发瞄准一个目标，甩枪路径用最小加加速度（smoothstep）曲线
  · 沿运动方向有系统性偏差（一部分人习惯打短，一部分习惯打过）
  · 垂直方向有随机抖动，偶尔出现「过冲后回拉」
  · 未命中后倾向继续打同一个目标（这是两枪联合修正能生效的前提）

用法：
  python simulate.py --shots 240 --seed 7 --out records/sim_demo.json
"""

from __future__ import annotations

import argparse
import json
import math
import random
from pathlib import Path


def smoothstep(x):
    x = max(0.0, min(1.0, x))
    return x * x * (3.0 - 2.0 * x)


def make_targets(rng, n=3):
    """三到五个目标，横向排开，间距和半径接近游戏里的量级。"""
    ts = []
    spacing = rng.uniform(3.2, 5.2)          # 度
    r = rng.uniform(1.2, 1.9)                # 角半径（度）
    x0 = -spacing * (n - 1) / 2
    for i in range(n):
        ts.append({
            "tid": i + 1,
            "u": x0 + i * spacing + rng.uniform(-0.4, 0.4),
            "v": rng.uniform(-2.2, 2.2),
            "r": r,
            "num": None,
        })
    return ts, spacing


def generate(n_shots=200, seed=7, undershoot_bias=1.0, noise=1.0, verbose=False):
    rng = random.Random(seed)
    targets, spacing = make_targets(rng, rng.choice((3, 3, 3, 4)))
    t_now = 0.0
    aim = (rng.uniform(-4, 4), rng.uniform(-3, 3))
    shots = []
    intended_tid = None

    for _ in range(n_shots):
        # 意图目标：上一发没打中就继续打它（练枪的常见行为）
        if intended_tid is None or rng.random() < 0.35:
            intended_tid = rng.choice([t["tid"] for t in targets])
        tgt = next(t for t in targets if t["tid"] == intended_tid)

        # 这一发的落点 = 目标 + 沿轴偏差 + 垂直抖动
        big = rng.random() < 0.25              # 25% 打出「误差接近半个间距」的模糊球
        axis_err = rng.gauss(0.0, 0.50 * tgt["r"] * noise * (1.6 if big else 1.0))
        if rng.random() < 0.55:                # 系统性偏差方向
            axis_err = abs(axis_err) * undershoot_bias
        perp_err = rng.gauss(0.0, 0.35 * tgt["r"] * noise)

        # 运动方向：从当前准心指向目标
        dx = tgt["u"] - aim[0]
        dy = tgt["v"] - aim[1]
        dist = math.hypot(dx, dy) or 1e-6
        ux, uy = dx / dist, dy / dist
        end = (tgt["u"] + ux * axis_err - uy * perp_err,
               tgt["v"] + uy * axis_err + ux * perp_err)

        dur = rng.uniform(0.10, 0.22)
        # 一部分枪会先冲过目标再回拉（真实甩枪的典型形态）
        over = rng.random() < 0.38
        if over:
            extra = rng.uniform(0.6, 1.8) * tgt["r"]
            peak = (end[0] + ux * extra, end[1] + uy * extra)
            split = rng.uniform(0.5, 0.7)
        else:
            peak = end
            split = 1.0

        n_frames = max(6, int(dur * 60))
        trail = []
        for k in range(n_frames + 1):
            f = k / n_frames
            if f <= split:
                s = smoothstep(f / split)
                px = aim[0] + (peak[0] - aim[0]) * s
                py = aim[1] + (peak[1] - aim[1]) * s
            else:
                s = smoothstep((f - split) / (1.0 - split))
                px = peak[0] + (end[0] - peak[0]) * s
                py = peak[1] + (end[1] - peak[1]) * s
            trail.append([round(t_now + f * dur, 4),
                          round(math.radians(-(px + rng.gauss(0, 0.08))), 5),
                          round(math.radians(py + rng.gauss(0, 0.08)), 5)])
        t_click = t_now + dur

        # 命中判定：落点是否落在任一目标角半径内
        hit_tid = None
        best = 1e9
        for t in targets:
            d = math.hypot(end[0] - t["u"], end[1] - t["v"])
            if d <= t["r"] and d < best:
                best, hit_tid = d, t["tid"]

        if hit_tid is not None:
            kind = "hit"
            result = "hit"
        else:
            # 真实类别：相对意图目标，沿运动方向分解
            e_par = (end[0] - tgt["u"]) * ux + (end[1] - tgt["v"]) * uy
            e_perp = abs(-(end[0] - tgt["u"]) * uy + (end[1] - tgt["v"]) * ux)
            if abs(e_par) < e_perp:
                kind = "lateral"
            else:
                kind = "under" if e_par < 0 else "over"
            result = "miss"

        shots.append({
            "t": round(t_click, 4),
            "result": result,
            "hit_tid": hit_tid,
            "aim": [round(math.radians(-end[0]), 5), round(math.radians(end[1]), 5)],
            # 注意：录制格式里的 u/v 是「相对点击瞬间准心」的偏移
            "targets": [{"tid": t["tid"],
                         "u": round(t["u"] - end[0], 3),
                         "v": round(t["v"] - end[1], 3),
                         "r": round(t["r"], 3), "num": None} for t in targets],
            "trail": trail,
            "truth": {"kind": kind, "tid": intended_tid},
        })

        aim = end
        t_now = t_click + rng.uniform(0.05, 0.25)
        if hit_tid is not None:
            intended_tid = None

    return {
        "mode": "sixshot_beginner",
        "mode_name": "合成靶（六目标初级参数）",
        "targets": len(targets),
        "radius": 0.44,
        "sequence": False,
        "bullet": None,
        "recorded_at": "synthetic",
        "shots": shots,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", type=int, default=240)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--bias", type=float, default=1.0, help=">1 更爱打短，<1 更爱打过")
    ap.add_argument("--noise", type=float, default=1.0, help="误差放大倍数，>1 更容易出现模糊球")
    ap.add_argument("--out", default="records/sim_demo.json")
    args = ap.parse_args()

    data = generate(args.shots, args.seed, args.bias, args.noise)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    hits = sum(1 for s in data["shots"] if s["result"] == "hit")
    print(f"生成 {len(data['shots'])} 发（命中 {hits}）→ {out}")


if __name__ == "__main__":
    main()
