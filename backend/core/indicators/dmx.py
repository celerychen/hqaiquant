"""
DMX 双极性方向指标 (Dual-Polarity Directional Movement Index)

Jurik Research 提出的「双极性」方向指标：先对 +DM / −DM 用 JMA 平滑（降噪、低延迟），
再套双极性公式，得到有界且可正可负的趋势方向线：
  - 正值 = 上涨趋势占优
  - 负值 = 下跌趋势占优
  - 接近 0  = 无明显方向（震荡 / 横盘）
官方称其可替代经典 DMI 与 ADX。

经典 DMI：        DMI  = |+DM − −DM| / |+DM + −DM|      （有界、非负、滞后、带锯齿）
双极性 DMX：      DMX  = (+DM − −DM) / (+DM + −DM)      （去绝对值 → 可正可负）

其中 +DM / −DM 先经 JMA 平滑（本实现复用 backend/core/indicators/jma.py）：
  +DM_t = max(High_t − High_{t-1}, 0)  当 (High_t − High_{t-1}) > (Low_{t-1} − Low_t)
        = 0                            否则
  −DM_t = max(Low_{t-1} − Low_t, 0)   当 (Low_{t-1} − Low_t) > (High_t − High_{t-1})
        = 0                            否则

可选对 DMX 序列再做一次均线平滑（叠加均线，与 CHOP 一致）：
  params:
    window (int):    JMA 平滑 +DM/−DM 的周期（窗口），默认 14
    ma_type (str):   均线类型，取值 MA / EMA / IIR / ONE_EURO / JMA / NONE，默认 'MA'
    ma_period (int): 均线周期，默认 9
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

        # 用 JMA 平滑 +DM / −DM（复用已实现的 Jurik 自适应均线，phase=0 中性）
        sm_plus = pd.Series(
            JMAIndicator._calc_jma(plus_dm.to_numpy(dtype=np.float64), window, 0.0),
            index=df.index
        )
        sm_minus = pd.Series(
            JMAIndicator._calc_jma(minus_dm.to_numpy(dtype=np.float64), window, 0.0),
            index=df.index
        )

        # 双极性公式：分母为零（双侧 DM 皆 0，如横盘）时 DMX 无定义 → 取 0
        denom = sm_plus + sm_minus
        dmx_vals = np.where(denom != 0, (sm_plus - sm_minus) / denom, 0.0)
        dmx = pd.Series(dmx_vals, index=df.index, name=f"DMX_{window}")

        result = pd.DataFrame({
            "date": df["date"],
            "close": df["close"],
            f"DMX_{window}": dmx
        })

        # ── 可选：对 DMX 序列再做一次均线平滑（与 CHOP 完全一致）──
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
