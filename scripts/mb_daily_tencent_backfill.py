#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""东财限频期间的主板日K兜底: 用腾讯 fqkline 补缺日 → 合并进 mb_daily.pkl.

背景: 2026-09-22 发现 mb_daily.pkl 绝大多数主板股停在 9/18 (东财限频 +
fetch_mainboard_daily 原增量逻辑"存在即跳过"只补缺股不补缺日期), 且东财
kline API 仍在限频冷却(预检 3 只全失败)。腾讯 fqkline (tx_quote 同源)
实测稳定, 用于补缺。

注意:
  · amount 腾讯不提供 → vol(手)×100 × (O+H+L+C)/4 近似 (成交额排名选池用途
    误差 ~1-2%, 对 TopN 排序影响可忽略; 东财恢复后 16:30 cron 重拉, 此后
    以东财真实值为准)
  · 腾讯补的行放前面合并: 与既有碎片(72 只的 9/21)重复时统一保腾讯口径
  · 原子写回 (tmp → replace), 中断不影响原 pkl

用法:
  python3 scripts/mb_daily_tencent_backfill.py                 # 补 < 9/21 的
  python3 scripts/mb_daily_tencent_backfill.py --since 2026-09-22
  python3 scripts/mb_daily_tencent_backfill.py --recent 8 --sleep 0.1

  # 推荐 (2026-11-27 新增): 一次补齐"所有落后股 + 有缺口的股"
  python3 scripts/mb_daily_tencent_backfill.py --as-of 2026-11-27 --source sina --sleep 0.3
      --as-of: 选 最后日期早于该日 的个股 + 最近 15 个交易日里有缺口的个股, 每股只取它
      还没有的行。(--since 只选"最后日期 < since"的股: 2026-11-27 踩过 —— 436 只停在
      11-20, 用 --since 11-19 没补到; 另有 330 只只缺 11-18 一根, --since 也看不到)
"""
from __future__ import annotations

import argparse
import os as _os

_os.environ["no_proxy"] = _os.environ["NO_PROXY"] = "*"

import time
from pathlib import Path

import pandas as pd
import requests

OUT_PKL = Path.home() / ".tradingagents" / "youzi" / "mb_daily.pkl"
URL = ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
       "?param={sym},day,,,{recent},qfq")
SINA_URL = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php"
            "/CN_MarketData.getKLineData?symbol={sym}&scale=240&ma=no"
            "&datalen={recent}")
HEAD = {"Referer": "https://gu.qq.com", "User-Agent": "Mozilla/5.0"}


def _sym(code: str) -> str:
    return ("sh" if code[0] in "569" else "sz") + code


def fetch_recent(code: str, recent: int, source: str = "tencent"):
    """日K最近 recent 根 → DataFrame[code,date,open,close,high,low,amount] 或 None.

    tencent: fqkline qfq 前复权, volume=手, WAF 对高频敏感 (501).
    sina:    CN_MarketData 不复权, volume=股, 宽松; 补最近两日时与 qfq 等价
             (除非当日恰除权, 极少; 东财恢复后 cron 重拉覆盖).
    """
    try:
        if source == "sina":
            r = requests.get(SINA_URL.format(sym=_sym(code), recent=recent),
                             headers=HEAD, timeout=8)
            rows = r.json()
            if not isinstance(rows, list) or not rows:
                return None
            recs = []
            for w in rows:
                o, c, h, l = (float(w["open"]), float(w["close"]),
                              float(w["high"]), float(w["low"]))
                vol = float(w["volume"])               # 股
                recs.append({"code": code, "date": pd.Timestamp(w["day"]),
                             "open": o, "close": c, "high": h, "low": l,
                             "amount": vol * (o + h + l + c) / 4.0})
            return pd.DataFrame(recs) if recs else None
        r = requests.get(URL.format(sym=_sym(code), recent=recent),
                         headers=HEAD, timeout=8)
        node = (r.json().get("data") or {}).get(_sym(code), {})
        rows = node.get("qfqday") or node.get("day") or []
        recs = []
        for w in rows:
            if len(w) < 6:
                continue
            o, c, h, l = (float(w[1]), float(w[2]), float(w[3]), float(w[4]))
            vol = float(w[5])                          # 手
            recs.append({"code": code, "date": pd.Timestamp(w[0]),
                         "open": o, "close": c, "high": h, "low": l,
                         "amount": vol * 100.0 * (o + h + l + c) / 4.0})
        return pd.DataFrame(recs) if recs else None
    except Exception:
        return None


def _trade_days() -> list:
    """交易日历(升序 'YYYY-MM-DD'): 读 trading_day_gate 的年度缓存, 缺失在线拉; 拿不到返回 []."""
    try:
        import trading_day_gate as G
        y = pd.Timestamp.now().year
        days: set = set()
        for yy in (y - 1, y, y + 1):
            days |= set(G._load_cache(yy) or G._fetch_year(yy) or [])
        return sorted(days)
    except Exception:
        return []


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-09-21",
                    help="补该日期(含)之后缺的日K (默认 2026-09-21)")
    ap.add_argument("--as-of", default="",
                    help="补到该日(含): 最后日期早于该日的个股 + 近 --hole-days 个交易日里有缺口的"
                         "个股, 每股只取它还没有的行 (给了则不看 --since)")
    ap.add_argument("--hole-days", type=int, default=15,
                    help="--as-of 模式下检查内部缺口的交易日数 (0=只补落后股)")
    ap.add_argument("--recent", type=int, default=8, help="每股拉最近 N 根 (--as-of 建议 40)")
    ap.add_argument("--sleep", type=float, default=0.4, help="节流秒/只 (过快触发腾讯WAF 501)")
    ap.add_argument("--cooldown", type=float, default=90.0,
                    help="连续失败熔断后的冷却秒数")
    ap.add_argument("--source", choices=["tencent", "sina"], default="tencent",
                    help="日K源 (东财/WAF 受限时可切 sina)")
    ap.add_argument("--out", default="", help="输出 pkl 路径 (默认主 pkl, 可指到临时文件避免竞态)")
    args = ap.parse_args()
    since = pd.Timestamp(args.since)
    as_of = pd.Timestamp(args.as_of) if args.as_of else None

    out_pkl = Path(args.out) if args.out else OUT_PKL
    # 基线: 优先用 --out (断点续跑), 否则主 pkl
    base_pkl = out_pkl if out_pkl.exists() else OUT_PKL
    if not base_pkl.exists():
        print(f"! 找不到 {base_pkl}")
        return 1
    base = pd.read_pickle(base_pkl)
    if not pd.api.types.is_datetime64_any_dtype(base["date"]):
        base["date"] = pd.to_datetime(base["date"])
    codes = sorted(base["code"].unique())
    last_map = base.groupby("code")["date"].max().to_dict()
    have_sets: dict = {}
    recent_set: set = set()
    if as_of is not None:
        key = as_of.strftime("%Y-%m-%d")
        behind = [c for c in codes if pd.Timestamp(last_map[c]) < as_of]
        recent = [pd.Timestamp(x) for x in _trade_days() if x <= key][-args.hole_days:] \
            if args.hole_days > 0 else []
        recent_set = set(recent)
        holey = []
        if len(recent) >= 5:      # 日历可用才查内部缺口 (真停牌的股查了也没有新行, 无害)
            have_sets = {c: set(g["date"]) for c, g in
                         base[base["date"] >= recent[0]].groupby("code")}
            holey = [c for c in codes if c not in behind
                     and any(d not in have_sets.get(c, set()) for d in recent)]
        todo = sorted(set(behind) | set(holey))
        print(f"[基线] {len(codes)} 只, pkl 最后日期 {base['date'].max().date()}, "
              f"落后(最后日期 < {key}) {len(behind)} 只 + 近 {len(recent)} 个交易日有缺口 "
              f"{len(holey)} 只 → 待补 {len(todo)} 只  [{args.source}]", flush=True)
    else:
        todo = [c for c in codes if pd.Timestamp(last_map[c]) < since]
        print(f"[基线] {len(codes)} 只, pkl 最后日期 {base['date'].max().date()}, "
              f"落后(< {since.date()}) {len(todo)} 只待补  [{args.source}]", flush=True)
    if not todo:
        print("无落后标的, 无需补")
        return 0

    frames, ok, fail = [], 0, 0
    consec_fail = 0
    t0 = time.time()
    for i, code in enumerate(todo):
        d = fetch_recent(code, args.recent, args.source)
        if d is None:
            fail += 1
            consec_fail += 1
            if consec_fail >= 10:          # 疑似 WAF/限流 → 熔断冷却后自愈
                print(f"  [限流?] 连续 {consec_fail} 失败, 冷却 {args.cooldown:.0f}s ...",
                      flush=True)
                time.sleep(args.cooldown)
                consec_fail = 0
        else:
            consec_fail = 0
            if as_of is not None:          # 每股只留: 它还没有 且 不晚于 as-of 的行
                last_c = pd.Timestamp(last_map[code])
                hv = have_sets.get(code)
                if hv:
                    in_win = d["date"].isin(recent_set)
                    d = d[(d["date"] <= as_of)
                          & ((d["date"] > last_c) | (in_win & ~d["date"].isin(hv)))]
                else:
                    d = d[(d["date"] <= as_of) & (d["date"] > last_c)]
            else:
                d = d[d["date"] >= since]
            if len(d):
                frames.append(d)
                ok += 1
        if (i + 1) % 200 == 0:
            el = time.time() - t0
            print(f"  ...{i+1}/{len(todo)} 成功 {ok} 失败 {fail} | "
                  f"已用 {el/60:.1f}min", flush=True)
        time.sleep(args.sleep)

    if not frames:
        print("! 无可补数据(全部失败)")
        return 1
    df = pd.concat(frames + [base], ignore_index=True).drop_duplicates(
        ["code", "date"], keep="first").reset_index(drop=True)
    tmp = out_pkl.with_suffix(".tmp.pkl")
    df.to_pickle(tmp)
    tmp.replace(out_pkl)
    print(f"[完成] 补 {ok} 只 / 失败 {fail} → 合并后 {df['code'].nunique()} 只 | "
          f"{len(df):,} 行 | {df['date'].min().date()}~{df['date'].max().date()} → {out_pkl}")
    print(f"  最新日期({df['date'].max().date()}) 个股数: "
          f"{(df['date'] == df['date'].max()).sum()}")
    if as_of is not None:
        lm = df.groupby("code")["date"].max()
        print(f"  复检: 仍落后(最后日期 < {as_of.date()}) {int((lm < as_of).sum())} 只 | "
              f"{as_of.date()} 当日有K {int((lm == as_of).sum())} 只")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
