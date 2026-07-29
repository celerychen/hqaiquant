"""
N 日涨幅二进制缓存（后复权，个股 / 行业指数 / 概念指数）。

设计：
  - 个股：后复权收盘价（tdx_source.get_kline(adjust="hfq", online=False)）算 N 日涨幅。
  - 行业 / 概念指数：直接读通达信现成 88x 板块指数 .day 文件。
    指数本身不复权（天然如此，无复权之说），直接用其收盘价算 N 日涨幅。

每个标的存一个 .bin 文件：
  头（固定 20 + 4*N 字节）：
    magic      : 4s   = b"RTR1"
    version    : uint32 = 1
    n_n        : uint32 = 列数（=len(N_LIST)）
    n_rows     : uint32 = 行数（交易日数）
    n_list     : n_n * int32 = N 值列表（升序）
  体（每行 4 + 4*n_n 字节）：
    date       : int32  (YYYYMMDD)
    ret[0..n_n-1] : n_n * float32  （N 日涨幅，缺失=NaN）

目录： <CACHE_DIR>/ret_cache/{stocks,industries,concepts}/*.bin

排除规则（"没有的数据"）：
  - 个股：无 .day / 空 / 行数<2 整只跳过；前 N 个交易日不足历史 → 该行 ret_N=NaN（不补 0）。
  - 板块：无 88x .day 文件 / 空 / 行数<2 跳过。
"""

import os
import struct

import numpy as np
import pandas as pd

from backend.core import tdx_source as tdx
from backend.core.tdx_source import (
    parse_day_file,
    get_config,
    scan_stocks,
    _is_stock,
)

# ─────────────────────────────────────────────
# 常量
# ─────────────────────────────────────────────
CACHE_DIR = tdx.CACHE_DIR
RET_CACHE_DIR = os.path.join(CACHE_DIR, "ret_cache")
STOCK_DIR = os.path.join(RET_CACHE_DIR, "stocks")
IND_DIR = os.path.join(RET_CACHE_DIR, "industries")
CONCEPT_DIR = os.path.join(RET_CACHE_DIR, "concepts")

# N 日集合（固定，升序）
N_LIST = [5, 10, 20, 30, 40, 50, 60, 70, 80, 100, 120, 150, 200, 250]
N_COUNT = len(N_LIST)

MAGIC = b"RTR1"
VERSION = 1

# 通达信板块指数代码段：行业 8803/8804，概念 8805/8806
INDUSTRY_PREFIXES = ("8803", "8804")
CONCEPT_PREFIXES = ("8805", "8806")

_ILLEGAL = '/\\:*?"<>|\r\n\t'  # 文件名非法字符


def _safe_name(name: str) -> str:
    for ch in _ILLEGAL:
        name = name.replace(ch, "_")
    return (name.strip() or "unnamed")[:120]


# ─────────────────────────────────────────────
# 二进制读写
# ─────────────────────────────────────────────
def write_entity_file(path: str, dates: np.ndarray, arr: np.ndarray):
    """写入单标的收益缓存。

    dates: int32(N,) YYYYMMDD
    arr  : float (n, N_COUNT)  N 日涨幅
    原子写：先写 .tmp 再 os.replace。
    """
    n_rows, n_n = arr.shape
    if n_n != N_COUNT:
        raise ValueError(f"arr 列数 {n_n} != {N_COUNT}")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    dates_i32 = np.ascontiguousarray(dates.astype("<i4"))
    arr_f32 = np.ascontiguousarray(arr.astype("<f4"))
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(struct.pack("<4sIII", MAGIC, VERSION, N_COUNT, n_rows))
        f.write(np.asarray(N_LIST, dtype="<i4").tobytes())
        f.write(dates_i32.tobytes())
        f.write(arr_f32.tobytes())
    os.replace(tmp, path)


def read_entity_file(path: str):
    """读取单标的收益缓存。返回 (dates:int32[n], arr:float32[n,N_COUNT], n_list:int32[N_COUNT])。"""
    with open(path, "rb") as f:
        head = f.read(4 + 4 + 4 + 4)
        magic, ver, n_n, n_rows = struct.unpack("<4sIII", head)
        if magic != MAGIC:
            raise ValueError(f"magic 不匹配: 读到 {magic!r}，期望 {MAGIC!r}")
        nlist = np.frombuffer(f.read(4 * n_n), dtype="<i4")
        dates = np.frombuffer(f.read(4 * n_rows), dtype="<i4")
        arr = np.frombuffer(f.read(4 * n_n * n_rows), dtype="<f4").reshape(n_rows, n_n)
    return dates, arr, nlist


# ─────────────────────────────────────────────
# 计算
# ─────────────────────────────────────────────
def _compute_returns_from_closes(closes: np.ndarray) -> np.ndarray:
    """closes: float64(n) 升序（按交易日）。返回 (n, N_COUNT) 涨幅，前 N 天 NaN。

    按交易日 N 日前计算（标准 RPS 口径），非日历日。缺口日缺失行已在源数据层处理。
    """
    n = len(closes)
    s = pd.Series(closes)
    arr = np.full((n, N_COUNT), np.nan, dtype=np.float64)
    for i, N in enumerate(N_LIST):
        if N < n:
            arr[:, i] = (s / s.shift(N) - 1.0).values
        # N >= n 时整列保持 NaN（历史不足）
    return arr


def compute_stock_returns(code: str, root=None):
    """个股后复权 N 日涨幅。返回 (dates:int32[n], arr) 或 None（无数据/不足）。"""
    df = tdx.get_kline(code, adjust="hfq", root=root, limit=None, online=False)
    if df is None or df.empty or "close" not in df.columns or len(df) < 2:
        return None
    closes = df["close"].values.astype(np.float64)
    dates_dt = df["date"].values
    dates = np.array(
        [int(pd.Timestamp(d).strftime("%Y%m%d")) for d in dates_dt], dtype=np.int64
    )
    arr = _compute_returns_from_closes(closes)
    return dates, arr


def compute_index_returns(tdx_code: str, root=None):
    """板块指数（直接读 88x .day，不复权）N 日涨幅。返回 (dates, arr) 或 None。"""
    root = root or get_config()["vipdoc_root"]
    df = parse_day_file(tdx_code, root)
    if df is None or df.empty or "close" not in df.columns or len(df) < 2:
        return None
    closes = df["close"].values.astype(np.float64)
    dates_dt = df.index
    dates = np.array(
        [int(pd.Timestamp(d).strftime("%Y%m%d")) for d in dates_dt], dtype=np.int64
    )
    arr = _compute_returns_from_closes(closes)
    return dates, arr


def _load_tdxzs_names(root):
    """tdxzs3.cfg: 名称|代码|...|T码 。返回 {880代码: 名称}。"""
    hq = os.path.join(os.path.dirname(os.path.abspath(root)), "T0002", "hq_cache")
    zs = os.path.join(hq, "tdxzs3.cfg")
    names = {}
    if os.path.exists(zs):
        with open(zs, encoding="gbk", errors="replace") as f:
            for line in f:
                p = line.rstrip().split("|")
                if len(p) >= 2 and p[1].strip().startswith("880"):
                    names[p[1].strip()] = p[0].strip()
    return names


def list_sector_indices(root=None):
    """枚举 vipdoc 中 88x 板块指数，按代码段分行业/概念。

    返回 [(scope, tdx_code, name)]，scope ∈ ('industry','concept')。
    行业=8803/8804，概念=8805/8806；其余 8800/8802/8807+ 跳过。
    """
    root = root or get_config()["vipdoc_root"]
    names = _load_tdxzs_names(root)
    sh_lday = os.path.join(root, "sh", "lday")
    out = []
    if not os.path.isdir(sh_lday):
        return out
    for fn in sorted(os.listdir(sh_lday)):
        if not (fn.startswith("sh88") and fn.endswith(".day")):
            continue
        code6 = fn[2:8]
        if code6.startswith(INDUSTRY_PREFIXES):
            scope = "industry"
        elif code6.startswith(CONCEPT_PREFIXES):
            scope = "concept"
        else:
            continue
        tdx_code = "sh" + code6
        name = names.get(code6, code6)
        out.append((scope, tdx_code, name))
    return out


# ─────────────────────────────────────────────
# 全量构建
# ─────────────────────────────────────────────
def build_all(root=None, progress_cb=None, only=None):
    """全量计算并落盘。

    only: None=全部; 'stock'/'industry'/'concept' 限定单类。
    progress_cb(scope, done, total, stats) 可选回调。
    返回统计 dict。
    """
    root = root or get_config()["vipdoc_root"]
    stats = {
        "stock": 0,
        "industry": 0,
        "concept": 0,
        "skip": 0,
        "errors": [],
    }

    def _emit(scope, done, total):
        if progress_cb:
            try:
                progress_cb(scope, done, total, stats)
            except Exception:
                pass

    # ── 个股（后复权）──
    if only in (None, "stock"):
        codes = [c for c, _ in scan_stocks(root) if _is_stock(c)]
        total = len(codes)
        for i, code in enumerate(codes):
            try:
                res = compute_stock_returns(code, root=root)
                if res is None:
                    stats["skip"] += 1
                else:
                    dates, arr = res
                    write_entity_file(os.path.join(STOCK_DIR, f"{code}.bin"), dates, arr)
                    stats["stock"] += 1
            except Exception as e:
                stats["errors"].append(f"stock {code}: {e}")
            if (i + 1) % 200 == 0:
                _emit("stock", i + 1, total)
        _emit("stock", total, total)

    # ── 板块（行业 / 概念，直接读 88x）──
    sectors = list_sector_indices(root)
    for scope in ("industry", "concept"):
        if only not in (None, scope):
            continue
        items = [s for s in sectors if s[0] == scope]
        total = len(items)
        d = IND_DIR if scope == "industry" else CONCEPT_DIR
        for i, (sc, tdx_code, name) in enumerate(items):
            try:
                res = compute_index_returns(tdx_code, root=root)
                if res is None:
                    stats["skip"] += 1
                else:
                    dates, arr = res
                    write_entity_file(
                        os.path.join(d, f"{_safe_name(name)}.bin"), dates, arr
                    )
                    stats[scope] += 1
            except Exception as e:
                stats["errors"].append(f"{scope} {tdx_code}: {e}")
            if (i + 1) % 50 == 0:
                _emit(scope, i + 1, total)
        _emit(scope, total, total)

    return stats
