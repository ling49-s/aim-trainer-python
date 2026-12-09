#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Aim Trainer 3D · Python 第一人称练枪

在 2D 版基础上升级为真 3D 靶场：
  · OpenGL 透视投影 + 深度测试 + 雾化，第一人称自由转动视角
  · 手枪视图模型（滑套 / 枪管 / 握把 / 扳机护圈 / 准星），带后坐力与枪口火光
  · 射线-球体求交判定命中，目标在三维空间随机重生且互不重叠
  · 玩法与计分沿用原版：+1000 / -100，60 秒，BEST 本地持久化

依赖：pygame-ce、PyOpenGL

运行：  python aim_trainer3d.py
自检：  python aim_trainer3d.py --selftest
"""

from __future__ import annotations

import json
import math
import os
import random
import sys
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import pygame
from OpenGL.GL import *
from OpenGL.GLU import (gluNewQuadric, gluPerspective, gluQuadricNormals, gluSphere,
                        gluCylinder, gluProject, GLU_SMOOTH)

# ────────────────────────────── 规则 ──────────────────────────────

ROUND_SECONDS = 60
HIT_SCORE = 1000
MISS_PENALTY = 100

# 半径 / 间距单位为「米」，与三维靶场一致
MODES = {
    "gridshot": {
        "name": "网格射击（终极）",
        "targets": 3,
        "radius": 0.55,
        "spacing": 1.1,
        "slots": None,
        "desc": "大球随机重生 · 适合热身",
    },
    "gridshot3x3": {
        "name": "网格射击（3×3）",
        "targets": 3,
        "radius": 0.45,
        "spacing": 0.30,
        "slots": (3, 3),
        "desc": "九宫格固定位置 · 稳定节奏",
    },
    "sixshot": {
        "name": "六目标（终极）",
        "targets": 9,
        "radius": 0.28,
        "spacing": 0.75,
        "slots": None,
        "desc": "顺序切换 · 按 1→6 击破，错击扣分",
        "sequence": True,
        "numbers": 6,
        "obstacles": 3,
    },
    "sixshot_beginner": {
        "name": "六目标（初级）",
        "targets": 6,
        "radius": 0.44,
        "spacing": 1.45,
        "slots": None,
        "desc": "间距宽松 · 新手友好",
    },
    # 键名沿用 lead_medium（历史原因，存档按 key 记录），显示名为「初级」
    "lead_medium": {
        "name": "提前量（初级）",
        "targets": 1,
        "radius": 2.2,
        "spacing": 0.0,
        "slots": None,
        "desc": "单目标 · 150–200 m",
        "speed": 6.0,
        "bullet": 280.0,
        "scope": 3.0,
        "cooldown": 1.3,          # AWM 拉栓时间（秒）
    },
    "lead_hard": {
        "name": "提前量（终极）",
        "targets": 2,
        "radius": 2.2,
        "spacing": 14.0,
        "slots": None,
        "desc": "双目标 · 大提前量",
        "speed": 8.0,
        "bullet": 220.0,
        "scope": 3.0,
        "cooldown": 1.3,
    },
}
MODE_ORDER = ["gridshot3x3", "gridshot", "sixshot_beginner", "sixshot"]
LEAD_ORDER = ["lead_medium", "lead_hard"]
ALL_MODES = MODE_ORDER + LEAD_ORDER


def lead_angle_deg(target_speed: float, bullet_speed: float) -> float:
    """横向匀速目标需要的提前角，与距离无关。"""
    return math.degrees(math.atan2(target_speed, bullet_speed))

CROSSHAIRS = {"dot": "点", "cross": "十字", "ring": "圆环"}
CROSSHAIR_ORDER = ["dot", "cross", "ring"]

# ────────────────────────────── 场景常量 ──────────────────────────────

WIN_W, WIN_H = 1280, 720
EYE = (0.0, 1.62, 0.0)          # 眼睛位置
ARENA_X = 7.5                    # 左右墙
ARENA_Z_BACK, ARENA_Z_FRONT = -16.0, 3.5
CEIL_Y = 5.6
ZONE_X = (-4.6, 4.6)             # 近距模式目标出现范围
ZONE_Y = (0.85, 3.45)
ZONE_Z = (-11.5, -6.2)

# 提前量模式是远距离靶道：目标在 150~200 m 处横向移动
FAR_ZONE_X = (-32.0, 32.0)
FAR_ZONE_Y = (2.6, 8.5)
FAR_ZONE_Z = (-200.0, -150.0)

VIEW_GAP = math.radians(1.5)      # 目标在画面上的最小角间隙，防止视觉重叠


def scene_for(mode: dict) -> dict:
    """近距房间 / 远距靶道两套场景尺度。"""
    if mode.get("bullet"):
        return {"x": 45.0, "back": -272.0, "front": 8.0, "ceil": 34.0,
                "fog": (120.0, 430.0), "grid": 10.0, "far": 700.0}
    return {"x": ARENA_X, "back": ARENA_Z_BACK, "front": ARENA_Z_FRONT,
            "ceil": CEIL_Y, "fog": (11.0, 30.0), "grid": 1.0, "far": 60.0}


def zone_for(mode: dict):
    if mode.get("bullet"):
        return FAR_ZONE_X, FAR_ZONE_Y, FAR_ZONE_Z
    return ZONE_X, ZONE_Y, ZONE_Z

FOV_PLAY = 74.0
FOV_GUN = 55.0
ADS_ZOOM = 1.25                  # 机瞄放大倍数

# 灵敏度按「三角洲行动」口径：每鼠标计数转动 0.022° × 灵敏度（社区换算标准，与 CS2 同系数）
DF_DEG_PER_COUNT = 0.022
SENS_DEFAULT = 3.0
SENS_MIN, SENS_MAX, SENS_STEP = 0.1, 10.0, 0.1
ADS_MODES = {"hold": "长按", "toggle": "单点"}


def sens_to_rad(value: float) -> float:
    """灵敏度数值 → 每像素转动的弧度。"""
    return math.radians(DF_DEG_PER_COUNT * value)


def sens_cm360(value: float, dpi: float = 800.0) -> float:
    """转满 360° 需要的鼠标垫距离（厘米），用于换算预览。"""
    return 2.54 * 360.0 / (dpi * value * DF_DEG_PER_COUNT)


def ads_fov(base_fov: float, ads: float) -> float:
    """机瞄时的透视 FOV。

    放大倍数按真实光学定义：tan(fov/2) 缩小 zoom 倍，物体视角才放大 zoom 倍。
    直接 fov/1.25 得到的其实是约 1.33 倍，会偏大。
    """
    zoom = 1.0 + (ADS_ZOOM - 1.0) * ads
    half = math.radians(base_fov) / 2.0
    return math.degrees(2.0 * math.atan(math.tan(half) / zoom))


def ads_sensitivity(base_sens: float, ads: float) -> float:
    """机瞄时按同样倍数降低灵敏度，保证鼠标位移与准心位移的手感一致。"""
    zoom = 1.0 + (ADS_ZOOM - 1.0) * ads
    return base_sens / zoom

# 配色（RGB 0-1）
C_BG = (0.043, 0.059, 0.078)
C_FLOOR = (0.105, 0.125, 0.150)
C_WALL = (0.125, 0.145, 0.175)
C_WALL_BACK = (0.098, 0.112, 0.138)
C_GRID = (0.13, 0.42, 0.52)
C_CYAN = (0.0, 0.83, 1.0)
C_CYAN_DIM = (0.06, 0.20, 0.26)
C_RED = (1.0, 0.25, 0.36)
C_ORANGE = (1.0, 0.62, 0.25)
C_TEXT = (0.90, 0.95, 1.0)
C_DIM = (0.49, 0.55, 0.63)
C_GOLD = (1.0, 0.82, 0.40)
C_PANEL = (0.078, 0.106, 0.145)
C_PANEL_HI = (0.106, 0.149, 0.204)
C_LINE = (0.141, 0.196, 0.267)

def data_dir() -> Path:
    """可写目录：源码运行时用脚本所在目录，打包成 exe 后写 %APPDATA%。

    安装到 Program Files 时程序目录是只读的，成绩和录制必须放到用户目录。
    """
    if getattr(sys, "frozen", False):
        base = Path(os.environ.get("APPDATA") or Path.home()) / "AimTrainer"
        base.mkdir(parents=True, exist_ok=True)
        return base
    return Path(__file__).resolve().parent


DATA_FILE = data_dir() / "aim_scores_3d.json"


# ────────────────────────────── 引擎（纯逻辑） ──────────────────────────────


@dataclass
class Target:
    x: float
    y: float
    z: float
    r: float
    vx: float = 0.0
    vy: float = 0.0
    number: int | None = None      # 顺序切换模式的编号，None = 障碍球
    tid: int = 0                   # 采集用的稳定标识

    def position_at(self, t: float):
        return (self.x + self.vx * t, self.y + self.vy * t, self.z)

    def step(self, dt: float, xr=None, yr=None):
        """提前量模式的目标匀速横移，碰到边界反弹。"""
        if not (self.vx or self.vy):
            return
        xr = xr or ZONE_X
        yr = yr or ZONE_Y
        self.x += self.vx * dt
        self.y += self.vy * dt
        if self.x - self.r < xr[0]:
            self.x = xr[0] + self.r
            self.vx = abs(self.vx)
        elif self.x + self.r > xr[1]:
            self.x = xr[1] - self.r
            self.vx = -abs(self.vx)
        if self.y - self.r < yr[0]:
            self.y = yr[0] + self.r
            self.vy = abs(self.vy)
        elif self.y + self.r > yr[1]:
            self.y = yr[1] - self.r
            self.vy = -abs(self.vy)


@dataclass
class Bullet:
    """提前量模式下的一发子弹：开火时解算好命中，按飞行时间延迟结算。"""
    origin: tuple
    direction: tuple
    speed: float
    flight: float
    target: Target | None
    impact: tuple
    target_pos: tuple
    gap: float
    kind: str
    t0: float = 0.0
    resolved: bool = False
    lead: str = ""
    vfrom: tuple = ()
    vto: tuple = ()


class Engine:
    """三维靶场状态与射线判定，不依赖 OpenGL，可独立测试。"""

    def __init__(self, mode: dict, rng: random.Random | None = None):
        self.mode = mode
        self.rng = rng or random.Random()
        self.targets: list[Target] = []
        self.bullets: list[Bullet] = []
        self.events: list[tuple] = []      # 延迟结算产生的事件，供界面消费
        self.hits = 0
        self.misses = 0
        self.under = 0                     # 提前不足次数
        self.over = 0                      # 提前过量次数
        self.gaps: list[float] = []
        self.kill_times: list[float] = []
        self.seq_next = 1                  # 顺序切换模式：下一个应打的编号
        self.wrong_hits = 0                # 顺序切换模式：打错次数
        self.rounds_done = 0               # 顺序切换模式：打完整轮数
        self._tid_seq = 0
        self.started = time.perf_counter()
        self._slots = self._make_slots() if mode.get("slots") else None
        for _ in range(mode["targets"]):
            self._spawn()
        if mode.get("sequence"):
            self._assign_numbers()

    def _make_slots(self):
        """3×3 九宫格：正方形格子，中心在 (0, 2.6)，位于 z=-9 的墙面上。"""
        cols, rows = self.mode["slots"]
        step = 1.5
        xs = [(i - (cols - 1) / 2.0) * step for i in range(cols)]
        ys = [2.6 + (i - (rows - 1) / 2.0) * step for i in range(rows)]
        z = -9.0
        return [(x, y, z) for y in ys for x in xs]

    def view_slack(self, pos, radius: float) -> float:
        """候选点在视野中的最小角间隙（弧度）。负数表示会和别的目标在画面上重叠。

        玩家位置固定，所以「屏幕上体积重合」等价于球心方向的夹角小于两者角半径之和：
        角半径 = asin(r / 距离)。
        """
        vx, vy, vz = pos[0] - EYE[0], pos[1] - EYE[1], pos[2] - EYE[2]
        d_new = math.sqrt(vx * vx + vy * vy + vz * vz)
        if d_new <= radius:
            return -math.inf
        half_new = math.asin(min(1.0, radius / d_new))

        worst = math.inf
        for t in self.targets:
            tx, ty, tz = t.x - EYE[0], t.y - EYE[1], t.z - EYE[2]
            d_t = math.sqrt(tx * tx + ty * ty + tz * tz)
            if d_t <= t.r:
                continue
            cos_a = (vx * tx + vy * ty + vz * tz) / (d_new * d_t)
            ang = math.acos(max(-1.0, min(1.0, cos_a)))
            need = half_new + math.asin(min(1.0, t.r / d_t)) + VIEW_GAP
            worst = min(worst, ang - need)
        return worst

    @staticmethod
    def _ang_gap(pos, radius: float, other, orad: float) -> float:
        """两点在玩家视野里的角间隙（弧度），负数表示会重叠。"""
        vx, vy, vz = pos[0] - EYE[0], pos[1] - EYE[1], pos[2] - EYE[2]
        ax, ay, az = other[0] - EYE[0], other[1] - EYE[1], other[2] - EYE[2]
        dv = math.sqrt(vx * vx + vy * vy + vz * vz)
        da = math.sqrt(ax * ax + ay * ay + az * az)
        if dv <= radius or da <= orad:
            return -math.inf
        cos_a = (vx * ax + vy * ay + vz * az) / (dv * da)
        ang = math.acos(max(-1.0, min(1.0, cos_a)))
        return ang - (math.asin(min(1.0, radius / dv))
                      + math.asin(min(1.0, orad / da)) + VIEW_GAP)

    def _random_position(self, radius: float, avoid=None, avoid_r: float = 0.0):
        gap = self.mode["spacing"]
        xr, yr, zr = zone_for(self.mode)
        best, best_slack = None, -math.inf
        for _ in range(500):
            x = self.rng.uniform(*xr)
            y = self.rng.uniform(*yr)
            z = self.rng.uniform(*zr)
            if any(math.dist((x, y, z), (t.x, t.y, t.z)) < t.r + radius + gap
                   for t in self.targets):
                continue
            # 刚被打掉的那个位置不能再用，否则看起来像「球没消失」
            if avoid is not None and self._ang_gap((x, y, z), radius, avoid, avoid_r) < 0.0:
                continue
            slack = self.view_slack((x, y, z), radius)
            if slack >= 0.0:
                return x, y, z
            if slack > best_slack:
                best, best_slack = (x, y, z), slack
        if best is not None:
            return best
        return 0.0, 2.1, (zr[0] + zr[1]) / 2

    def _spawn(self, avoid=None):
        radius = self.mode["radius"]
        if self._slots:
            used = {(round(t.x, 2), round(t.y, 2), round(t.z, 2)) for t in self.targets}
            if avoid is not None:
                used.add((round(avoid[0], 2), round(avoid[1], 2), round(avoid[2], 2)))
            free = [s for s in self._slots if (round(s[0], 2), round(s[1], 2), round(s[2], 2)) not in used]
            if not free:
                # 只剩刚腾出来的那一格时才允许复用
                free = [s for s in self._slots
                        if (round(s[0], 2), round(s[1], 2), round(s[2], 2)) not in
                        {(round(t.x, 2), round(t.y, 2), round(t.z, 2)) for t in self.targets}]
            if not free:
                return
            x, y, z = self.rng.choice(free)
        else:
            x, y, z = self._random_position(radius, avoid=avoid, avoid_r=radius)

        vx = vy = 0.0
        speed = self.mode.get("speed", 0.0)
        if speed:
            s = speed * self.rng.uniform(0.85, 1.15)
            vy = s * self.rng.uniform(-0.22, 0.22)
            vx = self.rng.choice((-1.0, 1.0)) * math.sqrt(max(s * s - vy * vy, 0.01))
        self.targets.append(Target(x, y, z, radius, vx, vy, tid=self._next_tid()))

    def _next_tid(self) -> int:
        self._tid_seq += 1
        return self._tid_seq

    def raycast(self, origin, direction):
        """返回 (命中的目标 或 None, 距离)。"""
        ox, oy, oz = origin
        dx, dy, dz = direction
        best_t, best = math.inf, None
        for t in self.targets:
            cx, cy, cz = ox - t.x, oy - t.y, oz - t.z
            b = cx * dx + cy * dy + cz * dz
            c = cx * cx + cy * cy + cz * cz - t.r * t.r
            disc = b * b - c
            if disc < 0:
                continue
            sq = math.sqrt(disc)
            tt = -b - sq
            if tt <= 0.05:
                tt = -b + sq
            if tt <= 0.05:
                continue
            if tt < best_t:
                best_t, best = tt, t
        return best, (best_t if best else math.inf)

    # ── 提前量：时空射线求交 ──

    @staticmethod
    def _intercept(origin, direction, speed, target: Target):
        """|P + D·s·t - (T + V·t)| = r 的最小正根。"""
        ax, ay, az = origin[0] - target.x, origin[1] - target.y, origin[2] - target.z
        bx = direction[0] * speed - target.vx
        by = direction[1] * speed - target.vy
        bz = direction[2] * speed
        a = bx * bx + by * by + bz * bz
        b = 2.0 * (ax * bx + ay * by + az * bz)
        c = ax * ax + ay * ay + az * az - target.r * target.r
        if c <= 0.0:
            return 0.0
        disc = b * b - 4.0 * a * c
        if disc < 0.0:
            return None
        sq = math.sqrt(disc)
        t = (-b - sq) / (2.0 * a)
        if t >= 0.0:
            return t
        t = (-b + sq) / (2.0 * a)
        return t if t >= 0.0 else None

    @staticmethod
    def _closest(origin, direction, speed, target: Target):
        """落空时子弹与目标的最近距离、时刻、双方位置。"""
        ax, ay, az = origin[0] - target.x, origin[1] - target.y, origin[2] - target.z
        bx = direction[0] * speed - target.vx
        by = direction[1] * speed - target.vy
        bz = direction[2] * speed
        denom = bx * bx + by * by + bz * bz
        t = 0.0
        if denom > 1e-9:
            t = max(0.0, -(ax * bx + ay * by + az * bz) / denom)
        bullet = (origin[0] + direction[0] * speed * t,
                  origin[1] + direction[1] * speed * t,
                  origin[2] + direction[2] * speed * t)
        tgt = target.position_at(t)
        return t, math.dist(bullet, tgt), bullet, tgt

    @staticmethod
    def _lead_side(bullet, tgt, direction, target: Target) -> str:
        """子弹落在目标身后为提前不足，落在身前为提前过量。"""
        mx, my, mz = bullet[0] - tgt[0], bullet[1] - tgt[1], bullet[2] - tgt[2]
        dd = mx * direction[0] + my * direction[1] + mz * direction[2]
        mx, my, mz = mx - dd * direction[0], my - dd * direction[1], mz - dd * direction[2]
        vx, vy, vz = target.vx, target.vy, 0.0
        dv = vx * direction[0] + vy * direction[1] + vz * direction[2]
        vx, vy, vz = vx - dv * direction[0], vy - dv * direction[1], vz - dv * direction[2]
        d = mx * vx + my * vy + mz * vz
        if d < -1e-6:
            return "under"
        if d > 1e-6:
            return "over"
        return ""

    def _fire_projectile(self, origin, direction, speed, now):
        best_t, best_target = math.inf, None
        for t in self.targets:
            tt = self._intercept(origin, direction, speed, t)
            if tt is not None and tt < best_t:
                best_t, best_target = tt, t

        if best_target is not None:
            impact = (origin[0] + direction[0] * speed * best_t,
                      origin[1] + direction[1] * speed * best_t,
                      origin[2] + direction[2] * speed * best_t)
            self.bullets.append(Bullet(origin, direction, speed, best_t,
                                       best_target, impact, impact, 0.0, "hit", t0=now))
            return "pending", best_t

        worst = None
        for t in self.targets:
            tt, gap, bullet, tgt = self._closest(origin, direction, speed, t)
            if worst is None or gap < worst[1]:
                worst = (tt, gap, bullet, tgt, t)

        if worst is None:
            far = 40.0
            impact = (origin[0] + direction[0] * far,
                      origin[1] + direction[1] * far,
                      origin[2] + direction[2] * far)
            self.bullets.append(Bullet(origin, direction, speed, far / speed,
                                       None, impact, impact, 0.0, "miss", t0=now))
            return "pending", far / speed

        tt, gap, bullet, tgt, target = worst
        lead = self._lead_side(bullet, tgt, direction, target)
        self.bullets.append(Bullet(origin, direction, speed, tt, None, bullet, tgt,
                                   gap, "miss", t0=now, lead=lead))
        return "pending", tt

    def step(self, dt: float, now: float):
        """推进目标运动，并结算已飞抵的子弹。"""
        xr, yr, _ = zone_for(self.mode)
        for t in self.targets:
            t.step(dt, xr, yr)
        for b in self.bullets:
            if not b.resolved and now >= b.t0 + b.flight:
                b.resolved = True
                if b.target is not None and b.target in self.targets:
                    vacated = b.target_pos
                    self.targets.remove(b.target)
                    self.hits += 1
                    self.kill_times.append(now - self.started)
                    self._spawn(avoid=vacated)
                    self.events.append(("hit", b))
                else:
                    self.misses += 1
                    self.gaps.append(b.gap)
                    if b.lead == "under":
                        self.under += 1
                    elif b.lead == "over":
                        self.over += 1
                    self.events.append(("miss", b))

    def shoot(self, origin, direction, now: float | None = None):
        """静态模式立即判定；提前量模式返回 'pending'，等子弹飞抵再结算。"""
        now = time.perf_counter() if now is None else now
        speed = self.mode.get("bullet", 0.0)
        if speed:
            return self._fire_projectile(origin, direction, speed, now)
        if self.mode.get("sequence"):
            return self._shoot_sequence(origin, direction, now)

        target, dist = self.raycast(origin, direction)
        if target is None:
            self.misses += 1
            return "miss", math.inf
        vacated = (target.x, target.y, target.z)
        self.targets.remove(target)
        self.hits += 1
        self.kill_times.append(now - self.started)
        self._spawn(avoid=vacated)
        return "hit", dist

    # ── 顺序切换 ──

    def _assign_numbers(self):
        """把 1..N 随机分配给场上 N 个球，其余的保持为障碍球。"""
        n = int(self.mode.get("numbers", 6))
        pool = self.targets[:]
        self.rng.shuffle(pool)
        for i, t in enumerate(pool):
            t.number = (i + 1) if i < n else None
        self.seq_next = 1

    def _relocate(self, target: Target):
        """打错的球：保持编号（或无障碍），换到新位置。"""
        self.targets.remove(target)
        radius = self.mode["radius"]
        x, y, z = self._random_position(radius)
        target.x, target.y, target.z = x, y, z
        self.targets.append(target)

    def _spawn_obstacle(self, avoid=None):
        """打掉一个编号球后，补一个没有数字的障碍球。"""
        radius = self.mode["radius"]
        x, y, z = self._random_position(radius, avoid=avoid, avoid_r=radius)
        self.targets.append(Target(x, y, z, radius, number=None, tid=self._next_tid()))

    def _shoot_sequence(self, origin, direction, now):
        """按 1→6 顺序击破；打错扣分并让该球换位置。"""
        target, dist = self.raycast(origin, direction)
        if target is None:
            self.misses += 1
            return "miss", math.inf

        if target.number is not None and target.number == self.seq_next:
            vacated = (target.x, target.y, target.z)
            self.targets.remove(target)
            self.hits += 1
            self.kill_times.append(now - self.started)
            self.seq_next += 1
            self._spawn_obstacle(avoid=vacated)
            if self.seq_next > int(self.mode.get("numbers", 6)):
                # 一轮打完：场上所有球重新分配编号，位置不变
                self.rounds_done += 1
                self._assign_numbers()
            return "hit", dist

        # 顺序错误：扣分，该球换位置后继续
        self.misses += 1
        self.wrong_hits += 1
        self._relocate(target)
        return "wrong", dist

    @property
    def shots(self) -> int:
        return self.hits + self.misses

    @property
    def score(self) -> int:
        return max(0, self.hits * HIT_SCORE - self.misses * MISS_PENALTY)

    @property
    def accuracy(self) -> float:
        return (self.hits / self.shots * 100.0) if self.shots else 0.0

    @property
    def avg_ttk(self) -> float:
        if not self.kill_times:
            return 0.0
        gaps = [self.kill_times[0]] + [b - a for a, b in zip(self.kill_times, self.kill_times[1:])]
        return sum(gaps) / len(gaps)

    @property
    def avg_gap(self) -> float:
        """提前量模式下打空的平均偏差（米）。"""
        return (sum(self.gaps) / len(self.gaps)) if self.gaps else 0.0


# ────────────────────────────── 定位分析 ──────────────────────────────
#
# 结算页用：判断每一发未命中是「定位不足」「定位过多」「横向偏离」还是「无效击枪」。
# 细节与验证见 tools/README.md，这里是与游戏一起发布的精简版（最近目标 + 模糊闸门 +
# 两枪联合修正）。

AMB_RATIO = 0.22       # 前两名目标距离差小于此比例 → 视为模糊
AMB_FAR = 1.6          # 且最近目标不超过目标半径的这么多倍
FIX_GAP = 0.90         # 两枪联合修正的最大间隔（秒）
MOVE_MIN = 0.12        # 小于这个角位移视为「没动」（度）


def _aim_pt(shot):
    """yaw/pitch（弧度）→ 世界瞄准坐标（度，X 右 Y 上）。"""
    yaw, pitch = shot["aim"]
    return (-math.degrees(yaw), math.degrees(pitch))


def _tgt_pt(shot, tgt):
    x, y = _aim_pt(shot)
    return (x + tgt["u"], y + tgt["v"])


def _classify(shot, tid):
    """在「意图就是 tid」的前提下做误差分解。"""
    tg = shot.get("targets") or []
    tgt = next((t for t in tg if t["tid"] == tid), None)
    if tgt is None:
        return None
    A = _aim_pt(shot)
    trail = shot.get("trail") or []
    start = (-math.degrees(trail[0][1]), math.degrees(trail[0][2])) if trail else A
    mv = (A[0] - start[0], A[1] - start[1])
    if math.hypot(*mv) < MOVE_MIN:
        return {"kind": "uncertain", "tid": tid, "par": 0.0}
    u = (mv[0] / math.hypot(*mv), mv[1] / math.hypot(*mv))
    T = _tgt_pt(shot, tgt)
    e = (A[0] - T[0], A[1] - T[1])
    par = e[0] * u[0] + e[1] * u[1]
    perp = math.hypot(e[0] - par * u[0], e[1] - par * u[1])
    if abs(par) < abs(perp):
        return {"kind": "lateral", "tid": tid, "par": par}
    return {"kind": "under" if par < 0 else "over", "tid": tid, "par": par}


def analyze_shots(shots) -> dict:
    """返回 {under, over, lateral, uncertain, hits, avg_par, corrected}。"""
    out = {"hit": 0, "under": 0, "over": 0, "lateral": 0, "uncertain": 0,
           "avg_par": 0.0, "corrected": 0}
    if not shots:
        return out

    res = []
    for s in shots:
        if s["result"] == "hit":
            res.append({"kind": "hit"})
            continue
        tg = s.get("targets") or []
        if not tg:
            res.append({"kind": "uncertain"})
            continue
        A = _aim_pt(s)
        ds = {t["tid"]: math.hypot(A[0] - _tgt_pt(s, t)[0], A[1] - _tgt_pt(s, t)[1]) for t in tg}
        tid = min(ds, key=ds.get)
        ranked = sorted(ds.values())
        rmax = max(t["r"] for t in tg)
        # 落点卡在两个目标中间 → 单帧无法判断意图，交给补枪定
        ambiguous = (len(ranked) >= 2 and ranked[0] > 1e-6
                     and (ranked[1] - ranked[0]) < AMB_RATIO * ranked[0]
                     and ranked[0] < AMB_FAR * rmax)
        r = _classify(s, tid) or {"kind": "uncertain", "tid": tid}
        if ambiguous:
            r = {"kind": "uncertain", "tid": tid, "par": 0.0, "ambiguous": True}
        res.append(r)

    # 两枪联合修正：0.9 秒内补枪命中某个候选目标 → 上一发改判为对着它
    for i, r in enumerate(res):
        if r["kind"] != "uncertain":
            continue
        for j in range(i + 1, min(i + 3, len(shots))):
            if shots[j]["t"] - shots[i]["t"] > FIX_GAP:
                break
            if shots[j]["result"] != "hit":
                continue
            k = shots[j].get("hit_tid")
            cand = shots[i].get("targets") or []
            if k is None or not any(t["tid"] == k for t in cand):
                break
            fixed = _classify(shots[i], k)
            if fixed:
                res[i] = fixed
                out["corrected"] += 1
            break

    pars = []
    for r in res:
        out[r["kind"]] = out.get(r["kind"], 0) + 1
        if r["kind"] in ("under", "over") and r.get("par") is not None:
            pars.append(abs(r["par"]))
    out["avg_par"] = (sum(pars) / len(pars)) if pars else 0.0
    return out


# ────────────────────────────── 存档 ──────────────────────────────


def load_data() -> dict:
    try:
        with open(DATA_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_data(d: dict) -> None:
    try:
        with open(DATA_FILE, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


# ────────────────────────────── 文字（渲染到纹理） ──────────────────────────────

_FONT_CANDIDATES = {
    "ui": ["C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/simhei.ttf"],
    "num": ["C:/Windows/Fonts/consola.ttf", "C:/Windows/Fonts/arialbd.ttf"],
}


def _rgb255(color):
    """把 0-1 的浮点色转换成 pygame 需要的 0-255 整数。"""
    if max(color[:3]) <= 1.0:
        return tuple(int(round(c * 255)) for c in color[:3])
    return tuple(int(c) for c in color[:3])


class TextPainter:
    """把文字渲染成 OpenGL 纹理并缓存，避免每帧重建。"""

    def __init__(self):
        self._fonts: dict[tuple[str, int, bool], pygame.font.Font] = {}
        self._tex: dict[tuple, tuple[int, int, int]] = {}

    def font(self, size: int, num: bool = False, bold: bool = False):
        key = ("num" if num else "ui", size, bold)
        if key not in self._fonts:
            path = None
            for cand in _FONT_CANDIDATES["num" if num else "ui"]:
                if Path(cand).exists():
                    path = cand
                    break
            try:
                f = pygame.font.Font(path, size) if path else pygame.font.SysFont(None, size)
            except Exception:
                f = pygame.font.SysFont(None, size)
            f.set_bold(bold)
            self._fonts[key] = f
        return self._fonts[key]

    def _texture(self, text: str, size: int, color, num: bool, bold: bool):
        key = (text, size, color, num, bold)
        if key in self._tex:
            return self._tex[key]
        surf = self.font(size, num, bold).render(text, True, _rgb255(color))
        w, h = surf.get_size()
        data = pygame.image.tostring(surf, "RGBA", True)
        tex = glGenTextures(1)
        glBindTexture(GL_TEXTURE_2D, tex)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)
        glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, w, h, 0, GL_RGBA, GL_UNSIGNED_BYTE, data)
        if len(self._tex) > 400:      # 简单上限，防纹理堆积
            old = next(iter(self._tex))
            glDeleteTextures([self._tex.pop(old)[0]])
        self._tex[key] = (tex, w, h)
        return self._tex[key]

    def draw(self, text, x, y, size=22, color=(230, 241, 255), anchor="left", num=False, bold=False):
        if not text:
            return 0, 0
        tex, w, h = self._texture(str(text), size, color, num, bold)
        if anchor == "center":
            x -= w / 2
        elif anchor == "right":
            x -= w
        glEnable(GL_TEXTURE_2D)
        glBindTexture(GL_TEXTURE_2D, tex)
        glColor4f(1, 1, 1, 1)
        glBegin(GL_QUADS)
        glTexCoord2f(0, 0); glVertex2f(x, y + h)
        glTexCoord2f(1, 0); glVertex2f(x + w, y + h)
        glTexCoord2f(1, 1); glVertex2f(x + w, y)
        glTexCoord2f(0, 1); glVertex2f(x, y)
        glEnd()
        glDisable(GL_TEXTURE_2D)
        return w, h


# ────────────────────────────── 2D 绘制辅助 ──────────────────────────────


def fill_rect(x0, y0, x1, y1, color, alpha=1.0):
    glDisable(GL_TEXTURE_2D)
    glColor4f(color[0], color[1], color[2], alpha)
    glBegin(GL_QUADS)
    glVertex2f(x0, y0); glVertex2f(x1, y0)
    glVertex2f(x1, y1); glVertex2f(x0, y1)
    glEnd()


def stroke_rect(x0, y0, x1, y1, color, width=1.5, alpha=1.0):
    glDisable(GL_TEXTURE_2D)
    glColor4f(color[0], color[1], color[2], alpha)
    glLineWidth(width)
    glBegin(GL_LINE_LOOP)
    glVertex2f(x0, y0); glVertex2f(x1, y0)
    glVertex2f(x1, y1); glVertex2f(x0, y1)
    glEnd()
    glLineWidth(1.0)


def fill_round_rect(x0, y0, x1, y1, color, r=14, alpha=1.0):
    """圆角矩形：中心矩形 + 四角三角扇。"""
    glDisable(GL_TEXTURE_2D)
    glColor4f(color[0], color[1], color[2], alpha)
    fill_rect(x0 + r, y0, x1 - r, y1, color, alpha)
    fill_rect(x0, y0 + r, x1, y1 - r, color, alpha)
    for cx, cy, a0 in ((x1 - r, y1 - r, 0), (x0 + r, y1 - r, 90),
                       (x0 + r, y0 + r, 180), (x1 - r, y0 + r, 270)):
        glColor4f(color[0], color[1], color[2], alpha)
        glBegin(GL_TRIANGLE_FAN)
        glVertex2f(cx, cy)
        for i in range(9):
            ang = math.radians(a0 + i * 90 / 8)
            glVertex2f(cx + r * math.cos(ang), cy + r * math.sin(ang))
        glEnd()


# ────────────────────────────── 游戏主体 ──────────────────────────────


def direction_from(yaw: float, pitch: float):
    """由视角角得到世界空间视线方向。

    与 render_scene 中的 glRotatef(-pitch, X) · glRotatef(-yaw, Y) 严格互逆：
    相机空间 (0,0,-1) 经 R_y(yaw)·R_x(pitch) 变换后即该向量。
    """
    cp, sp = math.cos(pitch), math.sin(pitch)
    return (-math.sin(yaw) * cp, sp, -math.cos(yaw) * cp)


class Game:
    def __init__(self, record: bool = False):
        pygame.init()
        pygame.display.gl_set_attribute(pygame.GL_DEPTH_SIZE, 24)
        pygame.display.gl_set_attribute(pygame.GL_MULTISAMPLEBUFFERS, 1)
        pygame.display.gl_set_attribute(pygame.GL_MULTISAMPLESAMPLES, 4)
        self.screen = pygame.display.set_mode(
            (WIN_W, WIN_H), pygame.OPENGL | pygame.DOUBLEBUF | pygame.RESIZABLE
        )
        pygame.display.set_caption("Aim Trainer 3D · 复刻版")
        self._set_icon()

        # 采集（只写字，不参与任何判定）
        self.recording = record
        self.shot_log: list[dict] = []
        self.aim_hist: deque = deque(maxlen=160)
        self.round_meta: dict = {}

        self.clock = pygame.time.Clock()
        self.text = TextPainter()
        self.quadric = gluNewQuadric()
        gluQuadricNormals(self.quadric, GLU_SMOOTH)

        self.data = load_data()
        self.best = self.data.setdefault("best", {})
        self.crosshair = self.data.get("crosshair", "cross")
        if self.crosshair not in CROSSHAIRS:
            self.crosshair = "cross"

        try:
            self.sens = float(self.data.get("sens", SENS_DEFAULT))
        except (TypeError, ValueError):
            self.sens = SENS_DEFAULT
        self.sens = max(SENS_MIN, min(SENS_MAX, self.sens))

        # 默认单点开镜：点一下右键开、再点一下关
        self.ads_mode = self.data.get("ads_mode", "toggle")
        if self.ads_mode not in ADS_MODES:
            self.ads_mode = "toggle"

        self.state = "menu"
        self.engine: Engine | None = None
        self.mode_key = MODE_ORDER[0]
        self.mode = MODES[self.mode_key]
        self.pending_key = None
        self.settings_from_pause = False
        self.labels: list[tuple] = []      # 顺序切换模式：球下方数字的屏幕坐标
        self.last_shot = -99.0
        self.blocked_flash = 0.0
        self.vel_text = ""
        self.vel_note = ""
        self.vel_note_t = 0.0
        self.scene = scene_for(MODES[self.mode_key])
        self.scope_zoom = ADS_ZOOM
        self.round_start = 0.0
        self.paused_at = 0.0
        self.result = None
        self.is_record = False

        self.yaw = 0.0
        self.pitch = 0.0
        self.ads = 0.0          # 0 = 腰射，1 = 完全开镜
        self.ads_hold = False   # 右键是否按住
        self.recoil = 0.0
        self.flash = 0.0
        self.effects: list[dict] = []
        self.feedback = None           # 提前量模式的浮动提示
        self.hitmark = 0.0
        self.missmark = 0.0
        self.zones: list[tuple] = []   # 菜单热区
        self.repeat = None             # 长按连加的按钮
        self.running = True
        self.time_now = 0.0
        self.menu_yaw = 0.0
        self.dt = 0.0

        self._init_gl()
        self.set_grab(False)

    def _set_icon(self):
        s = pygame.Surface((64, 64), pygame.SRCALPHA)
        pygame.draw.circle(s, (0, 212, 255), (32, 32), 24, 5)
        for a, b in (((32, 2), (32, 16)), ((32, 48), (32, 62)),
                     ((2, 32), (16, 32)), ((48, 32), (62, 32))):
            pygame.draw.line(s, (255, 64, 92), a, b, 5)
        pygame.display.set_icon(s)

    def _init_gl(self):
        glEnable(GL_DEPTH_TEST)
        glDepthFunc(GL_LEQUAL)
        glShadeModel(GL_SMOOTH)
        glClearColor(*C_BG, 1.0)
        glEnable(GL_LINE_SMOOTH)
        glHint(GL_LINE_SMOOTH_HINT, GL_NICEST)
        glEnable(GL_BLEND)
        glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
        glEnable(GL_COLOR_MATERIAL)
        glColorMaterial(GL_FRONT_AND_BACK, GL_AMBIENT_AND_DIFFUSE)
        glEnable(GL_NORMALIZE)

        glEnable(GL_LIGHTING)
        glEnable(GL_LIGHT0)
        glLightModelfv(GL_LIGHT_MODEL_AMBIENT, (0.24, 0.28, 0.33, 1.0))
        glLightfv(GL_LIGHT0, GL_POSITION, (2.5, 7.0, 3.0, 0.0))
        glLightfv(GL_LIGHT0, GL_DIFFUSE, (0.95, 0.97, 1.0, 1.0))
        glLightfv(GL_LIGHT0, GL_SPECULAR, (0.5, 0.55, 0.6, 1.0))
        glEnable(GL_LIGHT1)
        glLightfv(GL_LIGHT1, GL_POSITION, (-6.0, 3.0, -4.0, 0.0))
        glLightfv(GL_LIGHT1, GL_DIFFUSE, (0.18, 0.35, 0.45, 1.0))

        glEnable(GL_FOG)
        glFogi(GL_FOG_MODE, GL_LINEAR)
        glFogf(GL_FOG_START, 11.0)
        glFogf(GL_FOG_END, 30.0)
        glFogfv(GL_FOG_COLOR, (*C_BG, 1.0))
        glMaterialf(GL_FRONT_AND_BACK, GL_SHININESS, 42.0)

    # ── 输入与状态切换 ──

    def set_grab(self, on: bool):
        if on:
            pygame.event.set_grab(True)
            pygame.mouse.set_visible(False)
            pygame.mouse.get_rel()
        else:
            pygame.event.set_grab(False)
            pygame.mouse.set_visible(True)

    def start_round(self, key, bullet=None):
        self.mode_key = key
        mode = dict(MODES[key])
        if bullet is not None:
            mode["bullet"] = float(bullet)
        self.mode = mode
        self.engine = Engine(mode)
        self.scene = scene_for(mode)
        self.scope_zoom = float(mode.get("scope", ADS_ZOOM))
        self.shot_log = []
        self.aim_hist.clear()
        self.round_meta = {
            "mode": key,
            "mode_name": mode["name"],
            "targets": mode.get("targets"),
            "radius": mode.get("radius"),
            "sequence": bool(mode.get("sequence")),
            "bullet": mode.get("bullet"),
        }
        self.state = "playing"
        self.result = None
        self.is_record = False
        self.round_start = time.perf_counter()
        self.yaw, self.pitch = 0.0, 0.0
        self.ads, self.ads_hold = 0.0, False
        self.recoil = 0.0
        self.flash = 0.0
        self.effects.clear()
        self.feedback = None
        self.last_shot = -99.0
        self.blocked_flash = 0.0
        self._apply_fog()
        self.set_grab(True)

    def _apply_fog(self):
        glFogf(GL_FOG_START, self.scene["fog"][0])
        glFogf(GL_FOG_END, self.scene["fog"][1])

    def zoom_now(self) -> float:
        return 1.0 + (getattr(self, "scope_zoom", ADS_ZOOM) - 1.0) * self.ads

    def fov_now(self) -> float:
        half = math.radians(FOV_PLAY) / 2.0
        return math.degrees(2.0 * math.atan(math.tan(half) / self.zoom_now()))

    def show_menu(self):
        self.state = "menu"
        self.engine = None
        self.mode = MODES[MODE_ORDER[0]]
        self.pending_key = None
        self.scene = scene_for(MODES[MODE_ORDER[0]])
        self.scope_zoom = ADS_ZOOM
        self.ads_hold = False
        self.repeat = None
        self._apply_fog()
        self.set_grab(False)

    def pause(self):
        self.state = "paused"
        self.paused_at = time.perf_counter()
        self.ads_hold = False
        self.set_grab(False)

    def resume(self):
        self.round_start += time.perf_counter() - self.paused_at
        self.state = "playing"
        self.set_grab(True)

    def finish(self):
        assert self.engine
        self.state = "result"
        self.ads_hold = False
        self.set_grab(False)
        self.result = {
            "score": self.engine.score,
            "hits": self.engine.hits,
            "accuracy": self.engine.accuracy,
            "ttk": self.engine.avg_ttk,
            "shots": self.engine.shots,
            "gap": self.engine.avg_gap,
            "under": self.engine.under,
            "over": self.engine.over,
            "wrong": self.engine.wrong_hits,
            "rounds": self.engine.rounds_done,
        }
        # 静态模式：结算页展示定位分析
        if not self.mode.get("bullet"):
            self.result["analysis"] = analyze_shots(self.shot_log)
        prev = self.best.get(self.mode_key, 0)
        self.is_record = self.result["score"] > prev
        if self.is_record:
            self.best[self.mode_key] = self.result["score"]
            save_data(self.data)
        if self.recording:
            self.save_recording()

    # ── 事件 ──

    def handle_events(self):
        for e in pygame.event.get():
            if e.type == pygame.QUIT:
                self.running = False
            elif e.type == pygame.VIDEORESIZE:
                self.on_resize(e.w, e.h)
            elif e.type == pygame.KEYDOWN:
                self.on_key(e)
            elif e.type == pygame.MOUSEBUTTONDOWN and e.button == 1:
                self.on_click(*e.pos)
            elif e.type == pygame.MOUSEBUTTONDOWN and e.button == 3:
                self.on_right_down()
            elif e.type == pygame.MOUSEBUTTONUP and e.button == 3:
                self.on_right_up()

    def on_resize(self, w, h):
        self.screen = pygame.display.set_mode((max(800, w), max(600, h)),
                                              pygame.OPENGL | pygame.DOUBLEBUF | pygame.RESIZABLE)

    def on_key(self, e):
        if e.key == pygame.K_ESCAPE:
            if self.state == "playing":
                self.pause()
            elif self.state == "paused":
                self.resume()
            elif self.state == "settings":
                self.close_settings()
            elif self.state in ("result", "velocity"):
                self.show_menu()
            else:
                self.running = False
        elif self.state == "velocity":
            if e.key == pygame.K_BACKSPACE:
                self.vel_text = self.vel_text[:-1]
            elif e.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                self.confirm_velocity()
            elif len(self.vel_text) < 4 and e.unicode and e.unicode.isdigit():
                self.vel_text += e.unicode
        elif self.state == "settings" and e.key in (pygame.K_LEFT, pygame.K_RIGHT):
            self.adjust_sens(-SENS_STEP if e.key == pygame.K_LEFT else SENS_STEP)
        elif e.key == pygame.K_RETURN and self.state == "result":
            self.start_round(self.mode_key, bullet=self.mode.get("bullet"))
        elif e.key in (pygame.K_r,) and self.state in ("playing", "result"):
            self.start_round(self.mode_key, bullet=self.mode.get("bullet"))

    def on_click(self, x, y):
        if self.state == "playing":
            self.fire()
            return
        for x0, y0, x1, y1, cb in self.zones:
            if x0 <= x <= x1 and y0 <= y <= y1:
                cb()
                return
        if self.state == "paused":
            # 点空白处继续
            self.resume()
            return

    def fire(self):
        if not self.engine:
            return
        cd = float(self.mode.get("cooldown", 0.0))
        if cd > 0 and self.time_now - self.last_shot < cd:
            # 拉栓未完成，这一枪打不出去
            self.blocked_flash = 1.0
            return
        self.last_shot = self.time_now
        d = self.forward()

        # 采集：开火前先记下目标快照与轨迹（只用于结算分析，不参与判定）
        snap = trail = pre_tid = None
        if not self.mode.get("bullet"):
            pre = self.engine.raycast(EYE, d)[0]
            pre_tid = pre.tid if pre is not None else None
            snap = self._targets_snapshot()
            trail = [[round(t - self.round_start, 4), round(y, 5), round(p, 5)]
                     for (t, y, p) in self.aim_hist]

        res, dist = self.engine.shoot(EYE, d)
        self.recoil = 1.0
        self.flash = 1.0

        if snap is not None:
            self.shot_log.append({
                "t": round(self.time_now - self.round_start, 4),
                "result": res,                       # hit / miss / wrong
                "hit_tid": pre_tid if res in ("hit", "wrong") else None,
                "aim": [round(self.yaw, 5), round(self.pitch, 5)],
                "targets": snap,
                "trail": trail or [],
            })

        if res == "pending":
            # 提前量模式：子弹飞出去，命中结果等 step() 结算
            b = self.engine.bullets[-1]
            right = (-d[2], 0.0, d[0])
            scale = 1.0 - 0.55 * self.ads
            b.vfrom = (EYE[0] + right[0] * 0.20 * scale + d[0] * 0.62,
                       EYE[1] - 0.14 * scale + d[1] * 0.62,
                       EYE[2] + right[2] * 0.20 * scale + d[2] * 0.62)
            b.vto = b.impact
            return

        if res == "hit":
            self.hitmark = 1.0
            self.effects.append({
                "pos": (EYE[0] + d[0] * dist, EYE[1] + d[1] * dist, EYE[2] + d[2] * dist),
                "t": 0.0, "life": 0.32,
            })
        else:
            self.missmark = 1.0
            if res == "wrong":
                self.feedback = {"text": "顺序错误", "color": C_RED,
                                 "until": self.time_now + 0.6}

    def forward(self):
        # 必须与 render_scene 里的 glRotatef(-yaw) 保持一致，否则瞄准与实际弹道镜像
        return direction_from(self.yaw, self.pitch)

    # ── 采集（离线分析用，不参与任何判定） ──

    def _targets_snapshot(self):
        """把当前目标投影成「相对准心的角度偏移」，单位度。"""
        f = self.forward()
        right = (-f[2], 0.0, f[0])
        rl = math.hypot(right[0], right[2]) or 1.0
        right = (right[0] / rl, 0.0, right[2] / rl)
        up = (right[1] * f[2] - right[2] * f[1],
              right[2] * f[0] - right[0] * f[2],
              right[0] * f[1] - right[1] * f[0])
        out = []
        for t in self.engine.targets:
            dx, dy, dz = t.x - EYE[0], t.y - EYE[1], t.z - EYE[2]
            dist = math.sqrt(dx * dx + dy * dy + dz * dz)
            if dist <= 1e-6:
                continue
            n = (dx / dist, dy / dist, dz / dist)
            z = n[0] * f[0] + n[1] * f[1] + n[2] * f[2]
            if z <= 0.05:
                continue
            u = math.degrees(math.atan2(n[0] * right[0] + n[1] * right[1] + n[2] * right[2], z))
            v = math.degrees(math.atan2(n[0] * up[0] + n[1] * up[1] + n[2] * up[2], z))
            rdeg = math.degrees(math.asin(min(1.0, t.r / dist)))
            out.append({"tid": t.tid, "u": round(u, 3), "v": round(v, 3),
                        "r": round(rdeg, 3), "num": t.number})
        return out

    def save_recording(self):
        if not self.recording or not self.shot_log:
            return None
        folder = data_dir() / "records"
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = folder / f"shots_{stamp}.json"
        payload = dict(self.round_meta)
        payload["recorded_at"] = datetime.now().isoformat(timespec="seconds")
        payload["shots"] = self.shot_log
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=1)
            print(f"[record] {len(self.shot_log)} 发已写入 {path}")
        except Exception as e:
            print(f"[record] 写入失败: {e}")
            return None
        return path

    # ── 主循环 ──

    def run(self):
        while self.running:
            self.dt = min(self.clock.tick(120) / 1000.0, 0.05)
            self.time_now = time.perf_counter()
            self.handle_events()
            self.update()
            self.render()
            pygame.display.flip()
        pygame.quit()

    def update(self):
        if self.state == "playing":
            (dx, dy) = pygame.mouse.get_rel()
            sens = sens_to_rad(self.sens) / self.zoom_now()
            self.yaw -= dx * sens
            self.pitch -= dy * sens
            self.pitch = max(-1.45, min(1.45, self.pitch))
            self.aim_hist.append((self.time_now, self.yaw, self.pitch))
            if self.engine:
                self.engine.step(self.dt, self.time_now)
                self._consume_events()
            left = ROUND_SECONDS - (self.time_now - self.round_start)
            if left <= 0:
                self.finish()
        elif self.state in ("menu", "velocity") or (
                self.state == "settings" and not getattr(self, "settings_from_pause", False)):
            self.menu_yaw = math.sin(self.time_now * 0.13) * 0.30
            self.pitch = 0.02
            self._update_repeat()
        elif self.state == "settings":
            # 从暂停进来的设置：只处理按钮连加，不动镜头
            self._update_repeat()

        # 开镜过渡：约 0.2 秒到位/退出
        target = 1.0 if (self.ads_hold and self.state == "playing") else 0.0
        self.ads += (target - self.ads) * min(1.0, self.dt * 16.0)
        if abs(target - self.ads) < 0.003:
            self.ads = target

        self.recoil = max(0.0, self.recoil - self.dt * 7.0)
        self.flash = max(0.0, self.flash - self.dt * 18.0)
        self.blocked_flash = max(0.0, self.blocked_flash - self.dt * 4.0)
        self.hitmark = max(0.0, self.hitmark - self.dt * 3.2)
        self.missmark = max(0.0, self.missmark - self.dt * 3.2)
        for fx in self.effects:
            fx["t"] += self.dt
        self.effects = [f for f in self.effects if f["t"] < f["life"]]
        if self.feedback and self.feedback["until"] < self.time_now:
            self.feedback = None

    def _consume_events(self):
        """消费引擎里延迟结算的子弹结果。

        提前量模式打空时完全静默：不出提示、不标记、准心也不变红，
        小球照常移动——让玩家自己从「球没消失」判断没打中。
        """
        if not self.engine or not self.engine.events:
            return
        lead_mode = bool(self.engine.mode.get("bullet"))
        for kind, b in self.engine.events:
            if kind == "hit":
                self.hitmark = 1.0
                self.effects.append({"kind": "hit", "pos": b.impact, "to": None,
                                     "t": 0.0, "life": 0.32})
                if lead_mode:
                    self.feedback = {"text": "命中", "color": C_CYAN, "until": self.time_now + 0.45}
            elif not lead_mode:
                # 静态模式保持原有的打空反馈
                self.missmark = 1.0
        self.engine.events.clear()

    def _collect_labels(self, h):
        """把编号球的世界坐标投影到屏幕，供 2D 层画数字。"""
        self.labels = []
        if not (self.engine and self.engine.mode.get("sequence")):
            return
        if self.state not in ("playing", "paused"):
            return
        mv = glGetDoublev(GL_MODELVIEW_MATRIX)
        pj = glGetDoublev(GL_PROJECTION_MATRIX)
        vp = glGetIntegerv(GL_VIEWPORT)
        for t in self.engine.targets:
            if t.number is None:
                continue
            sx, sy, sz = gluProject(t.x, t.y - t.r * 1.45, t.z, mv, pj, vp)
            if 0.0 < sz < 1.0:
                self.labels.append((float(sx), float(h - sy), int(t.number)))

    # ── 渲染 ──

    def render(self):
        w, h = self.screen.get_size()
        self.w, self.h = w, h
        glViewport(0, 0, w, h)
        glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)

        # 从暂停进入设置时保持游戏视角，不要切回菜单的漂移镜头
        menu_cam = self.state in ("menu", "velocity") or (
            self.state == "settings" and not getattr(self, "settings_from_pause", False))
        yaw = self.menu_yaw if menu_cam else self.yaw
        self.render_scene(w, h, yaw)
        self._collect_labels(h)
        self.render_gun(w, h)

        # 2D 层
        glDisable(GL_DEPTH_TEST)
        glDisable(GL_LIGHTING)
        glDisable(GL_FOG)
        glMatrixMode(GL_PROJECTION)
        glLoadIdentity()
        glOrtho(0, w, h, 0, -1, 1)
        glMatrixMode(GL_MODELVIEW)
        glLoadIdentity()

        if self.state == "menu":
            self.draw_menu(w, h)
        elif self.state == "settings":
            self.draw_settings(w, h)
        elif self.state == "velocity":
            self.draw_velocity(w, h)
        else:
            if self.state != "result":
                self.draw_scope(w, h)
                self.draw_hud(w, h)
            if self.state == "paused":
                self.draw_pause(w, h)
            elif self.state == "result":
                self.draw_result(w, h)

        glEnable(GL_DEPTH_TEST)
        glEnable(GL_LIGHTING)
        glEnable(GL_FOG)

    def render_scene(self, w, h, yaw):
        glMatrixMode(GL_PROJECTION)
        glLoadIdentity()
        gluPerspective(self.fov_now(), w / h, 0.06, self.scene["far"])
        glMatrixMode(GL_MODELVIEW)
        glLoadIdentity()
        glRotatef(-math.degrees(self.pitch), 1, 0, 0)
        glRotatef(-math.degrees(yaw), 0, 1, 0)
        glTranslatef(-EYE[0], -EYE[1], -EYE[2])

        self.draw_arena()
        self.draw_targets()
        self.draw_bullets()
        self.draw_effects()

    def draw_arena(self):
        ax = self.scene["x"]
        back = self.scene["back"]
        front = self.scene["front"]
        ceil = self.scene["ceil"]
        grid = self.scene["grid"]

        # 地板
        glColor3f(*C_FLOOR)
        glBegin(GL_QUADS)
        glNormal3f(0, 1, 0)
        glVertex3f(-ax, 0, back)
        glVertex3f(ax, 0, back)
        glVertex3f(ax, 0, front)
        glVertex3f(-ax, 0, front)
        glEnd()

        # 网格线
        glDisable(GL_LIGHTING)
        glColor3f(*C_GRID)
        glLineWidth(1.0)
        glBegin(GL_LINES)
        z = front
        while z >= back:
            glVertex3f(-ax, 0.004, z)
            glVertex3f(ax, 0.004, z)
            z -= grid
        x = -ax
        while x <= ax:
            glVertex3f(x, 0.004, back)
            glVertex3f(x, 0.004, front)
            x += grid
        glEnd()
        glEnable(GL_LIGHTING)

        # 墙
        glColor3f(*C_WALL)
        glBegin(GL_QUADS)
        # 左
        glNormal3f(1, 0, 0)
        glVertex3f(-ax, 0, back); glVertex3f(-ax, 0, front)
        glVertex3f(-ax, ceil, front); glVertex3f(-ax, ceil, back)
        # 右
        glNormal3f(-1, 0, 0)
        glVertex3f(ax, 0, front); glVertex3f(ax, 0, back)
        glVertex3f(ax, ceil, back); glVertex3f(ax, ceil, front)
        # 后
        glColor3f(*C_WALL_BACK)
        glNormal3f(0, 0, 1)
        glVertex3f(-ax, 0, back); glVertex3f(ax, 0, back)
        glVertex3f(ax, ceil, back); glVertex3f(-ax, ceil, back)
        glEnd()

        # 后墙上的发光横条，给纵深一个参照
        glDisable(GL_LIGHTING)
        glColor3f(0.0, 0.42, 0.52)
        glBegin(GL_QUADS)
        glVertex3f(-ax, 0.06, back + 0.01)
        glVertex3f(ax, 0.06, back + 0.01)
        glVertex3f(ax, 0.10, back + 0.01)
        glVertex3f(-ax, 0.10, back + 0.01)
        glEnd()

        # 顶棚
        glColor3f(0.055, 0.068, 0.085)
        glBegin(GL_QUADS)
        glNormal3f(0, -1, 0)
        glVertex3f(-ax, ceil, back)
        glVertex3f(-ax, ceil, front)
        glVertex3f(ax, ceil, front)
        glVertex3f(ax, ceil, back)
        glEnd()
        glEnable(GL_LIGHTING)

    def draw_targets(self):
        if not self.engine:
            return
        for t in self.engine.targets:
            glPushMatrix()
            glTranslatef(t.x, t.y, t.z)
            glColor3f(*C_CYAN)
            glMaterialf(GL_FRONT_AND_BACK, GL_SHININESS, 80.0)
            gluSphere(self.quadric, t.r, 26, 18)
            glDisable(GL_LIGHTING)
            glColor3f(0.72, 0.96, 1.0)
            gluSphere(self.quadric, t.r * 0.22, 14, 10)
            glEnable(GL_LIGHTING)
            glPopMatrix()

    def draw_bullets(self):
        """提前量模式：从枪口到弹头画整条飞行轨迹。"""
        if not self.engine or not self.engine.bullets:
            return
        glDisable(GL_LIGHTING)
        glEnable(GL_BLEND)
        glBlendFunc(GL_SRC_ALPHA, GL_ONE)
        glLineWidth(2.0)
        for b in self.engine.bullets:
            if b.resolved or not b.vfrom:
                continue
            u = min(1.0, max(0.0, (self.time_now - b.t0) / max(b.flight, 1e-6)))
            hx = b.vfrom[0] + (b.vto[0] - b.vfrom[0]) * u
            hy = b.vfrom[1] + (b.vto[1] - b.vfrom[1]) * u
            hz = b.vfrom[2] + (b.vto[2] - b.vfrom[2]) * u
            glColor4f(1.0, 0.80, 0.35, 0.38 + 0.25 * u)
            glBegin(GL_LINES)
            glVertex3f(*b.vfrom)
            glVertex3f(hx, hy, hz)
            glEnd()
            glPushMatrix()
            glTranslatef(hx, hy, hz)
            glColor4f(1.0, 0.95, 0.72, 0.95)
            gluSphere(self.quadric, 0.035, 8, 6)
            glPopMatrix()
        glLineWidth(1.0)
        glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
        glEnable(GL_LIGHTING)

    def draw_effects(self):
        glDisable(GL_LIGHTING)
        for fx in self.effects:
            if fx.get("kind") == "miss":
                # 落空：标出子弹最近点，并连到目标当时的位置
                k = fx["t"] / fx["life"]
                glColor4f(1.0, 0.55, 0.25, 1.0 - k)
                glLineWidth(2.0)
                glBegin(GL_LINES)
                glVertex3f(*fx["pos"])
                glVertex3f(*fx["to"])
                glEnd()
                for px in (fx["pos"], fx["to"]):
                    glPushMatrix()
                    glTranslatef(*px)
                    glPolygonMode(GL_FRONT_AND_BACK, GL_LINE)
                    gluSphere(self.quadric, 0.07, 8, 6)
                    glPolygonMode(GL_FRONT_AND_BACK, GL_FILL)
                    glPopMatrix()
                continue

            k = fx["t"] / fx["life"]
            r = 0.12 + k * 0.55
            glPushMatrix()
            glTranslatef(*fx["pos"])
            glColor4f(0.35, 0.95, 1.0, 1.0 - k)
            glLineWidth(2.0)
            glPolygonMode(GL_FRONT_AND_BACK, GL_LINE)
            gluSphere(self.quadric, r, 10, 7)
            glPolygonMode(GL_FRONT_AND_BACK, GL_FILL)
            glPopMatrix()
        glLineWidth(1.0)
        glEnable(GL_LIGHTING)

    # ── 手枪视图模型 ──

    def box(self, x0, x1, y0, y1, z0, z1, color):
        glColor3f(*color)
        glBegin(GL_QUADS)
        glNormal3f(0, 0, -1)
        glVertex3f(x0, y0, z0); glVertex3f(x0, y1, z0)
        glVertex3f(x1, y1, z0); glVertex3f(x1, y0, z0)
        glNormal3f(0, 0, 1)
        glVertex3f(x0, y0, z1); glVertex3f(x1, y0, z1)
        glVertex3f(x1, y1, z1); glVertex3f(x0, y1, z1)
        glNormal3f(-1, 0, 0)
        glVertex3f(x0, y0, z0); glVertex3f(x0, y0, z1)
        glVertex3f(x0, y1, z1); glVertex3f(x0, y1, z0)
        glNormal3f(1, 0, 0)
        glVertex3f(x1, y0, z0); glVertex3f(x1, y1, z0)
        glVertex3f(x1, y1, z1); glVertex3f(x1, y0, z1)
        glNormal3f(0, 1, 0)
        glVertex3f(x0, y1, z0); glVertex3f(x0, y1, z1)
        glVertex3f(x1, y1, z1); glVertex3f(x1, y1, z0)
        glNormal3f(0, -1, 0)
        glVertex3f(x0, y0, z0); glVertex3f(x1, y0, z0)
        glVertex3f(x1, y0, z1); glVertex3f(x0, y0, z1)
        glEnd()

    def render_gun(self, w, h):
        scoped = bool(self.mode.get("scope"))
        # 开镜时看不到枪身，只看到镜内视野
        if scoped and self.ads > 0.5:
            return

        glClear(GL_DEPTH_BUFFER_BIT)
        glMatrixMode(GL_PROJECTION)
        glLoadIdentity()
        gluPerspective(FOV_GUN, w / h, 0.01, 8.0)
        glMatrixMode(GL_MODELVIEW)
        glLoadIdentity()
        glDisable(GL_FOG)

        if scoped:
            self._draw_awm()
        else:
            self._draw_pistol()

        glEnable(GL_FOG)

    def _muzzle_flash(self, pos, size):
        if self.flash <= 0.02:
            return
        glDisable(GL_LIGHTING)
        glEnable(GL_BLEND)
        glBlendFunc(GL_SRC_ALPHA, GL_ONE)
        glPushMatrix()
        glTranslatef(*pos)
        glRotatef(self.time_now * 900, 0, 0, 1)
        k = self.flash
        for ang, s in ((0, size), (45, size * 0.58), (90, size), (135, size * 0.58)):
            glPushMatrix()
            glRotatef(ang, 0, 0, 1)
            glColor4f(1.0, 0.92, 0.55, 0.85 * k)
            glBegin(GL_TRIANGLES)
            glVertex3f(0, 0, 0)
            glVertex3f(-s * 0.35, -s, 0)
            glVertex3f(s * 0.35, -s, 0)
            glEnd()
            glPopMatrix()
        glPopMatrix()
        glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
        glEnable(GL_LIGHTING)

    def _draw_pistol(self):
        kick = self.recoil
        a = self.ads
        sway_t = self.time_now
        sway_scale = 1.0 - 0.75 * a
        sway_x = math.sin(sway_t * 1.1) * 0.006 * sway_scale
        sway_y = math.sin(sway_t * 0.83) * 0.005 * sway_scale

        # 腰射 / 机瞄两套姿态之间插值：开镜时枪身收到画面中央，枪口朝向基本打直
        px = 0.262 + (0.030 - 0.262) * a
        py = -0.196 + (-0.068 + 0.196) * a
        pz = -0.640 + (-0.455 + 0.640) * a
        yaw_g = 12.0 + (5.0 - 12.0) * a
        pitch_g = 6.0 + (3.0 - 6.0) * a

        glTranslatef(px + sway_x, py + sway_y + 0.014 * kick, pz + 0.060 * kick)
        glRotatef(pitch_g + 11.0 * kick, 1, 0, 0)
        glRotatef(yaw_g + 5.0 * kick, 0, 1, 0)
        glRotatef(2.2 * math.sin(sway_t * 1.1) * sway_scale, 0, 0, 1)

        steel = (0.235, 0.255, 0.290)
        dark = (0.105, 0.115, 0.132)
        grip_c = (0.150, 0.160, 0.178)
        bright = (0.44, 0.47, 0.52)

        # 滑套
        self.box(-0.021, 0.021, 0.000, 0.038, -0.205, 0.015, steel)
        # 套筒防滑纹
        for i in range(4):
            z = -0.020 + i * 0.012
            self.box(-0.0225, 0.0225, 0.006, 0.032, z, z + 0.005, dark)
        # 枪管（露出滑套前端）
        self.box(-0.0125, 0.0125, 0.007, 0.031, -0.246, -0.200, (0.045, 0.05, 0.058))
        # 套筒前端斜切装饰
        self.box(-0.0225, 0.0225, 0.000, 0.038, -0.216, -0.205, dark)
        # 前准星
        self.box(-0.0035, 0.0035, 0.038, 0.047, -0.192, -0.176, bright)
        # 后照门
        self.box(-0.0135, -0.004, 0.038, 0.047, -0.004, 0.012, bright)
        self.box(0.004, 0.0135, 0.038, 0.047, -0.004, 0.012, bright)
        # 套筒座
        self.box(-0.018, 0.018, -0.023, 0.000, -0.150, 0.015, dark)
        # 扳机护圈
        self.box(-0.0055, 0.0055, -0.066, -0.054, -0.098, -0.028, dark)
        self.box(-0.0055, 0.0055, -0.056, -0.020, -0.106, -0.096, dark)
        # 扳机
        self.box(-0.004, 0.004, -0.048, -0.022, -0.074, -0.066, bright)
        # 握把（后倾）
        glPushMatrix()
        glTranslatef(0.0, -0.024, 0.012)
        glRotatef(-17.0, 1, 0, 0)
        self.box(-0.019, 0.019, -0.104, 0.004, -0.012, 0.038, grip_c)
        # 握把防滑纹
        for i in range(3):
            y = -0.086 + i * 0.026
            self.box(-0.0195, 0.0195, y, y + 0.008, -0.013, 0.039, (0.085, 0.094, 0.108))
        # 弹匣底板
        self.box(-0.020, 0.020, -0.114, -0.102, -0.014, 0.040, dark)
        glPopMatrix()
        # 击锤
        self.box(-0.008, 0.008, 0.020, 0.036, 0.015, 0.026, dark)

        self._muzzle_flash((0.0, 0.019, -0.250), 0.052)

    def _draw_awm(self):
        """AWM：黑枪管/机匣 + 橄榄色底盘 + 拇指孔枪托 + 顶部大瞄镜。"""
        kick = self.recoil
        a = self.ads
        sway_t = self.time_now
        sway_scale = 1.0 - 0.8 * a
        sway_x = math.sin(sway_t * 1.1) * 0.004 * sway_scale
        sway_y = math.sin(sway_t * 0.83) * 0.003 * sway_scale

        glTranslatef(0.300 + sway_x, -0.272 + sway_y + 0.030 * kick, -1.12 + 0.11 * kick)
        glRotatef(3.0 + 9.0 * kick, 1, 0, 0)
        glRotatef(7.0, 0, 1, 0)
        glRotatef(1.5 * math.sin(sway_t * 1.1), 0, 0, 1)

        black = (0.085, 0.090, 0.100)
        steel = (0.215, 0.225, 0.245)
        olive = (0.585, 0.560, 0.410)      # 参考图的橄榄色底盘
        olive_d = (0.420, 0.400, 0.285)
        rubber = (0.055, 0.058, 0.065)

        # ── 枪管与枪口制退器 ──
        self.box(-0.011, 0.011, 0.008, 0.030, -0.700, -0.300, black)
        self.box(-0.016, 0.016, 0.002, 0.036, -0.760, -0.700, black)
        for i in range(3):
            z = -0.752 + i * 0.017
            self.box(-0.017, 0.017, 0.004, 0.034, z, z + 0.007, steel)
        # 枪管与机匣的过渡锥
        self.box(-0.014, 0.014, 0.005, 0.033, -0.320, -0.280, steel)

        # ── 机匣 ──
        self.box(-0.022, 0.022, -0.008, 0.040, -0.300, -0.060, black)
        # 抛壳口
        self.box(-0.023, 0.023, 0.014, 0.034, -0.190, -0.130, (0.15, 0.155, 0.17))
        # 拉机柄（右侧，向后下弯）
        glPushMatrix()
        glTranslatef(0.024, 0.014, -0.075)
        glRotatef(-18.0, 0, 1, 0)
        self.box(0.000, 0.042, 0.004, 0.018, -0.008, 0.008, steel)
        glTranslatef(0.044, 0.006, 0.0)
        glColor3f(*steel)
        gluSphere(self.quadric, 0.012, 10, 8)
        glPopMatrix()

        # ── 橄榄色底盘：前护木 ──
        self.box(-0.026, 0.026, -0.042, 0.004, -0.470, -0.100, olive)
        # 护木上的导轨
        for i in range(6):
            z = -0.450 + i * 0.030
            self.box(-0.010, 0.010, 0.002, 0.010, z, z + 0.018, olive_d)
        # 前护木前端斜切
        self.box(-0.026, 0.026, -0.042, -0.010, -0.500, -0.470, olive_d)

        # ── 折叠两脚架 ──
        for sx in (-1, 1):
            glPushMatrix()
            glTranslatef(sx * 0.020, -0.040, -0.420)
            glRotatef(sx * 18.0, 1, 0, 0)
            self.box(-0.005, 0.005, -0.090, 0.000, -0.006, 0.006, black)
            glPopMatrix()

        # ── 弹匣 ──
        self.box(-0.018, 0.018, -0.092, -0.040, -0.250, -0.170, black)
        self.box(-0.020, 0.020, -0.100, -0.086, -0.252, -0.168, steel)

        # ── 扳机组 ──
        self.box(-0.005, 0.005, -0.060, -0.030, -0.150, -0.080, olive)
        self.box(-0.004, 0.004, -0.062, -0.044, -0.140, -0.120, steel)

        # ── 握把（后倾） ──
        glPushMatrix()
        glTranslatef(0.0, -0.030, -0.020)
        glRotatef(-16.0, 1, 0, 0)
        self.box(-0.017, 0.017, -0.105, 0.005, -0.020, 0.030, olive)
        for i in range(3):
            y = -0.085 + i * 0.026
            self.box(-0.018, 0.018, y, y + 0.008, -0.021, 0.031, olive_d)
        glPopMatrix()

        # ── 拇指孔枪托：上梁 + 托底，中间留孔 ──
        self.box(-0.019, 0.019, 0.008, 0.040, 0.010, 0.150, olive)     # 上梁
        self.box(-0.019, 0.019, -0.075, -0.030, 0.060, 0.150, olive)   # 托腹
        self.box(-0.019, 0.019, -0.075, 0.040, 0.150, 0.420, olive)    # 后段
        # 拇指孔的内壁（深色，制造镂空感）
        self.box(-0.010, 0.010, -0.028, 0.006, 0.055, 0.150, olive_d)
        # 贴腮板
        self.box(-0.013, 0.013, 0.040, 0.068, 0.180, 0.360, black)
        # 托底板
        self.box(-0.020, 0.020, -0.082, 0.045, 0.420, 0.448, rubber)
        # 长度调节垫片
        self.box(-0.018, 0.018, -0.070, 0.036, 0.448, 0.462, steel)

        # ── 瞄镜 ──
        glPushMatrix()
        glTranslatef(0.0, 0.078, 0.060)
        glRotatef(180.0, 0, 1, 0)
        glColor3f(*black)
        gluCylinder(self.quadric, 0.017, 0.017, 0.330, 20, 4)
        glPopMatrix()
        for zc, rr in ((-0.270, 0.024), (0.060, 0.022)):
            glPushMatrix()
            glTranslatef(0.0, 0.078, zc + 0.030)
            glRotatef(180.0, 0, 1, 0)
            glColor3f(*black)
            gluCylinder(self.quadric, rr, rr, 0.036, 18, 3)
            glPopMatrix()
        # 镜环
        for zc in (-0.190, -0.030):
            self.box(-0.010, 0.010, 0.058, 0.098, zc, zc + 0.022, black)
        # 镜座
        self.box(-0.008, 0.008, 0.038, 0.062, -0.200, -0.170, steel)
        self.box(-0.008, 0.008, 0.038, 0.062, -0.040, -0.010, steel)
        # 顶部小反射镜
        self.box(-0.009, 0.009, 0.098, 0.118, -0.070, -0.030, black)
        self.box(-0.007, 0.007, 0.118, 0.126, -0.066, -0.034, (0.35, 0.06, 0.06))

        self._muzzle_flash((0.0, 0.019, -0.768), 0.075)

    def draw_scope(self, w, h):
        """AWM 开镜时的镜内视野：外部黑场 + 圆形镜筒 + 分划板。"""
        a = min(1.0, max(0.0, (self.ads - 0.45) / 0.55))
        if a <= 0.01:
            return
        cx, cy = w / 2, h / 2
        R = min(w, h) * 0.42
        glDisable(GL_TEXTURE_2D)

        # 镜外全黑
        glColor4f(0.0, 0.0, 0.0, a)
        glBegin(GL_TRIANGLE_STRIP)
        for i in range(65):
            ang = math.tau * i / 64
            c, s = math.cos(ang), math.sin(ang)
            glVertex2f(cx + R * c, cy + R * s)
            glVertex2f(cx + R * 2.4 * c, cy + R * 2.4 * s)
        glEnd()

        # 镜筒暗角
        glColor4f(0.0, 0.0, 0.0, 0.5 * a)
        glBegin(GL_TRIANGLE_STRIP)
        for i in range(65):
            ang = math.tau * i / 64
            c, s = math.cos(ang), math.sin(ang)
            glVertex2f(cx + R * 0.80 * c, cy + R * 0.80 * s)
            glVertex2f(cx + R * c, cy + R * s)
        glEnd()

        # 分划板
        glColor4f(*C_CYAN, 0.92 * a)
        glLineWidth(1.6)
        gap = 9.0
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            glBegin(GL_LINES)
            glVertex2f(cx + dx * gap, cy + dy * gap)
            glVertex2f(cx + dx * R * 0.92, cy + dy * R * 0.92)
            glEnd()
        # 密位刻度
        glLineWidth(1.2)
        for frac in (0.22, 0.34, 0.46, 0.58):
            for sgn in (1, -1):
                glBegin(GL_LINES)
                glVertex2f(cx + sgn * R * frac, cy - 6)
                glVertex2f(cx + sgn * R * frac, cy + 6)
                glEnd()
                glBegin(GL_LINES)
                glVertex2f(cx - 6, cy + sgn * R * frac)
                glVertex2f(cx + 6, cy + sgn * R * frac)
                glEnd()
        # 中心点
        glBegin(GL_QUADS)
        glVertex2f(cx - 1.6, cy - 1.6); glVertex2f(cx + 1.6, cy - 1.6)
        glVertex2f(cx + 1.6, cy + 1.6); glVertex2f(cx - 1.6, cy + 1.6)
        glEnd()
        glLineWidth(1.0)

    # ── HUD ──

    def _crosshair_shape(self, cx, cy, style, scale=1.0, color=C_CYAN, alpha=1.0):
        """在指定位置画准心，HUD 和设置预览共用同一套画法。"""
        glDisable(GL_TEXTURE_2D)
        gap, arm = 6 * scale, 13 * scale
        glColor4f(color[0], color[1], color[2], alpha)
        glLineWidth(2.0)
        if style == "cross":
            glBegin(GL_LINES)
            glVertex2f(cx - gap - arm, cy); glVertex2f(cx - gap, cy)
            glVertex2f(cx + gap, cy); glVertex2f(cx + gap + arm, cy)
            glVertex2f(cx, cy - gap - arm); glVertex2f(cx, cy - gap)
            glVertex2f(cx, cy + gap); glVertex2f(cx, cy + gap + arm)
            glEnd()
        if style in ("dot", "cross"):
            r = 1.5 * max(0.85, scale)
            glBegin(GL_QUADS)
            glVertex2f(cx - r, cy - r); glVertex2f(cx + r, cy - r)
            glVertex2f(cx + r, cy + r); glVertex2f(cx - r, cy + r)
            glEnd()
        if style == "ring":
            glBegin(GL_LINE_LOOP)
            for i in range(28):
                ang = math.tau * i / 28
                glVertex2f(cx + 9 * scale * math.cos(ang), cy + 9 * scale * math.sin(ang))
            glEnd()
        glLineWidth(1.0)

    def draw_crosshair(self, w, h):
        cx, cy = w / 2, h / 2
        glDisable(GL_TEXTURE_2D)

        if self.hitmark > 0.01:
            glColor4f(*C_CYAN, self.hitmark)
            s = 10 + (1 - self.hitmark) * 8
            glLineWidth(2.5)
            for a, b in (((-s, -s), (-s * 0.4, -s * 0.4)), ((s, -s), (s * 0.4, -s * 0.4)),
                         ((-s, s), (-s * 0.4, s * 0.4)), ((s, s), (s * 0.4, s * 0.4))):
                glBegin(GL_LINES)
                glVertex2f(cx + a[0], cy + a[1])
                glVertex2f(cx + b[0], cy + b[1])
                glEnd()

        color = C_RED if self.missmark > 0.4 else C_CYAN
        alpha = 1.0 if self.missmark <= 0.4 else 0.5 + self.missmark * 0.5
        self._crosshair_shape(cx, cy, self.crosshair, 1.0 - 0.45 * self.ads, color, alpha)

    def draw_hud(self, w, h):
        e = self.engine
        # 顶部条
        fill_rect(0, 0, w, 74, (0.031, 0.043, 0.059), 0.72)

        left = max(0.0, ROUND_SECONDS - (self.time_now - self.round_start))
        secs = int(left)
        self.text.draw(f"{secs // 60:02d}:{secs % 60:02d}", 34, 12, 44,
                       C_RED if left <= 10 else C_TEXT, num=True, bold=True)
        if e:
            self.text.draw(f"{e.score:,}", w / 2, 8, 46, C_CYAN, anchor="center", num=True, bold=True)
        self.text.draw("SCORE", w / 2, 58, 13, C_DIM, anchor="center", num=True)

        if e:
            mode = self.mode
            if mode.get("scope"):
                self.text.draw(f"{mode['name']} · AWM {mode['scope']:.0f}×", w - 34, 12, 15,
                               C_DIM, anchor="right")
                self.text.draw(f"弹速 {mode['bullet']:.0f} m/s · 目标 {mode['speed']:.1f} m/s · "
                               f"提前 {lead_angle_deg(mode['speed'], mode['bullet']):.1f}° · "
                               f"150–200 m", w - 34, 32, 12, C_DIM, anchor="right")
                self.text.draw(f"命中 {e.hits} · 精确度 {e.accuracy:.0f}% · 平均 {e.avg_ttk:.2f}s",
                               w - 34, 52, 12, C_DIM, anchor="right")
            elif mode.get("bullet"):
                self.text.draw(mode["name"], w - 34, 12, 15, C_DIM, anchor="right")
                self.text.draw(f"弹速 {mode['bullet']:.0f} m/s · 目标 {mode['speed']:.1f} m/s · "
                               f"提前 {lead_angle_deg(mode['speed'], mode['bullet']):.1f}°",
                               w - 34, 32, 12, C_DIM, anchor="right")
                self.text.draw(f"命中 {e.hits} · 精确度 {e.accuracy:.0f}% · 平均 {e.avg_ttk:.2f}s",
                               w - 34, 52, 12, C_DIM, anchor="right")
            else:
                stats = f"命中 {e.hits} · 精确度 {e.accuracy:.0f}% · 平均 {e.avg_ttk:.2f}s"
                if mode.get("sequence"):
                    stats += f" · 错击 {e.wrong_hits}"
                self.text.draw(mode["name"], w - 34, 12, 15, C_DIM, anchor="right")
                self.text.draw(stats, w - 34, 34, 13, C_DIM, anchor="right")

        # 顺序切换：提示下一个该打的编号
        if e and self.mode.get("sequence"):
            self.text.draw(f"下一个 {e.seq_next}", w / 2, 82, 17, C_GOLD,
                           anchor="center", bold=True)

        # 编号球下方的数字（3D 投影到屏幕）
        for (lx, ly, num) in getattr(self, "labels", []):
            is_next = e is not None and num == e.seq_next
            col = C_CYAN if is_next else C_GOLD
            fill_rect(lx - 14, ly - 17, lx + 14, ly + 15, (0.02, 0.03, 0.04), 0.5)
            self.text.draw(str(num), lx, ly - 16, 24, col, anchor="center", num=True, bold=True)

        # 开镜时用镜内分划代替普通准心
        scoped = bool(self.mode.get("scope"))
        if not (scoped and self.ads > 0.45):
            self.draw_crosshair(w, h)

        # 拉栓进度条：射速受限的武器在准心下方显示
        cd = float(self.mode.get("cooldown", 0.0))
        if cd > 0:
            left = self.last_shot + cd - self.time_now
            if left > 0:
                k = 1.0 - left / cd
                bw, bh = 86, 5
                x = w / 2 - bw / 2
                y = h / 2 + 34
                fill_rect(x, y, x + bw, y + bh, (0.10, 0.14, 0.18), 0.75)
                col = C_RED if self.blocked_flash > 0.35 else C_CYAN
                fill_rect(x, y, x + bw * max(0.0, min(1.0, k)), y + bh, col, 0.9)

        if self.feedback:
            self.text.draw(self.feedback["text"], w / 2, h * 0.62, 24,
                           self.feedback["color"], anchor="center", bold=True)

        hint = ("左键射击 · 右键开镜(3×) · Esc 暂停 · R 重开" if scoped
                else "左键射击 · 右键开镜(1.25×) · Esc 暂停 · R 重开")
        self.text.draw(hint, 34, h - 30, 13, C_DIM)

    def draw_menu(self, w, h):
        glDisable(GL_DEPTH_TEST)
        fill_rect(0, 0, w, h, (0.024, 0.031, 0.043), 0.38)

        self.text.draw("AIM TRAINER", 60, 54, 46, C_CYAN, num=True, bold=True)

        self.zones.clear()
        cw, ch, gap = 500, 146, 18
        x0 = (w - (cw * 2 + gap)) / 2
        y0 = 140
        for i, key in enumerate(MODE_ORDER):
            col, row = i % 2, i // 2
            x = x0 + col * (cw + gap)
            y = y0 + row * (ch + gap)
            self._mode_card(key, x, y, cw, ch)

        # 提前量训练：子弹有飞行时间，必须预瞄
        self.text.draw("提前量训练 —— 子弹有飞行时间，要打在目标身前", 60, 474, 15, C_GOLD)
        n = len(LEAD_ORDER)
        lgap = 22
        lw = min(500, int((w - 120 - (n - 1) * lgap) / n))
        lh = 120
        lx0 = (w - (n * lw + (n - 1) * lgap)) / 2
        for i, key in enumerate(LEAD_ORDER):
            self._lead_card(key, lx0 + i * (lw + lgap), 498, lw, lh)

        # 准心样式已移入设置面板
        self.text.draw("鼠标转动视角 · 左键射击 · 右键开镜 1.25× · 60 秒", 60, h - 58, 14, C_DIM)
        self.text.draw("灵敏度、开镜方式与准心样式都在右上角的「设置」里调整", 60, h - 34, 14, C_DIM)

        self._button(w - 168, 34, w - 56, 86, "设置", self.show_settings, size=17)

    def _mode_card(self, key, x, y, cw, ch):
        mode = MODES[key]
        best = self.best.get(key, 0)
        fill_round_rect(x, y, x + cw, y + ch, C_PANEL, 14)
        stroke_rect(x, y, x + cw, y + ch, C_LINE, 1)

        self.text.draw(mode["name"], x + 26, y + 22, 21, C_TEXT, bold=True)
        self.text.draw(mode["desc"], x + 26, y + 56, 14, C_DIM)
        self.text.draw(f"{mode['targets']} 个目标 · 半径 {mode['radius']:.2f} m", x + 26, y + 82, 13, C_DIM)
        self.text.draw(f"BEST  {best:,}" if best else "BEST  —", x + 26, y + ch - 34, 16,
                       C_GOLD if best else C_DIM, num=True, bold=True)
        self.text.draw("开始 →", x + cw - 26, y + ch - 34, 16, C_CYAN, anchor="right")

        self.zones.append((x, y, x + cw, y + ch, lambda k=key: self.start_round(k)))

    def _lead_card(self, key, x, y, cw, ch):
        """提前量模式的紧凑卡片：显示当前弹速、目标速度与提前角。"""
        mode = MODES[key]
        best = self.best.get(key, 0)
        bullet = self.data.get("lead_bullet", {}).get(key, mode["bullet"])
        lead = lead_angle_deg(mode["speed"], bullet)
        fill_round_rect(x, y, x + cw, y + ch, C_PANEL, 12)
        stroke_rect(x, y, x + cw, y + ch, C_LINE, 1)

        self.text.draw(mode["name"], x + 22, y + 12, 19, C_TEXT, bold=True)
        self.text.draw(f"弹速 {bullet:.0f} m/s · 目标 {mode['speed']:.1f} m/s",
                       x + 22, y + 42, 13, C_DIM)
        cd = float(mode.get("cooldown", 0.0))
        spec = f"提前 {lead:.1f}°" + (f" · 拉栓 {cd:.1f}s" if cd > 0 else "")
        self.text.draw(spec, x + 22, y + 64, 13, C_GOLD)
        self.text.draw(f"BEST {best:,}" if best else "BEST —", x + 22, y + ch - 26, 14,
                       C_GOLD if best else C_DIM, num=True, bold=True)
        self.text.draw("设置弹速 →", x + cw - 22, y + ch - 26, 14, C_CYAN, anchor="right")

        self.zones.append((x, y, x + cw, y + ch, lambda k=key: self.ask_velocity(k)))

    def set_crosshair(self, key):
        self.crosshair = key
        self.data["crosshair"] = key
        save_data(self.data)

    # ── 设置 ──

    def show_settings(self, from_pause=False):
        """from_pause=True 时从暂停界面进来，返回时回到暂停而不是主菜单。"""
        self.settings_from_pause = bool(from_pause)
        self.state = "settings"
        self.ads_hold = False
        self.repeat = None
        self.set_grab(False)

    def close_settings(self):
        if getattr(self, "settings_from_pause", False):
            self.settings_from_pause = False
            self.state = "paused"
            self.set_grab(False)
        else:
            self.show_menu()

    # ── 子弹初速输入 ──

    def ask_velocity(self, key):
        """进入提前量模式前，先让玩家填子弹初速。"""
        self.pending_key = key
        self.state = "velocity"
        saved = self.data.get("lead_bullet", {})
        self.vel_text = str(int(round(saved.get(key, MODES[key]["bullet"]))))
        self.zones.clear()
        self.ads_hold = False
        self.repeat = None
        self.set_grab(False)

    def set_vel(self, value):
        self.vel_text = str(value)

    def confirm_velocity(self):
        key = self.pending_key
        if key is None:
            return
        try:
            want = float(self.vel_text)
        except (TypeError, ValueError):
            want = MODES[key]["bullet"]
        v = max(350.0, min(1000.0, want))
        self.data.setdefault("lead_bullet", {})[key] = v
        save_data(self.data)
        self.start_round(key, bullet=v)
        if abs(v - want) > 1e-6:
            self.feedback = {"text": f"弹速已限制到 {v:.0f} m/s", "color": C_ORANGE,
                             "until": self.time_now + 1.4}

    def draw_velocity(self, w, h):
        fill_rect(0, 0, w, h, (0.024, 0.031, 0.043), 0.88)
        cx = w / 2
        mode = MODES[self.pending_key]
        self.zones.clear()

        self.text.draw(mode["name"], cx, 92, 30, C_TEXT, anchor="center", bold=True)
        self.text.draw("设置子弹初速后开始训练", cx, 136, 15, C_DIM, anchor="center")

        box_w, box_h = 380, 104
        x0, y0 = cx - box_w / 2, 186
        fill_round_rect(x0, y0, x0 + box_w, y0 + box_h, C_PANEL, 14)
        stroke_rect(x0, y0, x0 + box_w, y0 + box_h, C_CYAN, 2)

        num = self.vel_text or "—"
        tw, th = self.text.draw(num, x0 + 40, y0 + box_h / 2 - 34, 62, C_CYAN, num=True, bold=True)
        if (self.time_now * 2.2) % 2 < 1.2:
            fill_rect(x0 + 44 + tw, y0 + 26, x0 + 46 + tw, y0 + 80, C_CYAN, 0.85)
        self.text.draw("m/s", x0 + box_w - 32, y0 + box_h / 2 - 12, 20, C_DIM, anchor="right")
        self.text.draw("范围 350 – 1000 m/s", cx, y0 + box_h + 18, 15, C_DIM, anchor="center")

        presets = (350, 500, 700, 1000)
        bw, gap = 130, 16
        total = len(presets) * bw + (len(presets) - 1) * gap
        px = cx - total / 2
        by = 352
        for v in presets:
            self._button(px, by, px + bw, by + 52, str(v),
                         lambda val=v: self.set_vel(val),
                         accent=self.vel_text == str(v), size=18)
            px += bw + gap

        self.text.draw("也可以直接按数字键输入，Backspace 删除", cx, 420, 14, C_DIM, anchor="center")

        self._button(cx - 150, 468, cx + 150, 532, "开始  Enter", self.confirm_velocity,
                     accent=True, size=18)
        self._button(cx - 150, 548, cx + 150, 600, "返回  Esc", self.show_menu, size=17)

        self.text.draw("弹速越低，飞行时间越长、需要的提前量越大", cx, h - 40, 14, C_DIM,
                       anchor="center")

    def adjust_sens(self, delta):
        self.sens = round(max(SENS_MIN, min(SENS_MAX, self.sens + delta)), 2)
        self.data["sens"] = self.sens
        save_data(self.data)

    def step_sens(self, delta):
        """点一下走一步，按住则连续调整。"""
        self.adjust_sens(delta)
        self.repeat = (lambda: self.adjust_sens(delta), self.time_now)

    def set_ads_mode(self, mode):
        self.ads_mode = mode
        self.data["ads_mode"] = mode
        save_data(self.data)

    def _update_repeat(self):
        if self.repeat is None:
            return
        if not pygame.mouse.get_pressed()[0]:
            self.repeat = None
            return
        fn, last = self.repeat
        if self.time_now - last >= 0.07:
            fn()
            self.repeat = (fn, self.time_now)

    def _button(self, x0, y0, x1, y1, label, cb, accent=False, size=17):
        fill_round_rect(x0, y0, x1, y1, C_PANEL_HI if accent else C_PANEL, 10)
        stroke_rect(x0, y0, x1, y1, C_CYAN if accent else C_LINE, 2 if accent else 1)
        self.text.draw(label, (x0 + x1) / 2, (y0 + y1) / 2 - size * 0.62, size,
                       C_TEXT, anchor="center", bold=True)
        self.zones.append((x0, y0, x1, y1, cb))

    def draw_settings(self, w, h):
        fill_rect(0, 0, w, h, (0.024, 0.031, 0.043), 0.74)
        self.text.draw("设置", 60, 34, 40, C_CYAN, bold=True)
        self.text.draw("Esc 返回主菜单", 60, 88, 14, C_DIM)

        x0, y0, x1, y1 = 60, 116, w - 60, h - 92
        fill_round_rect(x0, y0, x1, y1, C_PANEL, 16)
        stroke_rect(x0, y0, x1, y1, C_LINE, 1)
        self.zones.clear()

        lx = x0 + 46

        # ── 鼠标灵敏度 ──
        r1 = y0 + 42
        self.text.draw("鼠标灵敏度", lx, r1 + 12, 21, C_TEXT, bold=True)
        self.text.draw(f"{self.sens:.2f}", lx + 300, r1 - 4, 47, C_CYAN, num=True, bold=True)
        self._button(lx + 470, r1 + 2, lx + 524, r1 + 56, "−", lambda: self.step_sens(-SENS_STEP))
        self._button(lx + 536, r1 + 2, lx + 590, r1 + 56, "+", lambda: self.step_sens(SENS_STEP))

        cm = sens_cm360(self.sens)
        self.text.draw(f"≈ {cm:.1f} cm/360（800 DPI）", lx + 630, r1 + 6, 15, C_DIM)
        self.text.draw("三角洲口径：0.022°/计数 × 灵敏度，范围 0.10 ~ 10.00，可用 ← → 微调",
                       lx + 300, r1 + 64, 13, C_DIM)

        # ── 开镜方式 ──
        r2 = y0 + 146
        self.text.draw("开镜方式", lx, r2 + 14, 21, C_TEXT, bold=True)
        bx = lx + 300
        for key in ("hold", "toggle"):
            active = self.ads_mode == key
            self._button(bx, r2, bx + 128, r2 + 54, ADS_MODES[key],
                         lambda k=key: self.set_ads_mode(k), accent=active, size=18)
            bx += 140

        tip = ("按住右键开镜，松开即退出" if self.ads_mode == "hold"
               else "点一下右键开镜，再点一下退出")
        self.text.draw(tip, lx + 300, r2 + 62, 13, C_DIM)

        # ── 准心样式 ──
        r3 = y0 + 250
        self.text.draw("准心样式", lx, r3 + 14, 21, C_TEXT, bold=True)
        bx = lx + 300
        for key in CROSSHAIR_ORDER:
            active = key == self.crosshair
            self._button(bx, r3, bx + 128, r3 + 54, "", lambda k=key: self.set_crosshair(k),
                         accent=active)
            self._crosshair_shape(bx + 30, r3 + 27, key, 0.72,
                                  C_CYAN if active else C_DIM)
            self.text.draw(CROSSHAIRS[key], bx + 54, r3 + 17, 17,
                           C_TEXT if active else C_DIM, bold=active)
            bx += 140

        self.text.draw("准心在开镜时会自动缩小，命中/打空时分别闪青色与红色",
                       lx + 300, r3 + 62, 13, C_DIM)

        # ── 说明 ──
        r4 = y0 + 344
        self.text.draw("开镜时视野按武器倍率放大（手枪 1.25× / AWM 3×），灵敏度同步降低",
                       lx, r4, 14, C_DIM)
        self.text.draw("以上设置会自动保存，下次启动沿用", lx, r4 + 26, 14, C_DIM)

        self._button(x1 - 260, y1 - 76, x1 - 60, y1 - 22, "返回  Esc", self.close_settings, size=17)

    # ── 开镜输入 ──

    def on_right_down(self):
        if self.state != "playing":
            return
        if self.ads_mode == "toggle":
            self.ads_hold = not self.ads_hold
        else:
            self.ads_hold = True

    def on_right_up(self):
        if self.ads_mode == "hold":
            self.ads_hold = False

    def draw_pause(self, w, h):
        fill_rect(0, 0, w, h, (0.0, 0.0, 0.0), 0.62)
        self.text.draw("已暂停", w / 2, h / 2 - 210, 44, C_TEXT, anchor="center", bold=True)
        self.text.draw("点击空白处或按 Esc 继续", w / 2, h / 2 - 150, 15, C_DIM, anchor="center")

        self.zones.clear()
        bw, bh, gap = 320, 62, 16
        x0 = w / 2 - bw / 2
        y = h / 2 - 100
        self._button(x0, y, x0 + bw, y + bh, "继续  Esc", self.resume, accent=True, size=18)
        self._button(x0, y + bh + gap, x0 + bw, y + bh * 2 + gap,
                     "设置", lambda: self.show_settings(from_pause=True), size=18)
        self._button(x0, y + (bh + gap) * 2, x0 + bw, y + bh * 3 + gap * 2,
                     "返回大厅", self.show_menu, size=18)

    def draw_result(self, w, h):
        fill_rect(0, 0, w, h, (0.024, 0.031, 0.043), 0.86)
        cx = w / 2
        r = self.result
        mode = self.mode

        self.text.draw(mode["name"], cx, 96, 16, C_DIM, anchor="center")
        self.text.draw(f"{r['score']:,}", cx, 130, 96, C_CYAN, anchor="center", num=True, bold=True)
        self.text.draw("SCORE", cx, 244, 14, C_DIM, anchor="center", num=True)

        if self.is_record:
            fill_round_rect(cx - 92, 268, cx + 92, 306, (0.23, 0.18, 0.07), 8)
            stroke_rect(cx - 92, 268, cx + 92, 306, C_GOLD, 2)
            self.text.draw("★ NEW RECORD", cx, 277, 16, C_GOLD, anchor="center", bold=True)

        if mode.get("bullet"):
            stats = [("命中", f"{r['hits']}"), ("精确度", f"{r['accuracy']:.1f}%"),
                     ("平均偏差", f"{r.get('gap', 0):.2f} m"),
                     ("BEST", f"{self.best.get(self.mode_key, 0):,}")]
        else:
            stats = [("命中", f"{r['hits']}"), ("精确度", f"{r['accuracy']:.1f}%"),
                     ("平均击杀", f"{r['ttk']:.2f}s"), ("BEST", f"{self.best.get(self.mode_key, 0):,}")]
        bw, gap = 230, 18
        total = len(stats) * bw + (len(stats) - 1) * gap
        x = cx - total / 2
        for label, value in stats:
            fill_round_rect(x, 336, x + bw, 430, C_PANEL, 12)
            self.text.draw(label, x + bw / 2, 356, 14, C_DIM, anchor="center")
            self.text.draw(value, x + bw / 2, 386, 26, C_TEXT, anchor="center", num=True, bold=True)
            x += bw + gap

        if mode.get("bullet"):
            self.text.draw(f"提前不足 {r.get('under', 0)} 次 · 提前过量 {r.get('over', 0)} 次 · "
                           f"共射击 {r['shots']} 次", cx, 446, 15, C_DIM, anchor="center")
        elif mode.get("sequence"):
            self.draw_pos_analysis(w, cx, r.get("analysis"),
                                   prefix=f"错击 {r.get('wrong', 0)} · 完成 {r.get('rounds', 0)} 轮")
        else:
            self.draw_pos_analysis(w, cx, r.get("analysis"))

        self.zones.clear()
        bw2, bh2, by = 240, 58, 486
        x = cx - (bw2 * 2 + 22) / 2
        for label, cb, accent in (("再来一局  Enter", lambda: self.start_round(self.mode_key), True),
                                  ("返回菜单  Esc", self.show_menu, False)):
            fill_round_rect(x, by, x + bw2, by + bh2, C_PANEL_HI, 12)
            stroke_rect(x, by, x + bw2, by + bh2, C_CYAN if accent else C_LINE, 2 if accent else 1)
            self.text.draw(label, x + bw2 / 2, by + 18, 17, C_TEXT, anchor="center", bold=True)
            self.zones.append((x, by, x + bw2, by + bh2, cb))
            x += bw2 + 22

        if mode.get("bullet"):
            self.text.draw("提前不足：子弹落在目标身后 → 准心再往前放；提前过量则相反",
                           cx, 570, 13, C_DIM, anchor="center")
        elif mode.get("sequence"):
            self.text.draw("按 1→6 顺序击破；打错会扣分，且被打错的球会换位置",
                           cx, 570, 13, C_DIM, anchor="center")
        else:
            self.text.draw("沿轴向停短 = 定位不足，越过 = 定位过多；落在两球正中时判为无效击枪",
                           cx, 570, 13, C_DIM, anchor="center")

    def draw_pos_analysis(self, w, cx, a, prefix=""):
        """结算页的定位分析：一行数字 + 一条占比条。"""
        head = (prefix + "　") if prefix else ""
        if not a:
            self.text.draw(head + "本局未记录瞄准数据", cx, 440, 14, C_DIM, anchor="center")
            return
        miss = a["under"] + a["over"] + a["lateral"] + a["uncertain"]
        if miss == 0:
            self.text.draw(head + "全部命中 · 没有可统计的偏差", cx, 440, 15, C_CYAN,
                           anchor="center")
            return

        self.text.draw(head + f"定位不足 {a['under']} · 定位过多 {a['over']} · "
                       f"横向偏离 {a['lateral']} · 无效击枪 {a['uncertain']}"
                       f"　平均沿轴 {a['avg_par']:.1f}°",
                       cx, 440, 15, C_TEXT, anchor="center")

        segs = (("under", C_ORANGE), ("over", C_RED),
                ("lateral", C_CYAN), ("uncertain", C_DIM))
        total = sum(a[k] for k, _ in segs) or 1
        bw, bh = 520, 8
        x = cx - bw / 2
        y = 462
        fill_rect(x, y, x + bw, y + bh, C_PANEL_HI, 0.9)
        for key, col in segs:
            n = a[key]
            if n <= 0:
                continue
            seg = bw * n / total
            fill_rect(x, y, x + seg, y + bh, col, 0.95)
            x += seg



# ────────────────────────────── 自检 ──────────────────────────────


def selftest() -> int:
    rng = random.Random(5)
    fails = []

    def check(cond, msg):
        if not cond:
            fails.append(msg)

    def view_angle(a, b):
        """两个目标球心方向之间的夹角。"""
        va = (a.x - EYE[0], a.y - EYE[1], a.z - EYE[2])
        vb = (b.x - EYE[0], b.y - EYE[1], b.z - EYE[2])
        da = math.sqrt(sum(c * c for c in va))
        db = math.sqrt(sum(c * c for c in vb))
        cos_a = sum(x * y for x, y in zip(va, vb)) / (da * db)
        return math.acos(max(-1.0, min(1.0, cos_a))), da, db

    def overlaps(a, b):
        """画面上两个球体是否体积重合。"""
        ang, da, db = view_angle(a, b)
        return ang < math.asin(a.r / da) + math.asin(b.r / db) - 1e-9

    def any_overlap(targets):
        for i, a in enumerate(targets):
            for b in targets[i + 1:]:
                if overlaps(a, b):
                    return True
        return False

    for key in MODE_ORDER:
        mode = MODES[key]
        eng = Engine(mode, rng=rng)
        check(len(eng.targets) == mode["targets"], f"{key}: 初始目标数不对")

        for i, a in enumerate(eng.targets):
            for b in eng.targets[i + 1:]:
                d = math.dist((a.x, a.y, a.z), (b.x, b.y, b.z))
                # 槽位模式的坐标由固定网格决定，只保证球体不相交
                need = a.r + b.r if mode.get("slots") else a.r + b.r + mode["spacing"]
                check(d >= need - 1e-9, f"{key}: 目标重叠 d={d:.2f} < {need:.2f}")
        # 槽位模式的位置由九宫格决定，只校验随机模式的活动范围
        if not mode.get("slots"):
            for t in eng.targets:
                check(ZONE_X[0] - 1e-9 <= t.x <= ZONE_X[1] + 1e-9, f"{key}: x 越界")
                check(ZONE_Y[0] - 1e-9 <= t.y <= ZONE_Y[1] + 1e-9, f"{key}: y 越界")
                check(ZONE_Z[0] - 1e-9 <= t.z <= ZONE_Z[1] + 1e-9, f"{key}: z 越界")

        # 初始布局在视野里不许有体积重合
        check(not any_overlap(eng.targets), f"{key}: 初始目标在画面中重叠")

        # 正对目标中心射击：顺序模式要挑当前该打的那个
        if mode.get("sequence"):
            t = next(x for x in eng.targets if x.number == eng.seq_next)
        else:
            t = eng.targets[0]
        d = [t.x - EYE[0], t.y - EYE[1], t.z - EYE[2]]
        n = math.sqrt(sum(c * c for c in d))
        d = [c / n for c in d]
        check(eng.shoot(EYE, d)[0] == "hit", f"{key}: 正对目标未命中")
        check(eng.hits == 1 and eng.score == 1000, f"{key}: 命中计分不对")
        check(len(eng.targets) == mode["targets"], f"{key}: 命中后未补位")

        # 朝天花板打必定落空
        misses = eng.misses
        check(eng.shoot(EYE, (0.0, 1.0, 0.0))[0] == "miss", f"{key}: 天花板方向应落空")
        check(eng.misses == misses + 1 and eng.score == 1000 - MISS_PENALTY, f"{key}: 打空扣分不对")

        for _ in range(12):
            eng.shoot(EYE, (0.0, 1.0, 0.0))
        check(eng.score == 0, f"{key}: 分数未兜底到 0")

    # ── 重生位置 ──
    # 打掉球以后，新球不能生在刚腾出来的位置上，否则画面上像「球没消失」
    for key in ("gridshot", "sixshot_beginner", "gridshot3x3"):
        eng = Engine(MODES[key], rng=random.Random(11))
        bad = 0
        for _ in range(30):
            if not eng.targets:
                break
            t = eng.targets[0]
            old = (t.x, t.y, t.z)
            d = [t.x - EYE[0], t.y - EYE[1], t.z - EYE[2]]
            n = math.sqrt(sum(c * c for c in d))
            eng.shoot(EYE, [c / n for c in d])
            for nt in eng.targets:
                if Engine._ang_gap((nt.x, nt.y, nt.z), nt.r, old, t.r) < 0.0:
                    bad += 1
        check(bad == 0, f"{key}: 重生落点与刚打掉的球重叠 {bad} 次")

    # ── 顺序切换模式 ──
    seqm = MODES["sixshot"]
    seq = Engine(seqm, rng=random.Random(41))
    check(len(seq.targets) == 9, f"顺序模式应有 9 个球，实际 {len(seq.targets)}")
    nums = sorted(t.number for t in seq.targets if t.number is not None)
    check(nums == [1, 2, 3, 4, 5, 6], f"编号应为 1..6，实际 {nums}")
    check(len([t for t in seq.targets if t.number is None]) == 3, "应有 3 个障碍球")
    check(seq.seq_next == 1, "应从 1 开始")

    # 打错编号：扣分、不推进顺序、球换位置
    wrong_t = next(t for t in seq.targets if t.number == 3)
    old = (wrong_t.x, wrong_t.y, wrong_t.z)
    dd = [wrong_t.x - EYE[0], wrong_t.y - EYE[1], wrong_t.z - EYE[2]]
    nn = math.sqrt(sum(c * c for c in dd))
    dd = [c / nn for c in dd]
    check(seq.shoot(EYE, dd)[0] == "wrong", "打错编号应返回 wrong")
    check(seq.wrong_hits == 1, "错击计数不对")
    check(seq.seq_next == 1, "打错不应推进顺序")
    check(seq.misses == 1 and seq.score == 0, "打错要扣分")
    check(wrong_t in seq.targets, "打错的球应留在场上")
    check((wrong_t.x, wrong_t.y, wrong_t.z) != old, "打错的球应换位置")

    # 按 1→6 打完全部编号球，应进入新一轮
    for i in range(1, 7):
        t = next((x for x in seq.targets if x.number == i), None)
        check(t is not None, f"找不到编号 {i} 的球")
        if t is None:
            break
        dd = [t.x - EYE[0], t.y - EYE[1], t.z - EYE[2]]
        nn = math.sqrt(sum(c * c for c in dd))
        dd = [c / nn for c in dd]
        check(seq.shoot(EYE, dd)[0] == "hit", f"打编号 {i} 应命中")
        check(len(seq.targets) == 9, f"打掉 {i} 后场上仍应 9 个球，实际 {len(seq.targets)}")
    check(seq.rounds_done == 1, f"应完成 1 轮，实际 {seq.rounds_done}")
    check(seq.seq_next == 1, "新一轮应从 1 开始")
    nums2 = sorted(t.number for t in seq.targets if t.number is not None)
    check(nums2 == [1, 2, 3, 4, 5, 6], f"新一轮编号应为 1..6，实际 {nums2}")

    # ── 提前量模式 ──
    for key in LEAD_ORDER:
        mode = MODES[key]
        eng = Engine(mode, rng=random.Random(31))
        check(len(eng.targets) == mode["targets"], f"{key}: 初始目标数不对")
        for t in eng.targets:
            check(t.vx != 0 or t.vy != 0, f"{key}: 目标应当是移动的")

        # 按预测点瞄准：解算出的命中时刻，子弹与目标中心距离必须 ≤ 半径
        t = eng.targets[0]
        aim = (t.x, t.y, t.z)
        speed = mode["bullet"]
        for _ in range(12):
            dist = math.dist(EYE, aim)
            aim = t.position_at(dist / speed)
        d = [aim[0] - EYE[0], aim[1] - EYE[1], aim[2] - EYE[2]]
        n = math.sqrt(sum(c * c for c in d))
        d = [c / n for c in d]
        res, flight = eng.shoot(EYE, d)
        check(res == "pending", f"{key}: 提前量模式应延迟结算，实际 {res}")
        check(flight > 0, f"{key}: 飞行时间应大于 0")
        check(len(eng.bullets) == 1 and eng.bullets[0].kind == "hit",
              f"{key}: 按预测点瞄准应解算为命中")
        check(eng.hits == 0, f"{key}: 子弹未飞抵前不应计分")

        # 推进到命中时刻，应结算为命中并补位
        eng.step(0.0, eng.bullets[0].t0 + flight + 1e-4)
        check(eng.hits == 1, f"{key}: 飞抵后应计为命中")
        check(len(eng.targets) == mode["targets"], f"{key}: 命中后未补位")

        # 直瞄当前位置：提前距离超过半径就必然落空，没超过则仍能命中
        t = eng.targets[0]
        dist = math.dist(EYE, (t.x, t.y, t.z))
        lead_dist = mode["speed"] * dist / mode["bullet"]
        d = [t.x - EYE[0], t.y - EYE[1], t.z - EYE[2]]
        n = math.sqrt(sum(c * c for c in d))
        d = [c / n for c in d]
        eng.shoot(EYE, d)
        b = eng.bullets[-1]
        if lead_dist > t.r:
            check(b.kind == "miss", f"{key}: 提前距离 {lead_dist:.2f} m 超过半径，直瞄应落空")
            check(b.lead in ("under", "over"), f"{key}: 落空应给出提前量方向")
        else:
            check(b.kind == "hit", f"{key}: 提前距离 {lead_dist:.2f} m 小于半径，直瞄应能命中")

        # 目标运动不出界
        for _ in range(400):
            eng.step(1 / 60, time.perf_counter())
        fx, fy, _ = zone_for(mode)
        for t in eng.targets:
            check(fx[0] - 1e-6 <= t.x <= fx[1] + 1e-6, f"{key}: 目标 x 越界 {t.x:.1f}")
            check(fy[0] - 1e-6 <= t.y <= fy[1] + 1e-6, f"{key}: 目标 y 越界 {t.y:.1f}")
            check(FAR_ZONE_Z[0] - 1e-6 <= t.z <= FAR_ZONE_Z[1] + 1e-6, f"{key}: 目标距离不在 150–200 m")

    # 连续重生 200 次，视野内始终不出现体积重合
    for key in MODE_ORDER:
        eng = Engine(MODES[key], rng=random.Random(77))
        bad = 0
        for _ in range(200):
            t = eng.targets[0]
            d = (t.x - EYE[0], t.y - EYE[1], t.z - EYE[2])
            n = math.sqrt(sum(c * c for c in d))
            eng.shoot(EYE, (d[0] / n, d[1] / n, d[2] / n))
            if any_overlap(eng.targets):
                bad += 1
        check(bad == 0, f"{key}: 重生过程中出现 {bad} 次画面重叠")

    # 3×3 槽位
    eng = Engine(MODES["gridshot3x3"], rng=random.Random(9))
    valid = {(round(x, 2), round(y, 2), round(z, 2)) for x, y, z in eng._slots}
    for t in eng.targets:
        check((round(t.x, 2), round(t.y, 2), round(t.z, 2)) in valid, "3×3: 目标未在槽位")

    # 射线求交的边界：擦边不算、正穿算
    eng2 = Engine(MODES["sixshot"], rng=random.Random(21))
    t = eng2.targets[0]
    direct = [t.x - EYE[0], t.y - EYE[1], t.z - EYE[2]]
    n = math.sqrt(sum(c * c for c in direct))
    direct = [c / n for c in direct]
    hit, dist = eng2.raycast(EYE, direct)
    check(hit is t and dist > 0, "射线未命中正对目标")

    # 目标明显偏离视线方向时不应被误伤
    far = (t.x + t.r * 3, t.y, t.z)
    dd = [far[0] - EYE[0], far[1] - EYE[1], far[2] - EYE[2]]
    n = math.sqrt(sum(c * c for c in dd))
    dd = [c / n for c in dd]
    hit2, _ = eng2.raycast(EYE, dd)
    check(hit2 is not t, "偏离方向不应命中该目标")

    # 视线方向必须与相机旋转矩阵互逆，否则画面与弹道会左右镜像
    def rot_x(v, a):
        c, s = math.cos(a), math.sin(a)
        return (v[0], v[1] * c - v[2] * s, v[1] * s + v[2] * c)

    def rot_y(v, a):
        c, s = math.cos(a), math.sin(a)
        return (v[0] * c + v[2] * s, v[1], -v[0] * s + v[2] * c)

    for yaw, pitch in ((0.0, 0.0), (0.62, 0.0), (-0.62, 0.0), (0.31, 0.42), (-1.1, -0.35)):
        expect = rot_y(rot_x((0.0, 0.0, -1.0), pitch), yaw)
        got = direction_from(yaw, pitch)
        check(all(abs(a - b) < 1e-9 for a, b in zip(expect, got)),
              f"视角方向与相机旋转不一致 yaw={yaw:.2f} pitch={pitch:.2f}")

    # 机瞄：放大倍数按 tan(fov/2) 定义，必须真的是 1.25 倍
    fov_hip = ads_fov(FOV_PLAY, 0.0)
    fov_ads = ads_fov(FOV_PLAY, 1.0)
    check(abs(fov_hip - FOV_PLAY) < 1e-9, "腰射 FOV 应等于基准值")
    magnify = math.tan(math.radians(fov_hip) / 2) / math.tan(math.radians(fov_ads) / 2)
    check(abs(magnify - ADS_ZOOM) < 1e-6, f"开镜放大倍数为 {magnify:.4f}，应为 {ADS_ZOOM}")
    check(fov_ads < fov_hip, "开镜后 FOV 应变小")
    prev = fov_hip
    for k in (0.25, 0.5, 0.75, 1.0):
        cur = ads_fov(FOV_PLAY, k)
        check(cur <= prev + 1e-9, "FOV 应随开镜程度单调收窄")
        prev = cur
    check(abs(ads_sensitivity(sens_to_rad(SENS_DEFAULT), 1.0)
              - sens_to_rad(SENS_DEFAULT) / ADS_ZOOM) < 1e-12,
          "开镜灵敏度未按放大倍数缩放")
    check(abs(ads_sensitivity(sens_to_rad(SENS_DEFAULT), 0.0)
              - sens_to_rad(SENS_DEFAULT)) < 1e-12,
          "腰射灵敏度应保持基准值")

    # 灵敏度按三角洲口径 0.022°/计数 × 数值
    check(SENS_DEFAULT == 3.0, "默认灵敏度应为 3.0")
    check(abs(math.degrees(sens_to_rad(1.0)) - DF_DEG_PER_COUNT) < 1e-12,
          "灵敏度 1.0 应等于 0.022°/计数")
    check(abs(math.degrees(sens_to_rad(3.0)) - 0.066) < 1e-12,
          "灵敏度 3.0 应为 0.066°/计数")
    cm = sens_cm360(3.0, 800)
    check(abs(cm - 17.32) < 0.01, f"3.0 @800DPI 应约 17.32 cm/360，实际 {cm:.3f}")
    check(sens_cm360(1.0) > sens_cm360(3.0), "灵敏度越高 cm/360 应越小")

    if fails:
        print("自检失败：")
        for f in fails:
            print("  ✗", f)
        return 1
    print("自检通过：三维生成 / 视野内不重叠 / 射线判定 / 提前量 / 计分 / 视角方向 / 机瞄 均正常")
    return 0


def main():
    if "--selftest" in sys.argv:
        return selftest()
    # --record：把每发子弹的瞄准轨迹与目标快照写成 JSON，供离线分析（不改游戏判定）
    Game(record="--record" in sys.argv).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
