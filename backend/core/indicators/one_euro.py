"""
One Euro Filter（自适应低通滤波均线）

对外参数：
    periods (list[int]):  周期列表，默认 [5,10,20,30,60]
    beta (float):         速度项系数，[0, 0.1]，默认 0.05

内部换算：min_cutoff = freq / (π · (N - 1))  （N = period）
"""
import math

import numpy as np
import pandas as pd

from .base import BaseIndicator, IndicatorRegistry


# ── 底层 One Euro Filter ──
class OneEuroFilter:
    """
    One Euro Filter（一欧元滤波器）

    Args:
        freq:      采样频率（每日 1 次 → 1.0）
        min_cutoff: 最小截止频率
        beta:      速度项系数（越大越能跟踪快速变化）
        d_cutoff:  微分项截止频率
    """
    def __init__(self, freq: float, min_cutoff=1.0, beta=0.0, d_cutoff=1.0):
        self.freq = freq
        self.min_cutoff = min_cutoff
        self.beta = beta
        self.d_cutoff = d_cutoff
        self.x_prev = None
        self.dx_prev = None

        # Pre-compute constants
        self.dt = 1.0 / freq
        self.te = self.dt
        tau_d = 1.0 / (2 * math.pi * d_cutoff)
        self.alpha_d = 1.0 / (1.0 + tau_d / self.te)

    def filter(self, x):
        if self.x_prev is None:
            self.x_prev = x
            self.dx_prev = 0.0
            return x
        dx = (x - self.x_prev) / self.dt
        dx_hat = self.alpha_d * dx + (1.0 - self.alpha_d) * self.dx_prev
        cutoff = self.min_cutoff + self.beta * abs(dx_hat)
        tau = 1.0 / (2 * math.pi * cutoff)
        alpha = 1.0 / (1.0 + tau / self.te)
        x_hat = alpha * x + (1.0 - alpha) * self.x_prev
        self.x_prev = x_hat
        self.dx_prev = dx_hat
        return x_hat

    @classmethod
    def filter_with_days(cls, N: int, beta=0.0, freq=1.0):
        """按"等效周期 N"构造滤波器（内部换算为 min_cutoff）"""
        min_cutoff = freq / (math.pi * (N - 1))
        return cls(freq=freq, min_cutoff=min_cutoff, beta=beta)


# ── 指标注册 ──
@IndicatorRegistry.register("ONE_EURO")
class OneEuroIndicator(BaseIndicator):
    """One Euro Filter 自适应低通滤波均线"""

    @property
    def display_name(self) -> str:
        return "OneEuro（自适应低通滤波）"

    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        periods = self._parse_periods(params, default=[5, 10, 20, 30, 60])
        beta = float(params.get("beta", 0.05))
        close = df["close"].to_numpy()
        result = df[["date", "close"]].copy()
        for p in periods:
            f = OneEuroFilter.filter_with_days(N=p, beta=beta, freq=1.0)
            result[f"ONE_EURO_{p}"] = [float(f.filter(float(x))) for x in close]
        return result
