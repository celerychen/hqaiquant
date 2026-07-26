"""
DMX 双极性方向指标 (Dual-Polarity Directional Movement Index)

Jurik Research 提出的「双极性」方向指标：用原始 +DM / −DM 直接套双极性公式得到有界且可正可负
的趋势方向线，再对这条 DMX 线做【一次】均线平滑（仅一次，不做 ±DM 的 JMA 预平滑）：
  - 正值 = 上涨趋势占优
  - 负值 = 下跌趋势占优
  - 接近 0  = 无明显方向（震荡 / 横盘）
官方称其可替代经典 DMI 与 ADX。

经典 DMI：        DMI  = |+DM − −DM| / |+DM + −DM|      （有界、非负、滞后、带锯齿）
双极性 DMX：      DMX  = (+DM − −DM) / (+DM + −DM)      （去绝对值 → 可正可负，原始 ±DM 直接计算）

其中 +DM / −DM 为原始方向动量（不先平滑）：
  +DM_t = max(High_t − High_{t-1}, 0)  当 (High_t − High_{t-1}) > (Low_{t-1} − Low_t)
        = 0                            否则
  −DM_t = max(Low_{t-1} − Low_t, 0)   当 (Low_{t-1} − Low_t) > (High_t − High_{t-1})
        = 0                            否则

仅做一次平滑：对最终 DMX 线用所选均线类型叠加（ma_type + ma_period），这是唯一的平滑步骤。
  params:
    window (int):    展示/列名参数（原始 ±DM 计算 DMX 本身无需窗口），默认 14
    ma_type (str):   对 DMX 线做平滑的均线类型，取值 MA / EMA / IIR / ONE_EURO / JMA / NONE，默认 'MA'
    ma_period (int): 平滑周期，默认 9
"""
import numpy as np
import pandas as pd

from .base import BaseIndicator, IndicatorRegistry
from .jma import JMAIndicator


@IndicatorRegistry.register("DMX")
class DMXIndicator(BaseIndicator):
    @property
    def display_name(self) -> str:
        return "DMX 双极性方向指标"

    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        window = int(params.get("window", 14))
        if window < 2:
            raise ValueError(f"DMX 窗口周期至少为 2，当前为 {window}")

        high = df['high']
        low = df['low']
        prev_high = high.shift(1)
        prev_low = low.shift(1)

        up = high - prev_high
        down = prev_low - low
        plus_dm = pd.Series(
            np.where((up > down) & (up > 0), up, 0.0),
            index=df.index
        )
        minus_dm = pd.Series(
            np.where((down > up) & (down > 0), down, 0.0),
            index=df.index
        )

        # 原始 ±DM 直接套双极性公式（不做 JMA 预平滑）
        denom = plus_dm + minus_dm
        dmx_vals = np.where(denom != 0, (plus_dm - minus_dm) / denom, 0.0)
        dmx = pd.Series(dmx_vals, index=df.index, name=f"DMX_{window}")

        result = pd.DataFrame({
            "date": df["date"],
            "close": df["close"],
            f"DMX_{window}": dmx
        })

        # ── 仅做一次平滑：对最终 DMX 线用所选均线类型叠加（这就是唯一的一次平滑）──
        ma_type = str(params.get("ma_type", "MA")).upper()
        if ma_type and ma_type != "NONE":
            ma_period = int(params.get("ma_period", 9))
            if ma_period < 1:
                raise ValueError(f"DMX 均线周期至少为 1，当前为 {ma_period}")
            result[f"DMX_MA_{ma_type}_{ma_period}"] = self._smooth_dmx(dmx, ma_type, ma_period)

        return result

    @staticmethod
    def _smooth_dmx(dmx: pd.Series, ma_type: str, period: int) -> pd.Series:
        """
        对 DMX 序列应用指定类型的均线，复用一个已实现的底层算法。

        递归类（IIR / ONE_EURO / JMA）会跳过前导 NaN（DMX 自身预热段）后再计算，
        输出与输入等长，前导位置填 NaN。
        """
        s = pd.to_numeric(dmx, errors="coerce").astype(float)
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
            out[i0:] = apply_iir_filter(sub, alpha=np.float32(2.0 / (period + 1)), beta=0.25)
        elif mt == "ONE_EURO":
            from .one_euro import OneEuroFilter
            f = OneEuroFilter.filter_with_days(N=period, beta=0.05, freq=1.0)
            out[i0:] = np.array([float(f.filter(float(x))) for x in sub], dtype=np.float64)
        elif mt == "JMA":
            from .jma import JMAIndicator
            out[i0:] = JMAIndicator._calc_jma(sub, period, 0.0)
        else:
            # 未知类型回退到简单均线
            return s.rolling(period).mean()

        return pd.Series(out, index=s.index)
