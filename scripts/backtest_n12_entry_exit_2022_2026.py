#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读评估(2026-11-27): 个股 N12 两种入场(弱金叉 / 强势延续) × 科创50 N12 门控 × 两种出场。
数据: 修好的 mb_daily(3038 只, 2022-01~2026-11-26), 指标缓存 15:09 刚用修好的数据重算。只打印。"""
import sys
import time
import warnings
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path("/Users/licheng/文档/TradingAgents-astock")
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))
warnings.filterwarnings("ignore")
import scan_weak_golden_cross as W  # noqa: E402

t0 = time.time()
p = W.build_panel()
p = p.sort_values(["code", "date"]).reset_index(drop=True)
g = p.groupby("code", sort=False)
p["pos_prev"] = g["pos"].shift(1)
p["frac_prev"] = g["frac"].shift(1)
p["close_next"] = g["close"].shift(-1)
p["ret1"] = p["close_next"] / p["close"] - 1            # 信号日收盘买 → 次日收盘卖
p["year"] = p["date"].dt.year
base = (p["vol"] > W.MIN_VOL) & (p["pct"] < W.LIMIT)     # 与 14:46 实盘扫描同一套预过滤
p["weak_live"] = base & (p["pos_prev"] == 0) & (p["pos"] == 1) & (p["score"] >= 0.60) & (p["score"] < 0.75)
p["weak_full"] = p["weak_live"] & (p["frac"] < 1 - 1e-9) & (p["ret20"] < 10) & (p["bias20"] < 5)
p["strong"] = base & (p["frac"] >= 1 - 1e-9) & (p["frac_prev"] < 1 - 1e-9) & (p["score"] > 0.75)

mkt = p[base].groupby("date")["ret1"].mean()
p["ex1"] = p["ret1"] - p["date"].map(mkt)
gate = pd.read_csv(ROOT / "results/vote_ratio_n12_588000.csv")
gate["date"] = pd.to_datetime(gate["date"])
gr = p["date"].map(gate.set_index("date")["long_ratio"])
GATES = [("无门控", pd.Series(True, index=p.index)), ("科创50簇值=1", gr >= 1 - 1e-9),
         ("科创50簇值>0.5", gr > 0.5 + 1e-9)]
START = pd.Timestamp("2022-06-01")
valid = (p["date"] >= START) & p["ret1"].notna()

print("样本: %s 行 / %d 只 / %s~%s | 信号日 2022-06 起" % (
    f"{len(p):,}", p["code"].nunique(), p["date"].min().date(), p["date"].max().date()))
day_gate = gr[p["date"] >= START].groupby(p["date"][p["date"] >= START]).first()
print("门控(科创50簇值): =1 的交易日 %d 天, >0.5 的 %d 天 / 共 %d 天" % (
    int((day_gate >= 1 - 1e-9).sum()), int((day_gate > 0.5 + 1e-9).sum()), len(day_gate)))


def yr_str(r, years, scale=100.0):
    r = pd.Series(np.asarray(r))
    return " ".join("%d:%+.2f%%(%d)" % (yy, x.mean() * scale, len(x)) for yy, x in r.groupby(np.asarray(years)))


def tstat(r):
    r = np.asarray(r, float)
    return r.mean() / (r.std(ddof=1) / np.sqrt(len(r))) if len(r) > 1 else float("nan")


def show(name, s):
    if len(s) == 0:
        print("%-34s 无信号" % name)
        return
    r = s["ret1"].to_numpy() * 100
    ex = s["ex1"].to_numpy() * 100
    print("%-34s %5d笔/%4d日 均%+.3f%% 中位%+.2f%% 胜%.0f%% 超额%+.3f%%(按日t=%+.1f) | 超额分年 %s" % (
        name, len(s), s["date"].nunique(), r.mean(), np.median(r), (r > 0).mean() * 100, ex.mean(),
        tstat(s.assign(e=ex).groupby("date")["e"].mean()), yr_str(ex, s["year"].to_numpy(), 1.0)))


print("\n===== A. 次日收盘卖: 相对'同日全部高波动未涨停股'次日均值的超额 =====")
for en in ("weak_live", "weak_full", "strong"):
    for gn, gm in GATES:
        show("%s | %s" % (en, gn), p[valid & p[en] & gm])

# ---------- 持有到死叉的逐笔计算工具 ----------
codes = p["code"].to_numpy()
frac_l = p["frac"].to_numpy().tolist()
close_l = p["close"].to_numpy().tolist()
dates = p["date"]
HM = 20
starts = np.r_[0, np.flatnonzero(codes[1:] != codes[:-1]) + 1]
row_end = np.repeat(np.r_[starts[1:], len(codes)], np.diff(np.r_[starts, len(codes)]))
row_end_l = row_end.tolist()


def rule_ret(i):
    """第 i 行(信号日收盘)买入, 持有到首次 frac<=0.5 的收盘(最长 20 根) → (收益, 持有根数)."""
    hi = row_end_l[i]
    j = None
    for k in range(1, HM + 1):
        if i + k >= hi:
            j = hi - 1
            break
        if frac_l[i + k] <= 0.5 + 1e-9:
            j = i + k
            break
    if j is None:
        j = i + HM
    if j <= i or not (close_l[j] > 0):
        return None, 0
    return close_l[j] / close_l[i] - 1, j - i


base_rows = defaultdict(list)
for i in np.flatnonzero(base.to_numpy()):
    base_rows[dates.iloc[i]].append(int(i))

wide = p.pivot(index="date", columns="code", values="close")
bm = p.assign(b=base.astype(float)).pivot(index="date", columns="code", values="b").notna().to_numpy()
w = wide.to_numpy()
bm = bm & np.isfinite(w)
bmean = np.full((len(w), HM + 1), np.nan)       # 同日买入股票池任意股、固定持有 k 天的均值
for k in range(1, HM + 1):
    f = np.full_like(w, np.nan)
    f[:-k] = w[k:] / w[:-k] - 1
    ok = bm & np.isfinite(f)
    bmean[:, k] = np.where(ok.sum(axis=1) > 0, np.where(ok, f, 0).sum(axis=1) / np.maximum(ok.sum(axis=1), 1), np.nan)
cal = {d: i for i, d in enumerate(wide.index)}


def same_exit_bench(d):
    """对照: 与信号同一天, 股票池里每一只都用同一条卖出规则(持有到死叉)的平均收益."""
    rs = [r for r, _k in (rule_ret(i) for i in base_rows.get(d, [])) if r is not None]
    return (float(np.mean(rs)), len(rs)) if rs else (np.nan, 0)


cache = {}
print("\n===== B. 持有到簇值<=0.5(=14:55 卖出推送), 最长 20 日 =====")
print("  对照① = 同日买入股票池任意股、固定持有同样天数;  对照② = 同日买入股票池任意股、同样持有到死叉")
for en in ("weak_live", "weak_full", "strong"):
    for gn, gm in GATES:
        idx = np.flatnonzero((p[en] & gm & valid).to_numpy())
        rows = []
        for i in idx:
            r, k = rule_ret(int(i))
            if r is None:
                continue
            d = dates.iloc[i]
            if d not in cache:
                cache[d] = same_exit_bench(d)
            rows.append((r, k, bmean[cal[d], k], cache[d][0], p["year"].iloc[i], d))
        t = pd.DataFrame(rows, columns=["ret", "k", "b1", "b2", "year", "date"]).dropna()
        if t.empty:
            print("%-34s 无信号" % ("%s | %s" % (en, gn)))
            continue
        e1 = t["ret"] - t["b1"]
        e2 = t["ret"] - t["b2"]
        d1 = e1.groupby(t["date"]).mean()
        d2 = e2.groupby(t["date"]).mean()
        print("%-34s %4d笔/%3d日 均%+.2f%% 中位%+.2f%% 胜%.0f%% 持有%.1f日" % (
            "%s | %s" % (en, gn), len(t), t["date"].nunique(), t["ret"].mean() * 100,
            t["ret"].median() * 100, (t["ret"] > 0).mean() * 100, t["k"].mean()))
        print("      对①固定持有: 基准%+.2f%% 超额%+.2f%% 中位超额%+.2f%% 按信号日聚类 t=%+.1f (%d日) | 分年 %s" % (
            t["b1"].mean() * 100, e1.mean() * 100, e1.median() * 100, tstat(d1), len(d1),
            yr_str(e1, t["year"].to_numpy())))
        print("      对②同样持有到死叉: 基准%+.2f%% 超额%+.2f%% 中位超额%+.2f%% 按信号日聚类 t=%+.1f | 分年 %s" % (
            t["b2"].mean() * 100, e2.mean() * 100, e2.median() * 100, tstat(d2), yr_str(e2, t["year"].to_numpy())))

print("\n===== C. 强势延续的簇分门槛敏感性(次日卖, 无门控) =====")
for lo in (0.60, 0.65, 0.70, 0.75, 0.80):
    m = base & (p["frac"] >= 1 - 1e-9) & (p["frac_prev"] < 1 - 1e-9) & (p["score"] > lo)
    show("strong score > %.2f" % lo, p[valid & m])

print("\n===== D. 股票池基准(对照用) =====")
d20 = pd.Series(bmean[1:-HM, HM], index=wide.index[1:-HM])
d20 = d20[d20.index >= START]
print("股票池等权、任意日买入固定持有 20 日: 均值 %+.2f%% | 分年 %s" % (
    d20.mean() * 100, yr_str(d20.to_numpy(), d20.index.year.to_numpy())))
alld = [same_exit_bench(d) for d in wide.index[(wide.index >= START)]]
r2 = pd.Series([x[0] for x in alld], index=wide.index[(wide.index >= START)]).dropna()
print("股票池等权、任意日买入持有到死叉: 均值 %+.2f%% | 分年 %s" % (
    r2.mean() * 100, yr_str(r2.to_numpy(), r2.index.year.to_numpy())))
print("完成 %s, 耗时 %.0fs" % (pd.Timestamp.now().strftime("%H:%M:%S"), time.time() - t0))
