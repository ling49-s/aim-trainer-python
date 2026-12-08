#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
射击记录分析器（离线原型，不改游戏判定）

读取 aim_trainer3d.py --record 产出的 JSON，对每一发未命中的子弹判断：
  · 定位不足（准心停在目标前方，沿运动方向没到位）
  · 定位过多（准心越过了目标）
  · 横向偏离（主要误差垂直于运动方向）
  · 不确定（落点同时贴近多个目标，单帧无法判断意图）

判定流程：
  1. 目标意图推断：落点接近度 + 轨迹经过度 + 运动方向对齐 → 归一化成概率
  2. 置信度不足时留给后续枪次修正（两枪联合：补枪通常朝同一个目标微调）
  3. 误差分解到「运动方向」上，得到沿轴误差，正负即不足/过多

用法：
  python analyze_shots.py records/shots_xxx.json
  python analyze_shots.py records/shots_xxx.json --verbose
  python analyze_shots.py records/shots_xxx.json --truth     # 有标注数据时对比准确率
"""

from __future__ import annotations

import argparse
import json
import math
import sys

WINDOW = 0.35          # 取点击前多少秒的轨迹（秒）
MIN_SIGMA = 0.25       # 角度打分的最小尺度（度）
MOVE_EPS = 0.12        # 判定「有移动」的最小角度位移（度）
P_DECIDE = 0.75        # 高于此置信度直接判定
P_MAYBE = 0.55         # 介于两者之间 → 交给后续枪次修正
CORRECT_GAP = 0.90     # 两枪联合修正的最大间隔（秒）

CAT_CN = {
    "hit": "命中",
    "under": "定位不足",
    "over": "定位过多",
    "lateral": "横向偏离",
    "uncertain": "无效击枪",
    "static": "静止开枪",
}


# ────────────────────────────── 几何工具 ──────────────────────────────


def _norm(v):
    n = math.hypot(v[0], v[1])
    return (v[0] / n, v[1] / n) if n > 1e-9 else (0.0, 0.0)


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1])


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1]


def aim_point(shot):
    """把 yaw/pitch 换成「世界瞄准坐标」：X 向右、Y 向上（度）。"""
    yaw, pitch = shot["aim"]
    return (-math.degrees(yaw), math.degrees(pitch))


def target_point(shot, tgt):
    """目标在世界瞄准坐标里的位置。"""
    ax, ay = aim_point(shot)
    return (ax + tgt["u"], ay + tgt["v"])


def trail_points(shot):
    """点击前的轨迹点（世界瞄准坐标，按时间排序）。"""
    t_click = shot["t"]
    pts = []
    for (t, yaw, pitch) in shot.get("trail", []):
        if t_click - WINDOW <= t <= t_click + 1e-6:
            pts.append((t, (-math.degrees(yaw), math.degrees(pitch))))
    pts.sort(key=lambda p: p[0])
    return pts


# ────────────────────────────── 单枪推断 ──────────────────────────────


def infer(shot, prior_tid=None, prior_w=1.0):
    """返回 dict：目标意图概率、最佳目标、误差分解、类别。

    prior_tid/prior_w：上一发没打中时，这一发大概率还在补同一个目标。
    """
    if shot["result"] == "hit":
        return {"cat": "hit", "tid": shot.get("hit_tid"), "p": 1.0,
                "uncertain": False, "e_par": 0.0, "e_perp": 0.0}

    targets = shot.get("targets") or []
    if not targets:
        return {"cat": "uncertain", "tid": None, "p": 0.0,
                "uncertain": True, "e_par": 0.0, "e_perp": 0.0}

    A = aim_point(shot)
    pts = trail_points(shot)
    path = [pt for (_, pt) in pts]
    A_start = path[0] if path else A

    move = _sub(A, A_start)
    moving = math.hypot(*move) >= MOVE_EPS
    u = _norm(move) if moving else (0.0, 0.0)

    # 轨迹各点的速度（度/秒），用于判断「是高速掠过还是减速停下」
    speeds = [0.0]
    for k in range(1, len(pts)):
        dt = pts[k][0] - pts[k - 1][0]
        dxy = math.hypot(*(_sub(path[k], path[k - 1])))
        speeds.append(dxy / dt if dt > 1e-6 else 0.0)
    v_max = max(speeds) if speeds else 0.0

    scores = {}
    dists = {}
    for tgt in targets:
        T = target_point(shot, tgt)
        d = math.hypot(*(_sub(A, T)))
        dists[tgt["tid"]] = d
        sigma = max(0.9 * max(tgt["r"], 0.05), MIN_SIGMA)
        near = 1.0 / (1.0 + (d / sigma) ** 2)          # 柯西核：重尾，避免一个因子独大
        # 轨迹接近度：只看「收尾阶段」（后 45% 路径）——起步段的位置不代表意图
        tail_from = max(0, int(len(path) * 0.55)) if len(path) >= 3 else 0
        if path:
            idx = range(tail_from, len(path))
            k_best = min(idx, key=lambda k: math.hypot(*(_sub(path[k], T))))
            m = math.hypot(*(_sub(path[k_best], T)))
            v_ratio = (speeds[k_best] / v_max) if v_max > 1e-6 else 0.0
        else:
            m, v_ratio = d, 0.0
        through = (1.0 / (1.0 + (m / (0.6 * sigma)) ** 2)) * (1.0 - 0.75 * v_ratio)
        if moving:
            to_t = _norm(_sub(T, A_start))
            align = 0.5 + 0.5 * _dot(u, to_t)
        else:
            align = 0.75
        prior = prior_w if tgt["tid"] == prior_tid else 1.0
        scores[tgt["tid"]] = max(near * through ** 0.6 * align * prior, 1e-9)

    total = sum(scores.values()) or 1.0
    probs = {k: v / total for k, v in scores.items()}
    best_tid, p_best = max(probs.items(), key=lambda kv: kv[1])
    tgt = next(t for t in targets if t["tid"] == best_tid)
    T = target_point(shot, tgt)

    # 几何模糊：前两名距离几乎一样，单帧无法判断意图
    ranked = sorted(dists.values())
    ambiguous = (len(ranked) >= 2
                 and ranked[0] > 1e-6
                 and (ranked[1] - ranked[0]) < 0.22 * ranked[0]
                 and ranked[0] < 1.6 * max(t["r"] for t in targets))

    e = _sub(A, T)                      # 准心 - 目标
    e_par = _dot(e, u) if moving else 0.0
    e_perp = math.hypot(e[0] - e_par * u[0], e[1] - e_par * u[1]) if moving else math.hypot(*e)

    if not moving:
        cat, uncertain = "static", True
    elif ambiguous or p_best < P_MAYBE:
        # 落点卡在两个目标中间：单帧信息不足，标记不确定，留给后续枪次修正
        cat, uncertain = "uncertain", True
    elif abs(e_par) >= abs(e_perp):
        cat = "under" if e_par < 0 else "over"
        uncertain = p_best < P_DECIDE
    else:
        cat, uncertain = "lateral", p_best < P_DECIDE

    return {
        "cat": cat,
        "tid": best_tid,
        "p": p_best,
        "uncertain": uncertain,
        "ambiguous": ambiguous,
        "e_par": e_par,
        "e_perp": e_perp,
        "probs": probs,
        "moving": moving,
    }


def analyze_round(shots, retry_prior=2.6):
    """按时间顺序推断，未命中后给同一目标加续打先验。"""
    results = []
    prev_tid, prev_missed = None, False
    for shot in shots:
        pw = retry_prior if (prev_missed and prev_tid is not None) else 1.0
        r = infer(shot, prior_tid=prev_tid, prior_w=pw)
        if r["cat"] == "hit":
            prev_tid, prev_missed = shot.get("hit_tid"), False
        else:
            prev_tid, prev_missed = r.get("tid"), True
        results.append(r)
    return refine(shots, results)


def classify_with(shot, tid):
    """在「意图就是 tid」的前提下重新做误差分解。"""
    targets = shot.get("targets") or []
    tgt = next((t for t in targets if t["tid"] == tid), None)
    if tgt is None:
        return None
    A = aim_point(shot)
    pts = trail_points(shot)
    A_start = pts[0][1] if pts else A
    move = _sub(A, A_start)
    if math.hypot(*move) < MOVE_EPS:
        return {"cat": "static", "tid": tid, "e_par": 0.0, "e_perp": 0.0}
    u = _norm(move)
    T = target_point(shot, tgt)
    e = _sub(A, T)
    e_par = _dot(e, u)
    e_perp = math.hypot(e[0] - e_par * u[0], e[1] - e_par * u[1])
    if abs(e_par) < abs(e_perp):
        return {"cat": "lateral", "tid": tid, "e_par": e_par, "e_perp": e_perp}
    return {"cat": "under" if e_par < 0 else "over", "tid": tid,
            "e_par": e_par, "e_perp": e_perp}


# ────────────────────────────── 两枪联合修正 ──────────────────────────────


def refine(shots, results):
    """用后续枪次修正置信度不足的判定（补枪通常朝同一目标微调）。"""
    for i, res in enumerate(results):
        if res["cat"] in ("hit",) or not res.get("uncertain"):
            continue
        cur = results[i]
        for j in range(i + 1, min(i + 3, len(shots))):
            gap = shots[j]["t"] - shots[i]["t"]
            if gap > CORRECT_GAP:
                break
            if shots[j]["result"] != "hit":
                continue
            nxt_tid = shots[j].get("hit_tid")
            cand = (shots[i].get("targets") or [])
            if nxt_tid is None or not any(t["tid"] == nxt_tid for t in cand):
                break
            fixed = classify_with(shots[i], nxt_tid)
            if fixed:
                fixed["corrected"] = True
                fixed["p"] = max(cur.get("p", 0.0), 0.9)
                fixed["uncertain"] = False
                results[i] = fixed
            break
    return results


# ────────────────────────────── 统计 ──────────────────────────────


def summarize(results):
    out = {k: 0 for k in CAT_CN}
    for r in results:
        out[r["cat"]] = out.get(r["cat"], 0) + 1
    misses = [r for r in results if r["cat"] != "hit"]
    out["_shots"] = len(results)
    out["_misses"] = len(misses)
    par = [abs(r.get("e_par", 0.0)) for r in misses if r["cat"] in ("under", "over")]
    out["_avg_par"] = sum(par) / len(par) if par else 0.0
    out["_corrected"] = sum(1 for r in results if r.get("corrected"))
    return out


def nearest_baseline(shots):
    """对照组：只用「落点最近的目标」，但同样标注模糊、同样允许两枪修正。"""
    res = []
    for shot in shots:
        if shot["result"] == "hit":
            res.append({"cat": "hit"})
            continue
        targets = shot.get("targets") or []
        if not targets:
            res.append({"cat": "uncertain", "uncertain": True})
            continue
        A = aim_point(shot)
        ds = {}
        for t in targets:
            ds[t["tid"]] = math.hypot(*(_sub(A, target_point(shot, t))))
        tid = min(ds, key=ds.get)
        ranked = sorted(ds.values())
        rmax = max(t["r"] for t in targets)
        amb = (len(ranked) >= 2 and ranked[0] > 1e-6
               and (ranked[1] - ranked[0]) < 0.22 * ranked[0]
               and ranked[0] < 1.6 * rmax)
        fixed = classify_with(shot, tid) or {"cat": "uncertain"}
        fixed["uncertain"] = amb
        fixed["ambiguous"] = amb
        res.append(fixed)
    return res


def accuracy(results, shots):
    ok = tot = 0
    ok_m = tot_m = 0
    for r, s in zip(results, shots):
        truth = s.get("truth")
        if not truth:
            continue
        tot += 1
        hit = r["cat"] == truth["kind"]
        ok += 1 if hit else 0
        if truth["kind"] != "hit":
            tot_m += 1
            ok_m += 1 if hit else 0
    return ok, tot, ok_m, tot_m


def main(argv=None):
    ap = argparse.ArgumentParser(description="射击记录分析")
    ap.add_argument("path", help="shots_*.json")
    ap.add_argument("--verbose", action="store_true", help="逐枪打印")
    ap.add_argument("--truth", action="store_true", help="与标注对比准确率")
    args = ap.parse_args(argv)

    with open(args.path, encoding="utf-8") as f:
        data = json.load(f)
    shots = data.get("shots", [])
    if not shots:
        print("文件里没有射击记录")
        return 1

    print(f"模式：{data.get('mode_name', data.get('mode'))}  共 {len(shots)} 发")
    results = analyze_round(shots)

    if args.verbose:
        print(f"\n{'#':>3} {'t':>6} {'结果':<6} {'判定':<8} {'置信':>5} {'沿轴':>6} {'横向':>6}")
        for i, (s, r) in enumerate(zip(shots, results), 1):
            print(f"{i:>3} {s['t']:>6.2f} {s['result']:<6} "
                  f"{CAT_CN.get(r['cat'], r['cat']):<8} {r.get('p', 0):>5.2f} "
                  f"{r.get('e_par', 0):>6.2f} {r.get('e_perp', 0):>6.2f}"
                  + ("  ←修正" if r.get("corrected") else ""))

    s_new = summarize(results)
    base_raw = nearest_baseline(shots)
    base_fix = refine(shots, [dict(r) for r in base_raw])
    s_base = summarize(base_raw)
    s_base_fix = summarize(base_fix)

    print("\n—— 判定结果 ——")
    print(f"{'':<8}{'轨迹法':>8}{'最近目标':>10}{'最近+修正':>10}")
    for key in ("hit", "under", "over", "lateral", "static", "uncertain"):
        print(f"  {CAT_CN[key]:<6}{s_new.get(key, 0):>8}{s_base.get(key, 0):>10}"
              f"{s_base_fix.get(key, 0):>10}")
    print(f"  未命中合计 {s_new['_misses']}（其中联合修正 {s_new['_corrected']} 发）")
    print(f"  平均沿轴误差 {s_new['_avg_par']:.2f}°")

    if args.truth:
        a_new, tot, m_new, m_tot = accuracy(results, shots)
        a_base, _, m_base, _ = accuracy(base_raw, shots)
        a_fix, _, m_fix, _ = accuracy(base_fix, shots)
        print("\n—— 与标注对比 ——")
        print(f"  轨迹法     全部 {a_new}/{tot} = {a_new / tot * 100:5.1f}%"
              f"   仅未命中 {m_new}/{m_tot} = {m_new / max(1, m_tot) * 100:5.1f}%")
        print(f"  最近目标   全部 {a_base}/{tot} = {a_base / tot * 100:5.1f}%"
              f"   仅未命中 {m_base}/{m_tot} = {m_base / max(1, m_tot) * 100:5.1f}%")
        print(f"  最近+修正  全部 {a_fix}/{tot} = {a_fix / tot * 100:5.1f}%"
              f"   仅未命中 {m_fix}/{m_tot} = {m_fix / max(1, m_tot) * 100:5.1f}%")

    return 0


if __name__ == "__main__":
    sys.exit(main())
