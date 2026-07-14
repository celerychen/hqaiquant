"""
指数移动平均线（EMA）
"""
import pandas as pd

from .base import BaseIndicator, IndicatorRegistry


@IndicatorRegistry.register("EMA")
class EMAIndicator(BaseIndicator):
    @property
    def display_name(self) -> str:
        return "EMA（指数均线）"

    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        close = df["close"]
        periods = self._parse_periods(params, default=[12, 26])
        result = df[["date", "close"]].copy()
        for p in periods:
            result[f"EMA{p}"] = close.ewm(span=p, adjust=False).mean()
        return result
