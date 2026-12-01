#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""在 588000(科创50ETF) 的【分钟级 K 线】上直接算 N12 TRIX 簇 → 门控交易 589020(科创半导体设备ETF鹏华)。

周期: 5 / 15 / 30 / 60 / 120 分钟(120 = 60 分钟两根合一, 即每天 11:30、15:00 两根 2 小时线)。
簇值: 与日线同一套 COMB_N12 = TRIX(10/12/14 × 9/12) 六票, 只是 K 线周期不同; 预热 100 根 bar 后才出信号。
数据: 新浪分钟线(ak.stock_zh_a_minute) × 东财/腾讯前复权日线做复权对齐(589020 在 2026-08-11 有份额拆分)。
成交: 信号 bar 收盘价成交(与日线回测同口径), 另给"下一根 bar 收盘才成交"的保守口径; 成本 0.05%/边。
对照: 同一区间用日线簇值门控(推送用的 vote_ratio_n12_588000.csv)、589020 买入持有。"""
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
warnings.filterwarnings("ignore")
import akshare as ak  # noqa: E402
import backtest_588000_n12 as B  # noqa: E402
import backtest_kc50_gate_589020 as G  # noqa: E402

SIGNAL, TARGET = "588000", "589020"
WARMUP = 100
END = pd.Timestamp("2026-11-27 15:00:00")
SLIP = G.SLIP
PAIRS_120 = {"10:30", "11:30", "14:00", "15:00"}


def minute(code: str, period: str) -> pd.Series:
    d = ak.stock_zh_a_minute(symbol="sh" + code, period=period, adjust="qfq")
    s = pd.Series(d["close"].to_numpy(float), index=pd.to_datetime(d["day"]))
    return s[~s.index.duplicated()].sort_index()


def adjust(s: pd.Series, daily_qfq: pd.Series) -> pd.Series:
    """用前复权日线收盘把分钟收盘复权: 每日 15:00 收盘应等于当日日线收盘, 差值即复权因子。"""
    last = s.groupby(s.index.normalize()).last()
    f = (daily_qfq.reindex(last.index) / last).dropna()
    f = f[np.isfinite(f) & (f > 0)]
    ratio = pd.Series(s.index.normalize(), index=s.index).map(f).astype(float)
    bad = int((ratio - 1).abs().gt(1e-6).sum())
    out = (s * ratio).dropna()
    print("  %s %s 根, 其中按复权因子调整 %d 根(因子范围 %.3f~%.3f)" % (
        s.name or "", len(out), bad, ratio.min() if bad else 1.0, ratio.max() if bad else 1.0))
    out.name = s.name
    return out


def to_120(s60: pd.Series) -> pd.Series:
    """60 分钟线 → 2 小时线: 11:30、15:00 收盘。"""
    return s60[s60.index.strftime("%H:%M").isin(["11:30", "15:00"])]


def simulate(frac: pd.Series, px: pd.Series, rule: str, lag: int):
    """frac: 信号 bar 收盘时的簇值; px: 标的在各 bar 的收盘价(对齐到信号 bar, 缺的用下一根)。"""
    p = px.reindex(frac.index).ffill()
    sig = (frac >= 1 - 1e-9).astype(int) if rule == "=1" else (frac > 0.5 + 1e-9).astype(int)
    if lag:
        sig = sig.shift(lag).fillna(0).astype(int)
    cash, units, prev, sw, curve, inpos = 1.0, 0.0, 0, 0, [], []
    for ts in p.index:
        tgt, x = int(sig.loc[ts]), float(p.loc[ts])
        if not np.isfinite(x) or x <= 0:
            curve.append(np.nan)
            inpos.append(np.nan)
            continue
        if tgt != prev:
            cash, units = (0.0, cash * (1 - SLIP) / x) if tgt else (units * x * (1 - SLIP), 0.0)
            sw += 1
            prev = tgt
        curve.append(cash if cash else units * x)
        inpos.append(prev)
    c = pd.Series(curve, index=p.index).dropna()
    return c, sw, float(np.nanmean(inpos))


def stats(c: pd.Series):
    yrs = (c.index[-1] - c.index[0]).days / 365.25
    return {"total": c.iloc[-1] - 1, "cagr": c.iloc[-1] ** (1 / yrs) - 1 if yrs > 0 else np.nan,
            "mdd": (c / c.cummax() - 1).min()}


def daily_ref(rule: str, start: pd.Timestamp, tgt: pd.Series, gate_frac: pd.Series):
    pos = (gate_frac >= 1 - 1e-9).astype(int) if rule == "=1" else (gate_frac > 0.5 + 1e-9).astype(int)
    px = tgt[tgt.index >= start]
    c, _ = G.run(pos, px, 0)
    return c


def main():
    daily_q = {c: G.load_completed(c) for c in (SIGNAL, TARGET)}
    gate = pd.read_csv(G.VOTE_CSV)
    gate["date"] = pd.to_datetime(gate["date"])
    gate_frac = gate.set_index("date")["long_ratio"]
    print("前复权日线: %s %s~%s, %s %s~%s; 截止 %s(不含当日未收盘 bar)" % (
        SIGNAL, daily_q[SIGNAL].index[0].date(), daily_q[SIGNAL].index[-1].date(),
        TARGET, daily_q[TARGET].index[0].date(), daily_q[TARGET].index[-1].date(), END.date()))
    base = {p: {c: minute(c, p) for c in (SIGNAL, TARGET)} for p in ("60", "30", "15", "5")}
    for p in base:                                   # 分钟 → 周期
        for c in base[p]:
            base[p][c] = adjust(base[p][c][base[p][c].index <= END], daily_q[c])
            base[p][c].name = "%s %s分钟" % (c, p)
    series = {"120分钟": (to_120(base["60"][SIGNAL]), to_120(base["60"][TARGET]))}
    for p, name in (("60", "60分钟"), ("30", "30分钟"), ("15", "15分钟"), ("5", "5分钟")):
        series[name] = (base[p][SIGNAL], base[p][TARGET])
    print("\n口径: 信号 bar 收盘价成交(成本 0.05%%/边), 预热 %d 根 bar; 括号内 = 下一根 bar 收盘才成交" % WARMUP)
    for rule in ("=1", ">0.5"):
        print("\n================ 门控口径: 簇值 %s 持有, 否则空仓 ================" % rule)
        print("%-8s %-22s | %-30s | %-30s | %s" % ("周期", "区间(信号起始~11-27)", "该周期K线上算簇值", "同区间 日线簇值门控", "买入持有"))
        for name, (sig_px, tgt_px) in series.items():
            frac = pd.Series(B.vote_from(sig_px.to_numpy(), B.COMB_N12, 0.5)[1], index=sig_px.index)
            frac = frac.iloc[WARMUP:]
            frac = frac[frac.index >= daily_q[TARGET].index[0]]
            if frac.empty:
                print("%-8s 预热后无数据" % name)
                continue
            start = frac.index[0]
            res = []
            for lag in (0, 1):
                c, sw, tm = simulate(frac, tgt_px, rule, lag)
                s = stats(c)
                res.append("%+6.1f%% 回撤%5.1f%% 切换%3d 持仓%2.0f%%" % (s["total"] * 100, s["mdd"] * 100, sw, tm * 100))
            d = stats(daily_ref(rule, start.normalize(), daily_q[TARGET], gate_frac))
            bh = daily_q[TARGET][daily_q[TARGET].index >= start.normalize()]
            print("%-8s %s~%s(%4d根) | %s | 总%+6.1f%% 回撤%5.1f%%        | %+.1f%%" % (
                name, start.strftime("%y-%m-%d"), END.strftime("%y-%m-%d"), len(frac), res[0],
                d["total"] * 100, d["mdd"] * 100, (bh.iloc[-1] / bh.iloc[0] - 1) * 100))
            print("%-8s %-31s (下一根 bar 成交: %s)" % ("", "", res[1]))
    # 细分区间: 看结论是否稳定
    print("\n================ 60 / 120 分钟分区间(簇值=1, 信号 bar 收盘成交) ================")
    cuts = [("2025-09-04", "2026-03-31"), ("2026-04-01", "2026-07-31"), ("2026-08-01", "2026-11-27")]
    for name in ("120分钟", "60分钟"):
        sig_px, tgt_px = series[name]
        frac = pd.Series(B.vote_from(sig_px.to_numpy(), B.COMB_N12, 0.5)[1], index=sig_px.index).iloc[WARMUP:]
        c, _, _ = simulate(frac, tgt_px, "=1", 0)
        cd = daily_ref("=1", frac.index[0].normalize(), daily_q[TARGET], gate_frac)
        print("%-8s" % name, end="")
        for a, b in cuts:
            seg = lambda x: x[(x.index >= a) & (x.index <= b)]  # noqa: E731
            cs, ds, bs = seg(c), seg(cd), seg(daily_q[TARGET])
            print(" | %s~%s 周期线%+6.1f%% 日线%+6.1f%% 持有%+6.1f%%" % (a[2:], b[2:], (cs.iloc[-1] / cs.iloc[0] - 1) * 100, (ds.iloc[-1] / ds.iloc[0] - 1) * 100,
                                                                (bs.iloc[-1] / bs.iloc[0] - 1) * 100), end="")
        print()
    print("\n================ 15 / 5 分钟分区间(簇值=1, 信号 bar 收盘成交) ================")
    for name, cuts2 in (("15分钟", [("2026-06-10", "2026-08-14"), ("2026-08-15", "2026-09-30"), ("2026-10-01", "2026-11-27")]),
                        ("5分钟", [("2026-09-30", "2026-10-30"), ("2026-10-31", "2026-11-27")])):
        sig_px, tgt_px = series[name]
        frac = pd.Series(B.vote_from(sig_px.to_numpy(), B.COMB_N12, 0.5)[1], index=sig_px.index).iloc[WARMUP:]
        c, _, _ = simulate(frac, tgt_px, "=1", 0)
        cd = daily_ref("=1", frac.index[0].normalize(), daily_q[TARGET], gate_frac)
        print("%-8s" % name, end="")
        for a, b in cuts2:
            seg = lambda x: x[(x.index >= a) & (x.index <= pd.Timestamp(b) + pd.Timedelta(hours=16))]  # noqa: E731
            cs, ds, bs = seg(c), seg(cd), seg(daily_q[TARGET])
            print(" | %s~%s 周期线%+6.1f%% 日线%+6.1f%% 持有%+6.1f%%" % (a[5:], b[5:], (cs.iloc[-1] / cs.iloc[0] - 1) * 100, (ds.iloc[-1] / ds.iloc[0] - 1) * 100,
                                                                (bs.iloc[-1] / bs.iloc[0] - 1) * 100), end="")
        print()


if __name__ == "__main__":
    main()
