"""
ATR 平均真实波幅指标

公式：
  TR = max(high-low, |high-close_prev|, |low-close_prev|)
  ATR(N) = TR 的 N 日简单移动平均

params:
    period (int): ATR 周期，默认 20
"""
import numpy as np
import pandas as pd

from .base import BaseIndicator, IndicatorRegistry


@IndicatorRegistry.register("ATR")
class ATRIndicator(BaseIndicator):
    @property
    def display_name(self) -> str:
        return "ATR（平均真实波幅）"

    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        period = int(params.get("period", 20))
        high = df["high"]
        low = df["low"]
        close = df["close"]

        high_low = high - low
        high_close = np.abs(high - close.shift(1))
        low_close = np.abs(low - close.shift(1))
        tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
        atr = tr.rolling(period).mean()

        return pd.DataFrame({
            "date": df["date"],
            "close": close,
            f"ATR_{period}": atr,
        })
