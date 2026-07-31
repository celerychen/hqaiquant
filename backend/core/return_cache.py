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
# 全量 / 增量 构建
# ─────────────────────────────────────────────
MAX_N = max(N_LIST)  # N 日涨幅所需最大回看交易日数


def _source_day_path(code: str, root: str) -> str:
    """个股/指数原始 .day 文件路径（用于 mtime 新鲜度判断）。"""
    mkt = "sh" if code.startswith("sh") else "sz"
    return os.path.join(root, mkt, "lday", code + ".day")


def _dates_from_series(idx):
    return np.array(
        [int(pd.Timestamp(d).strftime("%Y%m%d")) for d in idx], dtype=np.int64
    )


def _stock_closes_dates(code, root):
    df = tdx.get_kline(code, adjust="hfq", root=root, limit=None, online=False)
    if df is None or df.empty or len(df) < 2 or "close" not in df.columns:
        return None, None
    closes = df["close"].values.astype(np.float64)
    dates = _dates_from_series(df["date"].values)
    return closes, dates


def _index_closes_dates(tdx_code, root):
    df = parse_day_file(tdx_code, root)
    if df is None or df.empty or len(df) < 2 or "close" not in df.columns:
        return None, None
    closes = df["close"].values.astype(np.float64)
    dates = _dates_from_series(df.index)
    return closes, dates


def _finalize(path, dates, closes, incremental):
    """写入或增量追加单标的收益缓存。返回 (action, n_rows)，action∈{'full','append','skip'}。

    - incremental 且 .bin 存在、源最新交易日在缓存中：只算新增日、追加，历史行原样复用（不重算）。
    - incremental 且源历史被改（最新交易日不在源中）：退化全量（保证正确）。
    - 非 incremental：全量重算。
    """
    if incremental and os.path.exists(path):
        try:
            old_d, old_a = read_entity_file(path)
        except Exception:
            old_d, old_a = None, None
        if old_d is not None and len(old_d):
            old_last = int(old_d[-1])
            if old_last in set(int(x) for x in dates.tolist()):
                new_mask = dates > old_last
                new_days = dates[new_mask]
                if len(new_days) == 0:
                    return "skip", len(old_d)
                # 仅最早新交易日前的 MAX_N 根做回看，避免重算整段历史
                i0 = int(np.argmax(dates == old_last))
                start = max(0, i0 - MAX_N)
                sub_arr = _compute_returns_from_closes(closes[start:])
                sub_dates = dates[start:]
                idxmap = {int(x): j for j, x in enumerate(sub_dates.tolist())}
                new_arr = np.stack([sub_arr[idxmap[int(d)]] for d in new_days.tolist()])
                combined_d = np.concatenate([old_d.astype("<i4"), new_days.astype("<i4")])
                combined_a = np.concatenate([old_a, new_arr])
                write_entity_file(path, combined_d, combined_a)
                return "append", len(new_days)
            # old_last 不在源中（历史被改/回补）→ 退化全量
    arr = _compute_returns_from_closes(closes)
    write_entity_file(path, dates, arr)
    return "full", len(dates)


def _build_one_stock(code, root, incremental):
    path = os.path.join(STOCK_DIR, f"{code}.bin")
    day_path = _source_day_path(code, root)
    # 增量且源未变：跳过解析，直接复用缓存（最快路径）
    if (
        incremental
        and os.path.exists(path)
        and os.path.exists(day_path)
        and os.path.getmtime(day_path) <= os.path.getmtime(path)
    ):
        return "skip", 0
    closes, dates = _stock_closes_dates(code, root)
    if closes is None:
        return "skip", 0
    return _finalize(path, dates, closes, incremental)


def _build_one_index(scope, tdx_code, name, root, incremental):
    d = IND_DIR if scope == "industry" else CONCEPT_DIR
    path = os.path.join(d, f"{_safe_name(name)}.bin")
    day_path = os.path.join(root, "sh", "lday", tdx_code + ".day")
    if (
        incremental
        and os.path.exists(path)
        and os.path.exists(day_path)
        and os.path.getmtime(day_path) <= os.path.getmtime(path)
    ):
        return "skip", 0
    closes, dates = _index_closes_dates(tdx_code, root)
    if closes is None:
        return "skip", 0
    return _finalize(path, dates, closes, incremental)


def build_all(root=None, progress_cb=None, only=None, incremental=True):
    """计算并落盘。incremental=True 时只算/追加新增交易日，历史行从磁盘复用。

    only: None=全部; 'stock'/'industry'/'concept' 限定单类。
    返回统计 dict（含 skip/append/full 计数）。
    """
    root = root or get_config()["vipdoc_root"]
    stats = {
        "stock": 0,
        "industry": 0,
        "concept": 0,
        "skip": 0,
        "append": 0,
        "full": 0,
        "errors": [],
    }

    def _emit(scope, done, total):
        if progress_cb:
            try:
                progress_cb(scope, done, total, stats)
            except Exception:
                pass

    def _count(act):
        if act == "skip":
            stats["skip"] += 1
        elif act == "append":
            stats["append"] += 1
        elif act == "full":
            stats["full"] += 1

    # ── 个股（后复权）──
    if only in (None, "stock"):
        codes = [c for c, _ in scan_stocks(root) if _is_stock(c)]
        total = len(codes)
        for i, code in enumerate(codes):
            try:
                act, _ = _build_one_stock(code, root, incremental)
            except Exception as e:
                stats["errors"].append(f"stock {code}: {e}")
                act = "error"
            if act != "error":
                _count(act)
                stats["stock"] += 1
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
        for i, (sc, tdx_code, name) in enumerate(items):
            try:
                act, _ = _build_one_index(scope, tdx_code, name, root, incremental)
            except Exception as e:
                stats["errors"].append(f"{scope} {tdx_code}: {e}")
                act = "error"
            if act != "error":
                _count(act)
                stats[scope] += 1
            if (i + 1) % 50 == 0:
                _emit(scope, i + 1, total)
        _emit(scope, total, total)

    return stats
