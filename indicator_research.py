"""Honest history check of three TradingView indicators the user sent, and of one improved version.

Indicators (Pine Script, sent 2026-12-19):
  SA  - "Shoh Ake Bank Strategy v1 Pro": swing liquidity sweep + displacement candle, SL 1.5 ATR, TP 1R/2R/3R
  DTC - "DTC v1.36": EMA 30..60 fan lines up -> signal, SL 0.25 % of price, TP 1x..4x the stop
  ZZ  - "XAD-style ZigZag": 190-bar channel extremes. 'Historical' mode moves the mark after the fact
        (repaints); 'Confirmed' mode keeps it and stops out at the extreme.
  SWP - improved version: sweep of a confirmed swing + displacement, stop beyond the swept extreme,
        trend filter, London/NY hours, skip trades whose risk is too small for the spread.

Every signal is evaluated as the bar closes, with no look-ahead: swings are known only after their
right-hand bars closed, higher-timeframe trend uses the last CLOSED higher bar. Entry at the signal
bar's close. Inside a bar, when stop and target could both be hit, the stop counts first.
Costs: XAUUSD 0.40 $/oz round trip (spread 35 points + slippage), 0.20 $ for a cheap ECN account.
Periods: 2021-2023 (pick), 2024 (check), 2025-2026 (test, never used for picking).
"""
import json
import os
import time

import numpy as np
import pandas as pd

from scalp_research import gold_minutes, resample

VAL = pd.Timestamp("2024-01-01", tz="UTC")
TEST = pd.Timestamp("2025-01-01", tz="UTC")
COSTS = (0.40, 0.20)
OUT_MD = "reports/INDICATORS.md"
OUT_JSON = "reports/indicators.json"
TFS = os.getenv("TFS", "1m,5m,15m,1h").split(",")
MAXB = {"1m": 600, "5m": 400, "15m": 300, "30m": 250, "1h": 200}
OUT_MD = os.getenv("OUT_MD", OUT_MD)
OUT_JSON = os.getenv("OUT_JSON", OUT_JSON)


# ------------------------------------------------------------------ indicators

def ema(x, n):
    return pd.Series(x).ewm(span=n, adjust=False).mean().values


def rma(x, n):
    return pd.Series(x).ewm(alpha=1.0 / n, adjust=False).mean().values


def atr(h, l, c, n=14):
    pc = np.r_[c[0], c[:-1]]
    tr = np.maximum(h - l, np.maximum(np.abs(h - pc), np.abs(l - pc)))
    return rma(tr, n)


def pivots(h, l, L):
    """Confirmed pivots like ta.pivothigh(L, L): value at bar i means a swing at bar i-L, known at bar i."""
    n = len(h)
    ph = np.full(n, np.nan)
    pl = np.full(n, np.nan)
    win = 2 * L + 1
    hs = pd.Series(h).rolling(win).max().values
    ls = pd.Series(l).rolling(win).min().values
    for i in range(win - 1, n):
        c = i - L
        if h[c] == hs[i] and np.argmax(h[c - L:i + 1]) == L:
            ph[i] = h[c]
        if l[c] == ls[i] and np.argmin(l[c - L:i + 1]) == L:
            pl[i] = l[c]
    return ph, pl


def htf_trend(df, rule, tf):
    """+1/-1 from EMA20 vs EMA50 of the last CLOSED higher-timeframe bar (no look-ahead)."""
    hb = df["close"].resample(rule, label="left", closed="left").last().dropna()
    up = (pd.Series(ema(hb.values, 20), hb.index) > pd.Series(ema(hb.values, 50), hb.index)).astype(int) * 2 - 1
    closed_at = up.index + pd.Timedelta(rule)            # value known once the higher bar closed
    s = pd.Series(up.values, index=closed_at)
    t_close = df.index + pd.Timedelta(tf.replace("m", "min"))  # this bar's close time
    return s.reindex(t_close, method="ffill").fillna(0).values


# ------------------------------------------------------------------ trade evaluation

def evaluate(df, sig, maxb):
    """sig: list of (i, dir, entry, sl, tp). Returns DataFrame of trades (gross P/L in $)."""
    o, h, l, c = (df[k].values for k in ("open", "high", "low", "close"))
    n = len(c)
    rows = []
    for i, d, e, sl, tp in sig:
        j0, j1 = i + 1, min(i + 1 + maxb, n)
        if j0 >= n:
            continue
        hh, ll, oo = h[j0:j1], l[j0:j1], o[j0:j1]
        if d == 1:
            hit_sl = ll <= sl
            hit_tp = hh >= tp if tp is not None else np.zeros(len(hh), bool)
        else:
            hit_sl = hh >= sl
            hit_tp = ll <= tp if tp is not None else np.zeros(len(hh), bool)
        a = np.argmax(hit_sl) if hit_sl.any() else 10 ** 9
        b = np.argmax(hit_tp) if hit_tp.any() else 10 ** 9
        if a == 10 ** 9 and b == 10 ** 9:
            k, px, why = j1 - 1, c[j1 - 1], "time"
        elif a <= b:
            k, why = j0 + a, "stop"
            px = min(oo[a], sl) if d == 1 else max(oo[a], sl)
        else:
            k, why = j0 + b, "target"
            px = max(oo[b], tp) if d == 1 else min(oo[b], tp)
        rows.append((df.index[i], d, e, sl, px, d * (px - e), abs(e - sl), why, k - i))
    return pd.DataFrame(rows, columns=["time", "dir", "entry", "sl", "exit", "gross", "risk", "why", "bars"])


def pf(net):
    w, ls = net[net > 0].sum(), -net[net <= 0].sum()
    return float(w / ls) if ls > 0 else (99.0 if w > 0 else None)


def summary(tr, cost):
    out = {}
    if tr is None or len(tr) == 0:
        return {"n": 0}
    net = tr["gross"].values - cost
    t = tr["time"]
    for nm, m in (("all", np.ones(len(tr), bool)), ("disc", t < VAL), ("val", (t >= VAL) & (t < TEST)),
                  ("test", t >= TEST)):
        x = net[np.asarray(m)]
        out[f"n_{nm}"] = int(len(x))
        out[f"pf_{nm}"] = pf(x) if len(x) else None
        out[f"wr_{nm}"] = float((x > 0).mean()) if len(x) else None
        out[f"sum_{nm}"] = float(x.sum()) if len(x) else 0.0
        out[f"risk_{nm}"] = float(tr["risk"].values[np.asarray(m)].mean()) if len(x) else None
    eq = np.cumsum(net)
    out["maxdd"] = float((np.maximum.accumulate(np.r_[0, eq]) - np.r_[0, eq]).max())
    out["n"] = int(len(tr))
    return out


# ------------------------------------------------------------------ SA: Shoh Ake Bank Strategy v1 Pro

def sig_sa(df, tp_rr, ema_filter=False, swing=7, atr_mult=1.5):
    o, h, l, c = (df[k].values for k in ("open", "high", "low", "close"))
    ph, pl = pivots(h, l, swing)
    a = atr(h, l, c, 14)
    e200 = ema(c, 200)
    body = np.abs(c - o)
    avgb = pd.Series(body).rolling(10).mean().values
    lsh = lsl = np.nan
    was_low = was_high = False
    bsl = bsh = 999
    last_bar, last_type = -100, 0
    out = []
    for i in range(1, len(c)):
        if not np.isnan(ph[i]):
            lsh = ph[i]
        if not np.isnan(pl[i]):
            lsl = pl[i]
        sw_h = not np.isnan(lsh) and h[i] > lsh and c[i] < lsh
        sw_l = not np.isnan(lsl) and l[i] < lsl and c[i] > lsl
        bull = c[i] > o[i] and body[i] > avgb[i] and c[i] > h[i - 1]
        bear = c[i] < o[i] and body[i] > avgb[i] and c[i] < l[i - 1]
        if sw_l:
            was_low, bsl = True, 0
        else:
            bsl += 1
        if sw_h:
            was_high, bsh = True, 0
        else:
            bsh += 1
        rb = (sw_l or (bsl <= 3 and was_low)) and bull and (c[i] > e200[i] if ema_filter else True)
        rs = (sw_h or (bsh <= 3 and was_high)) and bear and (c[i] < e200[i] if ema_filter else True)
        buy = rb and i - last_bar > 5 and last_type != 1
        sell = rs and i - last_bar > 5 and last_type != -1
        if buy:
            last_bar, last_type, was_low = i, 1, False
            d = atr_mult * a[i]
            out.append((i, 1, c[i], c[i] - d, c[i] + tp_rr * d))
        if sell:
            last_bar, last_type, was_high = i, -1, False
            d = atr_mult * a[i]
            out.append((i, -1, c[i], c[i] + d, c[i] - tp_rr * d))
    return out


# ------------------------------------------------------------------ DTC v1.36

def sig_dtc(df, tp_mult, sl_pct=0.25, atr_min=0.5):
    h, l, c = (df[k].values for k in ("high", "low", "close"))
    es = [ema(c, n) for n in (30, 35, 40, 45, 50, 60)]
    bull = np.all([es[k] > es[k + 1] for k in range(5)], axis=0)
    bear = np.all([es[k] < es[k + 1] for k in range(5)], axis=0)
    a = atr(h, l, c, 14)
    state = 0
    out = []
    for i in range(61, len(c)):
        ok = a[i] > atr_min
        if bull[i] and not bull[i - 1] and state != 1 and ok:
            state = 1
            d = c[i] * sl_pct / 100
            out.append((i, 1, c[i], c[i] - d, c[i] + tp_mult * d))
        elif bear[i] and not bear[i - 1] and state != -1 and ok:
            state = -1
            d = c[i] * sl_pct / 100
            out.append((i, -1, c[i], c[i] + d, c[i] - tp_mult * d))
    return out


# ------------------------------------------------------------------ XAD-style ZigZag

def run_zz(df, N=190, buf=0.001, tp1=None):
    """Confirmed mode exactly as the indicator: returns trades as it would have been seen live.
    Also returns the 'Historical' (repainting) trade list rebuilt from the final mark positions."""
    o, h, l, c = (df[k].values for k in ("open", "high", "low", "close"))
    hh = pd.Series(h).rolling(N).max().values
    ll = pd.Series(l).rolling(N).min().values
    n = len(c)
    pDir, pExt = 0, np.nan
    cur = None  # [dir, bar, entry, sl, tp]
    trades = []
    marks = []  # final (historical) marks: [dir, bar]

    def close(px, i, why):
        d, b, e, sl, _ = cur
        trades.append((df.index[b], d, e, sl, px, d * (px - e), abs(e - sl), why, i - b))

    for i in range(N, n):
        if cur is not None:
            d = cur[0]
            if (d == 1 and l[i] <= cur[3]) or (d == -1 and h[i] >= cur[3]):
                gap = (d == 1 and o[i] <= cur[3]) or (d == -1 and o[i] >= cur[3])
                close(o[i] if gap else cur[3], i, "stop")
                cur = None
            elif cur[4] is not None and ((d == 1 and h[i] >= cur[4]) or (d == -1 and l[i] <= cur[4])):
                close(max(o[i], cur[4]) if d == 1 else min(o[i], cur[4]), i, "target")
                cur = None
        cS, cB = h[i] >= hh[i], l[i] <= ll[i]
        cands = []
        if cS and cB:
            c1 = 1 if pDir == 1 else -1
            cands = [c1, -c1]
        elif cS:
            cands = [-1]
        elif cB:
            cands = [1]
        for t in cands:
            x = h[i] if t == -1 else l[i]
            if pDir == 0 or t != pDir:
                pDir, pExt = t, x
                if cur is not None:
                    close(c[i], i, "opposite")
                cur = [t, i, c[i], x - t * buf, (c[i] + t * tp1) if tp1 else None]
                marks.append([t, i])
            elif (t == -1 and h[i] > pExt) or (t == 1 and l[i] < pExt):
                pExt = x
                marks[-1][1] = i  # historical mode: mark moves here
                if cur is None:
                    cur = [t, i, c[i], x - t * buf, (c[i] + t * tp1) if tp1 else None]
    conf = pd.DataFrame(trades, columns=["time", "dir", "entry", "sl", "exit", "gross", "risk", "why", "bars"])
    hist = []
    for k in range(len(marks) - 1):
        d, b = marks[k]
        b2 = marks[k + 1][1]
        hist.append((df.index[b], d, c[b], np.nan, c[b2], d * (c[b2] - c[b]), np.nan, "opposite", b2 - b))
    hist = pd.DataFrame(hist, columns=conf.columns)
    return conf, hist


# ------------------------------------------------------------------ SWP: improved version

def sig_swp(df, L=5, trend="none", rr=2.0, htf=None, win=3, min_risk=2.7, hours=(7, 20)):
    o, h, l, c = (df[k].values for k in ("open", "high", "low", "close"))
    ph, pl = pivots(h, l, L)
    a = atr(h, l, c, 14)
    e50, e200 = ema(c, 50), ema(c, 200)
    body = np.abs(c - o)
    avgb = pd.Series(body).rolling(10).mean().values
    hr = df.index.hour.values
    lsh = lsl = np.nan
    used_h = used_l = True
    sw_l_bar = sw_h_bar = -10 ** 9
    ext_l, ext_h = np.nan, np.nan
    out = []
    for i in range(201, len(c)):
        if not np.isnan(ph[i]):
            lsh, used_h = ph[i], False
        if not np.isnan(pl[i]):
            lsl, used_l = pl[i], False
        if not used_l and l[i] < lsl and c[i] > lsl:
            used_l, sw_l_bar, ext_l = True, i, l[i]
        if not used_h and h[i] > lsh and c[i] < lsh:
            used_h, sw_h_bar, ext_h = True, i, h[i]
        if i - sw_l_bar <= win:
            ext_l = min(ext_l, l[i])
        if i - sw_h_bar <= win:
            ext_h = max(ext_h, h[i])
        if not (hours[0] <= hr[i] < hours[1]):
            continue
        if trend == "ema":
            up, dn = c[i] > e200[i] and e50[i] > e200[i], c[i] < e200[i] and e50[i] < e200[i]
        elif trend == "htf":
            up, dn = htf[i] == 1, htf[i] == -1
        else:
            up = dn = True
        bull = c[i] > o[i] and body[i] > avgb[i] and c[i] > h[i - 1]
        bear = c[i] < o[i] and body[i] > avgb[i] and c[i] < l[i - 1]
        if up and bull and i - sw_l_bar <= win:
            sl = ext_l - 0.1 * a[i]
            d = c[i] - sl
            if min_risk <= d <= 3 * a[i]:
                out.append((i, 1, c[i], sl, c[i] + rr * d))
                sw_l_bar = -10 ** 9
        elif dn and bear and i - sw_h_bar <= win:
            sl = ext_h + 0.1 * a[i]
            d = sl - c[i]
            if min_risk <= d <= 3 * a[i]:
                out.append((i, -1, c[i], sl, c[i] - rr * d))
                sw_h_bar = -10 ** 9
    return out


def sig_slz(df, L=5, trend="none", rr=2.0, mode="sweep", k=10, min_risk=2.7, hours=(7, 20)):
    """Smart-Liquidity-Zones-like rules, rebuilt from the user's screenshot (zones at swings,
    'SSL/BSL SWEEP' when a wick goes through a zone and the bar closes back, 'BOS' when a close
    breaks a swing). mode='sweep': trade the sweep bar itself. mode='bos': after a sweep within k bars,
    trade the first break of structure the other way (sweep -> BOS), stop beyond the swept extreme."""
    o, h, l, c = (df[x].values for x in ("open", "high", "low", "close"))
    ph, pl = pivots(h, l, L)
    a = atr(h, l, c, 14)
    e50, e200 = ema(c, 50), ema(c, 200)
    hr = df.index.hour.values
    lsh = lsl = np.nan
    used_h = used_l = True
    bos_h = bos_l = True
    swl = swh = -10 ** 9
    ext_l = ext_h = np.nan
    out = []
    for i in range(201, len(c)):
        if not np.isnan(ph[i]):
            lsh, used_h, bos_h = ph[i], False, False
        if not np.isnan(pl[i]):
            lsl, used_l, bos_l = pl[i], False, False
        sl_sweep = not used_l and l[i] < lsl and c[i] > lsl
        sh_sweep = not used_h and h[i] > lsh and c[i] < lsh
        if sl_sweep:
            used_l, swl, ext_l = True, i, l[i]
        if sh_sweep:
            used_h, swh, ext_h = True, i, h[i]
        if i - swl <= k:
            ext_l = min(ext_l, l[i])
        if i - swh <= k:
            ext_h = max(ext_h, h[i])
        bull_bos = not bos_h and c[i] > lsh
        bear_bos = not bos_l and c[i] < lsl
        if bull_bos:
            bos_h = True
        if bear_bos:
            bos_l = True
        if not (hours[0] <= hr[i] < hours[1]):
            continue
        if trend == "ema":
            up, dn = c[i] > e200[i] and e50[i] > e200[i], c[i] < e200[i] and e50[i] < e200[i]
        else:
            up = dn = True
        if mode == "sweep":
            buy, sell = sl_sweep and up, sh_sweep and dn
        else:
            buy, sell = bull_bos and i - swl <= k and up, bear_bos and i - swh <= k and dn
        if buy:
            sl = ext_l - 0.1 * a[i]
            d = c[i] - sl
            if min_risk <= d <= 4 * a[i]:
                out.append((i, 1, c[i], sl, c[i] + rr * d))
                swl = -10 ** 9
        elif sell:
            sl = ext_h + 0.1 * a[i]
            d = sl - c[i]
            if min_risk <= d <= 4 * a[i]:
                out.append((i, -1, c[i], sl, c[i] - rr * d))
                swh = -10 ** 9
    return out


def sig_random(df, like, seed, rr=2.0, side=None):
    """Control: same number of trades, same hours, random side, same stop distances (shuffled).
    side: optional +1/-1/0 array; then entries only where it is not 0, in its direction."""
    rng = np.random.default_rng(seed)
    c = df["close"].values
    hr = df.index.hour.values
    m = (hr >= 7) & (hr < 20)
    if side is not None:
        m &= side != 0
    ok = np.where(m)[0]
    ok = ok[ok > 201]
    idx = np.sort(rng.choice(ok, size=min(len(like), len(ok)), replace=False))
    risks = rng.permutation([abs(e - s) for _, _, e, s, _ in like])[:len(idx)]
    out = []
    for i, r in zip(idx, risks):
        d = (1 if rng.random() < .5 else -1) if side is None else int(side[i])
        out.append((int(i), d, c[i], c[i] - d * r, c[i] + d * rr * r))
    return out


# ------------------------------------------------------------------ main

def f2(x):
    return "–" if x is None else f"{x:.2f}"


def pc(x):
    return "–" if x is None else f"{100 * x:.0f}%"


def main():
    t0 = time.time()
    m1 = gold_minutes()
    m1 = m1[~m1.index.duplicated()]
    print(f"gold: {len(m1)} minute bars {m1.index[0]:%Y-%m-%d} .. {m1.index[-1]:%Y-%m-%d}", flush=True)
    rows = []

    def add(group, name, tf, tr, extra=None):
        r = {"group": group, "name": name, "tf": tf}
        for ci, cost in enumerate(COSTS):
            s = summary(tr, cost)
            r.update({(k if ci == 0 else k + "_ecn"): v for k, v in s.items()})
        if extra:
            r.update(extra)
        if tr is not None and len(tr):
            r["why"] = tr["why"].value_counts(normalize=True).round(3).to_dict()
            r["bars_med"] = float(tr["bars"].median())
        rows.append(r)
        print(f"{tf:>3} {group:<4} {name:<40} n={r.get('n', 0):>6} PF disc/val/test "
              f"{f2(r.get('pf_disc'))}/{f2(r.get('pf_val'))}/{f2(r.get('pf_test'))} "
              f"WR {pc(r.get('wr_all'))} ({time.time() - t0:.0f}s)", flush=True)
        return r

    swp_all = []
    for tf in TFS:
        df = resample(m1, tf)
        mb = MAXB[tf]
        # SA
        for ef in (False, True):
            sig = sig_sa(df, 3.0, ema_filter=ef)
            for rr in (1.0, 2.0, 3.0):
                s2 = [(i, d, e, sl, e + d * rr * abs(e - sl)) for i, d, e, sl, _ in sig]
                add("SA", f"Shoh Ake, TP 1:{rr:g}" + (", фильтр EMA 200" if ef else ""), tf, evaluate(df, s2, mb))
        # DTC
        sig = sig_dtc(df, 4.0)
        for m in (1.0, 2.0, 3.0, 4.0):
            s2 = [(i, d, e, sl, e + d * m * abs(e - sl)) for i, d, e, sl, _ in sig]
            add("DTC", f"DTC, TP{m:g} ({m:g}x стоп)", tf, evaluate(df, s2, mb * 3))
        # ZZ
        conf, hist = run_zz(df)
        add("ZZ", "ZigZag Historical (как на графике, с перерисовкой)", tf, hist)
        add("ZZ", "ZigZag Confirmed (без перерисовки)", tf, conf)
        conf5, _ = run_zz(df, tp1=5.0)
        add("ZZ", "ZigZag Confirmed, выход на TP1 5 $", tf, conf5)
        # SWP grid (only where it makes sense)
        if tf in ("5m", "15m", "30m", "1h"):
            htf = htf_trend(df, "4h" if tf == "1h" else "1h", tf)
            for L in (5, 10):
                for trend in ("none", "ema", "htf"):
                    for rr in (1.5, 2.0):
                        sig = sig_swp(df, L=L, trend=trend, rr=rr, htf=htf)
                        nm = f"Sweep Pro L{L} {trend} 1:{rr:g}"
                        r = add("SWP", nm, tf, evaluate(df, sig, mb),
                                {"L": L, "trend": trend, "rr": rr})
                        swp_all.append((r, df, sig))
            if os.getenv("SLZ"):
                for L in (5, 10):
                    for trend in ("none", "ema"):
                        for rr in (1.5, 2.0):
                            for mode, nm in (("sweep", "Зоны ликвидности: вход на SWEEP"),
                                             ("bos", "Зоны ликвидности: SWEEP, затем BOS")):
                                sig = sig_slz(df, L=L, trend=trend, rr=rr, mode=mode)
                                grp = "SLZ" if mode == "sweep" else "SBOS"
                                r = add(grp, f"{nm} L{L} {trend} 1:{rr:g}", tf, evaluate(df, sig, mb),
                                        {"L": L, "trend": trend, "rr": rr})
                                if mode == "bos":
                                    swp_all.append((r, df, sig))
            # random control, three seeds, matched to the busiest variant
            like = max((s for r, d, s in swp_all if r["tf"] == tf), key=len)
            for seed in (1, 2, 3):
                add("RND", f"Случайный вход (контроль) #{seed}", tf, evaluate(df, sig_random(df, like, seed), mb))

    # pick the improved variant WITHOUT looking at 2025-26
    def ok(r):
        return (r.get("n_disc", 0) >= 60 and r.get("n_val", 0) >= 30 and (r.get("pf_disc") or 0) >= 1.10
                and (r.get("pf_val") or 0) >= 1.05)
    cand = [r for r, _, _ in swp_all if ok(r)]
    pick = max(cand, key=lambda r: (r["pf_disc"] or 0) + (r["pf_val"] or 0)) if cand else \
        max((r for r, _, _ in swp_all), key=lambda r: (r.get("pf_disc") or 0) + (r.get("pf_val") or 0))
    info = {"bars": int(len(m1)), "from": f"{m1.index[0]:%Y-%m-%d}", "to": f"{m1.index[-1]:%Y-%m-%d}",
            "pick": {k: pick[k] for k in ("name", "tf")}, "pick_passed": bool(cand), "n_pass": len(cand)}
    os.makedirs("reports", exist_ok=True)
    json.dump({"info": info, "rows": rows}, open(OUT_JSON, "w"), ensure_ascii=False, indent=1, default=str)
    write_md(rows, info, pick)
    print("done", info, flush=True)


def write_md(rows, info, pick):
    L = ["# Три индикатора и улучшенная версия: проверка на истории XAUUSD", "",
         f"Данные: XAUUSD Dukascopy, {info['bars']} минутных свечей, {info['from']} – {info['to']}. "
         "Вход по закрытию сигнальной свечи, стоп внутри свечи считается раньше тейка. "
         "Издержки 0.40 $ за сделку (в скобках 0.20 $, дешёвый ECN-счёт). PF выше 1 значит прибыль.", "",
         "Периоды: 2021–2023 подбор, 2024 проверка, 2025–2026 тест (в выборе не участвовал).", "",
         f"Улучшенная версия выбрана до теста: **{pick['name']} {pick['tf']}** "
         f"(прошла отбор: {'да' if info['pick_passed'] else 'нет'}, вариантов прошло: {info['n_pass']}).", ""]
    for tf in TFS:
        L += [f"## {tf}", "",
              "| Индикатор | Сделок | PF 2021–23 | PF 2024 | PF 2025–26 | Винрейт | Итог $ на 1 унцию | PF ECN 2025–26 | Средний стоп $ |",
              "|---|---|---|---|---|---|---|---|---|"]
        for r in rows:
            if r["tf"] != tf or r.get("n", 0) == 0:
                continue
            L.append(f"| {r['name']} | {r['n']} | {f2(r.get('pf_disc'))} | {f2(r.get('pf_val'))} | "
                     f"{f2(r.get('pf_test'))} | {pc(r.get('wr_all'))} | {r.get('sum_all', 0):.0f} | "
                     f"{f2(r.get('pf_test_ecn'))} | {f2(r.get('risk_all'))} |")
        L.append("")
    open(OUT_MD, "w").write("\n".join(L))


if __name__ == "__main__" and not os.getenv("DEEP"):
    main()


# ------------------------------------------------------------------ deep check of the 15m candidates

def deep():
    """Run with DEEP=1. Per-year and long/short split for the 15m sweep variants with the EMA filter,
    and how often 200 random-entry runs (same trades count, hours, stop sizes) do as well."""
    m1 = gold_minutes()
    m1 = m1[~m1.index.duplicated()]
    L_ = ["# Sweep Pro 15m: подробная проверка", "",
          "Издержки 0.40 $. Случайный контроль: 200 прогонов со случайной стороной и временем входа, "
          "те же часы, то же число сделок и те же размеры стопа.", ""]
    for tf in os.getenv("DEEP_TFS", "15m,30m").split(","):
        df = resample(m1, tf)
        htf = htf_trend(df, "1h", tf)
        for L, trend, kind in ((5, "ema", "swp"), (10, "ema", "swp"), (5, "none", "swp"), (5, "ema", "bos"), (10, "ema", "bos")):
            for rr in (1.5, 2.0):
                sig = sig_swp(df, L=L, trend=trend, rr=rr, htf=htf) if kind == "swp" else \
                    sig_slz(df, L=L, trend=trend, rr=rr, mode="bos")
                tr = evaluate(df, sig, MAXB[tf])
                net = tr["gross"].values - 0.40
                yrs = tr["time"].dt.year.values
                L_ += [f"## {tf} {'Sweep Pro' if kind == 'swp' else 'Sweep, затем BOS'} L{L} {trend} 1:{rr:g}: {len(tr)} сделок, PF {f2(pf(net))}, итог {net.sum():.0f} $", "",
                       "| Год | Сделок | PF | Винрейт | Итог $ |", "|---|---|---|---|---|"]
                for y in sorted(set(yrs)):
                    x = net[yrs == y]
                    L_.append(f"| {y} | {len(x)} | {f2(pf(x))} | {pc((x > 0).mean())} | {x.sum():.0f} |")
                for d, nm in ((1, "Покупки"), (-1, "Продажи")):
                    x = net[tr["dir"].values == d]
                    L_.append(f"| {nm} | {len(x)} | {f2(pf(x))} | {pc((x > 0).mean()) if len(x) else '–'} | {x.sum():.0f} |")
                c_, e50, e200 = df["close"].values, ema(df["close"].values, 50), ema(df["close"].values, 200)
                side = np.where((c_ > e200) & (e50 > e200), 1, np.where((c_ < e200) & (e50 < e200), -1, 0))
                p = pf(net) or 0
                L_.append("")
                for nm, sd in (("Случайные входы", None), ("Случайные входы по тренду EMA", side)):
                    rnd = []
                    for seed in range(200):
                        t2 = evaluate(df, sig_random(df, sig, 1000 + seed, rr=rr, side=sd), MAXB[tf])
                        rnd.append(pf(t2["gross"].values - 0.40) or 0)
                    rnd = np.array(rnd)
                    L_.append(f"{nm}: средний PF {rnd.mean():.2f}, 95-й процентиль {np.percentile(rnd, 95):.2f}, "
                              f"не хуже этого варианта: {(rnd >= p).mean() * 100:.0f}% прогонов.")
                L_.append("")
                print(L_[-2], flush=True)
    open("reports/INDICATORS_DEEP.md", "w").write("\n".join(L_))


if __name__ == "__main__" and os.getenv("DEEP"):
    deep()
