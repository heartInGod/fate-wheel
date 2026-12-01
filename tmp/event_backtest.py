"""回放 cache/calib/m5：估算盘中事件触发阈值的频率与信息量（研究用，不入库）。"""
import glob, json, os, statistics as st
from collections import defaultdict

ROOT = "/home/fox/projects/fate-wheel"
files = sorted(glob.glob(f"{ROOT}/cache/calib/m5/*.json"))
COOL = 6  # 同标的同方向冷却：6 根 5 分钟 K = 30 分钟


def load(p):
    rows = json.load(open(p))
    days = defaultdict(list)
    for r in rows:
        days[r["t"][:10]].append(r)
    return [(d, days[d]) for d in sorted(days) if len(days[d]) >= 40]


def daily(days):
    out = []
    for d, bars in days:
        out.append({"d": d, "h": max(b["h"] for b in bars), "l": min(b["l"] for b in bars), "c": bars[-1]["c"], "o": bars[0]["o"]})
    return out


# 参数网格
K_PX = [0.3, 0.4, 0.5, 0.6]          # 10 分钟价格变动 ≥ k × ATR20%
M_VOL = [2.5, 3.0, 4.0, 5.0]         # 单根 5 分钟量 ≥ m × 前 5 日同时刻均量（且该根涨跌 ≥ 0.2×ATR）

stats = {("px", k): [0, 0, []] for k in K_PX}
stats.update({("vol", m): [0, 0, []] for m in M_VOL})
stats[("combo", 0)] = [0, 0, []]
base_fwd = []
n_code_days = 0
on_slot = defaultdict(int)
for p in files:
    days = load(p)
    dl = daily(days)
    for i in range(25, len(days)):
        d, bars = days[i]
        prev = dl[i - 20:i]
        trs = [max(x["h"], prevc) - min(x["l"], prevc) for x, prevc in zip(prev[1:], [y["c"] for y in prev[:-1]])]
        pc = dl[i - 1]["c"]
        atr = st.mean(trs) / pc * 100
        if atr <= 0:
            continue
        n_code_days += 1
        same = defaultdict(list)
        for _, pb in days[i - 5:i]:
            for b in pb:
                same[b["t"][11:16]].append(b["v"])
        last = {}
        for j, b in enumerate(bars):
            if j < 2 or j + 6 >= len(bars):
                continue
            r10 = (b["c"] / bars[j - 2]["c"] - 1) * 100
            r5 = (b["c"] / bars[j - 1]["c"] - 1) * 100
            fwd = abs(bars[j + 6]["c"] / b["c"] - 1) * 100 / atr   # 之后 30 分钟绝对波动 / ATR
            base_fwd.append(fwd)
            avgv = st.mean(same[b["t"][11:16]]) if same[b["t"][11:16]] else None
            vr = b["v"] / avgv if avgv else 0
            hhmm = b["t"][11:16]
            for k in K_PX:
                if abs(r10) >= k * atr:
                    key = ("px", k)
                    if j - last.get(key, -99) >= COOL:
                        last[key] = j
                        s = stats[key]; s[0] += 1; s[2].append(fwd)
                        if hhmm[3:] in ("00", "15", "30", "45"):
                            s[1] += 1
            for m in M_VOL:
                if vr >= m and abs(r5) >= 0.2 * atr:
                    key = ("vol", m)
                    if j - last.get(key, -99) >= COOL:
                        last[key] = j
                        s = stats[key]; s[0] += 1; s[2].append(fwd)
            # 建议组合：价格 0.5×ATR，或 放量 4 倍且同向 0.25×ATR
            if abs(r10) >= 0.5 * atr or (vr >= 4 and abs(r5) >= 0.25 * atr):
                key = ("combo", 0)
                if j - last.get(key, -99) >= COOL:
                    last[key] = j
                    s = stats[key]; s[0] += 1; s[2].append(fwd)
                    on_slot[hhmm] += 1

print(f"标的 {len(files)} 只，标的·日 {n_code_days}；基线：任意时刻之后 30 分钟 |涨跌|/ATR 中位 {st.median(base_fwd):.2f}，P75 {sorted(base_fwd)[int(len(base_fwd)*.75)]:.2f}")
print("规则\t阈值\t次/标的·日\t30只组合每日约\t触发后30分钟|涨跌|/ATR 中位\tP75")
for (kind, v), (n, _, fw) in stats.items():
    if not fw:
        continue
    per = n / n_code_days
    print(f"{kind}\t{v}\t{per:.3f}\t{per*30:.1f}\t{st.median(fw):.2f}\t{sorted(fw)[int(len(fw)*.75)]:.2f}")
print("组合规则按时段分布（前 12）：", sorted(on_slot.items(), key=lambda x: -x[1])[:12])
