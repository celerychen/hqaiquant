"""
SuperTrend（超级趋势）指标
========================

算法（基于微信文章《SuperTrend 信号引擎》）：
  以 hl2 = (high + low) / 2 为源价，计算
      Upper = hl2 + Mult * ATR
      Lower = hl2 - Mult * ATR
  再用「棘轮递归」得到始终咬住价格的 SuperTrend 轨道线：
      - final_upper / final_lower 只向对持仓有利方向更新（ratchet）
      - 价格在轨道上 = 多头(trend=1)，跌破轨道 = 空头(trend=-1)
      - trend 翻转即多空反手信号（买 / 卖）

ATR 复用 atr.py 同款公式（TR 的 N 日简单移动平均），保证一致。

params:
    atr_period (int):     ATR 周期，默认 10
    multiplier  (float):  倍数 Mult，默认 3.0

返回列：
    date / close / SUPERTREND / SUPERTREND_DIR(1/-1) /
    SUPERTREND_UPPER / SUPERTREND_LOWER / SUPERTREND_SIGNAL

注：该指标为递归结构，状态从上一根 bar 继承，因此**必须在该股票
第一根 K 线起的完整序列上计算**（后端 /api/indicator 已用 limit=None
加载全量历史，再按界面日期切片返回可见窗口）。
"""
import numpy as np
import pandas as pd

from .base import BaseIndicator, IndicatorRegistry


@IndicatorRegistry.register("SUPERTREND")
class SuperTrendIndicator(BaseIndicator):
    @property
    def display_name(self) -> str:
        return "SuperTrend（超级趋势）"

    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        atr_period = int(params.get("atr_period", 10))
        mult = float(params.get("multiplier", 3.0))

        high = df["high"].astype(float)
        low = df["low"].astype(float)
        close = df["close"].astype(float)

        # ── ATR（与 atr.py 同款公式）──
        hl = high - low
        hc = (high - close.shift(1)).abs()
        lc = (low - close.shift(1)).abs()
        tr = pd.concat([hl, hc, lc], axis=1).max(axis=1)
        atr = tr.rolling(atr_period).mean()

        hl2 = (high + low) / 2.0
        upper = hl2 + mult * atr
        lower = hl2 - mult * atr

        n = len(df)
        supertrend = [None] * n
        direction = [None] * n     # 1 多头 / -1 空头
        final_up = [None] * n
        final_low = [None] * n
        signal = [None] * n

        prev_up = None
        prev_low = None
        prev_trend = 0            # 0 = 尚未确定（预热期）

        for i in range(n):
            if pd.isna(atr.iloc[i]):
                # 预热期（前 atr_period-1 根 ATR 为 NaN）：轨道线空缺，
                # 重置递归状态，下根有效 bar 重新初始化。
                prev_up = None
                prev_low = None
                prev_trend = 0
                continue

            u = float(upper.iloc[i])
            l = float(lower.iloc[i])
            c = float(close.iloc[i])

            if prev_trend == 0:
                # 首根有效 bar：默认初始化为多头
                fu = u
                fl = l
                trend = 1
            else:
                c_prev = float(close.iloc[i - 1])
                # 棘轮：只朝有利方向收紧
                fu = u if (u < prev_up or c_prev > prev_up) else prev_up
                fl = l if (l > prev_low or c_prev < prev_low) else prev_low
                # 趋势判定
                if prev_trend == 1:
                    trend = 1 if c > fl else -1
                else:
                    trend = -1 if c < fu else 1

            # 翻转信号
            if prev_trend == 1 and trend == -1:
                sig = -1          # 多 → 空：卖
            elif prev_trend == -1 and trend == 1:
                sig = 1           # 空 → 多：买
            else:
                sig = None

            st = fl if trend == 1 else fu

            final_up[i] = fu
            final_low[i] = fl
            supertrend[i] = st
            direction[i] = trend
            signal[i] = sig

            prev_up = fu
            prev_low = fl
            prev_trend = trend

        return pd.DataFrame({
            "date": df["date"],
            "close": close,
            "SUPERTREND": supertrend,
            "SUPERTREND_DIR": direction,
            "SUPERTREND_UPPER": final_up,
            "SUPERTREND_LOWER": final_low,
            "SUPERTREND_SIGNAL": signal,
        })
