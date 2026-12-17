"""Plain pandas/numpy indicators (no TA-Lib needed)."""
import numpy as np
import pandas as pd


def sma(s, n):
    return s.rolling(n, min_periods=n).mean()


def ema(s, n):
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def rsi(s, n):
    d = s.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    rs = up / dn.replace(0, np.nan)
    out = 100 - 100 / (1 + rs)
    return out.where(dn != 0, 100.0)


def atr(df, n=14):
    pc = df["close"].shift()
    tr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def bollinger(s, n=20, k=2.0):
    m = sma(s, n)
    sd = s.rolling(n, min_periods=n).std(ddof=0)
    return m - k * sd, m, m + k * sd


def stoch_rsi(s, rsi_n=14, stoch_n=14, k=3, d=3):
    r = rsi(s, rsi_n)
    lo, hi = r.rolling(stoch_n).min(), r.rolling(stoch_n).max()
    st = 100 * (r - lo) / (hi - lo).replace(0, np.nan)
    kk = st.rolling(k).mean()
    return kk, kk.rolling(d).mean()


def streak(s):
    """Consecutive up (+) / down (-) closes, as in Connors RSI."""
    ch = np.sign(s.diff().fillna(0).values)
    out = np.zeros(len(ch))
    for i in range(1, len(ch)):
        if ch[i] > 0:
            out[i] = out[i - 1] + 1 if out[i - 1] > 0 else 1
        elif ch[i] < 0:
            out[i] = out[i - 1] - 1 if out[i - 1] < 0 else -1
    return pd.Series(out, index=s.index)


def connors_rsi(s, n_rsi=3, n_streak=2, n_rank=100):
    roc = s.pct_change()
    rank = roc.rolling(n_rank).apply(lambda w: (w[:-1] < w[-1]).mean() * 100, raw=True)
    return (rsi(s, n_rsi) + rsi(streak(s), n_streak) + rank) / 3


def adx(df, n=14):
    up = df["high"].diff()
    dn = -df["low"].diff()
    pdm = np.where((up > dn) & (up > 0), up, 0.0)
    mdm = np.where((dn > up) & (dn > 0), dn, 0.0)
    a = atr(df, n)
    pdi = 100 * pd.Series(pdm, index=df.index).ewm(alpha=1 / n, adjust=False).mean() / a
    mdi = 100 * pd.Series(mdm, index=df.index).ewm(alpha=1 / n, adjust=False).mean() / a
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return dx.ewm(alpha=1 / n, adjust=False).mean()


def supertrend_dir(df, n=10, mult=3.0):
    """+1 uptrend / -1 downtrend. Uses only closed bars (no repainting)."""
    a = atr(df, n).values
    hl2 = ((df["high"] + df["low"]) / 2).values
    c = df["close"].values
    up, dn = hl2 - mult * a, hl2 + mult * a
    d = np.ones(len(c))
    fu, fd = up.copy(), dn.copy()
    for i in range(1, len(c)):
        if np.isnan(a[i]):
            continue
        fu[i] = max(up[i], fu[i - 1]) if c[i - 1] > fu[i - 1] else up[i]
        fd[i] = min(dn[i], fd[i - 1]) if c[i - 1] < fd[i - 1] else dn[i]
        if d[i - 1] == 1 and c[i] < fu[i]:
            d[i] = -1
        elif d[i - 1] == -1 and c[i] > fd[i]:
            d[i] = 1
        else:
            d[i] = d[i - 1]
    return pd.Series(d, index=df.index)
