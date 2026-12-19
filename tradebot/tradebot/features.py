"""Technical features via the `ta` library (SMA/RSI/ATR) over completed candles."""
import numpy as np
import pandas as pd
from . import config
from ta.momentum import RSIIndicator
from ta.trend import SMAIndicator
from ta.volatility import AverageTrueRange

def _last(series):
    v = series.iloc[-1]
    return None if pd.isna(v) else float(v)

def _atr(h, l, c, n=14):
    """ta's ATR raises on fewer than n rows; return NaN instead."""
    if len(c) <= n:
        return pd.Series(np.nan, index=c.index)
    out = AverageTrueRange(h, l, c, n).average_true_range().copy()
    out.iloc[:n - 1] = np.nan                  # ta leaves zeros before the first full window
    return out

def daily_atr_series(df, n=14):
    """Daily ATR(n) from intraday bars, aligned to every bar and CAUSAL: bars of UTC day d see the ATR of the
    last fully completed day before d. NaN until n+1 completed days exist."""
    day = (df["ts"] // 86400).astype("int64")
    g = df.assign(day=day).groupby("day", sort=True)
    d = pd.DataFrame({"high": g["high"].max(), "low": g["low"].min(), "close": g["close"].last()})
    atr = _atr(d["high"], d["low"], d["close"], n)
    days = d.index.values
    pos = np.searchsorted(days, day.values, side="left") - 1          # last day strictly before this bar's day
    vals = atr.values
    return pd.Series(np.where(pos >= 0, vals[np.clip(pos, 0, None)], np.nan), index=df.index)

def _stop_atr(setup, atr_bar, datr):
    return datr if setup.atr_mode == "daily" else atr_bar

def compute(candles, setup=None):
    """candles: list of dicts (open,high,low,close,volume) sorted ascending."""
    setup = setup or config.DEFAULT_SETUP
    if len(candles) < 30:
        return None
    df = pd.DataFrame(candles)
    c, h, l, v = df["close"], df["high"], df["low"], df["volume"]
    s10 = _last(SMAIndicator(c, 10).sma_indicator()); s30 = _last(SMAIndicator(c, 30).sma_indicator())
    vol_avg = float(v.iloc[-21:-1].mean())
    atr_bar = _last(_atr(h, l, c, 14))
    datr = _last(daily_atr_series(df)) if "ts" in df else None
    return {
        "bar_ts": float(df["ts"].iloc[-1]) if "ts" in df else None,
        "daily_atr": datr, "stop_atr": _stop_atr(setup, atr_bar, datr),
        "price": float(c.iloc[-1]),
        "ret_5": float(c.iloc[-1] / c.iloc[-6] - 1),
        "ret_24": float(c.iloc[-1] / c.iloc[-25] - 1) if len(c) > 25 else float(c.iloc[-1] / c.iloc[0] - 1),
        "sma_ratio": s10 / s30 - 1,
        "rsi": _last(RSIIndicator(c, 14).rsi()),
        "atr": atr_bar,
        "vol_ratio": float(v.iloc[-1] / vol_avg) if vol_avg else 1.0,
    }


def compute_frame(df, setup=None):
    """Vectorised, causal version of compute() for every bar (row i uses bars <= i). Used by the backtest."""
    c, h, l, v = df["close"], df["high"], df["low"], df["volume"]
    out = pd.DataFrame(index=df.index)
    out["price"] = c
    if "ts" in df:
        out["bar_ts"] = df["ts"].astype(float)
    out["ret_5"] = c / c.shift(5) - 1
    out["ret_24"] = c / c.shift(24) - 1
    out["sma_ratio"] = SMAIndicator(c, 10).sma_indicator() / SMAIndicator(c, 30).sma_indicator() - 1
    out["rsi"] = RSIIndicator(c, 14).rsi()
    out["atr"] = _atr(h, l, c, 14)
    out["daily_atr"] = daily_atr_series(df)
    out["stop_atr"] = _stop_atr(setup or config.DEFAULT_SETUP, out["atr"], out["daily_atr"])
    avg = v.shift(1).rolling(20).mean()
    out["vol_ratio"] = (v / avg).where(avg > 0, 1.0)
    return out
