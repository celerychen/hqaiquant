"""
Jurik Moving Average (JMA)

Mark Jurik 的自适应移动平均线——在高波动时快速跟踪趋势，低波动时强力平滑降噪。

params:
    periods (list[int]): 周期列表，默认 [7]
    phase (float): 相位控制 [-100, 100]，默认 0
        -100 = 最滞后（最平滑）
        0    = 中性
        +100 = 最超前（最灵敏）
"""
import numpy as np
import pandas as pd

from .base import BaseIndicator, IndicatorRegistry


@IndicatorRegistry.register("JMA")
class JMAIndicator(BaseIndicator):
    @property
    def display_name(self) -> str:
        return "JMA（Jurik 自适应均线）"

    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        periods = self._parse_periods(params, default=[7])
        phase = float(params.get("phase", 0))
        close = df["close"]
        result = df[["date", "close"]].copy()

        for _length in periods:
            jma_vals = self._calc_jma(close.to_numpy(dtype=np.float64), _length, phase)
            result[f"JMA_{_length}"] = jma_vals

        return result

    @staticmethod
    def _calc_jma(close: np.ndarray, length: int, phase: float) -> np.ndarray:
        """
        完整 JMA 算法实现（基于 pandas_ta jma_tmp.py）

        Args:
            close: 收盘价数组
            length: 周期（类似均线天数）
            phase: 相位 [-100, 100]
        Returns:
            JMA 值数组（前 length-1 个为 NaN）
        """
        _length = int(length)
        m = len(close)
        if m < _length:
            return np.full(m, np.nan)

        jma = np.zeros(m, dtype=np.float64)
        volty = np.zeros(m, dtype=np.float64)
        v_sum = np.zeros(m, dtype=np.float64)

        # ── 静态变量 ──
        sum_length = 10
        ln = 0.5 * (_length - 1)
        pr = 0.5 if phase < -100 else 2.5 if phase > 100 else 1.5 + phase * 0.01
        length1 = max((np.log(np.sqrt(ln)) / np.log(2.0)) + 2.0, 0) if ln > 0 else 2.0
        pow1 = max(length1 - 2.0, 0.5)
        length2 = length1 * np.sqrt(ln) if ln > 0 else 0
        bet = length2 / (length2 + 1) if (length2 + 1) != 0 else 0
        beta = 0.45 * (_length - 1) / (0.45 * (_length - 1) + 2.0)

        # ── 初始值 ──
        kv = det0 = det1 = ma2 = 0.0
        jma[0] = ma1 = uBand = lBand = close[0]

        for i in range(1, m):
            price = close[i]

            # ── 价格波动率 ──
            del1 = price - uBand
            del2 = price - lBand
            volty[i] = max(abs(del1), abs(del2)) if abs(del1) != abs(del2) else 0

            # ── 相对波动率因子 ──
            v_sum[i] = v_sum[i - 1] + (volty[i] - volty[max(i - sum_length, 0)]) / sum_length
            start_idx = max(i - 65, 0)
            avg_volty = np.mean(v_sum[start_idx:i + 1])
            d_volty = 0 if avg_volty == 0 else volty[i] / avg_volty
            r_volty = max(1.0, min(np.power(length1, 1.0 / pow1), d_volty))

            # ── Jurik 波动率带 ──
            pow2 = np.power(r_volty, pow1)
            kv = np.power(bet, np.sqrt(pow2))
            uBand = price if (del1 > 0) else price - (kv * del1)
            lBand = price if (del2 < 0) else price - (kv * del2)

            # ── Jurik 动态因子（自适应 alpha） ──
            power = np.power(r_volty, pow1)
            alpha = np.power(beta, power)

            # ── 第一阶段：自适应 EMA ──
            ma1 = ((1 - alpha) * price) + (alpha * ma1)

            # ── 第二阶段：Kalman 滤波 ──
            det0 = ((price - ma1) * (1 - beta)) + (beta * det0)
            ma2 = ma1 + pr * det0

            # ── 第三阶段：Jurik 自适应滤波 ──
            det1 = ((ma2 - jma[i - 1]) * (1 - alpha) * (1 - alpha)) + (alpha * alpha * det1)
            jma[i] = jma[i - 1] + det1

        # 前 length-1 个值标记为 NaN（lookback）
        jma[:_length - 1] = np.nan

        return jma
