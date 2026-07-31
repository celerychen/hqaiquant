"""个股每日 N 日 RPS 时间序列缓存（离线，全部 A 股横截面排名）。

基于 return_cache 中每只个股的 N 日涨幅（后复权），对“全部 A 股”做横截面百分位排名，
得到每个交易日每只个股的 N 日 RPS 值。每个个股存一个 .bin：

  头（20 + 4*N 字节）：
    magic   : 4s  = b"RPS1"
    version : uint32 = 1
    n_n     : uint32 = 列数
    n_rows  : uint32 = 行数（最近交易日数，≤ LAST）
    n_list  : n_n * int32 = N 值列表（升序）
  体（每行 4 + 4*n_n 字节）：
    date    : int32  (YYYYMMDD)
    rps[0..n_n-1] : n_n * float32 （N 日 RPS，缺失=NaN）

RPS = 个股 ret_N 在“当日全部 A 股 ret_N”中的百分位排名 * 100，method="average"。
离线：仅读本地 return_cache，不联网。
"""

import os
import struct

import numpy as np
import pandas as pd

from backend.core import return_cache as rc

CACHE_DIR = rc.CACHE_DIR
RPS_DAILY_DIR = os.path.join(CACHE_DIR, "rps_daily")
STOCK_RPS_DIR = os.path.join(RPS_DAILY_DIR, "stocks")

N_LIST = rc.N_LIST
N_COUNT = len(N_LIST)
MAGIC = b"RPS1"
VERSION = 1

TAIL = 365      # 建横截面时每只最多取近 TAIL 个交易日（覆盖停牌后复牌的情形）
LAST = 100      # 每个个股输出的“最近交易日”数


# ─────────────────────────────────────────────
# 二进制读写
# ─────────────────────────────────────────────
def write_rps_file(path: str, dates: np.ndarray, arr: np.ndarray):
    """写入单标的 RPS 时间序列。dates:int (n,)；arr:float (n, N_COUNT)。"""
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


def read_rps_file(path: str):
    """读取单标的 RPS 时间序列。返回 (dates:int32[n], arr:float32[n,N_COUNT], nlist)。"""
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
# 全量 / 增量 构建
# ─────────────────────────────────────────────
import json

META_PATH = os.path.join(RPS_DAILY_DIR, "_meta.json")


def _read_meta():
    if os.path.exists(META_PATH):
        try:
            with open(META_PATH) as f:
                return int(json.load(f).get("last_date"))
        except Exception:
            return None
    return None


def _write_meta(last_date):
    os.makedirs(RPS_DAILY_DIR, exist_ok=True)
    with open(META_PATH, "w") as f:
        json.dump({"last_date": int(last_date)}, f)


def _load_tails(codes):
    tails = {}
    for code in codes:
        d, a, _ = rc.read_entity_file(os.path.join(rc.STOCK_DIR, code + ".bin"))
        k = min(TAIL, len(d))
        tails[code] = (
            np.asarray(d, dtype=np.int64)[-k:],
            np.asarray(a, dtype=np.float32)[-k:],
        )
    return tails


def _build_full(tails, codes, progress_cb):
    """原始全量逻辑（每次重建横截面矩阵）。返回 stats。"""
    all_days = np.array(
        sorted(set().union(*[set(t[0].tolist()) for t in tails.values()])),
        dtype=np.int64,
    )
    day_index = {int(d): i for i, d in enumerate(all_days)}
    code_index = {c: i for i, c in enumerate(codes)}
    num_days = len(all_days)
    num_codes = len(codes)
    code_rows = {}
    for code in codes:
        code_rows[code] = np.array(
            [day_index[int(x)] for x in tails[code][0]], dtype=np.int64
        )
    out = {}
    out_dates = {}
    for code in codes:
        n = len(tails[code][0])
        m = min(LAST, n)
        out[code] = np.full((m, N_COUNT), np.nan, dtype=np.float32)
        out_dates[code] = tails[code][0][-m:]
    for ci_n, N in enumerate(N_LIST):
        M = np.full((num_days, num_codes), np.nan, dtype=np.float32)
        for code in codes:
            rows = code_rows[code]
            col = code_index[code]
            M[rows, col] = tails[code][1][:, ci_n]
        R = (
            pd.DataFrame(M)
            .rank(axis=1, pct=True, method="average")
            .to_numpy(dtype=np.float64)
            * 100.0
        )
        R = R.astype(np.float32)
        for code in codes:
            rows = code_rows[code]
            col = code_index[code]
            m = out[code].shape[0]
            out[code][:, ci_n] = R[rows[-m:], col]
    total = len(codes)
    for i, code in enumerate(codes):
        write_rps_file(
            os.path.join(STOCK_RPS_DIR, f"{code}.bin"),
            out_dates[code],
            out[code],
        )
        if progress_cb and (i + 1) % 500 == 0:
            progress_cb("stock", i + 1, total)
    if progress_cb:
        progress_cb("stock", total, total)
    _write_meta(int(all_days[-1]))
    return {"stock": total, "days": num_days, "mode": "full"}


def _build_incremental(tails, codes, progress_cb):
    """只对新交易日建横截面排名、追加一行 RPS，历史行从磁盘复用。"""
    rps_last = _read_meta()
    if rps_last is None:
        return _build_full(tails, codes, progress_cb)
    # 防御：meta 的 last_date 超前于 return_cache 实际最大日期（幽灵日期，实际无数据）。
    # 这种脏 meta 不应触发全量重算——直接把 last_date 钳到真实最大日期并固化，
    # 之后按正常增量逻辑走（无新数据则秒回 skip，有新数据则从真实末端追加）。
    max_tail = max(int(tails[c][0][-1]) for c in codes)
    if rps_last > max_tail:
        rps_last = max_tail
        _write_meta(max_tail)
    candidates = set()
    for code in codes:
        for d in tails[code][0].tolist():
            if d > rps_last:
                candidates.add(int(d))
    global_new_days = sorted(candidates)
    if not global_new_days:
        return {"stock": len(codes), "days": 0, "mode": "skip", "last_date": rps_last}
    date_to_row = {
        code: {int(x): j for j, x in enumerate(tails[code][0].tolist())}
        for code in codes
    }
    code_index = {c: i for i, c in enumerate(codes)}
    num_codes = len(codes)
    R_by_day = {}
    for D in global_new_days:
        M = np.full((num_codes, N_COUNT), np.nan, dtype=np.float32)
        for code in codes:
            r = date_to_row[code].get(int(D))
            if r is not None:
                M[code_index[code]] = tails[code][1][r]
        R = (
            pd.DataFrame(M)
            .rank(axis=0, pct=True, method="average")
            .to_numpy(dtype=np.float64)
            * 100.0
        )
        R_by_day[int(D)] = R.astype(np.float32)
    total = len(codes)
    for i, code in enumerate(codes):
        path = os.path.join(STOCK_RPS_DIR, f"{code}.bin")
        old_d, old_a, _ = read_rps_file(path)
        stock_new = [int(d) for d in tails[code][0].tolist() if d > rps_last]
        if not stock_new:
            continue
        new_arr = np.stack([R_by_day[int(d)][code_index[code]] for d in stock_new])
        combined_d = np.concatenate(
            [old_d.astype("<i4"), np.array(stock_new, dtype="<i4")]
        )
        combined_a = np.concatenate([old_a, new_arr])
        kk = min(LAST, len(combined_d))
        write_rps_file(path, combined_d[-kk:], combined_a[-kk:])
        if progress_cb and (i + 1) % 500 == 0:
            progress_cb("stock", i + 1, total)
    if progress_cb:
        progress_cb("stock", total, total)
    new_last = int(max(global_new_days))
    _write_meta(new_last)
    return {
        "stock": total,
        "days": len(global_new_days),
        "mode": "append",
        "last_date": new_last,
    }


def build_all(progress_cb=None, incremental=True):
    """计算全部 A 股个股每日 N 日 RPS 时间序列并落盘。

    incremental=True：仅对新交易日追加 RPS（历史行从磁盘复用），无新增时秒回。
    incremental=False：全量重建横截面矩阵。
    """
    files = sorted(f for f in os.listdir(rc.STOCK_DIR) if f.endswith(".bin"))
    codes = [f[:-4] for f in files]
    if not codes:
        return {"stock": 0, "days": 0, "mode": "none"}
    tails = _load_tails(codes)
    if not incremental:
        return _build_full(tails, codes, progress_cb)
    return _build_incremental(tails, codes, progress_cb)
