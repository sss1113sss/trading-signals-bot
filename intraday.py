"""Would the same strategies work on gold M1 / M5 / M15?

Downloads free Dukascopy minute candles (XAUUSD, Bid) from START to yesterday, builds
1, 5 and 15 minute bars and backtests every strategy with the same engine as research.py.
It also tests a rule like the one in many signal channels (trend + ADX + RSI, stop 1 ATR,
target 2 ATR) and the cost of arriving late: a signal acted on 2 bars after it fired,
which is what a scheduled GitHub Actions run gives at best.

Writes reports/INTRADAY.md. Nothing here changes the live bot.
"""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from signals import gold
from signals import indicators as ta
from signals.backtest import run, stats
from signals.strategies import STRATEGIES, Rules, Strategy

START = date.fromisoformat(os.getenv("START", "2025-01-01"))
SPLIT = pd.Timestamp(os.getenv("SPLIT", "2026-01-01"), tz="UTC")
TFS = os.getenv("TFS", "1m,5m,15m").split(",")
COSTS = (0.50, 0.20)   # round trip per oz: typical retail spread + commission, and a tight ECN account
DELAY = 2              # bars


def channel_rule(df):
    """Trend (EMA 50 / EMA 200) + ADX > 25 + RSI 14 crossing 50: stop 1 ATR, target 2 ATR (R:R 1:2)."""
    c = df["close"]
    e50, e200, r, a = ta.ema(c, 50), ta.ema(c, 200), ta.rsi(c, 14), ta.adx(df, 14)
    up = (e50 > e200) & (a > 25) & (r > 50) & (r.shift(1) <= 50)
    dn = (e50 < e200) & (a > 25) & (r < 50) & (r.shift(1) >= 50)
    return Rules(long=up, short=dn, atr=ta.atr(df, 14))


CHANNEL = Strategy("channel_rr2", "Тренд + ADX + RSI, R:R 1:2 (как в каналах)", "«75% confidence»",
                   "стоп 1 ATR, тейк 2 ATR", channel_rule, sl_atr=1, tp_atr=2, max_bars=120)


def delayed(st, d):
    def build(df):
        r = st.build(df)
        sh = lambda s: None if s is None else s.shift(d)
        return Rules(long=r.long.shift(d).fillna(False).astype(bool), short=r.short.shift(d).fillna(False).astype(bool),
                     exit_long=r.exit_long, exit_short=r.exit_short, atr=sh(r.atr),
                     sl_dist=sh(r.sl_dist), tp_dist=sh(r.tp_dist))
    return Strategy(st.key + f"_late{d}", st.name + f" (вход на {d} свечи позже)", st.claim, st.exit_text, build,
                    st.sl_atr, st.tp_atr, st.max_bars, st.tags, st.tfs)


def day(d):
    t0 = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
    url = f"{gold.BASE.format(sym='XAUUSD')}/{d.year}/{d.month - 1:02d}/{d.day:02d}/BID_candles_min_1.bi5"
    return gold._candles(gold._get(url), t0)


def minutes():
    days = [START + timedelta(i) for i in range((date.today() - START).days)]
    days = [d for d in days if d.weekday() != 5]
    with ThreadPoolExecutor(6) as ex:
        rows = [r for rs in ex.map(day, days) for r in rs]
    print(f"{len(days)} days, {len(rows)} minute candles, {len(gold.FAILED)} files failed", flush=True)
    return gold._df(rows)


def with_cost(tr, df, cost):
    if len(tr) == 0:
        return tr
    entry = df["open"].reindex(tr["entry_time"]).values
    out = tr.copy()
    out["net"] = out["gross"] - cost / entry
    return out


def pf(tr):
    s = stats(tr)
    return s.get("profit_factor", 0.0) if s["trades"] else None


def main():
    m1 = minutes()
    rows = []
    for tf in TFS:
        df = m1 if tf == "1m" else m1.resample(tf.replace("m", "min")).agg(
            {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}).dropna()
        strats = [s for s in STRATEGIES if s.tfs is None] + [CHANNEL]
        strats += [delayed(s, DELAY) for s in strats]
        for st in strats:
            tr = run(df, st, cost_abs=0.0)
            if len(tr) < 30:
                continue
            row = {"tf": tf, "key": st.key, "name": st.name, "trades": len(tr)}
            for cost in COSTS:
                t = with_cost(tr, df, cost)
                s = stats(t)
                row[f"wr_{cost}"], row[f"pf_{cost}"] = s["winrate"], s["profit_factor"]
                row[f"exp_usd_{cost}"] = float((t["net"] * df["open"].reindex(t["entry_time"]).values).mean())
                row[f"dd_{cost}"] = s["max_drawdown"]
                row[f"pf_h1_{cost}"] = pf(t[t.entry_time < SPLIT])
                row[f"pf_h2_{cost}"] = pf(t[t.entry_time >= SPLIT])
            rows.append(row)
            print(f"{tf} {st.key}: {len(tr)} trades, PF {row['pf_0.5']:.2f} at 0.50$, {row['pf_0.2']:.2f} at 0.20$",
                  flush=True)
    os.makedirs("reports", exist_ok=True)
    json.dump(rows, open("reports/intraday.json", "w"), indent=1, default=float)
    write_md(rows, m1)


def f2(x):
    return "—" if x is None else f"{x:.2f}"


def write_md(rows, m1):
    L = ["# Золото на M1 / M5 / M15: проверка на истории", "",
         f"Данные: Dukascopy XAUUSD Bid, минутные свечи {m1.index[0]:%Y-%m-%d} – {m1.index[-1]:%Y-%m-%d}. "
         f"Издержки на сделку: 0.50 $ (обычный счёт) и 0.20 $ (ECN) за унцию. "
         f"PF выше 1 значит прибыль. «Поздно» означает вход на {DELAY} свечи позже сигнала.", ""]
    for tf in TFS:
        rs = sorted((r for r in rows if r["tf"] == tf), key=lambda r: -r["pf_0.5"])
        if not rs:
            continue
        L += [f"## {tf}", "", "| Стратегия | Сделок | Винрейт | PF 0.50 $ | PF 0.20 $ | PF 2025 / 2026 (0.50 $) | $ за сделку (0.50 $) |",
              "|---|---|---|---|---|---|---|"]
        for r in rs:
            L.append(f"| {r['name']} | {r['trades']} | {r['wr_0.5']:.0%} | {r['pf_0.5']:.2f} | {r['pf_0.2']:.2f} | "
                     f"{f2(r['pf_h1_0.5'])} / {f2(r['pf_h2_0.5'])} | {r['exp_usd_0.5']:+.2f} |")
        L.append("")
    ok = [r for r in rows if r["pf_0.5"] >= 1.2 and (r["pf_h1_0.5"] or 0) >= 1.05 and (r["pf_h2_0.5"] or 0) >= 1.05]
    L += ["## Итог", "", ("Прибыльны в оба года при издержках 0.50 $: " + ", ".join(f"{r['name']} ({r['tf']})" for r in ok))
          if ok else "Ни одна стратегия не была прибыльной в оба года при издержках 0.50 $ (PF ≥ 1.2, каждый год ≥ 1.05).",
          "", f"Не скачались дни (файлов): {len(gold.FAILED)}."]
    open("reports/INTRADAY.md", "w").write("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    main()
