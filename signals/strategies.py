"""Strategies that are commonly advertised with a very high win rate, plus two
trend-following baselines. Parameters are the textbook / most-shared ones and are
NOT optimised, so the backtest is not curve-fitted.

Every rule uses only the closed bar, so nothing repaints: a signal on bar i is
acted on at the open of bar i+1.
"""
from dataclasses import dataclass, field
from typing import Callable, Optional
import pandas as pd
from . import indicators as ta


@dataclass
class Rules:
    long: pd.Series
    short: pd.Series
    exit_long: Optional[pd.Series] = None
    exit_short: Optional[pd.Series] = None
    atr: Optional[pd.Series] = None
    sl_dist: Optional[pd.Series] = None   # stop distance in price, overrides sl_atr
    tp_dist: Optional[pd.Series] = None   # target distance in price, overrides tp_atr


@dataclass
class Strategy:
    key: str
    name: str
    claim: str           # what is usually advertised
    exit_text: str       # how the trade is closed, shown in the Telegram message
    build: Callable[[pd.DataFrame], Rules]
    sl_atr: Optional[float] = None
    tp_atr: Optional[float] = None
    max_bars: Optional[int] = None
    tags: list = field(default_factory=list)
    tfs: Optional[list] = None   # timeframes the rule makes sense on (None = all)


def _atr(df):
    return ta.atr(df, 14)


def rsi2_connors(df):
    c = df["close"]
    r, s200, s5 = ta.rsi(c, 2), ta.sma(c, 200), ta.sma(c, 5)
    return Rules(long=(c > s200) & (r < 10), short=(c < s200) & (r > 90),
                 exit_long=c > s5, exit_short=c < s5, atr=_atr(df))


def connors_crsi(df):
    c = df["close"]
    cr, s200 = ta.connors_rsi(c), ta.sma(c, 200)
    return Rules(long=(c > s200) & (cr < 10), short=(c < s200) & (cr > 90),
                 exit_long=cr > 70, exit_short=cr < 30, atr=_atr(df))


def bb_rsi(df):
    c = df["close"]
    lo, mid, hi = ta.bollinger(c, 20, 2)
    r = ta.rsi(c, 14)
    return Rules(long=(c < lo) & (r < 30), short=(c > hi) & (r > 70),
                 exit_long=c >= mid, exit_short=c <= mid, atr=_atr(df))


def ibs(df):
    c = df["close"]
    rng = (df["high"] - df["low"]).replace(0, float("nan"))
    v = (c - df["low"]) / rng
    s200 = ta.sma(c, 200)
    return Rules(long=(c > s200) & (v < 0.15), short=(c < s200) & (v > 0.85),
                 exit_long=v > 0.75, exit_short=v < 0.25, atr=_atr(df))


def stochrsi_ema200(df):
    c = df["close"]
    k, d = ta.stoch_rsi(c)
    e = ta.ema(c, 200)
    up = (k > d) & (k.shift() <= d.shift())
    dn = (k < d) & (k.shift() >= d.shift())
    return Rules(long=(c > e) & up & (k < 20), short=(c < e) & dn & (k > 80), atr=_atr(df))


def pullback_trend(df):
    """The classic '90% win rate' setup: trade with the trend, tiny target, wide stop."""
    c = df["close"]
    e50, e200 = ta.ema(c, 50), ta.ema(c, 200)
    r = ta.rsi(c, 14)
    trend_up = (c > e200) & (e50 > e200)
    trend_dn = (c < e200) & (e50 < e200)
    return Rules(long=trend_up & (r < 40), short=trend_dn & (r > 60), atr=_atr(df))


def supertrend_adx(df):
    d = ta.supertrend_dir(df, 10, 3)
    a = ta.adx(df, 14)
    flip_up = (d == 1) & (d.shift() == -1)
    flip_dn = (d == -1) & (d.shift() == 1)
    return Rules(long=flip_up & (a > 20), short=flip_dn & (a > 20),
                 exit_long=flip_dn, exit_short=flip_up, atr=_atr(df))


def donchian(df):
    c = df["close"]
    hi20, lo20 = df["high"].rolling(20).max().shift(), df["low"].rolling(20).min().shift()
    hi10, lo10 = df["high"].rolling(10).max().shift(), df["low"].rolling(10).min().shift()
    return Rules(long=c > hi20, short=c < lo20, exit_long=c < lo10, exit_short=c > hi10, atr=_atr(df))


def london_breakout(df):
    """Gold favourite: Asian range 00:00-07:00 UTC, trade its break 07:00-11:00 UTC,
    stop at the other side of the range, target 1x range, close by 20:00 UTC. 1h only."""
    idx = df.index
    day = idx.floor("D")
    asia = (idx.hour < 7)
    hi = df["high"].where(asia).groupby(day).transform("max")
    lo = df["low"].where(asia).groupby(day).transform("min")
    c = df["close"]
    window = (idx.hour >= 7) & (idx.hour <= 10)
    rng = (hi - lo)
    a = _atr(df)
    ok = window & (rng > 0.3 * a) & (rng < 3 * a)
    first_up = (c > hi) & ok
    first_dn = (c < lo) & ok
    # only the first break of the day
    taken = (first_up | first_dn).groupby(day).cumsum()
    late = pd.Series(idx.hour >= 20, index=idx)
    return Rules(long=first_up & (taken == 1), short=first_dn & (taken == 1),
                 exit_long=late, exit_short=late, atr=a, sl_dist=rng, tp_dist=rng)


STRATEGIES = [
    Strategy("rsi2", "RSI(2) Коннорса", "винрейт 75-90% на акциях",
             "выход, когда цена закроется выше/ниже SMA(5)", rsi2_connors, tags=["mean-reversion"]),
    Strategy("crsi", "Connors RSI", "винрейт 75-85%",
             "выход, когда Connors RSI вернётся к 70 (лонг) или 30 (шорт)", connors_crsi, tags=["mean-reversion"]),
    Strategy("bb_rsi", "Боллинджер + RSI", "«90% винрейт» в видео",
             "выход у средней линии Боллинджера", bb_rsi, sl_atr=2.0, tags=["mean-reversion"]),
    Strategy("ibs", "IBS (сила закрытия бара)", "винрейт 70-80%",
             "выход, когда бар закроется у своего максимума/минимума", ibs, tags=["mean-reversion"]),
    Strategy("stochrsi", "Stoch RSI + EMA 200", "«90% винрейт» в видео",
             "тейк 1 ATR, стоп 1.5 ATR", stochrsi_ema200, sl_atr=1.5, tp_atr=1.0, max_bars=48,
             tags=["mean-reversion"]),
    Strategy("scalp_05_3", "Откат по тренду, тейк 0.5 / стоп 3 ATR", "«90%+ винрейт» скальпинг",
             "тейк 0.5 ATR, стоп 3 ATR", pullback_trend, sl_atr=3.0, tp_atr=0.5, max_bars=48,
             tags=["tiny-target"]),
    Strategy("scalp_03_6", "Откат по тренду, тейк 0.3 / стоп 6 ATR", "«95% винрейт» скальпинг",
             "тейк 0.3 ATR, стоп 6 ATR", pullback_trend, sl_atr=6.0, tp_atr=0.3, max_bars=96,
             tags=["tiny-target"]),
    Strategy("london", "Пробой азиатской сессии (Лондон)", "«80-90% винрейт» на золоте",
             "стоп за другой стороной азиатского диапазона, тейк 1 диапазон, выход до 20:00 UTC",
             london_breakout, tags=["breakout"], tfs=["1h"]),
    Strategy("supertrend", "Supertrend + ADX (тренд)", "для сравнения: винрейт 35-45%",
             "выход при развороте Supertrend, стоп 3 ATR", supertrend_adx, sl_atr=3.0, tags=["trend"]),
    Strategy("donchian", "Пробой канала Дончиана 20/10 (тренд)", "для сравнения: винрейт 30-40%",
             "выход при пробое 10-барного минимума/максимума, стоп 2 ATR", donchian, sl_atr=2.0, tags=["trend"]),
]

BY_KEY = {s.key: s for s in STRATEGIES}
