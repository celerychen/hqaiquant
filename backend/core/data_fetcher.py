"""
数据获取模块 - 从 stock_data/tdxdata/tdx_output/ 加载本地 CSV
支持三种复权方式：
  qfq/   — 前复权（直接读 qfq/ 目录）
  hfq/   — 后复权（bfq 数据 × adjust_factors 的 backAdjustFactor 实时计算）
  noright — 不复权（直接读 bfq/ 目录）
"""

import json
import re
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
TDX_OUTPUT_DIR = ROOT / "stock_data" / "tdxdata" / "tdx_output"

# 指数前缀（指数无复权概念，始终读 bfq）
INDEX_PREFIXES = {
    "sh": ("000", "999", "110", "950",
            "510", "512", "513", "515", "516", "517", "518"),
    "sz": ("399", "159", "150"),
}


def _is_index(code: str) -> bool:
    """判断是否指数（不复权）"""
    m = re.match(r"^(sh|sz)(\d+)$", code)
    if not m:
        return False
    market, num = m.group(1), m.group(2)
    return any(num.startswith(pfx) for pfx in INDEX_PREFIXES.get(market, ()))


def _normalize_code(code: str) -> str:
    """标准化代码：sh.600000 → sh600000"""
    return code.replace(".", "").lower()


def _get_csv_path(code: str, adjust: str = "qfq") -> Optional[Path]:
    """根据代码和复权方式返回本地 CSV 路径，不存在返回 None"""
    code = _normalize_code(code)
    m = re.match(r"^(sh|sz)(\d+)$", code)
    if not m:
        return None
    market = m.group(1)  # sh / sz

    # 指数始终读 bfq（无复权概念）
    if _is_index(code):
        adjust = "bfq"

    # hfq 和 noright 都读 bfq 目录（hfq 后续实时计算）
    dir_name = "bfq" if adjust in ("hfq", "noright") else adjust
    p = TDX_OUTPUT_DIR / dir_name / market / f"{code}.csv"
    return p if p.exists() else None


def _load_adjust_factors(code: str) -> Optional[pd.DataFrame]:
    """加载复权因子表（adjust_factors/{code}.csv）"""
    code = _normalize_code(code)
    factor_path = TDX_OUTPUT_DIR / "adjust_factors" / f"{code}.csv"
    if not factor_path.exists():
        return None
    df = pd.read_csv(factor_path, parse_dates=["dividOperateDate"])
    if df.empty:
        return None
    return df


def _apply_hfq(bfq_df: pd.DataFrame, factor_df: pd.DataFrame) -> pd.DataFrame:
    """
    BFQ DataFrame + 复权因子 → 后复权 DataFrame
    核心算法来自 tdx_full_pipeline.py 的 apply_adjustment（已验证）

    bfq_df: 不复权 K 线数据（date 为普通列）
    factor_df: 复权因子表
      columns: ['dividOperateDate', 'foreAdjustFactor', 'backAdjustFactor']
    """
    f_dates = factor_df["dividOperateDate"].values
    f_back  = factor_df["backAdjustFactor"].values

    # 临时将 date 设为 index 以对齐复权因子
    bfq_indexed = bfq_df.set_index("date")
    bfq_dates = bfq_indexed.index.values

    # 每个交易日对应的最近一次除权因子索引
    idx = np.clip(
        np.searchsorted(f_dates, bfq_dates, side="right") - 1,
        0,
        len(f_dates) - 1,
    )

    hfq = bfq_indexed.copy()
    for col in ("open", "high", "low", "close"):
        hfq[col] = (bfq_indexed[col].values * f_back[idx]).round(4)

    # 恢复 date 为普通列
    hfq = hfq.reset_index()
    return hfq


def load_stock(
    code: str,
    start_date: str | None = None,
    end_date: str | None = None,
    limit: int = 750,
    adjust: str = "qfq",
    source: str = "csv",
) -> pd.DataFrame:
    """
    加载 K 线数据。

    Args:
        code: 股票代码，如 sh600036
        adjust: "qfq" 前复权 / "hfq" 后复权（实时计算）/ "noright" 不复权
        source: "csv" 离线CSV源（默认）/ "tdx" 通达信vipdoc实时源

    指数始终返回不复权数据（adjust 参数对指数无效）
    """
    code = _normalize_code(code)

    # 通达信实时源：直接解析 vipdoc 并实时复权
    if source == "tdx":
        from backend.core.tdx_source import get_kline, invalidate_scan_cache
        try:
            return get_kline(
                code,
                adjust=adjust,
                start_date=start_date,
                end_date=end_date,
                limit=limit,
            )
        except Exception:
            # 任何解析异常都回退为空（前端将提示无数据）
            return pd.DataFrame()

    # 确定实际读取的目录
    if _is_index(code):
        adjust = "bfq"  # 指数强制不复权

    csv_path = _get_csv_path(code, adjust)
    if not csv_path or not csv_path.exists():
        return pd.DataFrame()

    df = pd.read_csv(csv_path, parse_dates=["date"])

    # 后复权：实时计算
    if adjust == "hfq":
        factor_df = _load_adjust_factors(code)
        if factor_df is not None:
            df = _apply_hfq(df, factor_df)

    # 计算 pctChg
    if "pctChg" not in df.columns and "close" in df.columns:
        df["pctChg"] = df["close"].pct_change() * 100

    # 日期过滤（若过滤后为空，则忽略该过滤条件，返回全部数据）
    if start_date:
        filtered = df[df["date"] >= start_date]
        if not filtered.empty:
            df = filtered
    if end_date:
        filtered = df[df["date"] <= end_date]
        if not filtered.empty:
            df = filtered

    # 取最后 limit 行，按日期升序排列
    if limit is not None:
        df = df.tail(limit)
    df = df.sort_values("date").reset_index(drop=True)

    return df


def get_stock_name(code: str, source: str = "csv") -> str:
    """从 CSV 或名称缓存中获取股票名称"""
    code = _normalize_code(code)
    if source == "tdx":
        from backend.core.tdx_source import get_stock_name as tdx_name
        return tdx_name(code)
    csv_path = _get_csv_path(code)
    if csv_path and csv_path.exists():
        try:
            df = pd.read_csv(csv_path, nrows=1)
            if "name" in df.columns:
                return str(df["name"].iloc[0])
        except Exception:
            pass
    cache = _get_name_cache()
    return cache.get(code, "")


def list_local_stocks(source: str = "csv") -> list[str]:
    """列出本地已有数据的股票代码列表"""
    if source == "tdx":
        from backend.core.tdx_source import list_local_stocks as tdx_list
        return tdx_list()
    codes = set()
    for adjust in ("qfq", "bfq"):
        adj_dir = TDX_OUTPUT_DIR / adjust
        if not adj_dir.exists():
            continue
        for market_dir in adj_dir.iterdir():
            if not market_dir.is_dir():
                continue
            for f in market_dir.glob("*.csv"):
                codes.add(f.stem)
    return sorted(codes)


# ── 股票搜索（基于 stock_name_cache.json）────────────────────

_NAME_CACHE: dict | None = None
_INITIALS_CACHE: dict | None = None


def _get_name_cache() -> dict:
    global _NAME_CACHE
    if _NAME_CACHE is not None:
        return _NAME_CACHE
    cache_path = TDX_OUTPUT_DIR / "stock_name_cache.json"
    if not cache_path.exists():
        _NAME_CACHE = {}
        return _NAME_CACHE
    with open(cache_path, "r", encoding="utf-8") as f:
        _NAME_CACHE = json.load(f).get("name_map", {})
    return _NAME_CACHE


def _get_initials_cache() -> dict:
    global _INITIALS_CACHE
    if _INITIALS_CACHE is not None:
        return _INITIALS_CACHE
    _INITIALS_CACHE = {}
    name_cache = _get_name_cache()
    try:
        from pypinyin import pinyin, Style
        for code, name in name_cache.items():
            try:
                initials = "".join(
                    p[0][0].lower()
                    for p in pinyin(name, style=Style.FIRST_LETTER)
                )
                _INITIALS_CACHE[code] = initials
            except Exception:
                _INITIALS_CACHE[code] = ""
    except ImportError:
        pass
    return _INITIALS_CACHE


def search_stocks(keyword: str, limit: int = 10, source: str = "csv") -> list[dict]:
    """
    搜索股票：匹配代码、名称、拼音首字母
    返回 [
      {"code": "sh600000", "name": "浦发银行",
       "pinyin": "pfyh", "local": True},
      ...
    ]
    """
    if not keyword:
        return []
    if source == "tdx":
        from backend.core.tdx_source import search_stocks as tdx_search
        return tdx_search(keyword, limit=limit)
    kw = keyword.lower().strip()
    name_cache = _get_name_cache()
    initials_cache = _get_initials_cache()
    local_codes = set(list_local_stocks())

    results = []
    for code, name in name_cache.items():
        initials = initials_cache.get(code, "")
        if (kw in code.lower()
                or kw in name
                or (initials and kw in initials)):
            results.append({
                "code": code,
                "name": name,
                "pinyin": initials,
                "local": code in local_codes,
            })
            if len(results) >= limit:
                break

    return results
