#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""个股 N12(弱金叉 / 强势延续, 科创50簇值=1 门控) 收益曲线 + "空仓是否错失"核查(2026-11-27)。

口径: 信号日收盘买入, 持有到首次簇值<=0.5 的收盘卖出(最长 20 日); 实盘扫描同一套条件(年化波动>60%、
当日涨幅<9.5%; 弱金叉要求 frac<1 / ret20<10 / bias20<5, 簇分 0.60-0.75; 强势延续要求满票切换且簇分>0.75)。
组合模拟: 最多同时持 K 只, 每只建仓 = min(总资产/K, 可用现金/当日信号数)(同日信号平分, 不按顺序抢仓位),
仓位已满或资金不足则放弃该日信号; 空仓资金收益 0; 不扣成本。
输出: results/n12_stock_equity_curve.png / .json。只读 mb_daily(经 wgc_panel.pkl 指标缓存)。"""
import json
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path("/Users/licheng/文档/TradingAgents-astock")
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))
warnings.filterwarnings("ignore")
import scan_weak_golden_cross as W  # noqa: E402

HM = 20
START = pd.Timestamp("2022-06-01")
SLOTS = (3, 5, 10)
OUT_PNG = ROOT / "results/n12_stock_equity_curve.png"
OUT_JSON = ROOT / "results/n12_stock_equity_curve.json"

p = W.build_panel().sort_values(["code", "date"]).reset_index(drop=True)
g = p.groupby("code", sort=False)
p["pos_prev"] = g["pos"].shift(1)
p["frac_prev"] = g["frac"].shift(1)
base = (p["vol"] > W.MIN_VOL) & (p["pct"] < W.LIMIT)
p["weak"] = (base & (p["pos_prev"] == 0) & (p["pos"] == 1) & (p["score"] >= W.SC_LO) & (p["score"] < W.SC_HI)
             & (p["frac"] < 1 - 1e-9) & (p["ret20"] < W.RET20_MAX) & (p["bias20"] < W.BIAS20_MAX))
p["strong"] = base & (p["frac"] >= 1 - 1e-9) & (p["frac_prev"] < 1 - 1e-9) & (p["score"] > W.SC_STRONG)
gate = pd.read_csv(ROOT / "results/vote_ratio_n12_588000.csv")
gate["date"] = pd.to_datetime(gate["date"])
gr = p["date"].map(gate.set_index("date")["long_ratio"])
gated = gr >= 1 - 1e-9
p["weak_lo50"] = (base & (p["pos_prev"] == 0) & (p["pos"] == 1) & (p["score"] >= 0.50) & (p["score"] < W.SC_HI)
                  & (p["frac"] < 1 - 1e-9) & (p["ret20"] < W.RET20_MAX) & (p["bias20"] < W.BIAS20_MAX))

codes = p["code"].to_numpy()
frac_l = p["frac"].to_numpy().tolist()
close_l = p["close"].to_numpy().tolist()
dates = p["date"]
starts = np.r_[0, np.flatnonzero(codes[1:] != codes[:-1]) + 1]
row_end = np.repeat(np.r_[starts[1:], len(codes)], np.diff(np.r_[starts, len(codes)])).tolist()


def rule(i):
    """第 i 行收盘买, 持有到首次 frac<=0.5 的收盘(最长 20 根) → (卖出行, 持有根数)。"""
    hi = row_end[i]
    for k in range(1, HM + 1):
        if i + k >= hi:
            return hi - 1, hi - 1 - i
        if frac_l[i + k] <= 0.5 + 1e-9:
            return i + k, k
    return i + HM, HM


base_rows = {}
for i in np.flatnonzero(base.to_numpy()):
    base_rows.setdefault(dates.iloc[i], []).append(int(i))


def pool_rule_mean(d):
    """同日买入股票池任意股、同一条卖出规则的平均收益( truncated 于数据末尾)。"""
    rs = []
    for i in base_rows.get(d, []):
        j, _ = rule(i)
        if j > i and close_l[i] > 0:
            rs.append(close_l[j] / close_l[i] - 1)
    return float(np.mean(rs)) if rs else np.nan


def trade_table(mask):
    idx = np.flatnonzero((mask & (p["date"] >= START) & gated).to_numpy())
    rows = []
    for i in idx:
        j, k = rule(int(i))
        rows.append((dates.iloc[i], dates.iloc[j], codes[i], close_l[i], close_l[j], close_l[j] / close_l[i] - 1, k))
    return pd.DataFrame(rows, columns=["entry", "exit", "code", "buy", "sell", "ret", "hold"])


tw, ts = trade_table(p["weak"]), trade_table(p["strong"])

# ---------- 组合模拟 ----------
wide = p.pivot(index="date", columns="code", values="close").ffill()
bmask = p.assign(b=base.astype(float)).pivot(index="date", columns="code", values="b").notna()
bmask = bmask & np.isfinite(wide.to_numpy())
cal = {d: i for i, d in enumerate(wide.index)}
dseq = wide.index


def simulate(t, k_max):
    cash, held, skipped, curve = 1.0, [], 0, np.full(len(dseq), np.nan)
    by_entry, by_exit = {}, {}
    for r in t.itertuples(index=False):
        by_entry.setdefault(r.entry, []).append(r)
        by_exit.setdefault(r.exit, []).append(r)
    for d in dseq:
        if d < START:
            continue
        px = wide.loc[d]
        for r in by_exit.get(d, []):
            pos = next((h for h in held if h[0] is r), None)
            if pos is not None:
                cash += pos[2] * px[r.code]
                held.remove(pos)
        eq = cash + sum(h[2] * px[h[0].code] for h in held)
        rows = by_entry.get(d, [])
        if rows:
            eq = cash + sum(h[2] * px[h[0].code] for h in held)
            if len(held) >= k_max:
                skipped += len(rows)
                continue
            per = min(eq / k_max, cash / len(rows))      # 同日多个信号平分可用现金, 不按代码顺序抢仓位
            if per < 0.25 * eq / k_max:
                skipped += len(rows)
                continue
            for r in rows:
                cash -= per
                held.append((r, per, per / r.buy))
        curve[cal[d]] = cash + sum(h[2] * px[h[0].code] for h in held)
    return pd.Series(curve, index=dseq).dropna(), skipped


def stats(curve):
    yearly = {int(y): float(c.iloc[-1] / c.iloc[0] - 1) for y, c in curve.groupby(curve.index.year)}
    dd = float((curve / curve.cummax() - 1).min())
    yrs = (curve.index[-1] - curve.index[0]).days / 365.25
    return {"total": float(curve.iloc[-1] - 1), "cagr": float(curve.iloc[-1] ** (1 / yrs) - 1), "mdd": dd,
            "yearly": yearly, "end": str(curve.index[-1].date())}


# 基准: 股票池(高波动未涨停)等权日收益 → 指数; 以及"仅在前一日科创50簇值=1 时持有"的择时指数
ret = wide.pct_change()
pool_ret = ret.where(bmask).mean(axis=1)
gate_by_day = gr.groupby(p["date"]).first().reindex(dseq).ffill()
gate_prev = gate_by_day.shift(1).fillna(0)
exposed = (gate_prev >= 1 - 1e-9).astype(float)
pool_curve = (1 + pool_ret.fillna(0)).cumprod()
pool_gate_curve = (1 + pool_ret.fillna(0) * exposed).cumprod()

curves = {}
for name, t in (("weak", tw), ("strong", ts), ("both", pd.concat([tw, ts]).sort_values("entry"))):
    for k in SLOTS:
        c, sk = simulate(t, k)
        curves["%s_K%d" % (name, k)] = (c, sk)
for nm, c in (("pool", pool_curve[pool_curve.index >= START]), ("pool_gate", pool_gate_curve[pool_gate_curve.index >= START])):
    curves[nm] = (c / c.iloc[0], 0)

print("信号: 弱金叉 %d 笔, 强势延续 %d 笔; 区间 %s~%s" % (len(tw), len(ts), dseq[cal[START]].date(), dseq[-1].date()))
res = {}
for nm, (c, sk) in curves.items():
    s = stats(c)
    res[nm] = dict(s, skipped=sk)
    print("%-12s 总收益 %+8.1f%% 年化 %+6.1f%% 最大回撤 %6.1f%% 放弃 %d | 逐年 %s" % (
        nm, s["total"] * 100, s["cagr"] * 100, s["mdd"] * 100, sk,
        " ".join("%d:%+.0f%%" % (y, v * 100) for y, v in s["yearly"].items())))

# ---------- 画图 ----------
import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

plt.rcParams["font.sans-serif"] = ["PingFang SC", "Heiti SC", "STHeiti", "Arial Unicode MS", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False
fig, (ax, ax2) = plt.subplots(2, 1, figsize=(13, 9), sharex=True, gridspec_kw={"height_ratios": [3, 1]})
ax.axvspan(pd.Timestamp("2024-02-21"), pd.Timestamp("2024-03-01"), color="orange", alpha=0.18)
ax.text(pd.Timestamp("2024-03-20"), 3.9, "橙色区 2024-02-21~03-01: 利润主要来源", fontsize=9, color="#a06000")
for nm, lab, col in (("weak_K5", "弱金叉(最多持5只)", "#d62728"), ("strong_K5", "强势延续(最多持5只)", "#1f77b4"),
                     ("both_K5", "两者合计(最多持5只)", "#2ca02c"), ("pool", "对照: 高波动股票池等权", "#7f7f7f"),
                     ("pool_gate", "对照: 股票池, 仅在科创50簇值=1时持有", "#9467bd")):
    c = curves[nm][0]
    ax.plot(c.index, c.to_numpy(), label="%s  期末 %.2f 倍" % (lab, c.iloc[-1]), color=col, lw=1.8 if nm != "pool" else 1.1)
ax.set_yscale("log")
ax.set_yticks([0.5, 0.75, 1, 1.5, 2, 3, 4])
ax.set_ylim(0.4, 4.5)
ax.get_yaxis().set_major_formatter(matplotlib.ticker.ScalarFormatter())
ax.get_yaxis().set_minor_formatter(matplotlib.ticker.NullFormatter())
ax.axhline(1, color="#999", lw=0.8, ls="--")
ax.set_title("个股 N12 信号收益曲线 (信号日收盘买, 持有到簇值<=0.5 卖, 最长20日; 科创50簇值=1 门控; 2022-06~%s; 未扣成本)" % dseq[-1].date(),
             fontsize=12)
ax.set_ylabel("净值(对数轴)")
ax.grid(alpha=0.3)
ax.legend(loc="upper left", fontsize=9)
for nm, col in (("weak_K5", "#d62728"), ("strong_K5", "#1f77b4"), ("both_K5", "#2ca02c")):
    c = curves[nm][0]
    dd = c / c.cummax() - 1
    ax2.plot(dd.index, dd.to_numpy() * 100, color=col, lw=1.0)
ax2.set_ylabel("回撤 %")
ax2.grid(alpha=0.3)
fig.tight_layout()
fig.savefig(OUT_PNG, dpi=130)
print("图已保存: %s" % OUT_PNG)

# ---------- 空仓是否错失 ----------
print("\n===== 空仓核查: 科创50簇值=1 的交易日, 按当天有无信号分组, 股票池随机买一只按同一卖出规则的收益 =====")
gd = pd.Series({d: pool_rule_mean(d) for d in dseq if d >= START and gate_by_day.get(d, 0) >= 1 - 1e-9})
sig_days = set(tw["entry"]) | set(ts["entry"])
grp = np.array(["有信号" if d in sig_days else "无信号" for d in gd.index])
gap_stats = {}
for k in ("有信号", "无信号"):
    v = gd[grp == k].dropna()
    gap_stats[k] = {"days": int(len(v)), "mean": float(v.mean()), "median": float(v.median()), "up": float((v > 0).mean())}
    print("%s: %d 天, 股票池同规则均值 %+.2f%% 中位 %+.2f%% 上涨天占 %.0f%%" % (k, len(v), v.mean() * 100, v.median() * 100, (v > 0).mean() * 100))

print("\n===== 2026-11-02 以来: 错过了什么 =====")
since = pool_curve[pool_curve.index >= "2026-10-30"]
marks = [d for d in ("2026-10-30", "2026-11-04", "2026-11-12", "2026-11-20", "2026-11-26") if pd.Timestamp(d) in since.index]
line = "股票池等权净值: " + " → ".join("%s %.3f" % (d[5:], since.loc[d]) for d in marks)
print(line)
print("11-02~11-12 股票池 %+.1f%% | 11-13~11-26 股票池 %+.1f%%" % (
    (since.loc["2026-11-12"] / since.loc["2026-10-30"] - 1) * 100, (since.loc["2026-11-26"] / since.loc["2026-11-12"] - 1) * 100))
win = (p["date"] >= "2026-11-02")
cross_all = win & base & (p["pos_prev"] == 0) & (p["pos"] == 1)


def desc(name, m):
    idx = np.flatnonzero(m.to_numpy())
    rs = np.array([(close_l[rule(int(i))[0]] / close_l[i] - 1) for i in idx]) * 100 if len(idx) else np.array([])
    if not len(rs):
        print("%-40s 0 笔" % name)
        return
    print("%-40s %4d 笔 均 %+.2f%% 中位 %+.2f%% 胜 %.0f%%" % (name, len(rs), rs.mean(), np.median(rs), (rs > 0).mean() * 100))


desc("期间全部金叉(pos 0->1), 不看簇分", cross_all)
desc("期间簇分 0.50-0.60 的金叉(被 0.60 门槛挡掉)", cross_all & (p["score"] >= 0.50) & (p["score"] < 0.60) & (p["frac"] < 1 - 1e-9))
desc("期间股票池全部(每天每只都买)", win & base)
print("(以上按'持有到死叉'计, 11-26 仍未死叉的按末根收盘截断)")

print("\n===== 弱金叉簇分下限敏感性(全样本, 簇值=1, 同一卖出规则) =====")
thr = {}
for lo in (0.50, 0.55, 0.60):
    m = (base & (p["pos_prev"] == 0) & (p["pos"] == 1) & (p["score"] >= lo) & (p["score"] < W.SC_HI)
         & (p["frac"] < 1 - 1e-9) & (p["ret20"] < W.RET20_MAX) & (p["bias20"] < W.BIAS20_MAX))
    t = trade_table(m)
    r = t["ret"].to_numpy() * 100
    bench = np.array([pool_rule_mean(d) for d in t["entry"]]) * 100
    ex_all = pd.Series(r - bench, index=t["entry"]).dropna()
    ex = ex_all.groupby(level=0).mean()
    yr = " ".join("%d:%+.2f%%(%d日)" % (y, x.mean(), x.index.nunique()) for y, x in ex_all.groupby(ex_all.index.year))
    thr["%.2f" % lo] = {"n": int(len(t)), "mean": float(r.mean()), "median": float(np.median(r)), "excess": float(ex_all.mean())}
    print("下限 %.2f: %d 笔/%d 日 均 %+.2f%% 中位 %+.2f%% 胜 %.0f%% | 对同日股票池同规则超额 %+.2f%% (按日 t=%+.1f) | 超额分年 %s" % (
        lo, len(t), t["entry"].nunique(), r.mean(), np.median(r), (r > 0).mean() * 100, ex_all.mean(),
        ex.mean() / (ex.std(ddof=1) / np.sqrt(len(ex))), yr))

with open(OUT_JSON, "w") as f:
    json.dump({"asof": str(dseq[-1].date()), "start": str(START.date()), "signals": {"weak": len(tw), "strong": len(ts)},
               "curves": res, "gap": gap_stats, "weak_score_floor": thr}, f, ensure_ascii=False, indent=1)
print("已落盘: %s" % OUT_JSON)
