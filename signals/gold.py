"""Free XAUUSD (spot gold) prices from Dukascopy's public datafeed. No key needed.

Dukascopy files (LZMA-compressed .bi5, big-endian records, BID prices, UTC, months 0-based):
  {Y}/{M}/BID_candles_hour_1.bi5        hour candles of a whole month
  {Y}/{M}/{D}/BID_candles_min_1.bi5     minute candles of one day
  {Y}/{M}/{D}/{H}h_ticks.bi5            ticks of one hour
Candle record: uint32 seconds-offset, open, close, low, high (uint32 points), float32 volume.
Tick record:   uint32 ms-offset, ask, bid (uint32 points), float32 askvol, bidvol.
MT5 charts show BID prices too, so levels match a broker chart up to its own spread.
Fallback: Yahoo Finance gold futures (GC=F), last ~2 years, close to spot but not equal.
"""
import lzma
import struct
import time
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import requests

BASE = "https://datafeed.dukascopy.com/datafeed/{sym}"
UA = {"User-Agent": "Mozilla/5.0 (signals-bot)"}
_S = requests.Session()
_S.headers.update(UA)


FAILED = []  # files that could not be downloaded (reported, never silently skipped)


LAST_QUOTE = None  # (time, bid, ask) of the newest tick downloaded in this run
DEADLINE = None  # time.time() after which no more downloads are started (live bot)


def _get(url, tries=4):
    name = url.rsplit("/datafeed/", 1)[-1]
    for k in range(tries):
        if DEADLINE and time.time() > DEADLINE:
            print("  time budget used up, skipping", name, flush=True)
            break
        t0 = time.time()
        try:
            r = _S.get(url, timeout=(10, 40))
            dt = time.time() - t0
            if dt > 8:
                print(f"  slow {name}: {dt:.0f}s, HTTP {r.status_code}", flush=True)
            if r.status_code == 404:
                return b""
            if r.status_code == 200:
                return lzma.decompress(r.content) if r.content else b""
            print(f"  {name}: HTTP {r.status_code}", flush=True)
        except (requests.RequestException, lzma.LZMAError) as e:
            print(f"  {name}: {type(e).__name__} after {time.time() - t0:.0f}s", flush=True)
        time.sleep(2 * (k + 1))
    FAILED.append(url.rsplit("/datafeed/", 1)[-1])
    return b""


def _scale(raw):
    """Points -> price. Gold uses 3 decimals; checked against a plausible range anyway."""
    med = float(np.median(raw))
    for f in (1000, 100, 10, 10000, 100000, 1):
        if 200 <= med / f <= 20000:
            return f
    return 1000


def _candles(buf, t0):
    if not buf:
        return []
    n = len(buf) // 24
    rec = struct.unpack(">" + "IIIIIf" * n, buf[: n * 24])
    a = np.array(rec, dtype=float).reshape(n, 6)
    f = _scale(a[:, 1])
    out = []
    for s, o, c, lo, hi, v in a:
        if v <= 0:  # market closed (weekend / holiday filler)
            continue
        out.append((t0 + timedelta(seconds=int(s)), o / f, hi / f, lo / f, c / f, v))
    return out


def _ticks_to_hour(buf, t0):
    if not buf:
        return []
    n = len(buf) // 20
    a = np.array(struct.unpack(">" + "IIIff" * n, buf[: n * 20]), dtype=float).reshape(n, 5)
    f = _scale(a[:, 2])
    bid = a[:, 2] / f
    global LAST_QUOTE  # last tick of the newest hour: shown as Bid/Ask/spread in signals
    if LAST_QUOTE is None or t0 >= LAST_QUOTE[0]:
        LAST_QUOTE = (t0 + timedelta(milliseconds=int(a[-1, 0])), float(a[-1, 2] / f), float(a[-1, 1] / f))
    return [(t0, bid[0], bid.max(), bid.min(), bid[-1], float(a[:, 4].sum()))]


def _month(sym, y, m):
    t0 = datetime(y, m, 1, tzinfo=timezone.utc)
    return _candles(_get(f"{BASE.format(sym=sym)}/{y}/{m - 1:02d}/BID_candles_hour_1.bi5"), t0)


def _day_hours(sym, d):
    """One day as hour candles, built from minute candles."""
    t0 = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
    rows = _candles(_get(f"{BASE.format(sym=sym)}/{d.year}/{d.month - 1:02d}/{d.day:02d}/BID_candles_min_1.bi5"), t0)
    if not rows:
        return []
    df = _df(rows)
    return list(df.resample("1h").agg({"open": "first", "high": "max", "low": "min", "close": "last",
                                       "volume": "sum"}).dropna().itertuples(name=None))


def _hour(sym, t):
    return _ticks_to_hour(_get(f"{BASE.format(sym=sym)}/{t.year}/{t.month - 1:02d}/{t.day:02d}/{t.hour:02d}h_ticks.bi5"), t)


def _df(rows):
    df = pd.DataFrame(rows, columns=["time", "open", "high", "low", "close", "volume"])
    df["time"] = pd.to_datetime(df["time"], utc=True)
    return df.drop_duplicates("time").sort_values("time").set_index("time").astype(float)


def hourly(sym="XAUUSD", start=None, end=None):
    """Closed 1h candles from `start` to now.
    Past months: one month file each. This month: day files. Yesterday and today: hour tick
    files (day files can appear late). Only what is after `start` is downloaded."""
    now = datetime.now(timezone.utc)
    end = end or now
    start = start or datetime(2018, 1, 1, tzinfo=timezone.utc)
    today = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
    recent_from = today - timedelta(days=1)
    rows = []
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        m0 = datetime(y, m, 1, tzinfo=timezone.utc)
        m1 = datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=timezone.utc)
        part = []
        if m1 <= recent_from and (now - m1).days > 3:  # a whole past month
            n0 = len(FAILED)
            part = _month(sym, y, m)
            if not part and len(FAILED) > n0:
                time.sleep(10)  # one more try after a pause: the server sometimes stalls
                part = _month(sym, y, m)
                if part:
                    del FAILED[n0:]
        if not part:  # this month, or a month whose file is not out yet: day by day
            d = max(m0, datetime(start.year, start.month, start.day, tzinfo=timezone.utc))
            while d < min(m1, recent_from):
                part += _day_hours(sym, d)
                d += timedelta(days=1)
        rows += part
        y, m = m1.year, m1.month
    t = max(recent_from, start.replace(minute=0, second=0, microsecond=0))
    while t + timedelta(hours=1) <= min(now, end + timedelta(hours=1)):
        if t.weekday() != 5:  # Saturday: market closed
            rows += _hour(sym, t)
        t += timedelta(hours=1)
    df = _df(rows) if rows else pd.DataFrame()
    if not df.empty:
        df = df[(df.index >= pd.Timestamp(start)) & (df.index + pd.Timedelta(hours=1) <= pd.Timestamp(now))]
    df.attrs["source"] = "dukascopy"
    return df


def yahoo_hourly(ticker="GC=F"):
    r = _S.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}",
               params={"range": "730d", "interval": "60m"}, timeout=30)
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    df = pd.DataFrame({"open": q["open"], "high": q["high"], "low": q["low"], "close": q["close"],
                       "volume": q["volume"]}, index=pd.to_datetime(res["timestamp"], unit="s", utc=True)).dropna()
    now = pd.Timestamp.now(tz="UTC")
    df = df[df.index + pd.Timedelta(hours=1) <= now].astype(float)
    df.attrs["source"] = "yahoo GC=F (фьючерс)"
    return df
