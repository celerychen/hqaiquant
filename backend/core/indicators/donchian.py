"""
唐奇安通道 (Donchian Channel)

由 Richard Donchian 提出的价格通道指标，也是海龟交易法则 (Turtle Trading) 的核心工具：

  - 上轨 = N 周期内【最高价】的最大值
  - 下轨 = N 周期内【最低价】的最小值
  - 中轨 = (上轨 + 下轨) / 2

交易信号（海龟 / 突破系统）：
  - 收盘价向上突破上轨 → 做多（突破信号）
  - 收盘价向下跌破下轨 → 做空（跌破信号）

params:
  window (int):  回看周期 N，默认 20
"""
import pandas as pd

from .base import BaseIndicator, IndicatorRegistry


@IndicatorRegistry.register("DONCHIAN")
class DonchianChannelIndicator(BaseIndicator):
    @property
    def display_name(self) -> str:
        return "唐奇安通道 Donchian"

    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        window = int(params.get("window", 20))
        if window < 2:
            raise ValueError(f"唐奇安通道窗口周期至少为 2，当前为 {window}")

        high = df["high"]
        low = df["low"]

        # N 周期内最高价最大值 / 最低价最小值（含当前 bar，与图表软件惯例一致）
        upper = high.rolling(window=window).max()
        lower = low.rolling(window=window).min()
        middle = (upper + lower) / 2.0

        return pd.DataFrame({
            "date": df["date"],
            "close": df["close"],
            f"DC_UP_{window}": upper,
            f"DC_LOW_{window}": lower,
            f"DC_MID_{window}": middle,
        })
