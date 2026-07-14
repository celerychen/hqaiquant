"""
指标基类 + 注册表
================
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar

import pandas as pd


class IndicatorRegistry:
    """
    指标计算器注册表（单例模式）

    使用方式：
        @IndicatorRegistry.register("MA")
        class MAIndicator(BaseIndicator): ...
    """
    _instance: ClassVar["IndicatorRegistry | None"] = None
    _indicators: ClassVar[dict[str, "BaseIndicator"]] = {}

    def __new__(cls) -> "IndicatorRegistry":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    @classmethod
    def register(cls, name: str):
        """装饰器：将计算器类注册到注册表"""
        def decorator(indicator_cls: type["BaseIndicator"]) -> type["BaseIndicator"]:
            instance = indicator_cls()
            instance._registered_name = name.upper()
            cls._indicators[name.upper()] = instance
            return indicator_cls
        return decorator

    @classmethod
    def get(cls, name: str) -> "BaseIndicator":
        """根据名称获取已注册的计算器实例"""
        name = name.upper()
        if name not in cls._indicators:
            available = sorted(cls._indicators.keys())
            raise ValueError(f"不支持的指标: {name}，可用指标: {available}")
        return cls._indicators[name]

    @classmethod
    def list_all(cls) -> list[str]:
        """列出所有已注册的指标名称"""
        return sorted(cls._indicators.keys())

    @classmethod
    def create(cls, name: str, df: pd.DataFrame, params: dict | None = None) -> pd.DataFrame:
        """
        统一计算入口（推荐用这个）

        Args:
            name:   指标名称，如 "MA", "MACD"
            df:     原始K线数据（含 date/open/high/low/close/volume）
            params: 参数字典，如 {"periods": [5, 10, 20]}

        Returns:
            指标 DataFrame
        """
        return cls.get(name).compute(df, params or {})

    @classmethod
    def clear(cls) -> None:
        """清空注册表（仅用于测试）"""
        cls._indicators.clear()


class BaseIndicator(ABC):
    """
    指标计算器抽象基类

    子类只需：
      1. 实现 name 属性（指标唯一标识）
      2. 实现 compute() 方法
      3. 可选：覆盖 display_name
    """

    # 注册时自动设置，无需手动填写
    _registered_name: str = ""

    @property
    def name(self) -> str:
        """指标唯一标识（大写），如 "MA" """
        return self._registered_name

    @property
    def display_name(self) -> str:
        """前端展示名称（默认同 name）"""
        return self.name

    @abstractmethod
    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        """
        计算指标（子类必须实现）

        Args:
            df:     原始K线数据，至少含 date/close 列
            params: 参数字典（已校验/补全）

        Returns:
            指标 DataFrame，必须含 date 列
        """
        ...

    def _parse_periods(self, params: dict, key: str = "periods", default: list[int] | None = None) -> list[int]:
        """
        通用辅助方法：从 params 中解析周期列表

        支持两种传入方式：
          - 列表：[5, 10, 20]
          - 字符串："5,10,20"
        """
        if default is None:
            default = [5, 10, 20]
        raw = params.get(key, default)
        if isinstance(raw, str):
            return [int(p.strip()) for p in raw.split(",") if p.strip()]
        return list(raw)
