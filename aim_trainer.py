#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Aim Trainer · Python 桌面复刻版

对照 https://github.com/jiao329/aim-trainer-web 的设计与玩法，用 tkinter 实现的精简版：
  · 配置驱动的训练模式（新增模式只改 MODES 表）
  · 命中 +1000 / 打空 -100（分数下限 0）
  · 60 秒一局，结算展示 命中 / 精确度 / 平均击杀
  · BEST 本地持久化，破纪录显示 NEW RECORD
  · 自定义准心（点 / 十字 / 圆环），Esc 暂停

零第三方依赖，仅需标准库 tkinter。

运行：  python aim_trainer.py
自检：  python aim_trainer.py --selftest
"""

from __future__ import annotations

import json
import math
import random
import sys
import time
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path

# ────────────────────────────── 规则常量 ──────────────────────────────

ROUND_SECONDS = 60
HIT_SCORE = 1000
MISS_PENALTY = 100

# ────────────────────────────── 模式配置 ──────────────────────────────
# 与网页版一致：玩法差异全部收敛到这张表，引擎代码不区分模式。
# slots 为 None 表示自由随机重生，否则按给定网格槽位分配。

MODES = {
    "gridshot": {
        "name": "网格射击（终极）",
        "targets": 3,
        "radius": 44,
        "spacing": 90,
        "slots": None,
        "desc": "大球随机重生 · 适合热身",
    },
    "gridshot3x3": {
        "name": "网格射击（3×3）",
        "targets": 3,
        "radius": 40,
        "spacing": 90,
        "slots": (3, 3),
        "desc": "9 个固定槽位 · 稳定节奏",
    },
    "sixshot": {
        "name": "六目标（终极）",
        "targets": 6,
        "radius": 28,
        "spacing": 70,
        "slots": None,
        "desc": "小球高难度 · 精度挑战",
    },
    "sixshot_beginner": {
        "name": "六目标（初级）",
        "targets": 6,
        "radius": 36,
        "spacing": 120,
        "slots": None,
        "desc": "间距宽松 · 新手友好",
    },
}

MODE_ORDER = ["gridshot", "gridshot3x3", "sixshot", "sixshot_beginner"]

CROSSHAIRS = {
    "dot": "点",
    "cross": "十字",
    "ring": "圆环",
}
CROSSHAIR_ORDER = ["dot", "cross", "ring"]

# ────────────────────────────── 配色 ──────────────────────────────

BG = "#0b0f14"
PANEL = "#141b25"
PANEL_HI = "#1b2634"
LINE = "#243244"
TEXT = "#e6f1ff"
DIM = "#7d8ba1"
CYAN = "#00d4ff"
CYAN_DIM = "#0e2530"
RED = "#ff405c"
GOLD = "#ffd166"


# ────────────────────────────── 引擎（纯逻辑，不依赖 GUI） ──────────────────────────────


@dataclass
class Target:
    x: float
    y: float
    r: float
    born: float


class Engine:
    """一局训练的全部状态与判定，可脱离 tkinter 单独测试。"""

    def __init__(self, mode: dict, bounds: tuple[float, float, float, float], rng=None):
        self.mode = mode
        self.x0, self.y0, self.x1, self.y1 = bounds
        self.rng = rng or random.Random()
        self.targets: list[Target] = []
        self.hits = 0
        self.misses = 0
        self.kill_times: list[float] = []
        self.started = time.perf_counter()
        self._slots = self._make_slots() if mode.get("slots") else None

        for _ in range(mode["targets"]):
            self._spawn(self.started)

    # ── 生成 ──

    def _make_slots(self):
        cols, rows = self.mode["slots"]
        w = (self.x1 - self.x0) / cols
        h = (self.y1 - self.y0) / rows
        return [
            (self.x0 + w * (c + 0.5), self.y0 + h * (r + 0.5))
            for r in range(rows)
            for c in range(cols)
        ]

    def _random_point(self, radius: float):
        gap = self.mode["spacing"]
        for _ in range(600):
            x = self.rng.uniform(self.x0 + radius, self.x1 - radius)
            y = self.rng.uniform(self.y0 + radius, self.y1 - radius)
            ok = all(
                math.hypot(x - t.x, y - t.y) >= t.r + radius + gap for t in self.targets
            )
            if ok:
                return x, y
        return (self.x0 + self.x1) / 2, (self.y0 + self.y1) / 2

    def _spawn(self, now: float):
        radius = self.mode["radius"]
        if self._slots:
            used = {(round(t.x), round(t.y)) for t in self.targets}
            free = [s for s in self._slots if (round(s[0]), round(s[1])) not in used]
            if not free:
                return
            x, y = self.rng.choice(free)
        else:
            x, y = self._random_point(radius)
        self.targets.append(Target(x, y, radius, now))

    # ── 判定 ──

    def shoot(self, x: float, y: float, now: float | None = None) -> str:
        """返回 'hit' 或 'miss'。命中时目标原地消失并在别处重生。"""
        now = time.perf_counter() if now is None else now
        best, best_d = None, math.inf
        for t in self.targets:
            d = math.hypot(x - t.x, y - t.y)
            if d <= t.r and d < best_d:
                best, best_d = t, d
        if best is None:
            self.misses += 1
            return "miss"
        self.targets.remove(best)
        self.hits += 1
        self.kill_times.append(now - self.started)
        self._spawn(now)
        return "hit"

    # ── 统计 ──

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
        """平均每次击杀的用时（秒）。"""
        if not self.kill_times:
            return 0.0
        gaps = [self.kill_times[0]] + [
            b - a for a, b in zip(self.kill_times, self.kill_times[1:])
        ]
        return sum(gaps) / len(gaps)


# ────────────────────────────── 存档 ──────────────────────────────

DATA_FILE = Path(__file__).resolve().with_name("aim_scores.json")


def load_data() -> dict:
    try:
        with open(DATA_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_data(data: dict) -> None:
    try:
        with open(DATA_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass  # 存档失败不影响游戏


# ────────────────────────────── 界面 ──────────────────────────────

WIN_W, WIN_H = 1120, 700
PX0, PY0, PX1, PY1 = 60, 100, 1060, 656  # 靶场区域

FONT_CN = "Microsoft YaHei UI"
FONT_NUM = "Consolas"


def mmss(seconds: float) -> str:
    seconds = max(0.0, seconds)
    return f"{int(seconds) // 60:02d}:{int(seconds % 60):02d}"


class AimTrainer:
    def __init__(self, root):
        self.root = root
        self.canvas = self._build_window()

        self.data = load_data()
        self.best = self.data.setdefault("best", {})
        self.crosshair = self.data.get("crosshair", "cross")
        if self.crosshair not in CROSSHAIRS:
            self.crosshair = "cross"

        self.state = "menu"
        self.engine: Engine | None = None
        self.mode_key = MODE_ORDER[0]
        self.round_start = 0.0
        self.paused_at = 0.0
        self.result = None
        self.is_record = False
        self.click_zones: list[tuple] = []  # (x0, y0, x1, y1, callback)
        self.alive = True

        self._bind_events()
        self._build_crosshair()
        self.show_menu()
        self._tick()

    # ── 窗口 ──

    def _build_window(self):
        self.root.title("Aim Trainer · 复刻版")
        self.root.geometry(f"{WIN_W}x{WIN_H}")
        self.root.resizable(False, False)
        self.root.configure(bg=BG)
        icon = Path(__file__).resolve().with_name("app.ico")
        if icon.exists():
            try:
                self.root.iconbitmap(str(icon))
            except Exception:
                pass
        c = tk.Canvas(self.root, width=WIN_W, height=WIN_H, bg=BG, highlightthickness=0)
        c.pack(fill="both", expand=True)

        # Tk 的 geometry 在 Windows 上算的是含标题栏的外框尺寸，
        # 这里把装饰边框的差值补回去，保证画布正好是 WIN_W × WIN_H，并居中显示。
        self.root.update_idletasks()
        dw = self.root.winfo_width() - c.winfo_width()
        dh = self.root.winfo_height() - c.winfo_height()
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        ow, oh = WIN_W + dw, WIN_H + dh
        self.root.geometry(f"{ow}x{oh}+{max(0, (sw - ow) // 2)}+{max(0, (sh - oh) // 2 - 20)}")

        self.root.protocol("WM_DELETE_WINDOW", self.close)
        return c

    def _bind_events(self):
        self.canvas.bind("<Button-1>", self.on_click)
        self.canvas.bind("<Motion>", self.on_motion)
        self.root.bind("<Escape>", self.on_escape)
        self.root.bind("<Return>", self.on_enter)

    def close(self):
        self.alive = False
        self.root.destroy()

    # ── 准心 ──

    def _build_crosshair(self):
        c = self.canvas

        def seg():
            return c.create_line(0, 0, 0, 0, fill=CYAN, width=2, tags="xh", capstyle="round")

        # 0-3 是四段短线，4 是圆环，5 是中心点
        self.xh = [
            seg(), seg(), seg(), seg(),
            c.create_oval(0, 0, 0, 0, outline=CYAN, width=2, tags="xh"),
            c.create_oval(0, 0, 0, 0, fill=CYAN, outline="", tags="xh"),
        ]
        self._mouse = (WIN_W / 2, WIN_H / 2)

    def _draw_crosshair(self, x: float, y: float):
        c = self.canvas
        if self.state != "playing":
            for item in self.xh:
                c.itemconfigure(item, state="hidden")
            return

        gap, arm = 5, 11
        style = self.crosshair
        c.coords(self.xh[0], x - gap - arm, y, x - gap, y)
        c.coords(self.xh[1], x + gap, y, x + gap + arm, y)
        c.coords(self.xh[2], x, y - gap - arm, x, y - gap)
        c.coords(self.xh[3], x, y + gap, x, y + gap + arm)
        for item in self.xh[:4]:
            c.itemconfigure(item, state="normal" if style == "cross" else "hidden")

        c.coords(self.xh[4], x - 9, y - 9, x + 9, y + 9)
        c.itemconfigure(self.xh[4], state="normal" if style == "ring" else "hidden")

        c.coords(self.xh[5], x - 1.6, y - 1.6, x + 1.6, y + 1.6)
        c.itemconfigure(self.xh[5], state="normal" if style in ("dot", "cross") else "hidden")
        c.tag_raise("xh")

    def on_motion(self, event):
        self._mouse = (event.x, event.y)
        self._draw_crosshair(event.x, event.y)

    # ── 面板绘制辅助 ──

    def card(self, x0, y0, x1, y1, *, fill=PANEL, outline=LINE, width=1, radius=14, tags="ui"):
        """圆角矩形（用平滑多边形近似）。"""
        c = self.canvas
        r = radius
        pts = [
            x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r,
            x1, y1 - r, x1, y1, x1 - r, y1, x0 + r, y1,
            x0, y1, x0, y1 - r, x0, y0 + r, x0, y0,
        ]
        return c.create_polygon(pts, smooth=True, fill=fill, outline=outline, width=width, tags=tags)

    def clear(self, tag="ui"):
        self.canvas.delete(tag)
        self.click_zones.clear()

    # ── 主菜单 ──

    def show_menu(self):
        self.state = "menu"
        self.clear()
        self.canvas.configure(cursor="")
        c = self.canvas

        c.create_text(PX0, 46, text="AIM TRAINER", anchor="w",
                      fill=CYAN, font=(FONT_NUM, 26, "bold"), tags="ui")
        c.create_text(PX0, 76, text="Python 复刻版 · 点击模式卡片开始 · Esc 返回",
                      anchor="w", fill=DIM, font=(FONT_CN, 10), tags="ui")

        # 2 × 2 模式卡片
        cw, ch, gap = 480, 168, 24
        for i, key in enumerate(MODE_ORDER):
            col, row = i % 2, i // 2
            x0 = PX0 + col * (cw + gap)
            y0 = 120 + row * (ch + gap)
            self._mode_card(key, x0, y0, x0 + cw, y0 + ch)

        # 准心选择
        y = 512
        c.create_text(PX0, y, text="准心", anchor="w", fill=DIM, font=(FONT_CN, 10), tags="ui")
        for i, key in enumerate(CROSSHAIR_ORDER):
            x0 = PX0 + 60 + i * 132
            active = key == self.crosshair
            self.card(x0, y - 4, x0 + 120, y + 40,
                      fill=PANEL_HI if active else PANEL,
                      outline=CYAN if active else LINE, width=2 if active else 1)
            c.create_text(x0 + 60, y + 18, text=CROSSHAIRS[key], fill=TEXT if active else DIM,
                          font=(FONT_CN, 11, "bold" if active else "normal"), tags="ui")
            self.click_zones.append((x0, y - 4, x0 + 120, y + 40,
                                     lambda k=key: self.set_crosshair(k)))

        c.create_text(PX0, 600, text="玩法：左键射击 · 命中 +1000 · 打空 -100 · 限时 60 秒",
                      anchor="w", fill=DIM, font=(FONT_CN, 10), tags="ui")
        c.create_text(PX0, 624, text="命中后目标立刻在别处重生，目标之间保持最小间距",
                      anchor="w", fill=DIM, font=(FONT_CN, 10), tags="ui")
        self._draw_crosshair(*self._mouse)
        c.tag_raise("xh")

    def _mode_card(self, key, x0, y0, x1, y1):
        mode = MODES[key]
        c = self.canvas
        best = self.best.get(key, 0)
        self.card(x0, y0, x1, y1)
        c.create_text(x0 + 26, y0 + 34, text=mode["name"], anchor="w",
                      fill=TEXT, font=(FONT_CN, 15, "bold"), tags="ui")
        c.create_text(x0 + 26, y0 + 66, text=mode["desc"], anchor="w",
                      fill=DIM, font=(FONT_CN, 10), tags="ui")
        c.create_text(x0 + 26, y0 + 100,
                      text=f"{mode['targets']} 个目标 · 半径 {mode['radius']}",
                      anchor="w", fill=DIM, font=(FONT_CN, 9), tags="ui")
        c.create_text(x0 + 26, y0 + 130,
                      text=f"BEST  {best:,}" if best else "BEST  —",
                      anchor="w", fill=GOLD if best else DIM,
                      font=(FONT_NUM, 11, "bold"), tags="ui")
        c.create_text(x1 - 26, y0 + 130, text="开始 →", anchor="e",
                      fill=CYAN, font=(FONT_CN, 11, "bold"), tags="ui")
        self.click_zones.append((x0, y0, x1, y1, lambda k=key: self.start_round(k)))

    def set_crosshair(self, key):
        self.crosshair = key
        self.data["crosshair"] = key
        save_data(self.data)
        if self.state == "menu":
            self.show_menu()

    # ── 开局 ──

    def start_round(self, key):
        self.mode_key = key
        mode = MODES[key]
        self.engine = Engine(mode, (PX0, PY0, PX1, PY1))
        self.state = "playing"
        self.result = None
        self.is_record = False
        self.round_start = time.perf_counter()

        self.clear()
        self.canvas.configure(cursor="none")
        c = self.canvas

        self.hud_time = c.create_text(PX0, 56, text=mmss(ROUND_SECONDS), anchor="w",
                                      fill=TEXT, font=(FONT_NUM, 30, "bold"), tags="hud")
        self.hud_mode = c.create_text(WIN_W - PX0, 44, text=mode["name"], anchor="e",
                                      fill=DIM, font=(FONT_CN, 10), tags="hud")
        self.hud_stats = c.create_text(WIN_W - PX0, 66, text="", anchor="e",
                                       fill=DIM, font=(FONT_CN, 10), tags="hud")
        self.hud_score = c.create_text((PX0 + PX1) / 2, 50, text="0", anchor="center",
                                       fill=CYAN, font=(FONT_NUM, 32, "bold"), tags="hud")
        self.hud_score_tag = c.create_text((PX0 + PX1) / 2, 78, text="SCORE", anchor="center",
                                           fill=DIM, font=(FONT_NUM, 8), tags="hud")

        self._draw_targets()
        self._update_hud()
        self.tag_raise_after_draw()
        self._draw_crosshair(*self._mouse)

    def _draw_targets(self):
        c = self.canvas
        c.delete("target")
        if not self.engine:
            return
        for t in self.engine.targets:
            c.create_oval(t.x - t.r, t.y - t.r, t.x + t.r, t.y + t.r,
                          fill=CYAN_DIM, outline=CYAN, width=3, tags="target")
            c.create_oval(t.x - t.r * 0.20, t.y - t.r * 0.20,
                          t.x + t.r * 0.20, t.y + t.r * 0.20,
                          fill=CYAN, outline="", tags="target")

    def tag_raise_after_draw(self):
        self.canvas.tag_raise("xh")

    def _update_hud(self):
        if not self.engine or self.state != "playing":
            return
        left = ROUND_SECONDS - (time.perf_counter() - self.round_start)
        self.canvas.itemconfigure(self.hud_time, text=mmss(left),
                                  fill=RED if left <= 10 else TEXT)
        self.canvas.itemconfigure(self.hud_score, text=f"{self.engine.score:,}")
        self.canvas.itemconfigure(
            self.hud_stats,
            text=f"命中 {self.engine.hits} · 精确度 {self.engine.accuracy:.0f}% · "
                 f"平均 {self.engine.avg_ttk:.2f}s",
        )

    # ── 射击 ──

    def on_click(self, event):
        x, y = event.x, event.y
        if self.state == "playing":
            self._shoot(x, y)
        elif self.state == "paused":
            self._resume()
        else:
            for x0, y0, x1, y1, cb in self.click_zones:
                if x0 <= x <= x1 and y0 <= y <= y1:
                    cb()
                    return

    def _shoot(self, x, y):
        if not self.engine:
            return
        result = self.engine.shoot(x, y)
        if result == "hit":
            self._flash(x, y, CYAN)
            self._draw_targets()
        else:
            self._flash(x, y, RED)
        self._update_hud()
        self.tag_raise_after_draw()

    def _flash(self, x, y, color):
        c = self.canvas
        r = 10
        oid = c.create_oval(x - r, y - r, x + r, y + r, outline=color, width=2, tags="fx")
        c.tag_raise(oid)
        c.tag_raise("xh")
        self.root.after(110, lambda: c.delete(oid))

    # ── 暂停 ──

    def on_escape(self, _event=None):
        if self.state == "playing":
            self._pause()
        elif self.state == "paused":
            self._resume()
        elif self.state == "result":
            self.show_menu()
        elif self.state == "menu":
            self.close()

    def _pause(self):
        self.state = "paused"
        self.paused_at = time.perf_counter()
        c = self.canvas
        c.create_rectangle(PX0, PY0, PX1, PY1, fill="#000000", stipple="gray50",
                           outline="", tags="pause")
        c.create_text((PX0 + PX1) / 2, (PY0 + PY1) / 2 - 14, text="已暂停",
                      fill=TEXT, font=(FONT_CN, 26, "bold"), tags="pause")
        c.create_text((PX0 + PX1) / 2, (PY0 + PY1) / 2 + 26,
                      text="点击任意处或 Esc 继续 · 结束后返回菜单",
                      fill=DIM, font=(FONT_CN, 10), tags="pause")
        self.canvas.tag_raise("pause")

    def _resume(self):
        if self.state != "paused":
            return
        self.round_start += time.perf_counter() - self.paused_at
        self.state = "playing"
        self.canvas.delete("pause")
        self.tag_raise_after_draw()

    def on_enter(self, _event=None):
        if self.state == "result":
            self.start_round(self.mode_key)

    # ── 结算 ──

    def _finish(self):
        assert self.engine is not None
        self.state = "result"
        self.canvas.delete("target")
        self.canvas.delete("hud")
        self.canvas.configure(cursor="")
        self.result = {
            "score": self.engine.score,
            "hits": self.engine.hits,
            "accuracy": self.engine.accuracy,
            "ttk": self.engine.avg_ttk,
        }

        prev = self.best.get(self.mode_key, 0)
        self.is_record = self.result["score"] > prev
        if self.is_record:
            self.best[self.mode_key] = self.result["score"]
            save_data(self.data)

        self._draw_result()

    def _draw_result(self):
        c = self.canvas
        cx = (PX0 + PX1) / 2
        mode = MODES[self.mode_key]
        r = self.result

        c.create_text(cx, 150, text=mode["name"], fill=DIM, font=(FONT_CN, 11), tags="ui")
        c.create_text(cx, 232, text=f"{r['score']:,}", fill=CYAN,
                      font=(FONT_NUM, 68, "bold"), tags="ui")
        c.create_text(cx, 284, text="SCORE", fill=DIM, font=(FONT_NUM, 9), tags="ui")

        if self.is_record:
            self.card(cx - 86, 306, cx + 86, 340, fill="#3a2d12", outline=GOLD, width=2)
            c.create_text(cx, 323, text="★ NEW RECORD", fill=GOLD,
                          font=(FONT_CN, 11, "bold"), tags="ui")

        stats = [
            ("命中", f"{r['hits']}"),
            ("精确度", f"{r['accuracy']:.1f}%"),
            ("平均击杀", f"{r['ttk']:.2f}s"),
            ("BEST", f"{self.best.get(self.mode_key, 0):,}"),
        ]
        bw, gap = 214, 18
        total = len(stats) * bw + (len(stats) - 1) * gap
        x = cx - total / 2
        for label, value in stats:
            self.card(x, 378, x + bw, 470)
            c.create_text(x + bw / 2, 408, text=label, fill=DIM, font=(FONT_CN, 10), tags="ui")
            c.create_text(x + bw / 2, 442, text=value, fill=TEXT,
                          font=(FONT_NUM, 17, "bold"), tags="ui")
            x += bw + gap

        # 按钮
        btn_w, btn_h, by = 220, 56, 528
        labels = [("再来一局  ↵", lambda: self.start_round(self.mode_key), CYAN),
                  ("返回菜单  Esc", self.show_menu, DIM)]
        x = cx - (btn_w * 2 + 20) / 2
        for text, cb, color in labels:
            self.card(x, by, x + btn_w, by + btn_h, fill=PANEL_HI,
                      outline=color if color == CYAN else LINE,
                      width=2 if color == CYAN else 1)
            c.create_text(x + btn_w / 2, by + btn_h / 2, text=text,
                          fill=TEXT, font=(FONT_CN, 12, "bold"), tags="ui")
            self.click_zones.append((x, by, x + btn_w, by + btn_h, cb))
            x += btn_w + 20

        c.create_text(cx, 632, text="提示：先看准再点，盲目连点会因打空扣分",
                      fill=DIM, font=(FONT_CN, 9), tags="ui")
        self._draw_crosshair(*self._mouse)
        c.tag_raise("xh")

    # ── 主循环 ──

    def _tick(self):
        if not self.alive:
            return
        if self.state == "playing":
            left = ROUND_SECONDS - (time.perf_counter() - self.round_start)
            if left <= 0:
                self._finish()
            else:
                self._update_hud()
        self.root.after(50, self._tick)


# ────────────────────────────── 自检 ──────────────────────────────


def selftest() -> int:
    rng = random.Random(7)
    failures = []

    def check(cond, msg):
        if not cond:
            failures.append(msg)

    bounds = (0.0, 0.0, 1000.0, 560.0)
    for key, mode in MODES.items():
        eng = Engine(mode, bounds, rng=rng)
        check(len(eng.targets) == mode["targets"], f"{key}: 初始目标数不对")
        check(eng.score == 0 and eng.shots == 0, f"{key}: 初始统计不为 0")

        # 间距约束
        for i, a in enumerate(eng.targets):
            for b in eng.targets[i + 1:]:
                d = math.hypot(a.x - b.x, a.y - b.y)
                check(d >= a.r + b.r + mode["spacing"] - 1e-6, f"{key}: 目标重叠 d={d:.1f}")

        # 边界
        for t in eng.targets:
            check(t.x - t.r >= -1e-6 and t.x + t.r <= 1000 + 1e-6, f"{key}: 目标越界 x")
            check(t.y - t.r >= -1e-6 and t.y + t.r <= 560 + 1e-6, f"{key}: 目标越界 y")

        # 必中：打第一个目标
        first = eng.targets[0]
        check(eng.shoot(first.x, first.y) == "hit", f"{key}: 中心命中判定失败")
        check(eng.hits == 1 and eng.score == 1000, f"{key}: 命中计分不对")
        check(len(eng.targets) == mode["targets"], f"{key}: 命中后未补位")

        # 必不中：打角落
        misses_before = eng.misses
        check(eng.shoot(-50, -50) == "miss", f"{key}: 越界点应判打空")
        check(eng.misses == misses_before + 1, f"{key}: 打空计数不对")
        check(eng.score == 1000 - MISS_PENALTY, f"{key}: 打空扣分不对")

        # 分数下限
        for _ in range(12):
            eng.shoot(-50, -50)
        check(eng.score == 0, f"{key}: 分数未兜底到 0")

        # 精确度 & TTK
        eng2 = Engine(mode, bounds, rng=random.Random(11))
        for _ in range(5):
            t = eng2.targets[0]
            eng2.shoot(t.x, t.y, time.perf_counter())
        check(abs(eng2.accuracy - 100.0) < 1e-9, f"{key}: 全中精确度应为 100")
        check(eng2.avg_ttk >= 0, f"{key}: 平均击杀时间异常")

    # 3×3 模式必须落在槽位上
    slots = MODES["gridshot3x3"]
    eng = Engine(slots, bounds, rng=rng)
    eng3 = Engine(slots, bounds, rng=random.Random(3))
    valid = {(round(x), round(y)) for x, y in eng3._slots}
    for t in eng3.targets:
        check((round(t.x), round(t.y)) in valid, "3×3: 目标未落在槽位")

    if failures:
        print("自检失败：")
        for f in failures:
            print("  ✗", f)
        return 1
    print("自检通过：4 个模式的生成 / 判定 / 计分 / 统计逻辑均正常")
    return 0


# ────────────────────────────── 入口 ──────────────────────────────


def main():
    if "--selftest" in sys.argv:
        return selftest()

    root = tk.Tk()
    AimTrainer(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
