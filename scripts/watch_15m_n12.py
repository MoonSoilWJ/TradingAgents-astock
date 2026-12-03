#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""15 分钟 N12 簇值 实盘信号(信号推送, 不自动下单): 588000 的 15 分钟 K 线上算 N12 TRIX 簇,
簇值==1 → 持有 589020(科创半导体设备ETF鹏华), 簇值跌破 1 → 卖出信号。状态变化即推钉钉。

判定时点: 每根 15 分钟 bar 收盘后 1 分钟(上午 (m-570)%15==1, 下午 (m-780)%15==1),
即 09:46,10:01,...,11:31, 13:16,...,14:46。cron 每分钟调用, 非判定时点立即退出。
数据: 新浪 15 分钟线(adjust='qfq', 与本地回测同源) × 腾讯前复权日线逐日对齐(历史日因子);
当日因子=1(当日若有分红/拆分, 簇值 6 票投票对该级跳变不敏感)。
台账: ~/.tradingagents/rotation/n12_15m_589020_journal.jsonl(事件) + _state.json,
由 scripts/export_to_web.py 读出并同步到 etf.duwenjie.site。
策略依据: 聚宽回测 2025-09-05~2026-11-21 +78.0%/回撤-21.9%(T+1 由聚宽强制)。

用法:
    python3 scripts/watch_15m_n12.py            # cron 每分钟调用
    python3 scripts/watch_15m_n12.py --force    # 忽略判定时点(手动/测试)
    python3 scripts/watch_15m_n12.py --dry-run  # 只打印, 不推送不写台账
    python3 scripts/watch_15m_n12.py --status   # 查看当前状态
    python3 scripts/watch_15m_n12.py --test-push
"""
import argparse
import csv
import json
import os
import sys
import warnings
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))
warnings.filterwarnings("ignore")
os.environ.setdefault("no_proxy", "*")
os.environ.setdefault("NO_PROXY", "*")

import akshare as ak  # noqa: E402
import backtest_588000_n12 as B  # noqa: E402
import backtest_kc50_gate_589020 as G  # noqa: E402
import scan_weak_golden_cross as W  # noqa: E402  (仅用 score_series, 不触发面板构建)

SIGNAL, TARGET = "588000", "589020"
TARGET_NAME = "科创半导体设备ETF鹏华"
WARMUP = 120                       # 15m bar 预热根数(与聚宽一致)
EPS = 1 - 1e-9
COST = 0.0005                      # 单边滑点(净值口径, 与回测一致)
ROT = Path.home() / ".tradingagents" / "rotation"
STATE = ROT / "n12_15m_589020_state.json"
JL = ROT / "n12_15m_589020_journal.jsonl"
DEC_CSV = ROOT / "results" / "n12_15m_589020_决策记录.csv"   # 每个判定时点一行, Numbers/Excel 可直接打开(放项目内)


# ── 数据 ──────────────────────────────────────────────────────────
def _is_decision_time(now: datetime) -> bool:
    m = now.hour * 60 + now.minute
    if 570 <= m <= 690:
        return (m - 570) % 15 == 1
    if 780 <= m <= 900:
        return (m - 780) % 15 == 1
    return False


def _last_decision(now: datetime, loose: bool = False):
    """最近一个判定时点(≤now, 判定分钟=bar收盘+1分)。默认: 距今超过 4 分钟视为错过(返回 None)。

    背景: cron 链条前段的 gate 偶发拖慢(在线预取)会顶过判定时点, 此时用本该判定的时刻
    补跑判定(数据截断到该时刻, 与回测同口径), 避免 15 分钟网格出现空洞。"""
    t = now.replace(second=0, microsecond=0) - timedelta(minutes=1)
    for _ in range(80):
        m = t.hour * 60 + t.minute
        if 570 <= m <= 900 and (m - 570) % 15 == 1:
            break
        t -= timedelta(minutes=1)
    else:
        return None
    if not loose and (now - t) > timedelta(minutes=4):
        return None
    return t


def _sina_15m() -> pd.Series:
    df = ak.stock_zh_a_minute(symbol="sh" + SIGNAL, period="15", adjust="qfq")
    s = pd.Series(df["close"].astype(float).to_numpy(), index=pd.to_datetime(df["day"]))
    return s[~s.index.duplicated()].sort_index()


def _expect_last_bar(now: datetime):
    """当前时刻应已收盘的最后一根 15 分钟 bar(网格: 09:45..11:30 / 13:15..15:00)。
    开盘后第一根 bar 还没收盘(如 09:31)返回 None, 跳过严格校验。"""
    base = datetime.combine(now.date(), datetime.min.time())
    ends = [base + timedelta(minutes=570 + 15 * k + 15) for k in range(8)]   # 09:45..11:30
    ends += [base + timedelta(minutes=780 + 15 * k + 15) for k in range(8)]  # 13:15..15:00
    past = [e for e in ends if e <= now - timedelta(minutes=1)]
    return max(past) if past else None


def fetch_frac(now: datetime):
    """返回 (frac, 最新bar时刻, 已收盘收盘价序列, 错误信息)。"""
    try:
        s = _sina_15m()
    except Exception as e:  # noqa: BLE001
        return None, None, None, "新浪分钟线拉取失败: %s" % str(e)[:80]
    if s.empty:
        return None, None, None, "新浪分钟线为空"
    s = s[s.index <= pd.Timestamp(now)]              # 丢弃未收盘的 bar(新浪会带 forming bar, 标签=结束时刻)
    if s.empty:
        return None, None, None, "全部为未收盘 bar"
    expect = _expect_last_bar(now)
    if expect is not None and s.index[-1] < expect - timedelta(minutes=3):
        return None, s.index[-1], None, "数据滞后(最新 %s, 应为 %s)" % (s.index[-1], expect)
    # 历史日按腾讯前复权日线对齐(与回测 adjust() 同口径); 当日因子=1
    daily_q = G.load_completed(SIGNAL)
    last_by_day = s.groupby(s.index.normalize()).last()
    fac = (daily_q.reindex(last_by_day.index) / last_by_day).astype(float)
    fac.loc[fac.index >= pd.Timestamp(now.date())] = 1.0
    fac = fac.reindex(s.index.normalize()).ffill().fillna(1.0)
    adj = s * pd.Series(fac.to_numpy(), index=s.index)
    closes = adj.to_numpy()[-420:]
    if len(closes) < WARMUP + 40:
        return None, s.index[-1], None, "bar 不足(%d)" % len(closes)
    frac = float(B.vote_from(closes, B.COMB_N12, 0.5)[1][-1])
    return frac, s.index[-1], closes, None


def _analysis(closes) -> dict:
    """六票明细 + 簇分, 随信号落盘。"""
    per, votes = [], 0
    for n, m in B.COMB_N12:
        tr, sg = B.trix_series(closes, n, m)
        v = int(tr[-1] > sg[-1])
        votes += v
        per.append("TRIX(%d,%d) %+.5f/%+.5f %s" % (n, m, tr[-1], sg[-1], "多" if v else "空"))
    try:
        score = round(float(W.score_series(closes)[-1]), 3)
    except Exception:  # noqa: BLE001
        score = None
    return {"per_combo": per, "votes": "%d/6" % votes, "score": score,
            "last_close": round(float(closes[-1]), 3), "only_closed_bars": True}


def target_price():
    try:
        import tx_quote
        v = tx_quote.snapshot([TARGET]).get(TARGET, {})
        return float(v.get("price") or 0), float(v.get("prev_close") or 0)
    except Exception:  # noqa: BLE001
        return 0.0, 0.0


# ── 状态/台账 ─────────────────────────────────────────────────────
def load_state() -> dict:
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {"pos": 0, "last_frac": None, "updated": None, "nav": 1.0}


def save_state(st: dict) -> None:
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")


def append_journal(ev: dict) -> None:
    with JL.open("a", encoding="utf-8") as f:
        f.write(json.dumps(ev, ensure_ascii=False) + "\n")


def notify(title: str, text: str, dry: bool) -> bool:
    if dry:
        print("--- [dry-run 推送预览] ---\n" + title + "\n" + text)
        return True
    try:
        # 先 import(内部 load_dotenv 读 .env), 再读环境变量
        from tradingagents.notify.dingtalk import send_markdown
    except Exception as e:  # noqa: BLE001
        print("钉钉模块不可用: %s" % e)
        return False
    webhook = (os.getenv("DINGTALK_ROTATION_WEBHOOK") or os.getenv("DINGTALK_WEBHOOK") or "").strip()
    keyword = (os.getenv("DINGTALK_ROTATION_KEYWORD") or os.getenv("DINGTALK_KEYWORD") or "轮动").strip()
    if not webhook:
        print("! 钉钉未配置 (.env 缺 DINGTALK_ROTATION_WEBHOOK / DINGTALK_WEBHOOK), 只写台账不推送")
        return False
    try:
        return bool(send_markdown(title, text, webhook=webhook or None, keyword=keyword))
    except Exception as e:  # noqa: BLE001
        print("推送异常: %s" % e)
        return False


# ── 判定记录(CSV, 电脑上直接看) ───────────────────────────────────
def record_decision(st: dict, frac: float, ana: dict, px: float, day_pct: float,
                    now: datetime, pos_state: int, signal: str) -> None:
    """每个判定时点追加一行: 时间,簇值,簇分,589020价格,当日涨跌%,持仓,信号,净值。同一时点只记一次。"""
    new = not DEC_CSV.exists()
    if not new:
        try:
            last_ts = DEC_CSV.read_text(encoding="utf-8-sig").strip().splitlines()[-1].split(",")[0]
            if last_ts == now.strftime("%Y-%m-%d %H:%M"):
                return
        except Exception:  # noqa: BLE001
            pass
    with DEC_CSV.open("a", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["时间", "簇值", "簇分", "589020价格", "当日涨跌%", "持仓", "信号", "净值"])
        w.writerow([now.strftime("%Y-%m-%d %H:%M"), round(frac, 2), ana.get("score"),
                    round(px, 3) if px else "", round(day_pct, 2) if px else "",
                    pos_state, signal, st.get("nav", 1.0)])


# ── 主流程 ────────────────────────────────────────────────────────
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="忽略判定时点(手动/测试)")
    ap.add_argument("--dry-run", action="store_true", help="只打印, 不推送不写台账")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--test-push", action="store_true")
    args = ap.parse_args()
    now = datetime.now()

    if args.status:
        st = load_state()
        print(json.dumps(st, ensure_ascii=False, indent=1))
        return 0
    if args.test_push:
        ok = notify("轮动 | 15分钟N12信号 测试", "这是一条测试推送(%s)。信号脚本 scripts/watch_15m_n12.py 链路正常。" % now.strftime("%m-%d %H:%M"), args.dry_run)
        print("测试推送: %s" % ("成功" if ok else "失败/未配置"))
        return 0

    dm = _last_decision(now, loose=args.force)
    if dm is None:
        return 0                                     # 距上一判定时点超过 4 分钟, 等下一个判定点

    st = load_state()
    if st.get("last_dm") == dm.strftime("%Y-%m-%d %H:%M") and not args.force:
        return 0                                     # 该判定点已处理过(补跑窗口内防重复)
    frac, last_bar, closes, err = fetch_frac(dm)
    if frac is None:
        print("[N12-15m] %s(判定 %s) 取数失败: %s" % (now.strftime("%H:%M"), dm.strftime("%H:%M"), err), flush=True)
        return 3
    ana = _analysis(closes)
    prev_frac = st.get("last_frac")
    on = frac >= EPS
    want = 1 if on else 0
    pos = int(st.get("pos") or 0)
    px, prev_px = target_price()
    day_pct = (px / prev_px - 1) * 100 if px and prev_px else 0.0
    delayed = "" if (now - dm) <= timedelta(minutes=1) else " (补跑, 推送 %s)" % now.strftime("%H:%M")
    print("%s %s frac=%.2f (前值 %.2f) pos=%d want=%d 589020=%.3f 簇分 %.2f%s" % (
        "[N12-15m]", dm.strftime("%m-%d %H:%M"), frac, prev_frac if prev_frac is not None else -1, pos, want, px,
        ana.get("score") or 0, delayed), flush=True)

    sig_tag = "" if want == pos else ("买入" if want == 1 else "卖出")
    if not args.dry_run:
        record_decision(st, frac, ana, px, day_pct, dm, want, sig_tag)

    st["last_frac"] = frac
    st["last_bar"] = str(last_bar)
    st["last_dm"] = dm.strftime("%Y-%m-%d %H:%M")

    if want == pos:
        if not args.dry_run:
            save_state(st)
        return 0

    act = "buy" if want == 1 else "sell"
    if act == "buy":
        buy_px, buy_ts = px, dm.strftime("%Y-%m-%d %H:%M")
        title = "轮动 | 15分钟N12 买入信号 · %s(%s)%s" % (TARGET_NAME, TARGET, delayed)
        lines = ["- 时间: %s" % dm.strftime("%Y-%m-%d %H:%M"),
                 "- 15分钟簇值: %.2f → %.2f (6/6 看多)" % (prev_frac if prev_frac is not None else -1, frac),
                 "- 现价: %.3f (今日 %+.2f%%)" % (px, day_pct) if px else "- 现价获取失败",
                 "- 规则: 簇值跌破 1 推卖出; **T+1: 当日买入不可当日卖出**",
                 "- 六票: " + " ".join(p.split(") ")[1] for p in ana["per_combo"]) + " | 簇分 %.2f" % (ana["score"] or 0),
                 "> 信号仅供参考, 不自动下单"]
        st.update({"pos": 1, "buy_ts": buy_ts, "buy_price": px})
    else:
        buy_px = float(st.get("buy_price") or 0)
        buy_ts = str(st.get("buy_ts") or "")
        title = "轮动 | 15分钟N12 卖出信号 · %s(%s)%s" % (TARGET_NAME, TARGET, delayed)
        lines = ["- 时间: %s" % dm.strftime("%Y-%m-%d %H:%M"),
                 "- 15分钟簇值: %.2f → %.2f (跌破满票)" % (prev_frac if prev_frac is not None else -1, frac),
                 "- 现价: %.3f (今日 %+.2f%%)" % (px, day_pct) if px else "- 现价获取失败",
                 "- 本笔: %s 买入 %.3f → 浮动 %+.2f%%" % (buy_ts, buy_px, (px / buy_px - 1) * 100) if buy_px else "",
                 "- 若为当日买入(T+1), 最早明日卖出",
                 "- 六票: " + " ".join(p.split(") ")[1] for p in ana["per_combo"]) + " | 簇分 %.2f" % (ana["score"] or 0)]
        st.update({"pos": 0, "buy_ts": None, "buy_price": None})

    if not args.dry_run:
        # 台账: 买事件记基准, 卖事件更新净值; 附六票分析
        if act == "sell" and buy_px:
            st["nav"] = round(float(st.get("nav") or 1.0) * (px * (1 - COST)) / (buy_px * (1 + COST)), 6)
        ev = {"ts": dm.strftime("%Y-%m-%d %H:%M"), "action": act, "price": px or None,
              "frac": frac, "prev_frac": prev_frac, "nav": st.get("nav", 1.0), "analysis": ana}
        if act == "buy":
            ev["buy_ts"], ev["buy_price"] = buy_ts, px
        else:
            ev["buy_ts"], ev["buy_price"] = buy_ts, buy_px
        append_journal(ev)
        st["updated"] = now.strftime("%Y-%m-%d %H:%M")
        st["last_signal"] = act
        save_state(st)
        ok = notify(title, "\n".join([l for l in lines if l]), args.dry_run)
        print("推送: %s" % ("成功" if ok else "失败/未配置"))
    else:
        print("--- [dry-run 推送预览] ---\n" + title + "\n" + "\n".join([l for l in lines if l]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
