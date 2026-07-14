"""
自动加载所有指标模块（触发 @register 装饰器）
"""
from importlib import import_module
from pathlib import Path

# 当前包目录下所有指标模块（不含 base / _load_all 自身）
# 跳过非指标的工具/参考文件（不含 @register 装饰器）
_SKIP = {"__init__", "base", "_load_all", "ts_regression", "rsrs_ref", "jma_tmp"}
_pkg_dir = Path(__file__).parent
for _f in _pkg_dir.glob("*.py"):
    if _f.stem in _SKIP:
        continue
    import_module(f".{_f.stem}", package=__package__)
