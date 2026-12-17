"""Free public market data. No API keys.

Sources, tried in order:
  research (long history): data.binance.vision monthly files -> Coinbase candles
  live (recent bars):      data-api.binance.vision klines   -> Coinbase candles
Binance's main API refuses US servers (GitHub Actions runs in the US), so the
market-data mirrors and Coinbase are used instead.
"""
import io
import os
import time
import zipfile
from datetime import datetime, timezone

import pandas as pd
import requests

UA = {"User-Agent": "signals-bot/1.0"}
TF_MIN = {"15m": 15, "1h": 60, "4h": 240, "1d": 1440}
CB_GRAN = {"15m": 900, "1h": 3600, "1d": 86400}  # Coinbase has no 4h: built from 1h
CACHE = os.path.join(os.path.dirname(__file__), "..", "data", "cache")


def coinbase_product(symbol):
    base = symbol[:-4] if symbol.endswith("USDT") else symbol[:-3]
    return f"{base}-USD"


def _frame(rows):
    df = pd.DataFrame(rows, columns=["time", "open", "high", "low", "close", "volume"])
    df["time"] = pd.to_datetime(df["time"], unit="ms", utc=True)
    df = df.astype({c: float for c in ["open", "high", "low", "close", "volume"]})
    return df.drop_duplicates("time").sort_values("time").set_index("time")


def resample(df, tf, offset=None):
    """offset="22h" aligns 4h/1d bars with the gold day (opens ~22:00 UTC), as on MT5 brokers."""
    rule = {"4h": "4h", "1d": "24h", "1h": "1h"}[tf]
    kw = {"offset": offset} if offset and tf != "1h" else {}
    out = df.resample(rule, label="left", closed="left", origin="epoch", **kw).agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    return out.dropna()


# ---------- long history for research ----------

def _binance_month(symbol, tf, y, m):
    url = f"https://data.binance.vision/data/spot/monthly/klines/{symbol}/{tf}/{symbol}-{tf}-{y}-{m:02d}.zip"
    r = requests.get(url, headers=UA, timeout=60)
    if r.status_code != 200:
        return None
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        raw = pd.read_csv(z.open(z.namelist()[0]), header=None)
    if not str(raw.iloc[0, 0]).isdigit():  # some files carry a header row
        raw = raw.iloc[1:]
    t = raw[0].astype("int64")
    t = t.where(t < 10**14, t // 1000)  # since 2025 Binance writes microseconds
    return list(zip(t, raw[1], raw[2], raw[3], raw[4], raw[5]))


def _coinbase_range(symbol, tf, start, end):
    gran = CB_GRAN[tf]
    rows, t = [], start
    step = gran * 300
    while t < end:
        t2 = min(t + step, end)
        r = requests.get(f"https://api.exchange.coinbase.com/products/{coinbase_product(symbol)}/candles",
                         params={"granularity": gran,
                                 "start": datetime.fromtimestamp(t, timezone.utc).isoformat(),
                                 "end": datetime.fromtimestamp(t2, timezone.utc).isoformat()},
                         headers=UA, timeout=30)
        if r.status_code == 429:
            time.sleep(1)
            continue
        r.raise_for_status()
        for ts, lo, hi, op, cl, vol in r.json():
            rows.append((ts * 1000, op, hi, lo, cl, vol))
        t = t2
        time.sleep(0.15)
    return rows


def is_fx(symbol):
    return symbol.startswith(("XAU", "XAG")) or (len(symbol) == 6 and not symbol.endswith("USDT"))


def history(symbol, start="2021-01", end=None, tf="1h"):
    """1h (by default) candles from `start` (YYYY-MM) to the last full month."""
    os.makedirs(CACHE, exist_ok=True)
    if is_fx(symbol):
        from . import gold
        path = os.path.join(CACHE, f"{symbol}_1h.csv.gz")
        if os.path.exists(path) and time.time() - os.path.getmtime(path) < 6 * 86400:
            return pd.read_csv(path, index_col=0, parse_dates=True)
        y, m = map(int, start.split("-"))
        df = gold.hourly(symbol, datetime(y, m, 1, tzinfo=timezone.utc))
        if df.empty:
            print(f"  {symbol}: Dukascopy unavailable, using Yahoo gold futures (2 years only)")
            df = gold.yahoo_hourly()
        df.to_csv(path, compression="gzip")
        return df
    path = os.path.join(CACHE, f"{symbol}_{tf}.csv.gz")
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < 6 * 86400:
        df = pd.read_csv(path, index_col=0, parse_dates=True)
        return df
    now = datetime.now(timezone.utc)
    y, m = map(int, start.split("-"))
    rows, missing = [], 0
    while (y, m) < (now.year, now.month):
        try:
            part = _binance_month(symbol, tf, y, m)
        except Exception as e:  # network or bad file
            print(f"  binance {symbol} {y}-{m:02d}: {e}")
            part = None
        if part:
            rows += part
        else:
            missing += 1
        m += 1
        if m == 13:
            y, m = y + 1, 1
    if missing and not rows:
        print(f"  {symbol}: Binance files unavailable, using Coinbase")
        t0 = int(datetime(int(start[:4]), int(start[5:7]), 1, tzinfo=timezone.utc).timestamp())
        rows = _coinbase_range(symbol, tf, t0, int(now.timestamp()))
    df = _frame(rows)
    df.to_csv(path, compression="gzip")
    return df


# ---------- recent bars for the live bot ----------

LIVE = os.path.join(os.path.dirname(__file__), "..", "data", "live")
_LIVE_MEM = {}


def live_hourly(symbol, days):
    """Hourly gold kept in data/live (GitHub Actions cache). Each run downloads only new hours."""
    from . import gold
    if symbol in _LIVE_MEM:
        return _LIVE_MEM[symbol]
    os.makedirs(LIVE, exist_ok=True)
    path = os.path.join(LIVE, f"{symbol}_1h.csv.gz")
    now = pd.Timestamp.now(tz="UTC")
    old = pd.read_csv(path, index_col=0, parse_dates=True) if os.path.exists(path) else pd.DataFrame()
    since = now - pd.Timedelta(days=days)
    start = old.index[-1] + pd.Timedelta(hours=1) if len(old) and old.index[-1] > since else since
    try:
        new = gold.hourly(symbol, start.to_pydatetime())
    except Exception as e:
        print("  dukascopy live failed:", e)
        new = pd.DataFrame()
    df = pd.concat([old, new]) if len(old) else new
    if df.empty:
        df = gold.yahoo_hourly()
    else:
        df = df[~df.index.duplicated(keep="last")].sort_index()
        df = df[df.index >= since - pd.Timedelta(days=30)]
        df.to_csv(path, compression="gzip")
        df.attrs["source"] = "dukascopy"
        print(f"  {symbol}: {len(new)} new hours, last bar {df.index[-1]}")
    _LIVE_MEM[symbol] = df
    return df


def recent(symbol, tf, bars=1000):
    """Last `bars` CLOSED candles. The still-forming candle is dropped."""
    if is_fx(symbol):
        days = int(bars * TF_MIN[tf] / 60 / 22 * 7 / 5) + 10  # ~22 trading hours a day, 5 days a week
        df = live_hourly(symbol, days)
        src = df.attrs.get("source")
        if tf != "1h":
            df = resample(df, tf, "22h")
            df = df[df.index + pd.Timedelta(minutes=TF_MIN[tf]) <= pd.Timestamp.now(tz="UTC")]
        df.attrs["source"] = src
        return df.iloc[-bars:]
    df = None
    try:
        r = requests.get("https://data-api.binance.vision/api/v3/klines",
                         params={"symbol": symbol, "interval": tf, "limit": min(bars, 1000)},
                         headers=UA, timeout=30)
        r.raise_for_status()
        df = _frame([(k[0], k[1], k[2], k[3], k[4], k[5]) for k in r.json()])
        src = "binance"
    except Exception as e:
        print(f"  binance live {symbol} {tf} failed ({e}), trying Coinbase")
    if df is None or df.empty:
        base_tf = "1h" if tf == "4h" else tf
        mult = 4 if tf == "4h" else 1
        end = int(time.time())
        start = end - bars * mult * TF_MIN[base_tf] * 60
        df = _frame(_coinbase_range(symbol, base_tf, start, end))
        if tf == "4h":
            df = resample(df, "4h")
        src = "coinbase"
    now = pd.Timestamp.now(tz="UTC")
    df = df[df.index + pd.Timedelta(minutes=TF_MIN[tf]) <= now]  # closed bars only
    df.attrs["source"] = src
    return df
