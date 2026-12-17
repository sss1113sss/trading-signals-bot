"""Backtest every strategy on free historical data and choose which ones the bot uses.

In-sample (IS): 2021-01 .. 2024-12, used to choose strategies.
Out-of-sample (OOS): 2025-01 .. last full month, never used for choosing, only to check.
Writes reports/RESULTS.md, reports/results.json and signals/selected.json.
"""
import json
import os
import sys

import pandas as pd

from signals import data
from signals.backtest import run, stats
from signals.strategies import STRATEGIES

SYMBOLS = os.getenv("SYMBOLS", "XAUUSD").split(",")
TIMEFRAMES = os.getenv("TIMEFRAMES", "1h,4h,1d").split(",")
SPLIT = pd.Timestamp(os.getenv("SPLIT", "2024-01-01"), tz="UTC")
START = os.getenv("START", "2018-01")
# Gold on MT5: spread ~0.20-0.40 $, commission ~0.07 $ per oz on ECN, plus slippage.
COST_ABS = float(os.getenv("COST_USD", "0.50"))  # round trip, $ per ounce


def cost_for(sym):
    return COST_ABS if data.is_fx(sym) else None

# A strategy (on one timeframe) is used only if, on IS data pooled over all markets:
MIN_TRADES = 60        # enough trades to mean something
MIN_PF = 1.2           # profit factor after fees
MIN_SHARE_POSITIVE = 0.6  # profitable on at least 60 % of the markets
# ...it is profitable in BOTH halves of the IS period (not one lucky stretch)...
HALF_MIN_PF = 1.05
# ...and on OOS data it still has PF >= 1.1, positive expectancy and enough trades.
OOS_MIN_PF = 1.1
OOS_MIN_TRADES = 30
# Candidates for a forward test: did well on 2024+ but failed the full check. The bot sends
# them marked as TEST so their live results can be watched (best on an MT5 demo account).
WATCH_MIN_OOS_PF = 1.3
WATCH_MIN_OOS_TRADES = 40
# Luck check: the same selection is run on random prices with gold's volatility.
# Whatever "passes" there is pure luck, so it shows how many false finds to expect.
RANDOM_RUNS = int(os.getenv("RANDOM_RUNS", "20"))


def _pf(s):
    return f"{s['profit_factor']:.2f} ({s['trades']})" if s.get("trades") else "—"


def pct(x, d=1):
    return "—" if x is None else f"{x * 100:.{d}f}%"


def main():
    hist = {}
    for s in SYMBOLS:
        print("loading", s)
        try:
            hist[s] = data.history(s, START)
            print(f"  {len(hist[s])} hourly bars {hist[s].index[0]} .. {hist[s].index[-1]}")
        except Exception as e:
            print(f"  {s} failed: {e}")
    if not hist:
        sys.exit("no data")

    for s, df in hist.items():  # seed the live bot's price store so it starts fast
        if data.is_fx(s) and df.attrs.get("source") == "dukascopy":
            os.makedirs(data.LIVE, exist_ok=True)
            df[df.index >= df.index[-1] - pd.Timedelta(days=750)].to_csv(
                os.path.join(data.LIVE, f"{s}_1h.csv.gz"), compression="gzip")
    rows, per_market = evaluate(hist, verbose=True)
    luck = random_control(hist)
    _save(rows, per_market, hist, luck)


def evaluate(hist, verbose=False):
    rows, per_market = [], {}
    mid = SPLIT - (SPLIT - min(df.index[0] for df in hist.values())) / 2
    for tf in TIMEFRAMES:
        frames = {s: data.resample(df, tf, "22h" if data.is_fx(s) else None) for s, df in hist.items()}
        for st in STRATEGIES:
            if st.tfs and tf not in st.tfs:
                continue
            is_tr, oos_tr, pos = [], [], 0
            for s, df in frames.items():
                tr = run(df, st, cost_abs=cost_for(s))
                if tr.empty:
                    continue
                tr["symbol"] = s
                a, b = tr[tr.entry_time < SPLIT], tr[tr.entry_time >= SPLIT]
                is_tr.append(a)
                oos_tr.append(b)
                si, so = stats(a), stats(b)
                per_market[f"{st.key}|{tf}|{s}"] = {"is": si, "oos": so}
                pos += si.get("expectancy", -1) > 0
            I = stats(pd.concat(is_tr)) if is_tr else {"trades": 0}
            ii = pd.concat(is_tr) if is_tr else pd.DataFrame()
            H1 = stats(ii[ii.entry_time < mid]) if len(ii) else {"trades": 0}
            H2 = stats(ii[ii.entry_time >= mid]) if len(ii) else {"trades": 0}
            oo = pd.concat(oos_tr) if oos_tr else pd.DataFrame()
            O = stats(oo) if len(oo) else {"trades": 0}
            O_long = stats(oo[oo.side == 1]) if len(oo) else {"trades": 0}
            O_short = stats(oo[oo.side == -1]) if len(oo) else {"trades": 0}
            share = pos / max(1, len(frames))
            chosen = (I["trades"] >= MIN_TRADES and I["profit_factor"] >= MIN_PF and I["expectancy"] > 0
                      and share >= MIN_SHARE_POSITIVE
                      and H1.get("profit_factor", 0) >= HALF_MIN_PF and H2.get("profit_factor", 0) >= HALF_MIN_PF)
            confirmed = (chosen and O["trades"] >= OOS_MIN_TRADES and O["profit_factor"] >= OOS_MIN_PF
                         and O["expectancy"] > 0)
            rows.append({"strategy": st.key, "name": st.name, "claim": st.claim, "tf": tf,
                         "is": I, "oos": O, "oos_long": O_long, "oos_short": O_short, "share_positive_is": share,
                         "chosen_is": chosen, "confirmed_oos": confirmed})
            if verbose:
                print(f"{tf:3s} {st.key:11s} IS n={I['trades']:5d} win={pct(I.get('winrate'),0):>4s} "
                  f"PF={I.get('profit_factor',0):.2f} | OOS n={O['trades']:4d} win={pct(O.get('winrate'),0):>4s} "
                  f"PF={O.get('profit_factor',0):.2f} {'USED' if confirmed else ''}")
    return rows, per_market


def random_control(hist):
    """Run the whole selection on random walks shaped like the real market."""
    import numpy as np
    found = []
    for k in range(RANDOM_RUNS):
        rng = np.random.default_rng(100 + k)
        fake = {}
        for s, df in hist.items():
            lr = np.log(df.close).diff().dropna().values
            r = rng.permutation(lr)  # same size of moves, order shuffled: no pattern left
            c = df.close.iloc[0] * np.exp(np.r_[0, np.cumsum(r)])
            body_hi = (df.high / df[["open", "close"]].max(axis=1)).values
            body_lo = (df.low / df[["open", "close"]].min(axis=1)).values
            o = np.r_[c[0], c[:-1]]
            f = pd.DataFrame({"open": o, "close": c, "volume": 1.0,
                              "high": np.maximum(o, c) * rng.permutation(body_hi),
                              "low": np.minimum(o, c) * rng.permutation(body_lo)}, index=df.index)
            fake[s] = f
        rows, _ = evaluate(fake)
        hits = [f"{r['strategy']}|{r['tf']}" for r in rows if r["confirmed_oos"]]
        print(f"random run {k + 1}: passed {hits or 'nothing'}")
        found.append(hits)
    return found


def _save(rows, per_market, hist, luck):
    os.makedirs("reports", exist_ok=True)
    json.dump({"symbols": list(hist), "split": str(SPLIT.date()), "rows": rows, "per_market": per_market,
               "random_control": luck},
              open("reports/results.json", "w"), indent=1, default=str)
    selected = [{"strategy": r["strategy"], "tf": r["tf"],
                 "oos_winrate": r["oos"]["winrate"], "oos_pf": r["oos"]["profit_factor"],
                 "oos_expectancy": r["oos"]["expectancy"], "oos_trades": r["oos"]["trades"]}
                for r in rows if r["confirmed_oos"]]
    watch = [{"strategy": r["strategy"], "tf": r["tf"],
              "oos_winrate": r["oos"]["winrate"], "oos_pf": r["oos"]["profit_factor"],
              "oos_expectancy": r["oos"]["expectancy"], "oos_trades": r["oos"]["trades"],
              "is_pf": r["is"].get("profit_factor"), "test": True}
             for r in rows if not r["confirmed_oos"] and r["oos"].get("trades", 0) >= WATCH_MIN_OOS_TRADES
             and r["oos"]["profit_factor"] >= WATCH_MIN_OOS_PF and r["oos"]["expectancy"] > 0]
    json.dump({"symbols": list(hist), "selected": selected, "watch": watch},
              open("signals/selected.json", "w"), indent=1)
    write_md(rows, hist, luck)


def write_md(rows, hist, luck):
    first = min(df.index[0] for df in hist.values()).date()
    last = max(df.index[-1] for df in hist.values()).date()
    src = ", ".join(f"{s}: {df.attrs.get('source', 'файлы')}" for s, df in hist.items())
    from signals import gold
    gaps = sorted(set(gold.FAILED))
    bh = []
    for s, df in hist.items():
        a = df[df.index >= SPLIT]
        if len(a):
            bh.append(f"{s} {a.close.iloc[0]:.0f} → {a.close.iloc[-1]:.0f} ({(a.close.iloc[-1] / a.close.iloc[0] - 1) * 100:+.0f}%)")
    cost = f"спред+комиссия {COST_ABS:.2f} $ за унцию на сделку" if any(data.is_fx(s) for s in hist) else \
        "комиссия 0.1% + проскальзывание 0.02% с каждой стороны"
    L = ["# Результаты проверки стратегий", "",
         f"Рынки: {', '.join(hist)} (бесплатные данные: {src}). Период: {first} — {last}.",
         f"Обучение (IS): до {SPLIT.date()}, проверка (OOS): после. Издержки: {cost}.",
         f"Для сравнения, просто держать на проверочном периоде: {'; '.join(bh)}.",
         f"Не скачались файлы: {', '.join(gaps)}." if gaps else "Все файлы данных скачались.",
         "Сигнал по закрытию свечи, вход по открытию следующей. Если в одной свече задеты и стоп и тейк, считается стоп.", "",
         "**Винрейт без прибыли ничего не значит.** Смотрите на PF (профит-фактор: >1 значит в плюсе) "
         "и матожидание (средний результат сделки после комиссий).", "",
         "| Стратегия | ТФ | Что обещают | Винрейт OOS | Нужно для нуля | PF OOS | PF лонги / шорты | Матожидание OOS | Макс. просадка OOS | Сделок OOS | PF IS | Используется |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in sorted(rows, key=lambda r: (-r["confirmed_oos"], -(r["oos"].get("profit_factor") or 0))):
        I, O = r["is"], r["oos"]
        if not O.get("trades"):
            continue
        L.append(f"| {r['name']} | {r['tf']} | {r['claim']} | {pct(O['winrate'],0)} | {pct(O['breakeven_winrate'],0)} | "
                 f"{O['profit_factor']:.2f} | {_pf(r['oos_long'])} / {_pf(r['oos_short'])} | {pct(O['expectancy'],2)} | {pct(O['max_drawdown'],0)} | {O['trades']} | "
                 f"{I.get('profit_factor',0):.2f} | {'да' if r['confirmed_oos'] else 'нет'} |")
    n_cand = len(rows)
    n_luck = sum(len(x) for x in luck)
    L += ["", "## Проверка на удачу", "",
          f"Тот же отбор прогнан на {len(luck)} наборах случайных цен с такой же волатильностью, как у реального рынка. "
          f"Там заработать нельзя, поэтому всё, что «прошло», — случайность. "
          f"Прошло в среднем {n_luck / max(1, len(luck)):.1f} из {n_cand} вариантов за прогон."]
    for k, x in enumerate(luck, 1):
        L.append(f"- прогон {k}: {', '.join(x) if x else 'ничего'}")
    hi = [r for r in rows if (r["oos"].get("winrate") or 0) >= 0.9 and r["oos"]["trades"] >= 20]
    L += ["", "## Есть ли стратегии с винрейтом выше 90%?", ""]
    if hi:
        for r in hi:
            O = r["oos"]
            L.append(f"- {r['name']} ({r['tf']}, {O['trades']} сделок): винрейт {pct(O['winrate'],0)}, PF {O['profit_factor']:.2f}, "
                     f"матожидание {pct(O['expectancy'],2)}, просадка {pct(O['max_drawdown'],0)}.")
    else:
        L.append("- Ни одна стратегия не дала 90% на проверочных данных.")
    open("reports/RESULTS.md", "w").write("\n".join(L) + "\n")


if __name__ == "__main__":
    main()
