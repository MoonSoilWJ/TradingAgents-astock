#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""科创50 N12 簇值门控 → 交易 科创半导体设备ETF鹏华(589020) 回测(2026-11-30)。

门控: 588000 的 6 组 TRIX(10/12/14 × 9/12) 投票看多占比 frac(results/vote_ratio_n12_588000.csv, 与每日推送同一份):
  "=1"  → frac==1 才持有, 否则空仓(现金);  ">0.5" → frac>0.5 持有(即仓位指标 pos)。
成交: 信号日收盘价(lag=0, 与 backtest_588000_n12.sim 同口径) 或 次日收盘价(lag=1, 保守); 成本 0.05%/边。
对照: 买入持有、589020 自身 N12 门控、588000 自身门控。默认只用已完成的日线(剔除当日未收盘 bar)。"""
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

VOTE_CSV = ROOT / "results/vote_ratio_n12_588000.csv"
TARGET = "589020"
SLIP = 0.0005


def _tx_qfq(code: str, n: int = 1500) -> pd.Series:
    """腾讯前复权日线(589020 在 2026-08-11 有份额拆分, 不复权数据单日 -51% 是假跳变, 必须用复权价)。"""
    import requests
    u = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=%s,day,,,%d,qfq" % (
        ("sh" if code[0] in "56" else "sz") + code, n)
    j = requests.get(u, headers={"Referer": "https://gu.qq.com", "User-Agent": "Mozilla/5.0"}, timeout=10).json()
    k = j["data"][(("sh" if code[0] in "56" else "sz") + code)]
    rows = k.get("qfqday") or k.get("day")
    return pd.Series([float(r[2]) for r in rows], index=pd.to_datetime([r[0] for r in rows]))


def load_etf(code: str) -> pd.Series:
    for adj in ("qfq",):
        try:
            d = ak.fund_etf_hist_em(symbol=code, period="daily", start_date="20100101", end_date="20261231", adjust=adj)
            return pd.Series(d["收盘"].to_numpy(float), index=pd.to_datetime(d["日期"]))
        except Exception as e:  # noqa: BLE001
            print("东财 %s 拉取失败(%s), 改腾讯" % (code, str(e)[:60]))
            break
    try:
        return _tx_qfq(code)
    except Exception as e:  # noqa: BLE001
        print("腾讯 %s 拉取失败(%s), 改新浪(不复权, 拆分处有假跳变, 结果仅供参考)" % (code, str(e)[:60]))
    d = ak.fund_etf_hist_sina(symbol=("sh" if code[0] in "56" else "sz") + code)
    return pd.Series(d["close"].to_numpy(float), index=pd.to_datetime(d["date"]))


def load_completed(code: str) -> pd.Series:
    """日线收盘价, 15:00 前运行则剔除当日未收盘 bar。"""
    s = load_etf(code)
    if pd.Timestamp.now().hour < 15:
        s = s[s.index < pd.Timestamp.now().normalize()]
    return s[s.index < pd.Timestamp.now().normalize()]


def run(pos: pd.Series, price: pd.Series, lag: int):
    """pos: 1=持有 0=空仓(按信号日)。lag=0 当日收盘成交, lag=1 次日收盘成交。返回 (净值, 持仓段表)。"""
    p = pos.reindex(price.index).ffill().fillna(0).astype(int)
    if lag:
        p = p.shift(lag).fillna(0).astype(int)
    eq, cash, units, prev, segs, ent, curve = 1.0, 1.0, 0.0, 0, [], None, []
    for d in p.index:
        target, px = int(p.loc[d]), float(price.loc[d])
        if target != prev and px > 0:
            if target:
                units, cash, ent = cash * (1 - SLIP) / px, 0.0, d
            else:
                cash, units = units * px * (1 - SLIP), 0.0
                segs.append((ent, d, px / float(price.loc[ent]) - 1))
            prev = target
        curve.append(cash if cash else units * px)
    c = pd.Series(curve, index=p.index)
    return c, pd.DataFrame(segs, columns=["entry", "exit", "ret"])


def stats(name, c, segs):
    yrs = (c.index[-1] - c.index[0]).days / 365.25
    seg = segs["ret"] if len(segs) else pd.Series(dtype=float)
    print("%-38s 总 %+7.1f%% 年化 %+6.1f%% 最大回撤 %6.1f%% | 持仓段 %2d 段 胜 %.0f%% 每段均 %+.2f%%" % (
        name, (c.iloc[-1] - 1) * 100, (c.iloc[-1] ** (1 / yrs) - 1) * 100, ((c / c.cummax() - 1).min()) * 100,
        len(seg), (seg > 0).mean() * 100 if len(seg) else float("nan"), seg.mean() * 100 if len(seg) else float("nan")))


def main():
    gate = pd.read_csv(VOTE_CSV)
    gate["date"] = pd.to_datetime(gate["date"])
    frac = gate.set_index("date")["long_ratio"]
    tgt = load_completed(TARGET)
    ref = load_completed("588000")
    tgt, ref = tgt.dropna(), ref.dropna()
    print("标的 %s 日线 %s~%s 共 %d 根(已完成 bar); 门控 = 588000 N12 簇值" % (TARGET, tgt.index[0].date(), tgt.index[-1].date(), len(tgt)))
    own = pd.Series(B.vote_from(tgt.to_numpy(), B.COMB_N12, 0.5)[1], index=tgt.index)
    own[own.index[: 60]] = np.nan     # 指标预热
    g1, g5 = (frac >= 1 - 1e-9).astype(int), (frac > 0.5 + 1e-9).astype(int)
    for lag in (0, 1):
        print("\n===== 成交口径: %s =====" % ("信号日收盘" if lag == 0 else "次日收盘(保守)"))
        c, s = run(g1, tgt, lag)
        stats("589020 | 科创50簇值=1 持有, 否则空仓", c, s)
        c5, s5 = run(g5, tgt, lag)
        stats("589020 | 科创50簇值>0.5 持有", c5, s5)
        cb, _ = run(pd.Series(1, index=tgt.index), tgt, lag)
        stats("589020 | 买入持有", cb, pd.DataFrame())
        co, so = run(own, tgt, lag)
        stats("589020 | 自身 N12 簇值=1", co, so)
        cr, sr = run(g1, ref, lag)
        stats("588000 | 自身簇值=1(门控用在科创50上)", cr, sr)
        if lag == 0:
            print("  -- 簇值=1 门控的持仓段(589020):")
            for r in s.itertuples(index=False):
                print("     %s → %s  %3d 日  %+6.2f%%" % (r.entry.date(), r.exit.date(), len(tgt[r.entry:r.exit]) - 1, r.ret * 100))
            inpos = g1.reindex(tgt.index).ffill().fillna(0)
            print("  持仓天数占比 %.0f%%" % (inpos.mean() * 100))


if __name__ == "__main__":
    main()
