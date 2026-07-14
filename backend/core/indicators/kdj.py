"""
KDJ 随机指标
"""
import pandas as pd

from .base import BaseIndicator, IndicatorRegistry


@IndicatorRegistry.register("KDJ")
class KDJIndicator(BaseIndicator):
    @property
    def display_name(self) -> str:
        return "KDJ（随机指标）"

    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        period = int(params.get("period", 9))
        m1 = int(params.get("m1", 3))
        m2 = int(params.get("m2", 3))
        close = df["close"]
        low_min = df["low"].rolling(period).min()
        high_max = df["high"].rolling(period).max()
        rsv = (close - low_min) / (high_max - low_min).replace(0, pd.NA) * 100
        K = rsv.ewm(alpha=1 / m1, adjust=False).mean()
        D = K.ewm(alpha=1 / m2, adjust=False).mean()
        J = 3 * K - 2 * D
        return pd.DataFrame({
            "date": df["date"],
            "close": close,
            "K": K,
            "D": D,
            "J": J,
        })
