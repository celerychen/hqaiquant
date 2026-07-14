"""
布林带（Bollinger Bands）
"""
import pandas as pd

from .base import BaseIndicator, IndicatorRegistry


@IndicatorRegistry.register("BOLL")
class BOLLIndicator(BaseIndicator):
    @property
    def display_name(self) -> str:
        return "BOLL（布林带）"

    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        period = int(params.get("period", 20))
        std_dev = float(params.get("std_dev", 2.0))
        close = df["close"]
        mid = close.rolling(period).mean()
        std = close.rolling(period).std()
        return pd.DataFrame({
            "date": df["date"],
            "close": close,
            "BOLL_MID": mid,
            "BOLL_UPPER": mid + std_dev * std,
            "BOLL_LOWER": mid - std_dev * std,
        })
