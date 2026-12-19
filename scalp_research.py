"""Scalping signals on 1 / 3 / 5 / 15 minutes: which rules survive real costs?

Open data only, no keys:
  XAUUSD  Dukascopy minute candles (Bid), 2021 -> yesterday
  BTCUSDT, ETHUSDT  Binance USD-M futures minute klines (data.binance.vision), 2021 -> yesterday

Every signal uses a fixed risk:reward of 1:2 (stop S, target 2S), like the signal bots users
see in Telegram, so the win rate needed to break even is about 33 % plus costs.

Honest test design (decided before looking at results):
  discovery   2021-01 .. 2023-12   rules are judged here
  validation  2024                  must still work here
  test        2025-01 .. now        never used for choosing; reported as is
A rule is "for the bot" only if PF >= 1.15 in discovery, >= 1.10 in validation and >= 1.05 in
test, each with >= 60 trades, at the realistic cost. Random entries with the same stop/target
are run as a control: if random entries pass, the bar is too low.

Output: reports/SCALP.md, reports/scalp.json (all rows), reports/scalp_conf.json
(win rate by timeframe, rule and session for the bot's Confidence line).
"""
import io
import json
import os
import pickle
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import requests

from signals import gold
from signals import indicators as ta
from signals.backtest import run, stats
from signals.strategies import Rules, Strategy

START = date.fromisoformat(os.getenv("START", "2021-01-01"))
VAL = pd.Timestamp("2024-01-01", tz="UTC")
TEST = pd.Timestamp("2025-01-01", tz="UTC")
TFS = os.getenv("TFS", "1m,3m,5m,15m").split(",")
ASSETS = os.getenv("ASSETS", "XAUUSD,BTCUSDT,ETHUSDT").split(",")
CACHE = os.getenv("CACHE", "data/m1cache")
# round-trip cost. Gold: price units per oz (0.40 = 35-point spread + slippage; 0.20 = ECN).
# Crypto: fraction of price (0.10 % = taker both sides + slippage; 0.04 % = maker).
COST = {"XAUUSD": (0.40, 0.20), "BTCUSDT": (0.001, 0.0004), "ETHUSDT": (0.001, 0.0004)}
MAX_BARS = {"1m": 60, "3m": 40, "5m": 36, "15m": 32}
RR = 2.0

S = requests.Session()
S.headers.update({"User-Agent": "Mozilla/5.0 (signals-bot research)"})


# ---------------------------------------------------------------- data

def _cache(name):
    os.makedirs(CACHE, exist_ok=True)
    return os.path.join(CACHE, name + ".pkl")


def _months(start, end):
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def _gold_day(d):
    t0 = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
    url = f"{gold.BASE.format(sym='XAUUSD')}/{d.year}/{d.month - 1:02d}/{d.day:02d}/BID_candles_min_1.bi5"
    return gold._candles(gold._get(url), t0)


def gold_minutes():
    today = date.today()
    parts = []
    for y, m in _months(START, today):
        m0 = date(y, m, 1)
        m1 = date(y + (m == 12), m % 12 + 1, 1)
        complete = m1 <= today - timedelta(days=2)
        p = _cache(f"XAUUSD-{y}-{m:02d}")
        if complete and os.path.exists(p):
            parts.append(pickle.load(open(p, "rb")))
            continue
        days = [m0 + timedelta(i) for i in range((min(m1, today) - m0).days)]
        days = [d for d in days if d.weekday() != 5]
        n0 = len(gold.FAILED)
        with ThreadPoolExecutor(8) as ex:
            rows = [r for rs in ex.map(_gold_day, days) for r in rs]
        df = gold._df(rows) if rows else None
        print(f"XAUUSD {y}-{m:02d}: {0 if df is None else len(df)} bars, {len(gold.FAILED) - n0} files failed", flush=True)
        if df is not None:
            parts.append(df)
            if complete and len(gold.FAILED) == n0:
                pickle.dump(df, open(p, "wb"))
    return pd.concat(parts).sort_index()


def _bn_zip(url):
    for k in range(4):
        try:
            r = S.get(url, timeout=60)
            if r.status_code == 404:
                return None
            r.raise_for_status()
            z = zipfile.ZipFile(io.BytesIO(r.content))
            raw = pd.read_csv(z.open(z.namelist()[0]), header=None)
            if not str(raw.iloc[0, 0]).isdigit():  # newer files have a header row
                raw = raw.iloc[1:]
            raw = raw.iloc[:, :6].astype(float)
            raw.columns = ["time", "open", "high", "low", "close", "volume"]
            t = raw["time"].astype("int64")
            unit = "us" if t.iloc[0] > 10 ** 14 else "ms"
            raw.index = pd.to_datetime(t, unit=unit, utc=True)
            return raw.drop(columns="time")
        except Exception as e:  # noqa: BLE001
            print(f"  {url.rsplit('/', 1)[-1]}: {type(e).__name__}", flush=True)
            time.sleep(3 * (k + 1))
    return None


def binance_minutes(sym):
    base = "https://data.binance.vision/data/futures/um"
    today = date.today()
    parts = []
    for y, m in _months(START, today):
        m1 = date(y + (m == 12), m % 12 + 1, 1)
        p = _cache(f"{sym}-{y}-{m:02d}")
        if os.path.exists(p):
            parts.append(pickle.load(open(p, "rb")))
            continue
        df = _bn_zip(f"{base}/monthly/klines/{sym}/1m/{sym}-1m-{y}-{m:02d}.zip")
        if df is not None:
            pickle.dump(df, open(p, "wb"))
        else:  # this month (or a monthly file not out yet): daily files
            days = [date(y, m, 1) + timedelta(i) for i in range((min(m1, today) - date(y, m, 1)).days)]
            with ThreadPoolExecutor(8) as ex:
                ds = [d for d in ex.map(lambda d: _bn_zip(f"{base}/daily/klines/{sym}/1m/{sym}-1m-{d}.zip"), days)
                      if d is not None]
            df = pd.concat(ds) if ds else None
        if df is not None:
            parts.append(df)
    out = pd.concat(parts).sort_index()
    out = out[~out.index.duplicated()]
    print(f"{sym}: {len(out)} minute bars {out.index[0]:%Y-%m-%d} .. {out.index[-1]:%Y-%m-%d}", flush=True)
    return out


def resample(m1, tf):
    if tf == "1m":
        return m1
    return m1.resample(tf.replace("m", "min"), label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}).dropna()


# ---------------------------------------------------------------- rules

def session_of(idx):
    """Session by UTC hour: asia 22-07, london 07-13, ny 13-22 (overlap counted as ny)."""
    h = idx.hour
    return np.where((h >= 7) & (h < 13), "london", np.where((h >= 13) & (h < 22), "ny", "asia"))


def active(idx):
    h = idx.hour
    return pd.Series((h >= 7) & (h < 20), index=idx)


def _rules(df, up, dn, sl_mult, sl=None):
    a = ta.atr(df, 14)
    sld = (sl if sl is not None else sl_mult * a)
    return Rules(long=up.fillna(False).astype(bool), short=dn.fillna(False).astype(bool), atr=a,
                 sl_dist=sld, tp_dist=RR * sld)


def htf_trend(df, rule="1h"):
    """+1 / -1 from the last CLOSED hour: EMA 50 vs EMA 200 on hour bars (no look-ahead)."""
    h = df["close"].resample(rule, label="left", closed="left").last().dropna()
    d = np.sign(ta.ema(h, 50) - ta.ema(h, 200))
    d.index = d.index + pd.Timedelta(rule)  # known only once the hour has closed
    return d.reindex(df.index, method="ffill")


def r_channel(df, sl_mult, sess):
    c = df["close"]
    e50, e200, r, a = ta.ema(c, 50), ta.ema(c, 200), ta.rsi(c, 14), ta.adx(df, 14)
    up = (e50 > e200) & (a > 25) & (r > 50) & (r.shift() <= 50)
    dn = (e50 < e200) & (a > 25) & (r < 50) & (r.shift() >= 50)
    return up & sess, dn & sess


def r_htf_pullback(df, sl_mult, sess):
    c = df["close"]
    tr = htf_trend(df)
    e20, r = ta.ema(c, 20), ta.rsi(c, 14)
    touched_up = df["low"].rolling(3).min() <= e20
    touched_dn = df["high"].rolling(3).max() >= e20
    up = (tr > 0) & touched_up & (c > e20) & (r > 50) & (r.shift() <= 50)
    dn = (tr < 0) & touched_dn & (c < e20) & (r < 50) & (r.shift() >= 50)
    return up & sess, dn & sess


def r_ema_cross(df, sl_mult, sess):
    c = df["close"]
    f, s, t = ta.ema(c, 9), ta.ema(c, 21), ta.ema(c, 200)
    up = (f > s) & (f.shift() <= s.shift()) & (c > t)
    dn = (f < s) & (f.shift() >= s.shift()) & (c < t)
    return up & sess, dn & sess


def r_donchian(df, sl_mult, sess):
    c = df["close"]
    hi, lo = df["high"].rolling(20).max().shift(), df["low"].rolling(20).min().shift()
    tr = htf_trend(df)
    up = (c > hi) & (c.shift() <= hi.shift()) & (tr > 0)
    dn = (c < lo) & (c.shift() >= lo.shift()) & (tr < 0)
    return up & sess, dn & sess


def r_momentum(df, sl_mult, sess):
    c, o = df["close"], df["open"]
    a, x, e50 = ta.atr(df, 14).shift(), ta.adx(df, 14), ta.ema(c, 50)
    body = c - o
    up = (body > 1.5 * a) & (c > e50) & (e50 > e50.shift(5)) & (x > 20)
    dn = (-body > 1.5 * a) & (c < e50) & (e50 < e50.shift(5)) & (x > 20)
    return up & sess, dn & sess


def r_squeeze(df, sl_mult, sess):
    c = df["close"]
    lo, mid, hi = ta.bollinger(c, 20, 2)
    w = (hi - lo) / mid
    tight = w.shift() <= w.rolling(240).quantile(0.10).shift()
    tr = htf_trend(df)
    up = tight & (c > hi) & (tr >= 0)
    dn = tight & (c < lo) & (tr <= 0)
    return up & sess, dn & sess


def r_vwap(df, sl_mult, sess):
    c = df["close"]
    tp = (df["high"] + df["low"] + c) / 3
    day = df.index.floor("D")
    v = df["volume"].replace(0, np.nan).fillna(1.0)
    vw = (tp * v).groupby(day).cumsum() / v.groupby(day).cumsum()
    tr = htf_trend(df)
    up = (tr > 0) & (df["low"] <= vw) & (c > vw) & (c > df["open"])
    dn = (tr < 0) & (df["high"] >= vw) & (c < vw) & (c < df["open"])
    return up & sess, dn & sess


def r_orb(tz, hh, mm, minutes=15, window=150):
    """Opening range breakout: range of the first `minutes` after hh:mm local time, first close
    outside it within `window` minutes. Stop: the other side of the range (0.5..2 ATR)."""
    def build(df, sl_mult, sess):
        loc = df.index.tz_convert(tz)
        mins = pd.Series(loc.hour * 60 + loc.minute, index=df.index) - (hh * 60 + mm)
        day = pd.Series(loc.date, index=df.index)
        in_rng = (mins >= 0) & (mins < minutes)
        rh = df["high"].where(in_rng).groupby(day).transform("max")
        rl = df["low"].where(in_rng).groupby(day).transform("min")
        after = (mins >= minutes) & (mins < minutes + window)
        c = df["close"]
        up0 = after & (c > rh)
        dn0 = after & (c < rl)
        first_up = up0 & (up0.astype(int).groupby(day).cumsum() == 1)
        first_dn = dn0 & (dn0.astype(int).groupby(day).cumsum() == 1)
        return first_up, first_dn, (rh - rl)
    build.orb = True
    return build


def r_random(seed):
    def build(df, sl_mult, sess):
        rng = np.random.default_rng(seed)
        p = 1 / 300
        x = rng.random(len(df))
        up = pd.Series(x < p / 2, index=df.index)
        dn = pd.Series((x >= p / 2) & (x < p), index=df.index)
        return up & sess, dn & sess
    return build


RULES = {
    "channel": ("Тренд + ADX + RSI (как в каналах)", r_channel),
    "htf_pullback": ("Откат к EMA 20 по тренду часового графика", r_htf_pullback),
    "ema_cross": ("Пересечение EMA 9/21 по EMA 200", r_ema_cross),
    "donchian": ("Пробой 20 свечей по тренду часового графика", r_donchian),
    "momentum": ("Сильная свеча по тренду", r_momentum),
    "squeeze": ("Пробой после сжатия Боллинджера", r_squeeze),
    "vwap": ("Отскок от VWAP по тренду", r_vwap),
    "orb_london": ("Пробой первых 15 минут Лондона", r_orb("Europe/London", 8, 0)),
    "orb_comex": ("Пробой первых 15 минут COMEX (Нью-Йорк 8:20)", r_orb("America/New_York", 8, 20)),
    "orb_ny": ("Пробой первых 15 минут Нью-Йорка (9:30)", r_orb("America/New_York", 9, 30)),
    "random_1": ("Случайный вход (контроль)", r_random(1)),
    "random_2": ("Случайный вход (контроль)", r_random(2)),
    "random_3": ("Случайный вход (контроль)", r_random(3)),
}


def make(key, sl_mult, use_sess, tf):
    name, fn = RULES[key]

    def build(df):
        sess = active(df.index) if use_sess else pd.Series(True, index=df.index)
        out = fn(df, sl_mult, sess)
        if getattr(fn, "orb", False):
            up, dn, width = out
            a = ta.atr(df, 14)
            sl = width.clip(lower=0.5 * a, upper=2.0 * a)
            return _rules(df, up, dn, sl_mult, sl=sl)
        up, dn = out
        return _rules(df, up, dn, sl_mult)

    tag = f"{key}|sl{sl_mult}|{'sess' if use_sess else 'all'}"
    return Strategy(tag, name, "", f"стоп {sl_mult} ATR, тейк {RR * sl_mult:g} ATR", build,
                    max_bars=MAX_BARS[tf])


def variants():
    for key in RULES:
        orb = getattr(RULES[key][1], "orb", False)
        for sl in ((1.0,) if orb else (1.0, 1.5)):
            for use_sess in ((False,) if orb else (True, False)):
                yield key, sl, use_sess


# ---------------------------------------------------------------- evaluation

def cost_frac(asset, cost, df, tr):
    if asset == "XAUUSD":
        return cost / df["open"].reindex(tr["entry_time"]).values
    return cost


def with_cost(tr, asset, cost, df):
    t = tr.copy()
    t["net"] = t["gross"] - cost_frac(asset, cost, df, tr)
    return t


def pf(t):
    if len(t) == 0:
        return None
    w, l = t["net"][t["net"] > 0].sum(), -t["net"][t["net"] <= 0].sum()
    return float(w / l) if l > 0 else 99.0


def part(t, a, b):
    return t[(t.entry_time >= a) & (t.entry_time < b)] if len(t) else t


def evaluate(asset, m1):
    rows, trades_keep = [], {}
    end = pd.Timestamp.now(tz="UTC")
    lo = pd.Timestamp(START, tz="UTC")
    for tf in TFS:
        df = resample(m1, tf)
        for key, sl, use_sess in variants():
            st = make(key, sl, use_sess, tf)
            t0 = time.time()
            tr = run(df, st, cost_abs=0.0)
            if len(tr) < 30:
                continue
            row = {"asset": asset, "tf": tf, "rule": key, "name": st.name, "sl": sl, "sess": use_sess,
                   "trades": len(tr)}
            for ci, cost in enumerate(COST[asset]):
                t = with_cost(tr, asset, cost, df)
                sfx = "" if ci == 0 else "_low"
                for nm, a, b in (("disc", lo, VAL), ("val", VAL, TEST), ("test", TEST, end)):
                    p = part(t, a, b)
                    row[f"n_{nm}"] = len(p)
                    row[f"pf_{nm}{sfx}"] = pf(p)
                    row[f"wr_{nm}{sfx}"] = float((p["net"] > 0).mean()) if len(p) else None
                row[f"pf_all{sfx}"] = pf(t)
                row[f"wr_all{sfx}"] = float((t["net"] > 0).mean())
            row["tp_rate_test"] = float((part(tr, TEST, end)["why"] == "target").mean()) if row["n_test"] else None
            row["pass"] = passes(row)
            rows.append(row)
            if not key.startswith("random"):
                trades_keep[(tf, st.key)] = (tr, df)
            print(f"{asset} {tf} {st.key}: {len(tr)} tr, PF disc/val/test "
                  f"{f2(row['pf_disc'])}/{f2(row['pf_val'])}/{f2(row['pf_test'])} ({time.time() - t0:.0f}s)", flush=True)
    return rows, trades_keep


def passes(r):
    ok = lambda k, v, n: r.get(k) is not None and r[k] >= v and r[f"n_{n}"] >= 60
    return bool(ok("pf_disc", 1.15, "disc") and ok("pf_val", 1.10, "val") and ok("pf_test", 1.05, "test"))


def chosen_before_test(r):
    return bool((r.get("pf_disc") or 0) >= 1.15 and (r.get("pf_val") or 0) >= 1.10
                and r["n_disc"] >= 60 and r["n_val"] >= 60)


def conf_table(asset, rows, keep):
    """Win rate (target hit before stop, after costs) in 2024+ by tf / rule variant / session.
    This is what the bot prints as Confidence: how often such a signal won, not a guess."""
    out = {}
    for r in rows:
        if r["rule"].startswith("random"):
            continue
        tag = f"{r['rule']}|sl{r['sl']}|{'sess' if r['sess'] else 'all'}"
        tr, df = keep[(r["tf"], tag)]
        t = with_cost(tr, asset, COST[asset][0], df)
        t = t[t.entry_time >= VAL]
        if len(t) < 30:
            continue
        ses = session_of(pd.DatetimeIndex(t["entry_time"]))
        d = {"all": [round(float((t["net"] > 0).mean()), 3), int(len(t)), round(pf(t) or 0, 2)]}
        for s in ("asia", "london", "ny"):
            p = t[ses == s]
            if len(p) >= 20:
                d[s] = [round(float((p["net"] > 0).mean()), 3), int(len(p)), round(pf(p) or 0, 2)]
        out[f"{asset}|{r['tf']}|{tag}"] = d
    return out


def f2(x):
    return "—" if x is None else f"{x:.2f}"


def pct(x):
    return "—" if x is None else f"{x:.0%}"


def write_md(rows, info):
    L = ["# Скальпинг-сигналы 1 / 3 / 5 / 15 минут: проверка на открытых данных", "",
         "Каждый сигнал со стопом S и тейком 2S (R:R 1:2), как в Telegram-ботах сигналов. "
         "Без издержек для прибыли нужен винрейт выше 33 %, с издержками больше.", "",
         "Данные: " + "; ".join(info), "",
         "Издержки на сделку: золото 0.40 $ за унцию (спред 35 пунктов + проскальзывание), "
         "в скобках 0.20 $ (ECN). Крипта 0.10 % (тейкер), в скобках 0.04 %.", "",
         "Периоды: подбор 2021–2023, проверка 2024, тест 2025–2026. Тест в выборе не участвовал. "
         "PF выше 1 значит прибыль.", ""]
    passed = [r for r in rows if r["pass"] and not r["rule"].startswith("random")]
    ctrl = [r for r in rows if r["rule"].startswith("random")]
    pre = [r for r in rows if chosen_before_test(r) and not r["rule"].startswith("random")]
    L += ["## Итог", ""]
    if passed:
        L.append("Прошли все три периода при реальных издержках:")
        for r in sorted(passed, key=lambda r: -(r["pf_test"] or 0)):
            L.append(f"- {r['asset']} {r['tf']}: {r['name']}, стоп {r['sl']} ATR"
                     f"{', только 07–20 UTC' if r['sess'] else ''}: PF {f2(r['pf_disc'])} / {f2(r['pf_val'])} / "
                     f"{f2(r['pf_test'])}, винрейт в тесте {pct(r['wr_test'])}, сделок в тесте {r['n_test']}")
    else:
        L.append("Ни одно правило не прошло все три периода при реальных издержках.")
    L += ["", f"Выбрано бы до теста (подбор и проверка пройдены): {len(pre)}; из них прибыльны в тесте "
          f"(PF ≥ 1.05): {sum(1 for r in pre if (r['pf_test'] or 0) >= 1.05)}.",
          f"Случайные входы (контроль): прошли отбор {sum(1 for r in ctrl if chosen_before_test(r))} из {len(ctrl)}, "
          f"средний PF в тесте {np.mean([r['pf_test'] or 0 for r in ctrl]):.2f}.", ""]
    for asset in sorted({r["asset"] for r in rows}):
        for tf in TFS:
            rs = [r for r in rows if r["asset"] == asset and r["tf"] == tf]
            if not rs:
                continue
            rs.sort(key=lambda r: -((r["pf_disc"] or 0) + (r["pf_val"] or 0)))
            L += [f"## {asset} {tf}", "",
                  "| Правило | Стоп | Часы | Сделок | PF 2021–23 | PF 2024 | PF 2025–26 | Винрейт 2025–26 | PF 2025–26 дешёвый счёт |",
                  "|---|---|---|---|---|---|---|---|---|"]
            for r in rs[:14]:
                L.append(f"| {r['name']} | {r['sl']} ATR | {'07–20 UTC' if r['sess'] else 'все'} | {r['trades']} | "
                         f"{f2(r['pf_disc'])} | {f2(r['pf_val'])} | {f2(r['pf_test'])} | {pct(r['wr_test'])} | "
                         f"{f2(r['pf_test_low'])} |")
            L.append("")
    open("reports/SCALP.md", "w").write("\n".join(L) + "\n")
    print("\n".join(L[:40]))


def main():
    os.makedirs("reports", exist_ok=True)
    rows, conf, info = [], {}, []
    for asset in ASSETS:
        t0 = time.time()
        try:
            m1 = gold_minutes() if asset == "XAUUSD" else binance_minutes(asset)
        except Exception as e:  # noqa: BLE001
            print(f"{asset}: data failed: {e!r}", flush=True)
            continue
        info.append(f"{asset} {m1.index[0]:%Y-%m-%d} – {m1.index[-1]:%Y-%m-%d}, {len(m1)} минутных свечей"
                    + (f", не скачано файлов: {len(gold.FAILED)}" if asset == "XAUUSD" else ""))
        print(f"{asset}: data ready in {time.time() - t0:.0f}s", flush=True)
        rs, keep = evaluate(asset, m1)
        rows += rs
        conf.update(conf_table(asset, rs, keep))
        json.dump(rows, open("reports/scalp.json", "w"), indent=1, default=float)
        json.dump(conf, open("reports/scalp_conf.json", "w"), indent=1)
        write_md(rows, info)


if __name__ == "__main__":
    main()
