"""
策略模式（Strategy Pattern）实现
=================================

组成：
  1. TradingStrategy（抽象策略接口）
  2. BacktestContext（上下文）
"""
from abc import ABC, abstractmethod
import pandas as pd


class TradingStrategy(ABC):
    """抽象策略（Strategy 接口）"""
    
    def __init__(self, name: str = "Unknown"):
        self.name = name
    
    @abstractmethod
    def calculate_indicators(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        """
        模块1：指标计算（抽象封装）
        
        Args:
            df:     原始K线数据（前复权）
            params: 参数字典
        
        Returns:
            添加了指标列的 DataFrame
        """
        ...
    
    @abstractmethod
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        模块2：信号生成（抽象封装）
        
        Args:
            df: 已经包含指标列的 DataFrame
        
        Returns:
            信号 DataFrame（含 date, signal, price, reason）
        """
        ...
    
    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        """
        完整流程：计算指标 → 生成信号
        
        这个方法组合了两个抽象模块
        """
        # 模块1：计算指标
        df = self.calculate_indicators(df, params)
        
        # 模块2：生成信号
        signals = self.generate_signals(df)
        
        return signals


class BacktestContext:
    """
    策略上下文（Context）
    
    使用策略模式：
      context = BacktestContext(BOMAStrategy())
      signals = context.generate_signals(df, params)
    """
    
    def __init__(self, strategy: TradingStrategy):
        self.strategy = strategy
    
    def generate_signals(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        """调用策略生成信号"""
        return self.strategy.compute(df, params)
