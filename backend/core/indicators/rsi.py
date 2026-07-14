"""
相对强弱指数（RSI）
"""
import numpy as np
import pandas as pd

from .base import BaseIndicator, IndicatorRegistry


@IndicatorRegistry.register("RSI")
class RSIIndicator(BaseIndicator):
    @property
    def display_name(self) -> str:
        return "RSI（相对强弱）"

    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        close = df["close"]
        periods = self._parse_periods(params, default=[6, 12, 24])
        delta = close.diff()
        result = df[["date", "close"]].copy()
        for p in periods:
            gain = delta.clip(lower=0).ewm(alpha=1 / p, adjust=False).mean()
            loss = (-delta.clip(upper=0)).ewm(alpha=1 / p, adjust=False).mean()
            rs = gain / loss.replace(0, np.nan)
            result[f"RSI{p}"] = (100 - 100 / (1 + rs))
        return result
