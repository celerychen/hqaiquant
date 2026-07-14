"""
均线斜率（角度，通达信兼容）

公式：
  A1  := MA(C, P)                                # P周期均线
  A1S := (A1 - REF(A1, 2)) / REF(A1, 2) * 100    # 2日前变化率(%)
  A1D := ATAN(A1S) * 180/π                       # 反正切转角度(度)

params:
    periods (list[int]):  周期列表，默认 [5, 10, 20, 60]
    ma_type (str):        "MA"（默认）/ "EMA" / "IIR" / "ONE_EURO" / "JMA"
    beta (float):         IIR/OneEuro 的 beta 参数，默认 0.25（IIR）/ 0.05（OneEuro）
    phase (int):          JMA 的 phase 参数，默认 0（-100~100）
"""
import numpy as np
import pandas as pd

from .base import BaseIndicator, IndicatorRegistry
from .iir import apply_iir_filter
from .one_euro import OneEuroFilter
from .jma import JMAIndicator


@IndicatorRegistry.register("MA_SLOPE")
class MASlopeIndicator(BaseIndicator):
    @property
    def display_name(self) -> str:
        return "MA_SLOPE（均线角度）"

    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        periods = self._parse_periods(params, default=[5, 10, 20, 60])
        ma_type = params.get("ma_type", "MA")
        beta = float(params.get("beta", 0.25))
        phase = int(params.get("phase", 0))
        close = df["close"]
        result = df[["date", "close"]].copy()

        # JMA 计算器（复用实例避免重复创建）
        _jma_ind = JMAIndicator()

        for p in periods:
            # ── 根据均线类型计算均线 ──
            if ma_type == "EMA":
                ma = close.ewm(span=p, adjust=False).mean()
            elif ma_type == "IIR":
                alpha = np.float32(2.0 / (p + 1))
                ma = pd.Series(apply_iir_filter(close.to_numpy(), alpha=alpha, beta=beta))
            elif ma_type == "ONE_EURO":
                f = OneEuroFilter.filter_with_days(N=p, beta=beta, freq=1.0)
                ma = pd.Series([float(f.filter(float(x))) for x in close.to_numpy()])
            elif ma_type == "JMA":
                jma_df = _jma_ind.compute(df, {"periods": [p], "phase": phase})
                ma = jma_df[f"JMA_{p}"]
            else:  # MA（默认）
                ma = close.rolling(p).mean()

            ma_prev = ma.shift(2)
            a1s = (ma - ma_prev) / ma_prev * 100
            a1d = np.degrees(np.arctan(a1s))

            prefix = ma_type if ma_type != "MA" else "SLOPE"
            result[f"{prefix}_{p}"] = a1d

        return result
