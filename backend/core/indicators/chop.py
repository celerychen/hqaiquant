"""
CHOP 震荡指标 (Choppiness Index)

衡量市场处于震荡还是趋势状态，取值范围 0–100：
  - 值越高（接近 100）= 震荡市
  - 值越低（接近 0）  = 趋势市
  - 常用经验阈值：>61.8 偏震荡，<38.2 偏趋势

公式（窗口 N）：
  TR_t      = max(High - Low, |High - Close_{t-1}|, |Low - Close_{t-1}|)
  ATR_sum   = sum(TR_t, N)                       # N 日真实波幅之和
  range_HL  = max(High, N) - min(Low, N)        # N 日最高价 - 最低价
  CHOP      = 100 * log10(ATR_sum / range_HL) / log10(N)

params:
    window (int): 滚动窗口，默认 14
"""
import numpy as np
import pandas as pd

from .base import BaseIndicator, IndicatorRegistry


@IndicatorRegistry.register("CHOP")
class ChoppinessIndexIndicator(BaseIndicator):
    @property
    def display_name(self) -> str:
        return "CHOP 震荡指标"

    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        window = int(params.get("window", 14))
        if window < 2:
            raise ValueError(f"CHOP 窗口周期至少为 2，当前为 {window}")

        high = df['high']
        low = df['low']
        close_prev = df['close'].shift(1)

        high_low = high - low
        high_close = (high - close_prev).abs()
        low_close = (low - close_prev).abs()

        # N 日真实波幅之和
        tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
        atr_sum = tr.rolling(window=window).sum()

        # N 日最高价 - 最低价
        highest_high = high.rolling(window=window).max()
        lowest_low = low.rolling(window=window).min()
        denominator = (highest_high - lowest_low).replace(0, np.nan)

        chop = 100 * np.log10(atr_sum / denominator) / np.log10(window)

        return pd.DataFrame({
            "date": df["date"],
            "close": df["close"],
            f"CHOP_{window}": chop
        })
