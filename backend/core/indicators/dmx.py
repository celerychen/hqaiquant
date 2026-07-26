"""
DMX 双极性方向指标 (Dual-Polarity Directional Movement Index)

Jurik Research 提出的「双极性」方向指标，可替代经典 DMI / ADX：
  - 正值 = 上涨趋势占优
  - 负值 = 下跌趋势占优
  - 接近 0 = 无明显方向（震荡 / 横盘）

正确计算方式（关键：先平滑，再比）：
  1) 逐根 bar 计算原始 +DM / −DM / TR：
       +DM_t = max(High_t − High_{t-1}, 0)  当 (High_t − High_{t-1}) > (Low_{t-1} − Low_t)
             = 0                            否则
       −DM_t = max(Low_{t-1} − Low_t, 0)   当 (Low_{t-1} − Low_t) > (High_t − High_{t-1})
             = 0                            否则
       TR_t  = max(High_t − Low_t, |High_t − Close_{t-1}|, |Low_t − Close_{t-1}|)
  2) 对 +DM / −DM / TR 三者各自做【一段窗口】的均线平滑（ma_type + window）。
     这一步是【唯一的一次平滑】——把上涨日与下跌日的数值混在一起，
     分子分母无法直接约分，于是 +DI / −DI 变成 0~100 的连续值。
  3) +DI = 100 · sm(+DM) / sm(TR)
     −DI = 100 · sm(−DM) / sm(TR)
     DMX = (+DI − −DI) / (+DI + −DI)        → 连续曲线，范围约 (−1, +1)

⚠️ 错误做法（旧实现）：直接用「当天的 +DM」除以「当天的 TR」再套双极性，
   得到的是 ±1 方波，无平滑、无连续趋势信息。

params:
  window (int):    平滑窗口（=「过去一段时间」的长度），默认 14
  ma_type (str):   平滑 +DM/−DM/TR 的均线类型，取值 MA / EMA / IIR / ONE_EURO / JMA，默认 'EMA'
                   （DMX 必须有平滑，故不提供 NONE 选项）
  ma_beta (float): 仅 IIR / ONE_EURO 生效；IIR 默认 0.25（[0,1)），ONE_EURO 默认 0.05（[0,0.1]）
  ma_phase (float): 仅 JMA 生效，相位 [-100,100]，默认 0（中性）
"""
import numpy as np
import pandas as pd

from .base import BaseIndicator, IndicatorRegistry


@IndicatorRegistry.register("DMX")
class DMXIndicator(BaseIndicator):
    @property
    def display_name(self) -> str:
        return "DMX 双极性方向指标"

    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        window = int(params.get("window", 14))
        if window < 2:
            raise ValueError(f"DMX 窗口周期至少为 2，当前为 {window}")

        ma_type = str(params.get("ma_type", "EMA")).upper()
        if ma_type not in ("MA", "EMA", "IIR", "ONE_EURO", "JMA"):
            raise ValueError(f"DMX 不支持的均线类型: {ma_type}（可选 MA/EMA/IIR/ONE_EURO/JMA）")

        high = df['high']
        low = df['low']
        close = df['close']
        prev_high = high.shift(1)
        prev_low = low.shift(1)
        prev_close = close.shift(1)

        # 1) 原始 +DM / −DM / TR（逐根 bar）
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
        tr = pd.concat(
            [high - low, (high - prev_close).abs(), (low - prev_close).abs()],
            axis=1
        ).max(axis=1)

        # 2) 唯一的一次平滑：对 +DM / −DM / TR 各自按 selected 均线做 window 周期平滑
        #    ⚠️ +DM/−DM/TR 是「幅度」，物理上必须 ≥ 0。自适应滤波（JMA/IIR 等）在稀疏
        #    脉冲序列上可能产生负向 overshoot，破坏 DMX∈[−1,1] 前提，故平滑后裁剪到非负。
        ma_beta = params.get("ma_beta")
        ma_phase = params.get("ma_phase")
        sm_plus = np.maximum(self._smooth_component(plus_dm, ma_type, window, beta=ma_beta, phase=ma_phase), 0.0)
        sm_minus = np.maximum(self._smooth_component(minus_dm, ma_type, window, beta=ma_beta, phase=ma_phase), 0.0)
        sm_tr = np.maximum(self._smooth_component(tr, ma_type, window, beta=ma_beta, phase=ma_phase), 0.0)

        # 3) +DI / −DI（0~100 连续值）；TR 平滑值为 0（横盘无波幅）时退化为 NaN
        safe_tr = sm_tr.replace(0, np.nan)
        pdi = 100.0 * sm_plus / safe_tr
        mdi = 100.0 * sm_minus / safe_tr

        # 双极性：分母为正则比值连续；两侧 DI 皆恰为 0（真·无方向）取 0；预热段（NaN）保留 NaN
        pdi_arr = pdi.to_numpy(dtype=np.float64)
        mdi_arr = mdi.to_numpy(dtype=np.float64)
        denom_arr = (pdi + mdi).to_numpy(dtype=np.float64)
        out = np.full(denom_arr.shape, np.nan, dtype=np.float64)
        finite = np.isfinite(denom_arr) & np.isfinite(pdi_arr) & np.isfinite(mdi_arr)
        out[finite] = (pdi_arr[finite] - mdi_arr[finite]) / denom_arr[finite]
        zero_dir = (denom_arr == 0) & np.isfinite(denom_arr)
        out[zero_dir] = 0.0
        dmx = pd.Series(out, index=df.index, name=f"DMX_{window}")

        return pd.DataFrame({
            "date": df["date"],
            "close": df["close"],
            f"DMX_{window}": dmx
        })

    @staticmethod
    def _smooth_component(series: pd.Series, ma_type: str, period: int,
                          beta=None, phase=None) -> pd.Series:
        """
        对序列应用指定类型的均线（复用一个已实现的底层算法）。

        递归类（IIR / ONE_EURO / JMA）会跳过前导 NaN 后再计算，
        输出与输入等长，前导位置填 NaN（即指标预热段）。
        """
        s = pd.to_numeric(series, errors="coerce").astype(float)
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
            return s.rolling(period).mean()

        return pd.Series(out, index=s.index)
