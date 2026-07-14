"""
MACD 指标（参数驱动，支持均线类型选择和 ATR 归一化）

params:
    fast (int):    快线周期，默认 12
    slow (int):    慢线周期，默认 26
    signal (int):  信号线周期，默认 9
    ma_type (str): "MA" / "EMA"（默认）/ "IIR" / "ONE_EURO" / "JMA"
    atr_norm (bool): 是否用 ATR(14) 归一化 DIF，默认 False
    beta (float):  ONE_EURO 的 beta 参数，默认 0.05
    phase (int):   JMA 的 phase 参数，默认 0
"""
import numpy as np
import pandas as pd

from .base import BaseIndicator, IndicatorRegistry
from .iir import apply_iir_filter
from .one_euro import OneEuroFilter
from .atr import ATRIndicator
from .jma import JMAIndicator


@IndicatorRegistry.register("MACD")
class MACDIndicator(BaseIndicator):
    @property
    def display_name(self) -> str:
        return "MACD"

    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        fast = int(params.get("fast", 12))
        slow = int(params.get("slow", 26))
        signal = int(params.get("signal", 9))
        ma_type = params.get("ma_type", "EMA")
        atr_norm = params.get("atr_norm", False)
        close = df["close"]
        high = df["high"]
        low = df["low"]

        # ── DIF：根据均线类型计算 ──
        if ma_type == "MA":
            dif_raw = close.rolling(fast).mean() - close.rolling(slow).mean()
        elif ma_type == "IIR":
            alpha_fast = np.float32(2.0 / (fast + 1))
            alpha_slow = np.float32(2.0 / (slow + 1))
            close_np = close.to_numpy()
            iir_fast = apply_iir_filter(close_np, alpha=alpha_fast, beta=0.25)
            iir_slow = apply_iir_filter(close_np, alpha=alpha_slow, beta=0.25)
            dif_raw = pd.Series(iir_fast) - pd.Series(iir_slow)
        elif ma_type == "ONE_EURO":
            beta = float(params.get("beta", 0.05))
            close_np = close.to_numpy()
            f_fast = OneEuroFilter.filter_with_days(N=fast, beta=beta, freq=1.0)
            f_slow = OneEuroFilter.filter_with_days(N=slow, beta=beta, freq=1.0)
            oe_fast = np.array([f_fast.filter(float(x)) for x in close_np])
            oe_slow = np.array([f_slow.filter(float(x)) for x in close_np])
            dif_raw = pd.Series(oe_fast) - pd.Series(oe_slow)
        elif ma_type == "JMA":
            phase = int(params.get("phase", 0))
            _jma_ind = JMAIndicator()
            jma_fast = _jma_ind.compute(df, {"periods": [fast], "phase": phase})
            jma_slow = _jma_ind.compute(df, {"periods": [slow], "phase": phase})
            dif_raw = jma_fast[f"JMA_{fast}"] - jma_slow[f"JMA_{slow}"]
        else:  # EMA（默认）
            dif_raw = close.ewm(span=fast, adjust=False).mean() - close.ewm(span=slow, adjust=False).mean()

        # ── ATR 归一化 ──
        if atr_norm:
            atr_period = int(params.get("atr_period", 14))
            atr_df = ATRIndicator().compute(df, {"period": atr_period})
            atr = atr_df[f"ATR_{atr_period}"]
            dif = dif_raw / atr * 50  # ATR 归一化后乘以 50（后续 MACD 柱状图会再乘 2，等效于乘以 100）
        else:
            dif = dif_raw

        dea = dif.ewm(span=signal, adjust=False).mean()
        macd_bar = (dif - dea) * 2

        return pd.DataFrame({
            "date": df["date"],
            "close": close,
            "DIF": dif,
            "DEA": dea,
            "MACD": macd_bar,
        })
