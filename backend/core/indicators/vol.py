"""
成交量均线（Volume MA）
"""
import pandas as pd

from .base import BaseIndicator, IndicatorRegistry


@IndicatorRegistry.register("VOL")
class VOLIndicator(BaseIndicator):
    @property
    def display_name(self) -> str:
        return "VOL（量均线）"

    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        periods = self._parse_periods(params, default=[5, 10])
        result = df[["date", "volume"]].copy()
        for p in periods:
            result[f"VOL_MA{p}"] = df["volume"].rolling(p).mean().round(0)
        return result
