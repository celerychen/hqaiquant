"""
简单移动平均线（SMA）
"""
import pandas as pd

from .base import BaseIndicator, IndicatorRegistry


@IndicatorRegistry.register("MA")
class MAIndicator(BaseIndicator):
    @property
    def display_name(self) -> str:
        return "MA（简单均线）"

    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        close = df["close"]
        periods = self._parse_periods(params, default=[5, 10, 20, 60])
        result = df[["date", "close"]].copy()
        for p in periods:
            result[f"MA{p}"] = close.rolling(p).mean()
        return result
