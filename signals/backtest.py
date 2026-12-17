"""Bar-by-bar backtest with fees, no look-ahead.

- Signal on the close of bar i, entry at the open of bar i+1.
- Stop and target are checked inside each bar with its high/low. When both could
  have been hit in the same bar, the stop is assumed first (the pessimistic case).
- Indicator exits fire on a bar's close and are filled at the next open.
- One position per strategy and market. Costs: fee + slippage on each side.
"""
import numpy as np
import pandas as pd

FEE = 0.001     # 0.1 % per side (Binance spot taker)
SLIP = 0.0002   # 0.02 % per side


def run(df, strat, fee=FEE, slip=SLIP, cost_abs=None):
    """cost_abs: round-trip cost in price units (spread + commission + slippage), e.g. 0.5 for gold."""
    rules = strat.build(df)
    sld = rules.sl_dist.values if rules.sl_dist is not None else None
    tpd = rules.tp_dist.values if rules.tp_dist is not None else None
    o, h, l, c = (df[k].values for k in ("open", "high", "low", "close"))
    a = rules.atr.values if rules.atr is not None else np.full(len(c), np.nan)
    L = rules.long.fillna(False).values
    S = rules.short.fillna(False).values
    XL = rules.exit_long.fillna(False).values if rules.exit_long is not None else np.zeros(len(c), bool)
    XS = rules.exit_short.fillna(False).values if rules.exit_short is not None else np.zeros(len(c), bool)
    cost = fee + slip
    trades = []
    pos, entry, sl, tp, ebar = 0, 0.0, None, None, 0
    i = 0
    n = len(c)
    while i < n - 1:
        if pos == 0:
            sig = 1 if (L[i] and not S[i]) else (-1 if (S[i] and not L[i]) else 0)
            if sig and not np.isnan(a[i]):
                pos, ebar, entry = sig, i + 1, o[i + 1]
                sl = entry - sig * strat.sl_atr * a[i] if strat.sl_atr else None
                tp = entry + sig * strat.tp_atr * a[i] if strat.tp_atr else None
                if sld is not None:
                    sl = entry - sig * sld[i]
                if tpd is not None:
                    tp = entry + sig * tpd[i]
            i += 1
            continue
        # in a position, bar i
        exit_px, why = None, None
        if pos == 1:
            if sl is not None and l[i] <= sl:
                exit_px, why = min(o[i], sl), "stop"
            elif tp is not None and h[i] >= tp:
                exit_px, why = max(o[i], tp), "target"
        else:
            if sl is not None and h[i] >= sl:
                exit_px, why = max(o[i], sl), "stop"
            elif tp is not None and l[i] <= tp:
                exit_px, why = min(o[i], tp), "target"
        if exit_px is None:
            if (pos == 1 and XL[i]) or (pos == -1 and XS[i]):
                exit_px, why = o[i + 1], "rule"
            elif strat.max_bars and i - ebar + 1 >= strat.max_bars:
                exit_px, why = c[i], "time"
        if exit_px is not None:
            gross = pos * (exit_px / entry - 1)
            fees = cost_abs / entry if cost_abs is not None else 2 * cost
            trades.append({"entry_time": df.index[ebar], "exit_time": df.index[min(i + (why == "rule"), n - 1)],
                           "side": pos, "gross": gross, "net": gross - fees,
                           "bars": i - ebar + 1, "why": why})
            pos = 0
            if why == "rule":
                i += 1  # filled at next open; look for a new entry from there
                continue
        i += 1
    return pd.DataFrame(trades)


def stats(tr):
    if tr is None or len(tr) == 0:
        return {"trades": 0}
    net, gross = tr["net"].values, tr["gross"].values
    wins, losses = net[net > 0], net[net <= 0]
    eq = np.cumprod(1 + net)
    dd = 1 - eq / np.maximum.accumulate(eq)
    gw, gl = gross[gross > 0].sum(), -gross[gross <= 0].sum()
    streak = mx = 0
    for x in net:
        streak = streak + 1 if x <= 0 else 0
        mx = max(mx, streak)
    aw = wins.mean() if len(wins) else 0.0
    al = losses.mean() if len(losses) else 0.0
    return {
        "trades": int(len(net)),
        "winrate": float((net > 0).mean()),
        "winrate_gross": float((gross > 0).mean()),
        "avg_win": float(aw), "avg_loss": float(al),
        "breakeven_winrate": float(-al / (aw - al)) if aw - al > 0 else None,
        "profit_factor": float(wins.sum() / -losses.sum()) if losses.sum() < 0 else float("inf"),
        "profit_factor_gross": float(gw / gl) if gl > 0 else float("inf"),
        "expectancy": float(net.mean()),
        "total_return": float(eq[-1] - 1),
        "max_drawdown": float(dd.max()),
        "max_losing_streak": int(mx),
        "avg_bars": float(tr["bars"].mean()),
    }
