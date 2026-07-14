"""
Yang-Zhang 波动率指标

公式：
  σ² = k·σₒ² + (1-k)·σ꜀² + k·σᵣ²
  其中 k = 0.34 / (1.34 + (n+1)/(n-1))

params:
    window (int): 滚动窗口，默认 20
    annualize (bool): 是否年化（×√240），默认 False
    trading_days (int): 年化交易日，默认 240
"""
import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

from .base import BaseIndicator, IndicatorRegistry


@IndicatorRegistry.register("YZ_VOLATILITY")
class YangZhangVolatilityIndicator(BaseIndicator):
    @property
    def display_name(self) -> str:
        return "Yang-Zhang 波动率"

    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        window = int(params.get("window", 20))
        annualize = bool(params.get("annualize", False))
        trading_days = int(params.get("trading_days", 240))

        O = df['open'].values
        H = df['high'].values
        L = df['low'].values
        C = df['close'].values
        n = len(O)

        if n < window + 1:
            raise ValueError(f"数据长度({n})不足，至少需要 {window+1} 天（含隔夜跳空）")

        # 隔夜跳空 ln(今日开盘 / 昨日收盘)
        o_t = np.full(n, np.nan)
        o_t[1:] = np.log(O[1:] / C[:-1])

        # 日内对数收益分量
        c_t = np.log(C / O)
        u_t = np.log(H / O)
        d_t = np.log(L / O)

        # 滑动窗口
        o_valid = o_t[1:]
        c_valid = c_t[1:]
        u_valid = u_t[1:]
        d_valid = d_t[1:]

        o_view = sliding_window_view(o_valid, window_shape=window)
        c_view = sliding_window_view(c_valid, window_shape=window)
        u_view = sliding_window_view(u_valid, window_shape=window)
        d_view = sliding_window_view(d_valid, window_shape=window)

        open_var = np.var(o_view, axis=1, ddof=1)
        close_var = np.var(c_view, axis=1, ddof=1)

        rs_comp = u_view * (u_view - c_view) + d_view * (d_view - c_view)
        rs_mean = np.mean(rs_comp, axis=1)
        rs_mean = np.maximum(0, rs_mean)

        k = 0.34 / (1.34 + (window + 1) / (window - 1))
        sigma2 = open_var + k * close_var + (1 - k) * rs_mean
        daily_vol = np.sqrt(sigma2)

        if annualize:
            daily_vol = daily_vol * np.sqrt(trading_days)

        result = np.full(n, np.nan)
        result[window:] = daily_vol

        return pd.DataFrame({
            "date": df["date"],
            "close": df["close"],
            f"YZ_VOL_{window}": result
        })
