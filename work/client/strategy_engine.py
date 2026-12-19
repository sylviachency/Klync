"""Dual-mode custom indicator & strategy engine for Klync:
1. Pine Script v5 common subset (safe transpiler -> Series/TA vectorized runtime)
2. Local Python strategy scripts (isolated safe namespace with built-in TA + ctx API)
"""
import ast
import hashlib
import json
import math
import os
import re
from pathlib import Path

CONFIG_DIR = Path.home() / ".config" / "klinechart"
SCRIPTS_FILE = CONFIG_DIR / "scripts.json"

PINE_COLORS = {
    "green": "#10d98e", "lime": "#22c55e", "teal": "#14b8a6", "aqua": "#38bdf8",
    "blue": "#3b82f6", "navy": "#1d4ed8", "purple": "#a855f7", "fuchsia": "#d946ef",
    "red": "#f23645", "maroon": "#be123c", "orange": "#f59e0b", "yellow": "#eab308",
    "white": "#f8fafc", "silver": "#cbd5e1", "gray": "#94a3b8", "black": "#0f172a",
}

DEFAULT_TEMPLATES = [
    {
        "id": "tpl_ema_cross",
        "name": "双均线金叉死叉 [仅供测试]",
        "lang": "pine",
        "builtin": True,
        "code": """//@version=5
strategy("双均线金叉死叉", overlay=true)
fastLen = input.int(12, "快线周期")
slowLen = input.int(26, "慢线周期")

fastMA = ta.ema(close, fastLen)
slowMA = ta.ema(close, slowLen)

plot(fastMA, title="EMA 快线", color=color.aqua, linewidth=2)
plot(slowMA, title="EMA 慢线", color=color.orange, linewidth=2)

buyCond = ta.crossover(fastMA, slowMA)
sellCond = ta.crossunder(fastMA, slowMA)

plotshape(buyCond, title="买入信号", location=location.belowbar, color=color.green, text="买")
plotshape(sellCond, title="卖出信号", location=location.abovebar, color=color.red, text="卖")

if buyCond
    strategy.entry("Long", strategy.long)
if sellCond
    strategy.close("Long")
""",
    },
    {
        "id": "tpl_supertrend",
        "name": "SuperTrend 超级趋势 [仅供测试]",
        "lang": "pine",
        "builtin": True,
        "code": """//@version=5
strategy("SuperTrend 超级趋势", overlay=true)
factor = input.float(3.0, "ATR 倍数")
atrLen = input.int(10, "ATR 周期")

[st, dir] = ta.supertrend(factor, atrLen)
upTrend = dir < 0 ? st : na
dnTrend = dir > 0 ? st : na

plot(upTrend, title="上升支撑", color=color.green, linewidth=2)
plot(dnTrend, title="下降阻力", color=color.red, linewidth=2)

longSig = ta.crossunder(dir, 0)
exitSig = ta.crossover(dir, 0)

if longSig
    strategy.entry("Long", strategy.long)
if exitSig
    strategy.close("Long")
""",
    },
    {
        "id": "tpl_rsi_swing",
        "name": "RSI 超买超卖波段 [仅供测试]",
        "lang": "pine",
        "builtin": True,
        "code": """//@version=5
strategy("RSI 波段策略", overlay=false)
len = input.int(14, "RSI 周期")
osLvl = input.int(30, "超卖线")
obLvl = input.int(70, "超买线")

r = ta.rsi(close, len)
plot(r, title="RSI", color=color.purple, linewidth=2)
hline(obLvl, title="超买 70", color=color.red)
hline(osLvl, title="超卖 30", color=color.green)

if ta.crossover(r, osLvl)
    strategy.entry("Long", strategy.long)
if ta.crossunder(r, obLvl)
    strategy.close("Long")
""",
    },
    {
        "id": "tpl_py_chanlun",
        "name": "缠论示例 · 笔/中枢/买卖点 [仅供测试]",
        "lang": "python",
        "builtin": True,
        "code": """# 仅供功能测试与演示，不构成任何投资建议，盈亏自负！
# Klync 内置缠论示例脚本（标准新笔 + 笔中枢 + MACD 面积背驰 + 一/二/三类买卖点演示）
# 关键特性：
# 1. 图表上的笔折线与中枢框展示「当前最新结构」；
# 2. 所有买卖信号与回测收益均按「逐日收盘无重绘（Walk-Forward）」锁定——绝不因后续笔延伸而事后擦除失败买点；
# 3. 示例规则：1买·背驰仅作左侧观察标记，2买·回踩 / 3买·突破作右侧信号，收盘跌破前低结构触发止损演示。
ctx.title = "缠论示例 · 仅供测试"
ctx.overlay = True

MIN_BI_GAP = 4       # 顶底分型合并 K 线最小间隔（4=标准新笔）
DIV_RATIO = 0.85     # MACD 柱面积背驰阈值（离开笔力度 < 前同向笔 * 0.85 判定背驰）

n = len(bars)
if n >= 30:
    _, _, macd_hist_s = ta.macd(close, 12, 26, 9)
    hist = macd_hist_s.values

    def bi_power(b):
        s, e = min(b["i1"], b["i2"]), max(b["i1"], b["i2"])
        if b["dir"] == "down":
            area = sum(abs(hist[x]) for x in range(s, e + 1) if hist[x] is not None and hist[x] < 0)
        else:
            area = sum(hist[x] for x in range(s, e + 1) if hist[x] is not None and hist[x] > 0)
        return area if area > 0 else abs(b["p2"] - b["p1"])

    def build_structure(m_list):
        # 识别顶底分型并构造交替「标准新笔」
        pivots = []
        mlen = len(m_list)
        for k in range(1, mlen - 1):
            prev_m, cur_m, next_m = m_list[k - 1], m_list[k], m_list[k + 1]
            is_top = cur_m["hi"] > prev_m["hi"] and cur_m["hi"] > next_m["hi"]
            is_bot = cur_m["lo"] < prev_m["lo"] and cur_m["lo"] < next_m["lo"]
            if not (is_top or is_bot):
                continue
            if is_top and is_bot:
                kind = "bot" if (pivots and pivots[-1]["kind"] == "top") else "top"
            else:
                kind = "top" if is_top else "bot"
            pt = {
                "kind": kind,
                "m_idx": k,
                "idx": cur_m["hi_i"] if kind == "top" else cur_m["lo_i"],
                "price": cur_m["hi"] if kind == "top" else cur_m["lo"],
                "confirm_i": next_m["end_i"],
            }
            if not pivots:
                pivots.append(pt)
                continue
            last_p = pivots[-1]
            if pt["kind"] == last_p["kind"]:
                if (pt["kind"] == "top" and pt["price"] > last_p["price"]) or (
                    pt["kind"] == "bot" and pt["price"] < last_p["price"]
                ):
                    pivots[-1] = pt
            else:
                gap_ok = (pt["m_idx"] - last_p["m_idx"]) >= MIN_BI_GAP
                price_ok = (pt["price"] > last_p["price"]) if pt["kind"] == "top" else (pt["price"] < last_p["price"])
                if gap_ok and price_ok:
                    pivots.append(pt)

        bis = []
        for j in range(1, len(pivots)):
            p1, p2 = pivots[j - 1], pivots[j]
            direction = "up" if p2["kind"] == "top" else "down"
            bis.append({
                "dir": direction,
                "i1": p1["idx"], "p1": p1["price"],
                "i2": p2["idx"], "p2": p2["price"],
                "hi": max(p1["price"], p2["price"]),
                "lo": min(p1["price"], p2["price"]),
                "confirm_i": p2["confirm_i"],
            })

        # 识别笔中枢（连续 3 笔重叠 [ZD, ZG]，最多延伸至 9 笔升级）
        hubs = []
        idx = 0
        while idx + 2 < len(bis):
            b0, b1, b2 = bis[idx], bis[idx + 1], bis[idx + 2]
            zg = min(b0["hi"], b1["hi"], b2["hi"])
            zd = max(b0["lo"], b1["lo"], b2["lo"])
            if zg > zd:
                end_bi = idx + 2
                cnt = 3
                while end_bi + 1 < len(bis) and cnt < 9:
                    nxt = bis[end_bi + 1]
                    if nxt["lo"] <= zg and nxt["hi"] >= zd:
                        end_bi += 1
                        cnt += 1
                    else:
                        break
                hubs.append({
                    "zd": zd, "zg": zg,
                    "start_bi": idx, "end_bi": end_bi,
                    "i1": b0["i1"], "i2": bis[end_bi]["i2"],
                })
                idx = end_bi + 1
            else:
                idx += 1
        return pivots, bis, hubs

    def detect_signal_at_tail(bis, hubs, cur_bar):
        # 仅检测在 cur_bar 当天收盘刚刚确认的最后一笔信号（严格因果，绝不偷看未来）
        if not bis:
            return None
        j = len(bis) - 1
        b = bis[j]
        if b["confirm_i"] != cur_bar:
            return None

        # 追溯本视图下该笔之前最近的已完成中枢与 1 买 / 1 卖锚点
        last_1b_idx, last_1b_lo = -99, None
        last_1s_idx, last_1s_hi = -99, None
        used_3b, used_3s = set(), set()

        for k in range(j + 1):
            bk = bis[k]
            prev_hub = None
            for h_idx, h in enumerate(hubs):
                if h["end_bi"] < k:
                    prev_hub = (h_idx, h)
            prev_same = bis[k - 2] if k >= 2 and bis[k - 2]["dir"] == bk["dir"] else None

            sig = None
            if bk["dir"] == "down":
                if prev_hub and prev_hub[0] not in used_3b and k >= 1:
                    h_idx, h = prev_hub
                    if bis[k - 1]["hi"] > h["zg"] and bk["lo"] > h["zg"]:
                        used_3b.add(h_idx)
                        sig = ("buy", "3买·突破", "#14b8a6", bk["lo"] * 0.985, bk["i2"])
                if sig is None and k == last_1b_idx + 2 and last_1b_lo is not None and bk["lo"] > last_1b_lo:
                    sig = ("buy", "2买·回踩", "#22c55e", last_1b_lo * 0.985, bk["i2"])
                if sig is None and prev_hub and prev_same:
                    _, h = prev_hub
                    if bk["lo"] < h["zd"] and bi_power(bk) < bi_power(prev_same) * DIV_RATIO:
                        last_1b_idx, last_1b_lo = k, bk["lo"]
                        sig = ("watch", "1买·背驰", "#38bdf8", None, bk["i2"])
            else:
                if prev_hub and prev_hub[0] not in used_3s and k >= 1:
                    h_idx, h = prev_hub
                    if bis[k - 1]["lo"] < h["zd"] and bk["hi"] < h["zd"]:
                        used_3s.add(h_idx)
                        sig = ("sell", "3卖·破位", "#e11d48", None, bk["i2"])
                if sig is None and k == last_1s_idx + 2 and last_1s_hi is not None and bk["hi"] < last_1s_hi:
                    sig = ("sell", "2卖·弱反", "#f97316", None, bk["i2"])
                if sig is None and prev_hub and prev_same:
                    _, h = prev_hub
                    if bk["hi"] > h["zg"] and bi_power(bk) < bi_power(prev_same) * DIV_RATIO:
                        last_1s_idx, last_1s_hi = k, bk["hi"]
                        sig = ("sell", "1卖·背驰", "#f23645", None, bk["i2"])
            if k == j:
                return sig
        return None

    # 1. 逐根 K 线增量合并并执行「真·逐日无重绘（Walk-Forward）」信号锁定与回测
    merged = []
    in_pos = False
    stop_px = None
    fired_pivots = set()

    for t in range(n):
        h, l = high[t], low[t]
        if not merged:
            merged.append({"hi": h, "lo": l, "hi_i": t, "lo_i": t, "end_i": t})
        else:
            last = merged[-1]
            contained = (h <= last["hi"] and l >= last["lo"]) or (h >= last["hi"] and l <= last["lo"])
            if contained:
                up_dir = True if len(merged) == 1 else (last["hi"] > merged[-2]["hi"])
                if up_dir:
                    if h >= last["hi"]:
                        last["hi"], last["hi_i"] = h, t
                    if l >= last["lo"]:
                        last["lo"], last["lo_i"] = l, t
                else:
                    if l <= last["lo"]:
                        last["lo"], last["lo_i"] = l, t
                    if h <= last["hi"]:
                        last["hi"], last["hi_i"] = h, t
                last["end_i"] = t
            else:
                merged.append({"hi": h, "lo": l, "hi_i": t, "lo_i": t, "end_i": t})

        # 仅当最新 3 根合并 K 线刚刚形成分型且右侧确认日为当天 t 时才重算结构（兼顾因果与毫秒级速度）
        sig = None
        if len(merged) >= 6 and merged[-1]["end_i"] == t:
            m_prev, m_cur, m_nxt = merged[-3], merged[-2], merged[-1]
            if (m_cur["hi"] > m_prev["hi"] and m_cur["hi"] > m_nxt["hi"]) or (
                m_cur["lo"] < m_prev["lo"] and m_cur["lo"] < m_nxt["lo"]
            ):
                _, sub_bis, sub_hubs = build_structure(merged)
                sig = detect_signal_at_tail(sub_bis, sub_hubs, t)

        if sig is not None:
            kind, lbl, col, stp, piv_i = sig
            fkey = (lbl, piv_i)
            if fkey not in fired_pivots:
                fired_pivots.add(fkey)
                if kind == "watch":
                    ctx.marker(t, lbl, col, "below")
                elif kind == "buy":
                    ctx.marker(t, lbl, col, "below")
                    if not in_pos:
                        ctx.buy(t, lbl)
                        in_pos = True
                        stop_px = stp
                elif kind == "sell":
                    ctx.marker(t, lbl, col, "above")
                    if in_pos:
                        ctx.sell(t, lbl)
                        in_pos = False
                        stop_px = None

        # 持仓中逐日检查缠论结构破位止损（收盘跌破前低止损线即离场，绝不隐瞒亏损）
        if in_pos and stop_px is not None and close[t] < stop_px:
            ctx.marker(t, "破位止损", "#f97316", "above")
            ctx.sell(t, "破位止损")
            in_pos = False
            stop_px = None

    # 2. 按最新完整结构绘制图表上的笔折线与中枢框
    pivots, bis, hubs = build_structure(merged)
    for bi in bis:
        ctx.segment(
            bi["i1"], bi["p1"], bi["i2"], bi["p2"],
            color="#f59e0b" if bi["dir"] == "up" else "#38bdf8",
            width=1.8, dashed=False,
        )
    if pivots:
        tail = pivots[-1]
        if tail["idx"] < n - 2:
            if tail["kind"] == "top":
                lo_i = min(range(tail["idx"] + 1, n), key=lambda x: low[x])
                if low[lo_i] < tail["price"]:
                    ctx.segment(tail["idx"], tail["price"], lo_i, low[lo_i], color="#94a3b8", width=1.4, dashed=True)
            else:
                hi_i = max(range(tail["idx"] + 1, n), key=lambda x: high[x])
                if high[hi_i] > tail["price"]:
                    ctx.segment(tail["idx"], tail["price"], hi_i, high[hi_i], color="#94a3b8", width=1.4, dashed=True)
    for hub in hubs:
        ctx.box(
            hub["i1"], hub["zd"], hub["i2"], hub["zg"],
            color="#a78bfa", fill="rgba(167,139,250,0.11)",
            label=f"中枢 {round(hub['zd'], 2)}~{round(hub['zg'], 2)}",
        )
""",
    },
    {
        "id": "tpl_py_boll",
        "name": "布林带突破 [仅供测试]",
        "lang": "python",
        "builtin": True,
        "code": """# Klync Python 策略模板：内置 bars / close / high / low / volume / ta / ctx
ctx.overlay = True
mid, upper, lower = ta.bb(close, 20, 2.0)

ctx.plot(mid, title="BOLL 中轨", color="#94a3b8", width=1.5)
ctx.plot(upper, title="BOLL 上轨", color="#38bdf8", width=1.5)
ctx.plot(lower, title="BOLL 下轨", color="#f59e0b", width=1.5)

# 收盘价下穿下轨反弹时做多，突破上轨止盈
upper, lower = upper.values, lower.values
for i in range(20, len(bars)):
    if close[i - 1] is not None and lower[i - 1] is not None:
        if close[i - 1] < lower[i - 1] and close[i] > lower[i]:
            ctx.buy(i, label="低吸")
        elif upper[i] is not None and close[i] > upper[i]:
            ctx.sell(i, label="止盈")
""",
    },
]


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _to_val(v):
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return float(v) if math.isfinite(v) else None
    return v


class Series:
    """Vectorized bar series supporting Pine Script arithmetic & history indexing s[1]."""

    def __init__(self, values):
        self.values = [_to_val(v) for v in values]

    def __len__(self):
        return len(self.values)

    def __bool__(self):
        raise ValueError("不能用整条指标序列判断条件。逐根判断请使用 series.values[i]")

    def __getitem__(self, offset):
        if isinstance(offset, slice):
            return self.values[offset]
        k = int(offset)
        if k <= 0:
            return self
        n = len(self.values)
        if k >= n:
            return Series([None] * n)
        return Series([None] * k + self.values[: n - k])

    def _bin(self, other, fn, reverse=False):
        n = len(self.values)
        ov = other.values if isinstance(other, Series) else [other] * n
        out = []
        for i in range(n):
            a, b = (ov[i], self.values[i]) if reverse else (self.values[i], ov[i])
            if a is None or b is None:
                out.append(None)
                continue
            try:
                r = fn(a, b)
                if isinstance(r, float) and not math.isfinite(r):
                    r = None
                out.append(r)
            except ZeroDivisionError:
                out.append(None)
        return Series(out)

    def __add__(self, o): return self._bin(o, lambda a, b: a + b)
    def __radd__(self, o): return self._bin(o, lambda a, b: a + b, True)
    def __sub__(self, o): return self._bin(o, lambda a, b: a - b)
    def __rsub__(self, o): return self._bin(o, lambda a, b: a - b, True)
    def __mul__(self, o): return self._bin(o, lambda a, b: a * b)
    def __rmul__(self, o): return self._bin(o, lambda a, b: a * b, True)
    def __truediv__(self, o): return self._bin(o, lambda a, b: None if b == 0 else a / b)
    def __rtruediv__(self, o): return self._bin(o, lambda a, b: None if b == 0 else a / b, True)
    def __neg__(self): return Series([None if v is None else -v for v in self.values])
    def __gt__(self, o): return self._bin(o, lambda a, b: bool(a > b))
    def __ge__(self, o): return self._bin(o, lambda a, b: bool(a >= b))
    def __lt__(self, o): return self._bin(o, lambda a, b: bool(a < b))
    def __le__(self, o): return self._bin(o, lambda a, b: bool(a <= b))
    def eq(self, o): return self._bin(o, lambda a, b: bool(a == b))
    def ne(self, o): return self._bin(o, lambda a, b: bool(a != b))


def _as_list(x, n):
    if isinstance(x, Series):
        return x.values
    if isinstance(x, list):
        return x
    return [x] * n


def _iff(cond, a, b, n):
    cv, av, bv = _as_list(cond, n), _as_list(a, n), _as_list(b, n)
    return Series([av[i] if cv[i] else bv[i] for i in range(n)])


def _and(a, b, n):
    av, bv = _as_list(a, n), _as_list(b, n)
    return Series([bool(av[i]) and bool(bv[i]) for i in range(n)])


def _or(a, b, n):
    av, bv = _as_list(a, n), _as_list(b, n)
    return Series([bool(av[i]) or bool(bv[i]) for i in range(n)])


def _not(a, n):
    av = _as_list(a, n)
    return Series([not bool(av[i]) for i in range(n)])


class TALib:
    """Shared TA library exposed as `ta.*` in both Pine Script and Python strategies."""

    def __init__(self, bars):
        self.bars = bars
        self.n = len(bars)
        self._high = [float(b["high"]) for b in bars]
        self._low = [float(b["low"]) for b in bars]
        self._close = [float(b["close"]) for b in bars]

    def _vals(self, src):
        if isinstance(src, Series):
            return src.values
        if isinstance(src, list):
            return src
        return [src] * self.n

    def sma(self, src, length):
        v = self._vals(src)
        k = max(1, int(length))
        out = [None] * self.n
        acc = 0.0
        valid = 0
        for i in range(self.n):
            if _is_num(v[i]):
                acc += v[i]
                valid += 1
            if i >= k and _is_num(v[i - k]):
                acc -= v[i - k]
                valid -= 1
            if i >= k - 1 and valid == k:
                out[i] = acc / k
        return Series(out)

    def ema(self, src, length):
        v = self._vals(src)
        k = max(1, int(length))
        alpha = 2.0 / (k + 1.0)
        out = [None] * self.n
        prev = None
        seed = []
        for i in range(self.n):
            val = v[i]
            if not _is_num(val):
                continue
            if prev is None:
                seed.append(val)
                if len(seed) == k:
                    prev = sum(seed) / k
                    out[i] = prev
            else:
                prev = alpha * val + (1.0 - alpha) * prev
                out[i] = prev
        return Series(out)

    def rma(self, src, length):
        v = self._vals(src)
        k = max(1, int(length))
        alpha = 1.0 / k
        out = [None] * self.n
        prev = None
        seed = []
        for i in range(self.n):
            val = v[i]
            if not _is_num(val):
                continue
            if prev is None:
                seed.append(val)
                if len(seed) == k:
                    prev = sum(seed) / k
                    out[i] = prev
            else:
                prev = alpha * val + (1.0 - alpha) * prev
                out[i] = prev
        return Series(out)

    def wma(self, src, length):
        v = self._vals(src)
        k = max(1, int(length))
        denom = k * (k + 1) / 2.0
        out = [None] * self.n
        for i in range(k - 1, self.n):
            window = v[i - k + 1: i + 1]
            if all(_is_num(x) for x in window):
                out[i] = sum(window[j] * (j + 1) for j in range(k)) / denom
        return Series(out)

    def stdev(self, src, length):
        v = self._vals(src)
        k = max(1, int(length))
        out = [None] * self.n
        for i in range(k - 1, self.n):
            w = v[i - k + 1: i + 1]
            if all(_is_num(x) for x in w):
                m = sum(w) / k
                out[i] = math.sqrt(sum((x - m) ** 2 for x in w) / k)
        return Series(out)

    def rsi(self, src, length=14):
        v = self._vals(src)
        k = max(1, int(length))
        gains = [None] * self.n
        losses = [None] * self.n
        for i in range(1, self.n):
            if _is_num(v[i]) and _is_num(v[i - 1]):
                d = v[i] - v[i - 1]
                gains[i] = max(0.0, d)
                losses[i] = max(0.0, -d)
        ag = self.rma(Series(gains), k).values
        al = self.rma(Series(losses), k).values
        out = [None] * self.n
        for i in range(self.n):
            if _is_num(ag[i]) and _is_num(al[i]):
                out[i] = 100.0 if al[i] == 0 else (100.0 - 100.0 / (1.0 + ag[i] / al[i]))
        return Series(out)

    def macd(self, src, fast=12, slow=26, signal=9):
        ef = self.ema(src, fast)
        es = self.ema(src, slow)
        line = ef - es
        sig = self.ema(line, signal)
        hist = line - sig
        return line, sig, hist

    def bb(self, src, length=20, mult=2.0):
        mid = self.sma(src, length)
        sd = self.stdev(src, length)
        upper = mid + sd * float(mult)
        lower = mid - sd * float(mult)
        return mid, upper, lower

    def atr(self, length=14):
        tr = [None] * self.n
        for i in range(self.n):
            h, l = self._high[i], self._low[i]
            if i == 0:
                tr[i] = h - l
            else:
                pc = self._close[i - 1]
                tr[i] = max(h - l, abs(h - pc), abs(l - pc))
        return self.rma(Series(tr), length)

    def supertrend(self, factor=3.0, atr_period=10):
        f = float(factor)
        atr_v = self.atr(atr_period).values
        st = [None] * self.n
        direction = [None] * self.n
        upper_b = [None] * self.n
        lower_b = [None] * self.n
        for i in range(self.n):
            if not _is_num(atr_v[i]):
                continue
            hl2 = (self._high[i] + self._low[i]) / 2.0
            bu = hl2 + f * atr_v[i]
            bl = hl2 - f * atr_v[i]
            if i == 0 or upper_b[i - 1] is None:
                upper_b[i], lower_b[i] = bu, bl
                direction[i] = -1.0 if self._close[i] >= hl2 else 1.0
                st[i] = lower_b[i] if direction[i] < 0 else upper_b[i]
                continue
            upper_b[i] = bu if (bu < upper_b[i - 1] or self._close[i - 1] > upper_b[i - 1]) else upper_b[i - 1]
            lower_b[i] = bl if (bl > lower_b[i - 1] or self._close[i - 1] < lower_b[i - 1]) else lower_b[i - 1]
            prev_st = st[i - 1]
            if prev_st == upper_b[i - 1]:
                direction[i] = -1.0 if self._close[i] > upper_b[i] else 1.0
            else:
                direction[i] = 1.0 if self._close[i] < lower_b[i] else -1.0
            st[i] = lower_b[i] if direction[i] < 0 else upper_b[i]
        return Series(st), Series(direction)

    def highest(self, src, length=14):
        v = self._vals(src)
        k = max(1, int(length))
        out = [None] * self.n
        for i in range(k - 1, self.n):
            w = [x for x in v[i - k + 1: i + 1] if _is_num(x)]
            if len(w) == k:
                out[i] = max(w)
        return Series(out)

    def lowest(self, src, length=14):
        v = self._vals(src)
        k = max(1, int(length))
        out = [None] * self.n
        for i in range(k - 1, self.n):
            w = [x for x in v[i - k + 1: i + 1] if _is_num(x)]
            if len(w) == k:
                out[i] = min(w)
        return Series(out)

    def crossover(self, a, b):
        av, bv = self._vals(a), self._vals(b)
        out = [False] * self.n
        for i in range(1, self.n):
            if _is_num(av[i]) and _is_num(bv[i]) and _is_num(av[i - 1]) and _is_num(bv[i - 1]):
                out[i] = av[i] > bv[i] and av[i - 1] <= bv[i - 1]
        return Series(out)

    def crossunder(self, a, b):
        av, bv = self._vals(a), self._vals(b)
        out = [False] * self.n
        for i in range(1, self.n):
            if _is_num(av[i]) and _is_num(bv[i]) and _is_num(av[i - 1]) and _is_num(bv[i - 1]):
                out[i] = av[i] < bv[i] and av[i - 1] >= bv[i - 1]
        return Series(out)

    def change(self, src, length=1):
        v = self._vals(src)
        k = max(1, int(length))
        out = [None] * self.n
        for i in range(k, self.n):
            if _is_num(v[i]) and _is_num(v[i - k]):
                out[i] = v[i] - v[i - k]
        return Series(out)

    def cum(self, src):
        v = self._vals(src)
        out = [None] * self.n
        acc = 0.0
        for i in range(self.n):
            if _is_num(v[i]):
                acc += v[i]
                out[i] = acc
        return Series(out)


class StrategyContext:
    """Collects plots, horizontal lines, markers, and strategy orders from Pine or Python."""

    def __init__(self, bars):
        self.bars = bars
        self.n = len(bars)
        self.title = "自定义策略"
        self.overlay = True
        self.initial_capital = 100000.0
        self.plots = []
        self.hlines = []
        self.markers = []
        self.segments = []
        self.boxes = []
        self._orders = []  # (index, side: 'buy'|'sell', label)

    def plot(self, series, title="", color="#38bdf8", width=1.8, style="line"):
        vals = series.values if isinstance(series, Series) else list(series)
        clean = [round(float(v), 6) if _is_num(v) else None for v in vals[: self.n]]
        if len(clean) < self.n:
            clean += [None] * (self.n - len(clean))
        self.plots.append({
            "key": f"p{len(self.plots)}",
            "title": str(title or f"Line {len(self.plots) + 1}")[:24],
            "color": _resolve_color(color),
            "width": max(1.0, min(4.0, float(width or 1.8))),
            "style": "bar" if style in ("bar", "histogram", "columns") else "line",
            "values": clean,
        })

    def hline(self, price, title="", color="#64748b"):
        if _is_num(price):
            self.hlines.append({
                "price": float(price),
                "title": str(title or "")[:24],
                "color": _resolve_color(color),
            })

    def segment(self, i1, p1, i2, p2, color="#f59e0b", width=1.8, dashed=False, label=""):
        if (
            isinstance(i1, int) and isinstance(i2, int)
            and not isinstance(i1, bool) and not isinstance(i2, bool)
            and 0 <= i1 < self.n and 0 <= i2 < self.n
            and _is_num(p1) and _is_num(p2)
        ):
            self.segments.append({
                "i1": i1, "p1": round(float(p1), 6),
                "i2": i2, "p2": round(float(p2), 6),
                "color": _resolve_color(color),
                "width": max(1.0, min(4.0, float(width or 1.8))),
                "dashed": bool(dashed),
                "label": str(label or "")[:20],
            })

    def box(self, i1, low, i2, high, color="#a78bfa", fill=None, label=""):
        if (
            isinstance(i1, int) and isinstance(i2, int)
            and not isinstance(i1, bool) and not isinstance(i2, bool)
            and 0 <= i1 < self.n and 0 <= i2 < self.n
            and _is_num(low) and _is_num(high)
        ):
            lo, hi = min(float(low), float(high)), max(float(low), float(high))
            self.boxes.append({
                "i1": min(i1, i2), "i2": max(i1, i2),
                "low": round(lo, 6), "high": round(hi, 6),
                "color": _resolve_color(color),
                "fill": str(fill) if isinstance(fill, str) and fill.strip() else "rgba(167,139,250,0.11)",
                "label": str(label or "")[:28],
            })

    def marker(self, index_or_cond, text="●", color="#10d98e", position="below"):
        pos = "above" if str(position).lower().startswith("above") else "below"
        col = _resolve_color(color)
        txt = str(text or "●")[:10]
        if isinstance(index_or_cond, int) and not isinstance(index_or_cond, bool):
            if 0 <= index_or_cond < self.n:
                self.markers.append({"index": index_or_cond, "text": txt, "color": col, "position": pos})
        else:
            conds = _as_list(index_or_cond, self.n)
            for i, flag in enumerate(conds):
                if flag:
                    self.markers.append({"index": i, "text": txt, "color": col, "position": pos})

    def buy(self, index_or_cond, label="买"):
        if isinstance(index_or_cond, int) and not isinstance(index_or_cond, bool):
            if 0 <= index_or_cond < self.n:
                self._orders.append((index_or_cond, "buy", str(label or "买")[:10]))
        else:
            for i, flag in enumerate(_as_list(index_or_cond, self.n)):
                if flag:
                    self._orders.append((i, "buy", str(label or "买")[:10]))

    def sell(self, index_or_cond, label="卖"):
        if isinstance(index_or_cond, int) and not isinstance(index_or_cond, bool):
            if 0 <= index_or_cond < self.n:
                self._orders.append((index_or_cond, "sell", str(label or "卖")[:10]))
        else:
            for i, flag in enumerate(_as_list(index_or_cond, self.n)):
                if flag:
                    self._orders.append((i, "sell", str(label or "卖")[:10]))

    def run_backtest(self):
        if not self._orders:
            return None
        # Deduplicate orders per bar preserving earliest side
        by_bar = {}
        for idx, side, lbl in self._orders:
            by_bar.setdefault(idx, (side, lbl))

        equity = self.initial_capital
        peak = equity
        max_dd = 0.0
        pos_entry = None
        trades = []
        win_count = 0
        gross_win = gross_loss = 0.0
        auto_markers = []
        fee = 0.0005  # 0.05% single-side commission

        for i in range(self.n):
            price = float(self.bars[i]["close"])
            ts = int(self.bars[i]["timestamp"])
            order = by_bar.get(i)
            if order:
                side, lbl = order
                if side == "buy" and pos_entry is None:
                    pos_entry = {"index": i, "price": price, "ts": ts}
                    auto_markers.append({"index": i, "text": lbl or "买", "color": "#10d98e", "position": "below", "trade": True})
                elif side == "sell" and pos_entry is not None:
                    ret = (price / pos_entry["price"] - 1.0) - fee * 2
                    pnl_amt = equity * ret
                    equity += pnl_amt
                    # Use net P&L before rounding the trade for display.
                    if pnl_amt > 0:
                        win_count += 1
                        gross_win += pnl_amt
                    else:
                        gross_loss -= pnl_amt
                    trades.append({
                        "entryTime": pos_entry["ts"],
                        "exitTime": ts,
                        "entryPrice": round(pos_entry["price"], 6),
                        "exitPrice": round(price, 6),
                        "pnlPct": round(ret * 100.0, 2) or round(ret * 100.0, 6),
                        "pnlAmt": round(pnl_amt, 2),
                        "barsHeld": i - pos_entry["index"],
                    })
                    pos_entry = None
                    auto_markers.append({"index": i, "text": lbl or "卖", "color": "#f23645", "position": "above", "trade": True})
            cur_eq = equity * (price / pos_entry["price"]) if pos_entry is not None else equity
            if cur_eq > peak:
                peak = cur_eq
            dd = (peak - cur_eq) / peak * 100.0 if peak > 0 else 0.0
            if dd > max_dd:
                max_dd = dd

        # Add auto trade markers if script didn't already draw plotshape on same bar
        existing = {(m["index"], m["position"]) for m in self.markers}
        for am in auto_markers:
            if (am["index"], am["position"]) not in existing:
                self.markers.append(am)

        last_close = float(self.bars[-1]["close"]) if self.bars else 0.0
        final_eq = equity * (last_close / pos_entry["price"]) if (pos_entry and last_close > 0) else equity
        total_ret = (final_eq / self.initial_capital - 1.0) * 100.0 if self.initial_capital else 0.0
        pf = (gross_win / gross_loss) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)
        return {
            "totalReturnPct": round(total_ret, 2) or round(total_ret, 6),
            "winRatePct": round((win_count / len(trades) * 100.0) if trades else 0.0, 1),
            "profitFactor": round(pf, 2),
            "maxDrawdownPct": round(max_dd, 2),
            "tradeCount": len(trades),
            "winCount": win_count,
            "lossCount": len(trades) - win_count,
            "finalEquity": round(final_eq, 2),
            "openPosition": ({"entryPrice": round(pos_entry["price"], 6), "unrealizedPct": round((last_close / pos_entry["price"] - 1.0) * 100.0, 2)} if pos_entry else None),
            "trades": trades[-30:],
        }


def _resolve_color(col):
    if isinstance(col, str):
        s = col.strip()
        if s.startswith("#") and len(s) in (4, 7, 9):
            return s
        return PINE_COLORS.get(s.lower(), "#38bdf8")
    return "#38bdf8"


class _Namespace:
    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)


def _split_ternary(expr):
    """Convert top-level Pine ternary `c ? a : b` to `_iff(c, a, b)` safely respecting strings & parens."""
    depth = 0
    in_str = None
    q_pos = -1
    c_pos = -1
    q_depth = 0
    i = 0
    while i < len(expr):
        ch = expr[i]
        if in_str:
            if ch == "\\" and i + 1 < len(expr):
                i += 2
                continue
            if ch == in_str:
                in_str = None
        else:
            if ch in ('"', "'"):
                in_str = ch
            elif ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
            elif depth == 0:
                if ch == "?":
                    if q_pos < 0:
                        q_pos = i
                    else:
                        q_depth += 1
                elif ch == ":" and q_pos >= 0:
                    if q_depth == 0:
                        c_pos = i
                        break
                    q_depth -= 1
        i += 1
    if q_pos >= 0 and c_pos > q_pos:
        cond = _split_ternary(expr[:q_pos].strip())
        t_br = _split_ternary(expr[q_pos + 1: c_pos].strip())
        f_br = _split_ternary(expr[c_pos + 1:].strip())
        return f"_iff({cond}, {t_br}, {f_br})"
    return expr


def _transform_pine_expr(expr):
    s = _split_ternary(expr)
    # Pine booleans / na / reassignment
    s = re.sub(r"\btrue\b", "True", s)
    s = re.sub(r"\bfalse\b", "False", s)
    s = re.sub(r"\bna\b(?!\s*\()", "None", s)
    # Convert `and`/`or`/`not` on Series via AST rewrite
    try:
        tree = ast.parse(s, mode="eval")
    except SyntaxError:
        return s

    class _Rewriter(ast.NodeTransformer):
        def visit_BoolOp(self, node):
            self.generic_visit(node)
            fn = "_and" if isinstance(node.op, ast.And) else "_or"
            cur = node.values[0]
            for nxt in node.values[1:]:
                cur = ast.Call(func=ast.Name(id=fn, ctx=ast.Load()), args=[cur, nxt], keywords=[])
            return cur

        def visit_UnaryOp(self, node):
            self.generic_visit(node)
            if isinstance(node.op, ast.Not):
                return ast.Call(func=ast.Name(id="_not", ctx=ast.Load()), args=[node.operand], keywords=[])
            return node

        def visit_Compare(self, node):
            self.generic_visit(node)
            if len(node.ops) == 1 and isinstance(node.ops[0], (ast.Eq, ast.NotEq)):
                m = "eq" if isinstance(node.ops[0], ast.Eq) else "ne"
                return ast.Call(
                    func=ast.Name(id="_cmp_" + m, ctx=ast.Load()),
                    args=[node.left, node.comparators[0]],
                    keywords=[],
                )
            return node

    tree = _Rewriter().visit(tree)
    ast.fix_missing_locations(tree)
    return ast.unparse(tree)


def _strip_pine_comment(line):
    in_str = None
    i = 0
    while i < len(line):
        ch = line[i]
        if in_str:
            if ch == "\\" and i + 1 < len(line):
                i += 2
                continue
            if ch == in_str:
                in_str = None
        else:
            if ch in ('"', "'"):
                in_str = ch
            elif ch == "/" and i + 1 < len(line) and line[i + 1] == "/":
                return line[:i]
        i += 1
    return line


def run_pine(code, bars):
    ctx = StrategyContext(bars)
    ta = TALib(bars)
    n = len(bars)

    s_open = Series([b["open"] for b in bars])
    s_high = Series([b["high"] for b in bars])
    s_low = Series([b["low"] for b in bars])
    s_close = Series([b["close"] for b in bars])
    s_vol = Series([b["volume"] for b in bars])
    s_hl2 = (s_high + s_low) / 2.0
    s_hlc3 = (s_high + s_low + s_close) / 3.0
    s_ohlc4 = (s_open + s_high + s_low + s_close) / 4.0

    def _color_new(c, transp=0):
        return _resolve_color(c)

    color_ns = _Namespace(**PINE_COLORS, new=_color_new)
    location_ns = _Namespace(belowbar="below", abovebar="above", top="above", bottom="below")
    shape_ns = _Namespace(triangleup="▲", triangledown="▼", labelup="▲", labeldown="▼", circle="●", cross="✕", diamond="◆")
    plot_ns = _Namespace(style_line="line", style_histogram="bar", style_columns="bar", style_circles="line", style_stepline="line")

    def _input_fn(defval, title="", *a, **kw):
        return defval

    input_ns = _Namespace(int=_input_fn, float=_input_fn, bool=_input_fn, string=_input_fn, source=_input_fn)

    def _math_apply(fn):
        def _wrap(x, *rest):
            if isinstance(x, Series):
                return Series([None if v is None else fn(v, *rest) for v in x.values])
            return None if x is None else fn(x, *rest)
        return _wrap

    math_ns = _Namespace(
        abs=_math_apply(abs), sqrt=_math_apply(lambda v: math.sqrt(v) if v >= 0 else None),
        log=_math_apply(lambda v: math.log(v) if v > 0 else None), round=_math_apply(round),
        max=lambda a, b: _iff(Series(_as_list(a, n)) > Series(_as_list(b, n)), a, b, n) if (isinstance(a, Series) or isinstance(b, Series)) else max(a, b),
        min=lambda a, b: _iff(Series(_as_list(a, n)) < Series(_as_list(b, n)), a, b, n) if (isinstance(a, Series) or isinstance(b, Series)) else min(a, b),
        avg=lambda *xs: sum(xs) / len(xs),
    )

    active_when = [None]

    def _indicator(title="自定义指标", overlay=False, *a, **kw):
        ctx.title = str(title)
        ctx.overlay = bool(overlay)

    def _strategy_fn(title="自定义策略", overlay=False, initial_capital=100000.0, *a, **kw):
        ctx.title = str(title)
        ctx.overlay = bool(overlay)
        if _is_num(initial_capital) and initial_capital > 0:
            ctx.initial_capital = float(initial_capital)

    def _order_condition(when):
        return _and(active_when[0], when, n) if block_cond_stack else when

    def _strat_entry(id_="Long", direction="long", when=True, *a, **kw):
        if str(direction).lower() == "short":
            raise ValueError("暂不支持做空（strategy.short），仅支持多头开仓和平仓")
        if str(direction).lower() != "long":
            raise ValueError("开仓方向仅支持 strategy.long")
        ctx.buy(_order_condition(when), label="买")

    def _strat_close(id_="Long", when=True, *a, **kw):
        ctx.sell(_order_condition(when), label="平")

    def _strat_close_all(when=True, *a, **kw):
        ctx.sell(_order_condition(when), label="平")

    class _StrategyCallable:
        long = "long"
        short = "short"
        def __call__(self, *a, **kw): _strategy_fn(*a, **kw)
        def entry(self, *a, **kw): _strat_entry(*a, **kw)
        def close(self, *a, **kw): _strat_close(*a, **kw)
        def close_all(self, *a, **kw): _strat_close_all(*a, **kw)

    def _plot(series, title="", color="#38bdf8", linewidth=2, style="line", *a, **kw):
        ctx.plot(series, title=title, color=color, width=linewidth, style=style)

    def _hline(price, title="", color="#64748b", *a, **kw):
        ctx.hline(price, title=title, color=color)

    def _plotshape(cond, title="", style="●", location="below", color="#10d98e", text="", *a, **kw):
        ctx.marker(cond, text=text or style or "●", color=color, position=location)

    env = {
        "__builtins__": {"abs": abs, "min": min, "max": max, "round": round, "int": int, "float": float, "bool": bool, "len": len, "str": str, "range": range, "sum": sum},
        "open": s_open, "high": s_high, "low": s_low, "close": s_close, "volume": s_vol,
        "hl2": s_hl2, "hlc3": s_hlc3, "ohlc4": s_ohlc4,
        "bar_index": Series(list(range(n))),
        "ta": ta, "math": math_ns, "color": color_ns, "location": location_ns,
        "shape": shape_ns, "plot": _plot, "hline": _hline, "plotshape": _plotshape,
        "indicator": _indicator, "study": _indicator, "strategy": _StrategyCallable(),
        "input": input_ns, "nz": lambda s, rep=0.0: Series([rep if v is None else v for v in _as_list(s, n)]),
        "na": lambda s: Series([v is None for v in _as_list(s, n)]) if isinstance(s, Series) else (s is None),
        "_iff": lambda c, a, b: _iff(c, a, b, n),
        "_and": lambda a, b: _and(a, b, n),
        "_or": lambda a, b: _or(a, b, n),
        "_not": lambda a: _not(a, n),
        "_cmp_eq": lambda a, b: a.eq(b) if isinstance(a, Series) else (b.eq(a) if isinstance(b, Series) else a == b),
        "_cmp_ne": lambda a, b: a.ne(b) if isinstance(a, Series) else (b.ne(a) if isinstance(b, Series) else a != b),
    }

    lines = code.splitlines()
    block_cond_stack = []  # list of (indent, cond_series)
    for lineno, raw_line in enumerate(lines, 1):
        stripped_comment = _strip_pine_comment(raw_line).rstrip()
        if not stripped_comment.strip():
            continue
        indent = len(stripped_comment) - len(stripped_comment.lstrip(" \t"))
        stmt = stripped_comment.strip()
        while block_cond_stack and indent <= block_cond_stack[-1][0]:
            block_cond_stack.pop()
        active_when[0] = None
        if block_cond_stack:
            cur_c = block_cond_stack[0][1]
            for _, nxt_c in block_cond_stack[1:]:
                cur_c = _and(cur_c, nxt_c, n)
            active_when[0] = cur_c

        # Handle `if <cond>` block header
        m_if = re.match(r"^if\s+(.+)$", stmt)
        if m_if:
            cond_py = _transform_pine_expr(m_if.group(1).strip())
            try:
                cond_val = eval(cond_py, env)
            except Exception as exc:
                raise ValueError(f"第 {lineno} 行条件表达式错误：{exc}") from None
            block_cond_stack.append((indent, cond_val))
            continue

        # The vectorized runtime can mask orders, not stateful per-bar assignments.
        if block_cond_stack and not re.match(r"^strategy\.(entry|close|close_all)\s*\(", stmt):
            raise ValueError(f"第 {lineno} 行：if 块暂不支持条件赋值等操作，仅支持 strategy.entry、close 和 close_all")

        # Strip optional Pine type qualifiers `var `, `float `, `int `, `bool `
        stmt = re.sub(r"^(var\s+)?(float|int|bool|string|series\s+\w+)\s+(?=[A-Za-z_]\w*\s*=)", "", stmt)
        stmt = re.sub(r"^var\s+(?=[A-Za-z_]\w*\s*=)", "", stmt)
        # Reassignment `:=` -> `=`
        stmt = stmt.replace(":=", "=")
        # Multi-return destructuring `[a, b] = expr`
        m_destr = re.match(r"^\[([A-Za-z0-9_,\s]+)\]\s*=\s*(.+)$", stmt)
        if m_destr:
            lhs = m_destr.group(1)
            rhs = _transform_pine_expr(m_destr.group(2).strip())
            try:
                vals = eval(rhs, env)
                names = [x.strip() for x in lhs.split(",") if x.strip()]
                for nm, vl in zip(names, vals):
                    if nm != "_":
                        env[nm] = vl
            except Exception as exc:
                raise ValueError(f"第 {lineno} 行解构赋值错误：{exc}") from None
            continue

        # Simple assignment `name = expr` (not `==`, `!=`, `<=`, `>=`)
        m_assign = re.match(r"^([A-Za-z_]\w*)\s*=(?!=)\s*(.+)$", stmt)
        if m_assign:
            lhs = m_assign.group(1)
            rhs = _transform_pine_expr(m_assign.group(2).strip())
            try:
                env[lhs] = eval(rhs, env)
            except Exception as exc:
                raise ValueError(f"第 {lineno} 行赋值错误（{lhs}）：{exc}") from None
            continue

        # Expression / function call (`indicator(...)`, `plot(...)`, `strategy.entry(...)`, etc.)
        # Handle `plot.style_*` safely when `plot` is callable
        stmt_safe = stmt.replace("plot.style_", "plot_style_")
        env.setdefault("plot_style_line", "line")
        env.setdefault("plot_style_histogram", "bar")
        env.setdefault("plot_style_columns", "bar")
        py_expr = _transform_pine_expr(stmt_safe)
        try:
            eval(py_expr, env)
        except Exception as exc:
            raise ValueError(f"第 {lineno} 行执行失败：{exc}") from None

    return {
        "title": ctx.title,
        "overlay": ctx.overlay,
        "plots": ctx.plots,
        "hlines": ctx.hlines,
        "markers": ctx.markers,
        "segments": ctx.segments,
        "boxes": ctx.boxes,
        "backtest": ctx.run_backtest(),
    }


def run_python(code, bars):
    ctx = StrategyContext(bars)
    ta = TALib(bars)
    safe_builtins = {
        "abs": abs, "all": all, "any": any, "bool": bool, "dict": dict, "enumerate": enumerate,
        "float": float, "int": int, "len": len, "list": list, "max": max, "min": min,
        "range": range, "round": round, "set": set, "sorted": sorted, "str": str, "sum": sum,
        "tuple": tuple, "zip": zip, "None": None, "True": True, "False": False,
    }
    ns = {
        "__builtins__": safe_builtins,
        "math": math, "ta": ta, "ctx": ctx, "bars": bars,
        "open": [float(b["open"]) for b in bars],
        "high": [float(b["high"]) for b in bars],
        "low": [float(b["low"]) for b in bars],
        "close": [float(b["close"]) for b in bars],
        "volume": [float(b["volume"]) for b in bars],
    }
    try:
        compiled = compile(code, "<klync-strategy>", "exec")
        exec(compiled, ns)
        if callable(ns.get("run")):
            ns["run"](bars, ta, ctx)
    except SyntaxError as exc:
        raise ValueError(f"Python 语法错误（第 {exc.lineno or '?'} 行）：{exc.msg}") from None
    except Exception as exc:
        raise ValueError(f"Python 策略运行错误：{exc}") from None
    return {
        "title": ctx.title,
        "overlay": ctx.overlay,
        "plots": ctx.plots,
        "hlines": ctx.hlines,
        "markers": ctx.markers,
        "segments": ctx.segments,
        "boxes": ctx.boxes,
        "backtest": ctx.run_backtest(),
    }


def _read_scripts_store():
    try:
        data = json.loads(SCRIPTS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            return data["items"]
    except (OSError, ValueError):
        pass
    return []


def _write_scripts_store(items):
    CONFIG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = SCRIPTS_FILE.with_suffix(".json.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"items": items}, fh, ensure_ascii=False, indent=2)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    os.replace(tmp, SCRIPTS_FILE)


def list_scripts():
    saved = _read_scripts_store()
    by_id = {x["id"]: x for x in saved if isinstance(x, dict) and x.get("id")}
    merged = []
    for tpl in DEFAULT_TEMPLATES:
        saved_tpl = by_id.pop(tpl["id"], {})
        # Running a built-in used to save its source even without edits. Upgrade
        # only the exact original Bollinger code, preserving user edits and names.
        if tpl["id"] == "tpl_py_boll" and saved_tpl.get("lang") == "python":
            digest = hashlib.sha256(str(saved_tpl.get("code", "")).strip().encode()).hexdigest()
            if digest == "90a0bd9051cff5e2dc1d62eebc978722c03c0ab4c4123b69d75d5047a9f6e1cc":
                saved_tpl = {**saved_tpl, "code": tpl["code"]}
        merged.append({**tpl, **saved_tpl, "builtin": True})
    for item in saved:
        if isinstance(item, dict) and item.get("id") in by_id:
            merged.append({**item, "builtin": False})
    return {"items": merged}


def save_script(args):
    sid = str(args.get("id") or "").strip()
    if not sid or not re.fullmatch(r"[A-Za-z0-9_-]{2,48}", sid):
        raise ValueError("脚本 ID 格式无效")
    name = str(args.get("name") or "").strip()[:40]
    if not name:
        raise ValueError("请输入脚本名称")
    lang = "python" if args.get("lang") == "python" else "pine"
    code = str(args.get("code") or "")
    if len(code) > 40000:
        raise ValueError("脚本内容超出 40KB 限制")
    saved = [x for x in _read_scripts_store() if isinstance(x, dict) and x.get("id") != sid]
    saved.append({"id": sid, "name": name, "lang": lang, "code": code})
    _write_scripts_store(saved)
    return {"ok": True, **list_scripts()}


def delete_script(args):
    sid = str(args.get("id") or "").strip()
    builtin_ids = {t["id"] for t in DEFAULT_TEMPLATES}
    saved = [x for x in _read_scripts_store() if isinstance(x, dict) and x.get("id") != sid]
    _write_scripts_store(saved)
    return {"ok": True, "resetBuiltin": sid in builtin_ids, **list_scripts()}


def execute_script(args, load_bars_fn):
    lang = "python" if args.get("lang") == "python" else "pine"
    code = str(args.get("code") or "")
    if not code.strip():
        raise ValueError("脚本代码为空")
    source = str(args.get("source") or "")
    symbol = str(args.get("symbol") or "")
    period = str(args.get("period") or "1d")
    check_script_safety(lang, code)
    res = load_bars_fn(source, symbol, period, None, False)
    bars = res.get("bars") or []
    if len(bars) < 5:
        raise ValueError("当前标的 K 线数量不足，无法运行策略")
    out = _run_isolated(lang, code, bars)
    out["barTimestamps"] = [int(b["timestamp"]) for b in bars]
    out["barCount"] = len(bars)
    return out


# ---------------------------------------------------------------------------
# Script isolation
#
# Restricted builtins alone are not a sandbox: `().__class__.__base__
# .__subclasses__()` or generator frames reach the interpreter's globals.
# Scripts therefore run (1) after a static check that rejects private and
# introspection attributes, and (2) in a separate process under macOS
# sandbox-exec with no network, no file writes, no reads of the home folder,
# a CPU limit and a wall-clock timeout.
# ---------------------------------------------------------------------------

_BLOCKED_ATTR_PREFIXES = ("_", "gi_", "cr_", "ag_", "f_", "tb_", "co_")
_PINE_BLOCKED = re.compile(r"__|\.\s*(?:_|gi_|cr_|ag_|f_|tb_|co_)")
_SANDBOX_EXEC = "/usr/bin/sandbox-exec"
_CHILD_TIMEOUT = 20
_CHILD_CPU_SECONDS = 15


def check_script_safety(lang, code):
    if lang == "python":
        try:
            tree = ast.parse(code)
        except SyntaxError as exc:
            raise ValueError(f"Python 语法错误（第 {exc.lineno or '?'} 行）：{exc.msg}") from None
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                raise ValueError(f"策略脚本不允许 import（第 {node.lineno} 行），可直接使用 math、ta、ctx")
            if isinstance(node, ast.Attribute) and node.attr.startswith(_BLOCKED_ATTR_PREFIXES):
                raise ValueError(f"策略脚本不允许访问内部属性 .{node.attr}（第 {node.lineno} 行）")
            if isinstance(node, ast.Name) and node.id.startswith("__"):
                raise ValueError(f"策略脚本不允许使用名称 {node.id}（第 {node.lineno} 行）")
    else:
        for lineno, line in enumerate(code.splitlines(), 1):
            if _PINE_BLOCKED.search(_strip_pine_comment(line)):
                raise ValueError(f"Pine 脚本第 {lineno} 行包含不允许的内部属性访问")


def _sandbox_profile():
    engine_dir = str(Path(__file__).resolve().parent).replace('"', '')
    home = str(Path.home()).replace('"', '')
    return ("(version 1)(allow default)(deny network*)(deny file-write*)"
            '(allow file-write* (literal "/dev/null"))'
            f'(deny file-read* (subpath "{home}"))'
            f'(allow file-read* (subpath "{engine_dir}"))')


def _run_isolated(lang, code, bars):
    import subprocess
    import sys
    cmd = [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--run-isolated"]
    if os.path.exists(_SANDBOX_EXEC):
        cmd = [_SANDBOX_EXEC, "-p", _sandbox_profile()] + cmd
    payload = json.dumps({"lang": lang, "code": code, "bars": bars})
    try:
        proc = subprocess.run(cmd, input=payload, capture_output=True, text=True,
                              timeout=_CHILD_TIMEOUT, cwd="/", env={"PATH": "/usr/bin:/bin"})
    except subprocess.TimeoutExpired:
        raise ValueError(f"策略运行超时（{_CHILD_TIMEOUT} 秒），请检查是否有死循环") from None
    if proc.returncode in (-24, -9):  # SIGXCPU / SIGKILL from the CPU limit
        raise ValueError(f"策略超出 CPU 时间限制（{_CHILD_CPU_SECONDS} 秒），请检查是否有死循环")
    try:
        res = json.loads(proc.stdout or "")
    except ValueError:
        raise ValueError("策略运行失败：" + ((proc.stderr or "").strip()[-200:] or f"进程退出码 {proc.returncode}")) from None
    if not isinstance(res, dict):
        raise ValueError("策略运行失败：返回格式无效")
    if "error" in res:
        raise ValueError(str(res["error"]))
    return res["result"]


def _isolated_main():
    import sys
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (_CHILD_CPU_SECONDS, _CHILD_CPU_SECONDS))
    except (ImportError, ValueError, OSError):
        pass
    try:
        req = json.loads(sys.stdin.read())
        lang, code, bars = req["lang"], req["code"], req["bars"]
        check_script_safety(lang, code)
        out = run_python(code, bars) if lang == "python" else run_pine(code, bars)
        sys.stdout.write(json.dumps({"result": out}))
    except Exception as exc:
        sys.stdout.write(json.dumps({"error": str(exc) or type(exc).__name__}))


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["--run-isolated"]:
        _isolated_main()
