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

可选对 CHOP 序列再做一次均线平滑（叠加均线）：
  params:
    window (int):     CHOP 滚动窗口，默认 14
    ma_type (str):    均线类型，取值 MA / EMA / IIR / ONE_EURO / JMA / NONE，默认 'MA'
    ma_period (int):  均线周期，默认 9
    ma_beta (float):  仅 IIR / ONE_EURO 生效；IIR 默认 0.25（[0,1)），ONE_EURO 默认 0.05（[0,0.1]）
    ma_phase (float): 仅 JMA 生效，相位 [-100,100]，默认 0（中性）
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

        result = pd.DataFrame({
            "date": df["date"],
            "close": df["close"],
            f"CHOP_{window}": chop
        })

        # ── 可选：对 CHOP 序列再做一次均线平滑 ──
        ma_type = str(params.get("ma_type", "MA")).upper()
        if ma_type and ma_type != "NONE":
            ma_period = int(params.get("ma_period", 9))
            if ma_period < 1:
                raise ValueError(f"CHOP 均线周期至少为 1，当前为 {ma_period}")
            ma_series = self._smooth_chop(
                chop, ma_type, ma_period,
                beta=params.get("ma_beta"), phase=params.get("ma_phase")
            )
            result[f"CHOP_MA_{ma_type}_{ma_period}"] = ma_series

        return result

    @staticmethod
    def _smooth_chop(chop: pd.Series, ma_type: str, period: int,
                     beta=None, phase=None) -> pd.Series:
        """
        对 CHOP 序列应用指定类型的均线，复用一个已实现的底层算法。

        递归类（IIR / ONE_EURO / JMA）会跳过前导 NaN（CHOP 自身预热段）后再计算，
        输出与输入等长，前导位置填 NaN。
        """
        s = pd.to_numeric(chop, errors="coerce").astype(float)
        mt = ma_type.upper()

        if mt == "MA":
            return s.rolling(period).mean()
        if mt == "EMA":
            return s.ewm(span=period, adjust=False).mean()

        # ── 递归类：跳过前导 NaN 再计算 ──
        arr = s.to_numpy(dtype=np.float64)
        out = np.full(arr.shape, np.nan, dtype=np.float64)
        valid_idx = np.where(np.isfinite(arr))[0]
        if valid_idx.size == 0:
            return pd.Series(out, index=s.index)

        i0 = valid_idx[0]
        sub = arr[i0:]

        if mt == "IIR":
            from .iir import apply_iir_filter
            b = 0.25 if beta is None else float(beta)
            out[i0:] = apply_iir_filter(sub, alpha=np.float32(2.0 / (period + 1)), beta=b)
        elif mt == "ONE_EURO":
            from .one_euro import OneEuroFilter
            b = 0.05 if beta is None else float(beta)
            f = OneEuroFilter.filter_with_days(N=period, beta=b, freq=1.0)
            out[i0:] = np.array([float(f.filter(float(x))) for x in sub], dtype=np.float64)
        elif mt == "JMA":
            from .jma import JMAIndicator
            ph = 0.0 if phase is None else float(phase)
            out[i0:] = JMAIndicator._calc_jma(sub, period, ph)
        else:
            # 未知类型回退到简单均线
            return s.rolling(period).mean()

        return pd.Series(out, index=s.index)
