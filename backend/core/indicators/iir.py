"""
2 阶 IIR 低通滤波均线（含底层 IIR 滤波器）

对外参数：
    periods (list[int]):  周期列表，默认 [5,10,20,60]
    beta (float):         2 阶极点偏移（[0, 1)），默认 0.25

内部换算：alpha = 2 / (period + 1)
"""
import numpy as np
import pandas as pd
from scipy.signal import lfilter, lfilter_zi


# ── 底层 IIR 滤波器 ──
def apply_iir_filter(raw_data, alpha=0.5, beta=0.0):
    """
    2 阶 IIR 低通滤波器

    Args:
        raw_data: list / ndarray / pd.Series，输入序列
        alpha:  衰减系数（对应 EMA 的 2/(days+1)）
        beta:   2 阶极点偏移，0~1 之间

    Returns:
        np.ndarray（dtype=float32），与输入等长
    """
    if raw_data is None or len(raw_data) == 0:
        return np.array([], dtype=np.float32)

    data = np.array(raw_data, dtype=np.float32)
    k = 1 - alpha / 2 - (alpha * beta) / 2
    b0 = 1 - k**2
    b1 = -2 * (1 - alpha) + 2 * k**2
    b2 = (1 - alpha)**2 - k**2
    a1 = -2 * (1 - alpha)
    a2 = (1 - alpha)**2

    b = [b0, b1, b2]
    a = [1, a1, a2]

    zi = lfilter_zi(b, a) * data[0]
    filtered_data, _ = lfilter(b, a, data, zi=zi)
    filtered_data[0] = data[0]

    return filtered_data


# ── 指标注册 ──
from .base import BaseIndicator, IndicatorRegistry  # noqa: E402


@IndicatorRegistry.register("IIR")
class IIRIndicator(BaseIndicator):
    """2 阶 IIR 低通滤波均线"""

    @property
    def display_name(self) -> str:
        return "IIR（低通滤波均线）"

    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        periods = self._parse_periods(params, default=[5, 10, 20, 60])
        beta = float(params.get("beta", 0.25))
        close = df["close"].to_numpy()
        result = df[["date", "close"]].copy()
        for p in periods:
            alpha = np.float32(2.0 / (p + 1))
            filtered = apply_iir_filter(close, alpha=alpha, beta=beta)
            result[f"IIR_{p}"] = filtered
        return result
