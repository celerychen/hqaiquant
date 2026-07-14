"""
RSRS 阻力支撑相对强度指标
========================
对最高价与最低价做滚动线性回归，得到斜率 beta，
再乘以 R² 得到右偏斜率 beta_r2，最后做 M 日标准化得到 zscore。

参数：
  N (int) : 回归窗口，默认 18
  M (int) : zscore 标准化窗口，默认 600

输出列：
  beta    : 原始斜率
  beta_r2 : 右偏斜率 = beta × r2
  zscore  : M 日标准化分数
"""
import numpy as np
import pandas as pd

from .base import BaseIndicator, IndicatorRegistry
from .ts_regression import ts_linear_regress


@IndicatorRegistry.register("RSRS")
class RSRSIndicator(BaseIndicator):
    @property
    def display_name(self) -> str:
        return "RSRS（阻力支撑强度）"

    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        N = int(params.get("N", 18))    # 回归窗口
        M = int(params.get("M", 600))   # 标准化滚动窗口

        low = df["low"].to_numpy(dtype=np.float32)
        high = df["high"].to_numpy(dtype=np.float32)

        # 滚动线性回归：high = alpha + beta * low
        beta, _alpha, r2 = ts_linear_regress(low, high, N)

        # 右偏斜率 = beta * r2
        beta_r2 = beta * r2

        # M 日标准化 zscore
        beta_s = pd.Series(beta)
        roll_mean = beta_s.rolling(M, min_periods=1).mean()
        roll_std = beta_s.rolling(M, min_periods=1).std()
        roll_std = roll_std.replace(0, np.nan)
        zscore = ((beta_s - roll_mean) / roll_std).values

        result = df[["date"]].copy()
        result["beta"] = beta
        result["beta_r2"] = beta_r2
        result["zscore"] = zscore

        return result
