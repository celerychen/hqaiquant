"""
技术指标注册表与基类
====================

架构：
  IndicatorRegistry  - 单例注册表，管理所有指标计算器
  BaseIndicator      - 抽象基类，定义指标计算接口

每个具体指标单独放在一个 .py 文件中，通过 @IndicatorRegistry.register("NAME") 装饰器注册。
本包在导入时会自动加载所有指标模块。
"""
from .base import BaseIndicator, IndicatorRegistry
from . import _load_all  # 触发所有指标模块的自动注册

__all__ = ["BaseIndicator", "IndicatorRegistry"]
