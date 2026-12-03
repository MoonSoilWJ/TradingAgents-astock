#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""聚宽策略: 在 588000(科创50ETF) 的分钟级 K 线上直接算 N12 TRIX 簇 → 门控交易 589020(科创半导体设备ETF鹏华)。
与本地 scripts/backtest_kc50_n12_intraday_tf.py 同一套指标/口径, 用于把 15 分钟结论拉长到两年以上验证。

═══ 使用方法(聚宽研究→策略→新建策略, 全文粘贴) ═══
1. 回测设置: 频率必须选【分钟】; 起始日期建议 2025-09-04(589020 上市日, 更早会因无数据自动空转),
   结束日期按需(如 2026-11-27); 初始资金随意(全仓进出, 与金额无关)。
2. MODE 三种口径(改下面常量):
   MODE = '15m'          只用 15 分钟簇值==1 持有, 否则空仓          (本地同口径: +77.9%/回撤-19.3%, T+1 后 +82.3%)
   MODE = 'daily_gate'   日线簇值==1 才允许交易 + 15分钟簇值择时     (本地同口径: +27.6%/回撤-12.0%)
   MODE = 'daily'        只用日线簇值==1, 每天 14:55 买卖           (本地同口径: +74.1%/回撤-41.1%)
3. SIGNAL_TF 可改 '5m'/'15m'/'30m'/'60m'/'120m' ('daily_gate'/'daily' 模式下 120m 无意义时忽略)。
   注意: 新浪/聚宽分钟数据起点不同 —— 60m 约 2024-11 起, 30m 约 2025-11 起, 15m 约 2026-06 起(本地),
   聚宽分钟数据更长, 正是本次验证的目的。
4. 对账口径: 与本地逐笔对账时把 USE_FIXED_SLIP = True(零滑点) 且 CLOSE_TAX/佣金=0;
   真实预期请用默认 0.05%/边 滑点。
5. T+1: 聚宽回测自动执行 T+1(当日买入不可当日卖出), 卖单被拒时本策略会在下一个判定时点自动重试。

═══ 已知事实 ═══
- 589020 是股票型 ETF(T+1), 当日回转不可行(聚宽会拒单); 2026-08-11 有份额拆分, 前复权数据已处理。
- 本地 15 分钟结论只有 2026-06-10~11-27 五个月样本, 本策略的目的就是验证它是否长期成立。
"""
import numpy as np
import pandas as pd

# ══════════════ 参数 ══════════════
SIGNAL_SEC = '588000.XSHG'            # 信号: 科创50ETF
TARGET_SEC = '589020.XSHG'            # 交易: 科创半导体设备ETF鹏华(2025-09-04 上市)
MODE = '15m'                          # '15m' | 'daily_gate' | 'daily'
SIGNAL_TF = '15m'                     # 分钟级模式用的 K 线周期: '5m'/'15m'/'30m'/'60m'/'120m'
RULE = 'any'                          # 'full'=簇值==1 才持有(与本地一致); 'pos'=簇值>0.5; 'any'=簇值>0 即持有(2026-12-02 测试)
SELL_LEVEL = None                     # 卖出阈值: 持仓时簇值 < 该值才卖。None=与买入阈值相同(现行);
                                      # 本地网格扫描最优为 0.667~0.833(滞后卖出, 2026-12-02), 聚宽长窗验证后再定
# RULE 追加两个"自适应"变体(2026-12-03 本地筛查后被列入待验证):
#   'vol_hys' = 高波动期严格(跌破1卖), 低波动期宽容(簇值 <0.833 才卖)
#   'regime'  = 慢涨 regime(日线 20 日收益>0 且波动<历史中位) 用 >0 口径, 其余用 =1 口径
VOL_HYS_LEVEL = 0.8333                # 'vol_hys' 低波动期的卖出线(簇值低于 5/6 即 4/6 才卖)
WARMUP_BARS = 120                     # 信号 K 线预热根数(120 根 15m ≈ 7.5 个交易日)
DAILY_WARMUP = 150                    # 日线簇值预热(根)
POSITION_PCT = 1.0                    # 每次买入占用总资产比例(1.0 = 全仓)
SLIPPAGE = 0.0005                     # 0.05%/单边
SLIP_KIND = 'fixed'                   # 'fixed'=FixedSlippage(绝对价差, ~1 元的 ETF 即约 0.05%);
                                      # 'pct'=PriceRelatedSlippage(比例滑点, 高价 ETF 如 518880(~5 元) 用这个, 否则成本被低估)
USE_FIXED_SLIP = False                # True = 零滑点(仅用于与本地逐笔对账)
DAILY_ORDER_TIME = '14:55'            # MODE='daily' 的委托时点
TODAY_PRICE_FOR_DAILY = True          # daily 模式: 14:55 用当前价补进日线序列(=本地"信号日收盘成交"口径)

COMB_N12 = [(10, 9), (10, 12), (12, 9), (12, 12), (14, 9), (14, 12)]
MORNING_ANCHOR = 570                  # 09:30 的分钟数(分钟 bar 锚点)
AFTERNOON_ANCHOR = 780                # 13:00
FQ = 'pre'


# ══════════════ 初始化 ══════════════
def initialize(context):
    set_benchmark('000688.XSHG')
    set_option('use_real_price', True)
    set_option('avoid_future_data', True)
    if USE_FIXED_SLIP:
        set_slippage(FixedSlippage(0))
    elif SLIP_KIND == 'pct':
        set_slippage(PriceRelatedSlippage(SLIPPAGE))
    else:
        set_slippage(FixedSlippage(SLIPPAGE))
    set_order_cost(OrderCost(open_tax=0, close_tax=0, open_commission=0, close_commission=0,
                             min_commission=0), type='fund')
    g.trades = []                      # (时间, 动作, 价格, 金额, 原因)
    g.state = 0                        # 当前应有仓位 1/0
    g.curve = []                       # 每日收盘净值
    g.days_in_pos = 0
    g.days_total = 0
    g.pending_sell = False             # 卖单被 T+1 拒单后, 下个判定时点重试
    g.fails = 0
    if MODE == 'daily':
        run_daily(trade_daily, time=DAILY_ORDER_TIME)
    log.info('[N12-TF] MODE=%s TF=%s RULE=%s 信号=%s 标的=%s 预热=%d根 | 目的: 验证15分钟簇值长期是否成立'
             % (MODE, SIGNAL_TF, RULE, SIGNAL_SEC, TARGET_SEC, WARMUP_BARS))


# ══════════════ 指标(与本地逐字一致) ══════════════
def _trix(close, N, M):
    s = pd.Series(np.asarray(close, dtype=float))
    e1 = s.ewm(span=N, adjust=False).mean()
    e2 = e1.ewm(span=N, adjust=False).mean()
    e3 = e2.ewm(span=N, adjust=False).mean()
    tr = e3.pct_change() * 100.0
    sig = tr.rolling(M).mean()
    return tr, sig


def _frac(closes):
    """N12 六票看多占比; 数据不足返回 nan。"""
    if closes is None or len(closes) < WARMUP_BARS + 2:
        return float('nan')
    votes = 0
    for n, m in COMB_N12:
        tr, sig = _trix(closes, n, m)
        if np.isnan(tr.iloc[-1]) or np.isnan(sig.iloc[-1]):
            return float('nan')
        votes += int(tr.iloc[-1] > sig.iloc[-1])
    return votes / float(len(COMB_N12))


def _on(frac):
    if np.isnan(frac):
        return False
    if RULE == 'full':
        return frac >= 1 - 1e-9
    if RULE == 'any':                     # 簇值>0(至少 1 票看多)即持有, ==0 才卖
        return frac > 1e-9
    return frac > 0.5 + 1e-9              # 'pos'


def _entry_level():
    if RULE == 'full':
        return 1 - 1e-9
    if RULE == 'any':
        return 1e-9
    return 0.5 + 1e-9


def _daily_regime():
    """588000 日线(不含当日)的 (20日收益, 当前20日波动年化, 波动历史中位)。用于 regime/vol_hys 变体。"""
    c = _closes(SIGNAL_SEC, DAILY_WARMUP + 80, '1d')
    if c is None or len(c) < 60:
        return None, None, None
    s = pd.Series(np.asarray(c, dtype=float))
    vol = s.pct_change().rolling(20).std() * np.sqrt(244)
    med = vol.expanding(min_periods=40).median()
    tr20 = float(s.iloc[-1] / s.iloc[-21] - 1) if len(s) > 21 else 0.0
    return tr20, float(vol.iloc[-1]), float(med.iloc[-1])


def _closes(sec, count, unit):
    if unit == '120m':                 # 聚宽 120m 支持不稳, 用 60m 两根合一(11:30 / 15:00 收盘), 与本地一致
        df = attribute_history(sec, count * 2 + 10, unit='60m', fields=['close'],
                               df=True, skip_paused=True, fq=FQ)
        if df is None or len(df) == 0:
            return None
        s = df['close'].astype(float)
        hm = [(d.hour, d.minute) for d in s.index]
        mask = np.array([(h, m) in ((11, 30), (15, 0)) for h, m in hm])
        return s[mask].values
    df = attribute_history(sec, count, unit=unit, fields=['close'],
                           df=True, skip_paused=True, fq=FQ)
    if df is None or len(df) == 0:
        return None
    return df['close'].astype(float).values


# ══════════════ 分钟级判定 ══════════════
def _is_decision_time(dt):
    if MODE != '15m' and MODE != 'daily_gate':
        return False
    m = dt.hour * 60 + dt.minute
    tf = int(SIGNAL_TF.rstrip('m'))
    if 570 <= m <= 690:                # 上午 09:30-11:30
        return (m - MORNING_ANCHOR) % tf == 1
    if 780 <= m <= 900:                # 下午 13:00-15:00
        return (m - AFTERNOON_ANCHOR) % tf == 1
    return False


def handle_data(context, data):
    if MODE == 'daily':
        return
    if not _is_decision_time(context.current_dt):
        return
    sig_close = _closes(SIGNAL_SEC, WARMUP_BARS + 260, SIGNAL_TF)
    frac_tf = _frac(sig_close)
    allow = True
    if MODE == 'daily_gate':
        dc = _closes(SIGNAL_SEC, DAILY_WARMUP + 60, '1d')     # 不含当日 → 即"昨收簇值"
        allow = _on(_frac_daily(dc))
    if RULE == 'regime':
        tr20, v_now, v_med = _daily_regime()
        slow = bool(tr20 is not None and tr20 > 0 and v_now == v_now and v_med == v_med and v_now < v_med)
        thr = 1e-9 if slow else 1 - 1e-9        # 慢涨: >0 即持有; 其余: 满票才持有
        want = 1 if (allow and not np.isnan(frac_tf) and frac_tf >= thr) else 0
    elif RULE == 'regime2':
        # 只看趋势方向(20 日收益>0), 不加低波动条件: >0 的超额更可能来自高波动强趋势段(如 2026-05 主升)
        tr20, _v, _vm = _daily_regime()
        up = bool(tr20 is not None and tr20 > 0)
        thr = 1e-9 if up else 1 - 1e-9
        want = 1 if (allow and not np.isnan(frac_tf) and frac_tf >= thr) else 0
    elif RULE == 'vol_hys' and g.state == 1:
        tr20, v_now, v_med = _daily_regime()
        high_vol = bool(v_now == v_now and v_med == v_med and v_now > v_med)
        sl = (1 - 1e-9) if high_vol else VOL_HYS_LEVEL   # 高波动严格 / 低波动宽容(丢两票才卖)
        want = 1 if (allow and not np.isnan(frac_tf) and frac_tf >= sl) else 0
    elif g.state == 1:
        # 持仓中: 滞后卖出——门控关闭或簇值跌破 SELL_LEVEL 才离场(None=与买入阈值相同)
        sl = (_entry_level() if SELL_LEVEL is None else SELL_LEVEL)
        want = 1 if (allow and not np.isnan(frac_tf) and frac_tf >= sl) else 0
    else:
        want = 1 if (allow and _on(frac_tf)) else 0
    _trade(context, want, '15m簇值 %.2f%s' % (frac_tf, '' if np.isnan(frac_tf) else
           ('' if allow else ' [日线门控关]')))


def _frac_daily(closes):
    if closes is None or len(closes) < DAILY_WARMUP:
        return float('nan')
    votes = 0
    for n, m in COMB_N12:
        tr, sig = _trix(closes, n, m)
        if np.isnan(tr.iloc[-1]) or np.isnan(sig.iloc[-1]):
            return float('nan')
        votes += int(tr.iloc[-1] > sig.iloc[-1])
    return votes / float(len(COMB_N12))


# ══════════════ 日线模式(参考口径) ══════════════
def trade_daily(context):
    closes = _closes(SIGNAL_SEC, DAILY_WARMUP + 60, '1d')
    if TODAY_PRICE_FOR_DAILY:
        px = get_current_data()[SIGNAL_SEC].last_price
        if px is not None and px > 0:
            closes = np.append(np.asarray(closes, float), float(px)) if closes is not None else None
    want = 1 if _on(_frac_daily(closes)) else 0
    _trade(context, want, '日线簇值(14:55 含当前价)')


# ══════════════ 下单(T+1 由聚宽强制, 拒单重试) ══════════════
def _pos(context):
    """当前持仓对象; 没有持仓返回 None(用 in 判断, 避免 JQ 的兼容性 WARNING 刷屏)。"""
    ps = context.portfolio.positions
    return ps[TARGET_SEC] if TARGET_SEC in ps else None


def _trade(context, want, why):
    pos = _pos(context)
    held = pos.closeable_amount if pos else 0
    total = pos.total_amount if pos else 0
    if want == g.state and not (g.pending_sell and want == 0):
        return
    if want == 1:
        o = order_target_value(TARGET_SEC, context.portfolio.total_value * POSITION_PCT)
        ok = o is not None and o.filled > 0
        if ok:
            price = o.price
            g.trades.append((context.current_dt, '买', price, o.filled * price, why))
            log.info('[买] %s 价格 %.3f 金额 %.0f | %s' % (context.current_dt, price, o.filled * price, why))
            g.state = 1
            g.pending_sell = False
    else:
        if total > 0 and held <= 0:            # 当日买入, T+1 拒单 → 稍后重试
            g.pending_sell = True
            return
        o = order_target(TARGET_SEC, 0)
        ok = o is not None and o.filled > 0
        if ok:
            price = o.price
            g.trades.append((context.current_dt, '卖', price, o.filled * price, why))
            log.info('[卖] %s 价格 %.3f 金额 %.0f | %s' % (context.current_dt, price, o.filled * price, why))
            g.state = 0
            g.pending_sell = False
        else:
            g.fails += 1


# ══════════════ 统计 ══════════════
def after_trading_end(context):
    v = context.portfolio.total_value
    g.curve.append((context.current_dt.date(), v))
    g.days_total += 1
    pos = _pos(context)
    if pos and pos.total_amount > 0:
        g.days_in_pos += 1


def on_strategy_end(context):
    ret = context.portfolio.total_value / context.portfolio.starting_cash - 1
    days = max(len(g.curve), 1)
    yrs = days / 244.0
    peak, mdd = -1e18, 0.0
    for _, v in g.curve:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    log.info('[SUMMARY] MODE=%s TF=%s RULE=%s | 总收益 %+.2f%% 年化 %+.2f%% 最大回撤 %+.2f%% | '
             '切换 %d 次(失败拒单 %d) | 持仓天数占比 %.0f%%' % (
                 MODE, SIGNAL_TF if MODE != 'daily' else 'daily', RULE, ret * 100,
                 ((1 + ret) ** (1 / yrs) - 1) * 100 if yrs > 0 else float('nan'), mdd * 100,
                 len([t for t in g.trades]), g.fails, 100.0 * g.days_in_pos / max(g.days_total, 1)))
    for dt, act, price, amt, why in g.trades:
        log.info('[明细] %s %s 价 %.3f 金额 %.0f | %s' % (dt, act, price, amt, why))
