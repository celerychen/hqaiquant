"""
通达信(vipdoc)实时数据源 —— 直接从本地 vipdoc 目录解析日线，并实时补齐前复权/后复权。

与离线 CSV 源(stock_data/tdxdata/tdx_output)的区别：
  - 不再依赖预先批量生成的 CSV，而是按需解析 .day 文件
  - 前复权(QFQ)/后复权(HFQ)通过 baostock 拉取的复权因子实时计算
  - 不复权(BFQ)数据完全离线可用；QFQ/HFQ 首次拉取因子后本地缓存

复权算法完整复刻 tdx_full_pipeline.apply_adjustment（已验证）：
  价格 × 对应交易日的 foreAdjustFactor(前复权) / backAdjustFactor(后复权)
"""

import os
import re
import json
import time
import errno
import logging
import threading
import socket
import struct
from typing import Optional

_logger = logging.getLogger("tdx_source")

import numpy as np
import pandas as pd

CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tdx_cache")
CONFIG_FILE = os.path.join(CACHE_DIR, "tdx_config.json")
NAME_FILE = os.path.join(CACHE_DIR, "stock_name_cache.json")
ADJ_FILE = os.path.join(CACHE_DIR, "adjust_factors.json")  # 聚合复权因子（单文件，避免几千个小文件）
MIN_CACHE_DIR = os.path.join(CACHE_DIR, "min_cache")          # 分钟线二进制缓存（每股票一个容器文件）
BS_INTERVAL = 0.15  # baostock 请求间隔（限流）

# 分钟线周期 / 复权 的二进制缓存编码
PERIOD_CODE = {"min5": 1, "min15": 2, "min30": 3, "min60": 4}
ADJ_CODE = {"noright": 0, "qfq": 1, "hfq": 2}
# 单条记录定长 40 字节：date(int32 YYYYMMDD) + minute(int32 HH*60+MM)
#   + open/high/low/close(float32×4) + amount(float64) + volume(float64)
_REC_DTYPE = np.dtype([
    ("date", "<i4"), ("minute", "<i4"),
    ("open", "<f4"), ("high", "<f4"), ("low", "<f4"), ("close", "<f4"),
    ("amount", "<f8"), ("volume", "<f8"),
])
_REC_SIZE = _REC_DTYPE.itemsize  # 40 字节/条

# 复权因子聚合缓存（内存 + 单文件）
_factor_cache = None
_factor_cache_loaded = False
_factor_lock = threading.Lock()

# 批量缓存任务状态
_batch_state = {"running": False, "done": 0, "total": 0, "current": "",
                "last_code": "", "error": None, "started_at": None, "stopped": False}
_batch_stop = threading.Event()

DEFAULT_ROOT = r"C:\new_tdx64\vipdoc"

# 指数前缀（指数无复权概念，始终返回不复权）
INDEX_PREFIXES = {
    "sh": ("000", "999", "110", "950", "510", "512", "513", "515", "516", "517", "518"),
    "sz": ("399", "159", "150"),
}

_bs_lock = threading.Lock()          # 串行化 baostock login/logout
_name_cache: Optional[dict] = None
_scanned_codes: Optional[set] = None

socket.setdefaulttimeout(60)


# ─────────────────────────────────────────────
# 配置
# ─────────────────────────────────────────────
def get_config() -> dict:
    """返回当前配置：{"vipdoc_root": "..."}"""
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            if cfg.get("vipdoc_root"):
                return cfg
        except Exception:
            pass
    return {"vipdoc_root": DEFAULT_ROOT}


def set_config(root: str) -> dict:
    """
    设置 vipdoc 根目录，并校验其下存在 lday 目录。
    成功写入配置，返回 {"ok": True, "vipdoc_root": root, "stocks": N}
    失败抛出 ValueError（路径无效）
    """
    root = (root or "").strip()
    if not root:
        raise ValueError("路径不能为空")
    if not os.path.isdir(root):
        raise ValueError(f"目录不存在: {root}")
    # 至少存在一个市场的 lday 目录
    markets = [m for m in ("sh", "sz", "bj") if os.path.isdir(os.path.join(root, m, "lday"))]
    if not markets:
        raise ValueError(f"该目录不是有效的 vipdoc 根目录（未找到 sh/sz/bj 的 lday 子目录）: {root}")

    os.makedirs(CACHE_DIR, exist_ok=True)
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump({"vipdoc_root": root}, f, ensure_ascii=False, indent=2)

    n = len(scan_stocks(root))
    return {"ok": True, "vipdoc_root": root, "markets": markets, "stocks": n}


# ─────────────────────────────────────────────
# 指数判定 / 代码标准化
# ─────────────────────────────────────────────
def _is_index(code: str) -> bool:
    m = re.match(r"^(sh|sz|bj)(\d+)$", code)
    if not m:
        return False
    market, num = m.group(1), m.group(2)
    return any(num.startswith(pfx) for pfx in INDEX_PREFIXES.get(market, ()))


# 仅股票存在复权因子；指数/基金/债券/B股等无复权意义，批量缓存应跳过。
_STOCK_PREFIXES = {
    "sh": ("600", "601", "603", "605", "688", "689", "900"),
    "sz": ("000", "001", "002", "003", "300", "301"),
}
def _is_stock(code: str) -> bool:
    m = re.match(r"^(sh|sz|bj)(\d+)$", code)
    if not m:
        return False
    market, num = m.group(1), m.group(2)
    return any(num.startswith(pfx) for pfx in _STOCK_PREFIXES.get(market, ()))


def _normalize_code(code: str) -> str:
    return code.replace(".", "").lower()


# ─────────────────────────────────────────────
# .day 文件解析（不复权）
# ─────────────────────────────────────────────
def parse_day_file(code: str, root: str) -> Optional[pd.DataFrame]:
    """解析单只股票的 .day 文件，返回以 date 为索引的 BFQ DataFrame。失败返回 None。"""
    code = _normalize_code(code)
    mkt = code[:2]
    fpath = os.path.join(root, mkt, "lday", code + ".day")
    if not os.path.exists(fpath):
        # 兼容部分目录结构：直接在 mkt 目录下放 .day
        fpath = os.path.join(root, mkt, code + ".day")
    if not os.path.exists(fpath):
        return None
    try:
        with open(fpath, "rb") as f:
            raw = f.read()
    except Exception:
        return None
    n = len(raw) // 32
    if n == 0:
        return None
    data = np.frombuffer(raw[: n * 32], dtype=np.uint32).reshape(n, 8)
    dates = data[:, 0]
    valid = (dates >= 19900101) & (dates <= 20991231)
    if not np.any(valid):
        return None
    data = data[valid]
    df = pd.DataFrame({
        "date": pd.to_datetime(data[:, 0].astype(str), format="%Y%m%d"),
        "open": data[:, 1] / 100.0,
        "high": data[:, 2] / 100.0,
        "low": data[:, 3] / 100.0,
        "close": data[:, 4] / 100.0,
        "amount": data[:, 5].astype(float),
        "volume": data[:, 6].astype(float),
    }).set_index("date").sort_index()
    return df


def scan_stocks(root: str, markets=("sh", "sz")) -> list:
    """扫描 root 下所有 .day 文件，返回 [(code, path), ...]，按 code 排序。"""
    fmap = []
    for mkt in markets:
        d = os.path.join(root, mkt, "lday")
        if not os.path.isdir(d):
            d = os.path.join(root, mkt)
        if not os.path.isdir(d):
            continue
        for fn in os.listdir(d):
            if fn.endswith(".day"):
                fmap.append((fn.replace(".day", ""), os.path.join(d, fn)))
    fmap.sort(key=lambda x: x[0])
    return fmap


# ─────────────────────────────────────────────
# 复权因子（baostock 在线拉取 + 本地缓存）
# ─────────────────────────────────────────────
def _bs_login():
    import baostock as bs
    bs.login()


def _bs_logout():
    import baostock as bs
    bs.logout()


# ─────────────────────────────────────────────
# 复权因子聚合存储（单文件 adjust_factors.json）
# 结构见文件头设计；stocks[code] = {has_factor, query_end, last_adjust,
#        factors:[{date,fore,back}], no_factor, no_factor_since}
# ─────────────────────────────────────────────
def _now_iso() -> str:
    from datetime import datetime
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _today_str() -> str:
    from datetime import datetime
    return datetime.now().strftime("%Y-%m-%d")


def _next_day(date_str: str) -> str:
    """'YYYY-MM-DD' -> 后一天 'YYYY-MM-DD'（用于增量查询起点）。"""
    from datetime import datetime, timedelta
    d = datetime.strptime(date_str, "%Y-%m-%d") + timedelta(days=1)
    return d.strftime("%Y-%m-%d")


def _load_factor_cache() -> dict:
    """读取聚合复权因子缓存到内存（仅首次读盘，之后复用内存对象）。"""
    global _factor_cache, _factor_cache_loaded
    with _factor_lock:
        if _factor_cache_loaded:
            return _factor_cache
        cache = {"version": 1, "source": "baostock", "updated_at": None, "stocks": {}}
        if os.path.exists(ADJ_FILE):
            try:
                with open(ADJ_FILE, "r", encoding="utf-8") as f:
                    cache = json.load(f)
                if "stocks" not in cache:
                    cache["stocks"] = {}
            except Exception:
                pass
        _factor_cache = cache
        _factor_cache_loaded = True
        return cache


def _save_factor_cache():
    """原子写回聚合复权因子文件（先写 .tmp 再 replace）。"""
    with _factor_lock:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = ADJ_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_factor_cache, f, ensure_ascii=False, indent=2)
        os.replace(tmp, ADJ_FILE)


def _stock_entry_to_df(entry: dict) -> pd.DataFrame:
    """把 stocks[code] 条目转为 apply_adjustment 需要的 DataFrame。"""
    factors = entry.get("factors") or []
    if not factors:
        return pd.DataFrame(columns=["dividOperateDate", "foreAdjustFactor", "backAdjustFactor"])
    df = pd.DataFrame([
        {"dividOperateDate": pd.to_datetime(f["date"]),
         "foreAdjustFactor": float(f["fore"]),
         "backAdjustFactor": float(f["back"])}
        for f in factors
    ])
    df.sort_values("dividOperateDate", inplace=True)
    return df


def fetch_adjust_factors(code: str, last_date: str, online: bool = True) -> pd.DataFrame:
    """
    获取单只股票的复权因子，优先读聚合缓存（单文件）。
    返回 DataFrame(columns=['dividOperateDate','foreAdjustFactor','backAdjustFactor'])，
    无因子返回空 DataFrame。
    online=False 时仅使用本地缓存，绝不访问网络：缓存命中（含偏旧因子）直接沿用，
    只有完全无缓存才返回空（调用方降级为不复权）。
    """
    from datetime import datetime, timedelta
    code = _normalize_code(code)
    cache = _load_factor_cache()
    entry = cache["stocks"].get(code)

    # 命中缓存且仍有效？
    if entry is not None:
        if entry.get("no_factor"):
            since = entry.get("no_factor_since")
            if since:
                try:
                    if datetime.now() - datetime.strptime(since, "%Y-%m-%d") < timedelta(days=30):
                        return _stock_entry_to_df(entry)
                except Exception:
                    pass
        if entry.get("query_end", "") >= last_date:
            return _stock_entry_to_df(entry)

    # 缓存未命中或偏旧时的处理
    if not online:
        # 离线模式：绝不访问网络。hfq 累积因子对历史仍有效，已有缓存（含 no_factor 标记）
        # 直接沿用；仅在完全无缓存时才降级为不复权（返回空）。
        if entry is not None:
            return _stock_entry_to_df(entry)
        return pd.DataFrame(columns=["dividOperateDate", "foreAdjustFactor", "backAdjustFactor"])
    try:
        import baostock as bs
        with _bs_lock:
            _bs_login()
            try:
                bs_code = code[:2] + "." + code[2:]
                rs = bs.query_adjust_factor(code=bs_code, start_date="1990-01-01", end_date=last_date)
                rows = []
                if rs.error_code == "0":
                    while rs.next():
                        r = rs.get_row_data()
                        rows.append({"date": r[1], "fore": float(r[2]), "back": float(r[3])})
                if rows:
                    entry = {"has_factor": True, "query_end": last_date,
                             "last_adjust": rows[-1]["date"], "factors": rows, "no_factor": False}
                else:
                    entry = {"has_factor": False, "no_factor": True,
                             "no_factor_since": _today_str(), "factors": []}
                cache["stocks"][code] = entry
                cache["updated_at"] = _now_iso()
                _save_factor_cache()
                return _stock_entry_to_df(entry)
            finally:
                _bs_logout()
    except Exception:
        # 拉取失败：若有旧缓存则沿用，否则返回空
        if entry is not None:
            return _stock_entry_to_df(entry)
        return pd.DataFrame(columns=["dividOperateDate", "foreAdjustFactor", "backAdjustFactor"])


def batch_cache_factors(codes: list = None) -> dict:
    """
    批量预拉取复权因子并写入聚合文件（彻底离线用）。
    codes 为 None 时默认拉取 vipdoc 下全部本地股票。
    复用单条 baostock 登录会话，按 100 只落盘一次，返回最终状态。
    """
    global _batch_state
    root = get_config()["vipdoc_root"]
    if not codes:
        codes = [c for c, _ in scan_stocks(root) if _is_stock(c)]  # 仅股票有复权因子
    total = len(codes)
    from datetime import datetime
    _batch_state = {"running": True, "done": 0, "total": total, "current": "",
                    "last_code": "", "error": None, "started_at": _now_iso(),
                    "stopped": False, "updated_count": 0, "updated_codes": []}
    _batch_stop.clear()

    try:
        import baostock as bs
        with _bs_lock:
            _bs_login()
            try:
                cache = _load_factor_cache()
                last_all = _today_str()
                for i, raw in enumerate(codes):
                    if _batch_stop.is_set():
                        _batch_state["stopped"] = True
                        break
                    code = _normalize_code(raw)
                    _batch_state["current"] = code
                    _batch_state["done"] = i + 1

                    entry = cache["stocks"].get(code)
                    need = True
                    if entry:
                        if entry.get("no_factor"):
                            since = entry.get("no_factor_since")
                            if since and (datetime.now() - datetime.strptime(since, "%Y-%m-%d")).days < 30:
                                need = False
                        elif entry.get("query_end", "") >= last_all:
                            need = False
                    if not need:
                        continue

                    # 增量起点：已有 query_end 则只查其后一天起的增量，
                    # 否则（首次/缺失）从头查。复权因子历史不可变，无需重下。
                    start_date = "1990-01-01"
                    if entry and entry.get("query_end"):
                        start_date = _next_day(entry["query_end"])

                    try:
                        bs_code = code[:2] + "." + code[2:]
                        rs = bs.query_adjust_factor(code=bs_code, start_date=start_date, end_date=last_all)
                        rows = []
                        if rs.error_code == "0":
                            while rs.next():
                                r = rs.get_row_data()
                                rows.append({"date": r[1], "fore": float(r[2]), "back": float(r[3])})
                        if rows:
                            # 合并增量（按日期去重、排序），不覆盖已有历史
                            old = entry.get("factors", []) if entry else []
                            old_dates = {f["date"] for f in old}
                            merged = list(old)
                            for f in rows:
                                if f["date"] not in old_dates:
                                    merged.append(f)
                                    old_dates.add(f["date"])
                            merged.sort(key=lambda x: x["date"])
                            cache["stocks"][code] = {"has_factor": True, "query_end": last_all,
                                                     "last_adjust": merged[-1]["date"],
                                                     "factors": merged, "no_factor": False}
                            _batch_state["updated_count"] += 1
                            _batch_state["updated_codes"].append(code)
                        else:
                            if entry and entry.get("query_end"):
                                # 无新因子：仅推进 query_end 到今天，不动 factors
                                cache["stocks"][code] = {**entry, "query_end": last_all}
                            else:
                                cache["stocks"][code] = {"has_factor": False, "no_factor": True,
                                                         "no_factor_since": _today_str(), "factors": []}
                    except Exception as e:
                        _batch_state["last_error"] = str(e)

                    # 每 100 只落盘一次，避免内存丢失 + 单文件写入开销可控
                    if (i + 1) % 100 == 0:
                        cache["updated_at"] = _now_iso()
                        _save_factor_cache()
                cache["updated_at"] = _now_iso()
                _save_factor_cache()
            finally:
                _bs_logout()
    except Exception as e:
        _batch_state["error"] = str(e)
    finally:
        _batch_state["running"] = False
    return _batch_state


def is_factors_cache_fresh(max_age_days: int = 7) -> dict:
    """
    检查离线复权因子缓存是否「足够新鲜、无需重复缓存」。

    判定：cache 文件的 updated_at 距今不超过 max_age_days 天，且所有本地
    股票均已被覆盖（有因子且 query_end>=今天，或近期 no_factor 标记）。

    复权因子只在极少数除权日出现且历史不可变，因此 7 天内的缓存几乎必然
    仍完整，无需重新拉取。

    返回 {"fresh": bool, "updated_at": str, "covered": int, "total": int, "age_days": int}
    """
    from datetime import datetime
    root = get_config()["vipdoc_root"]
    codes = [c for c, _ in scan_stocks(root) if _is_stock(c)]
    total = len(codes)
    if total == 0:
        return {"fresh": False, "updated_at": None, "covered": 0, "total": 0, "age_days": None}
    cache = _load_factor_cache()
    today = _today_str()
    updated_at = cache.get("updated_at") or ""
    age_days = None
    if updated_at:
        try:
            dt = datetime.strptime(updated_at[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S")
        except Exception:
            dt = datetime.strptime(updated_at[:10], "%Y-%m-%d")
        age_days = (datetime.now() - dt).days
    covered = 0
    for code in codes:
        e = cache["stocks"].get(code)
        if not e:
            continue
        if e.get("no_factor"):
            since = e.get("no_factor_since") or ""
            if since and (datetime.now() - datetime.strptime(since, "%Y-%m-%d")).days < 30:
                covered += 1
        elif e.get("query_end", "") >= today:
            covered += 1
    fresh = bool(age_days is not None and age_days <= max_age_days and covered == total)
    return {
        "fresh": fresh,
        "updated_at": updated_at,
        "covered": covered,
        "total": total,
        "age_days": age_days,
    }


def get_batch_state() -> dict:
    return _batch_state


def stop_batch_cache():
    _batch_stop.set()


def apply_adjustment(bfq_df: pd.DataFrame, factor_df: pd.DataFrame):
    """
    BFQ DataFrame + 复权因子 → (qfq_df, hfq_df)
    算法复刻 tdx_full_pipeline.apply_adjustment（已验证）。
    """
    if factor_df is None or factor_df.empty:
        d = bfq_df.copy()
        return d, d
    f_dates = factor_df["dividOperateDate"].values
    f_fore = factor_df["foreAdjustFactor"].values
    f_back = factor_df["backAdjustFactor"].values
    bfq_dates = bfq_df.index.values
    idx = np.clip(np.searchsorted(f_dates, bfq_dates, side="right") - 1, 0, len(f_dates) - 1)
    qfq = bfq_df.copy()
    hfq = bfq_df.copy()
    for col in ("open", "high", "low", "close"):
        qfq[col] = (bfq_df[col].values * f_fore[idx]).round(4)
        hfq[col] = (bfq_df[col].values * f_back[idx]).round(4)
    return qfq, hfq


# ─────────────────────────────────────────────
# 名称映射（baostock，带本地缓存）
# ─────────────────────────────────────────────
def ensure_name_cache(root: str) -> dict:
    """构建/读取代码→名称映射缓存，返回 {tdx_code: name}。baostock 不可用时返回空字典。"""
    global _name_cache
    if _name_cache is not None:
        return _name_cache

    if os.path.exists(NAME_FILE):
        try:
            with open(NAME_FILE, "r", encoding="utf-8") as f:
                cache = json.load(f)
            # 仅当扫描到的股票数变化较大时才更新（简单策略：缓存有效就复用）
            _name_cache = cache.get("name_map", {})
            return _name_cache
        except Exception:
            pass

    nm = {}
    try:
        import baostock as bs
        with _bs_lock:
            bs.login()
            try:
                rs = bs.query_stock_basic()
                while rs.next():
                    row = rs.get_row_data()
                    tdx = row[0].replace(".", "")
                    nm[tdx] = row[1]
                # 补充指数
                from datetime import datetime
                rs2 = bs.query_all_stock(day=datetime.now().strftime("%Y-%m-%d"))
                if rs2.error_code == "0":
                    while rs2.next():
                        row = rs2.get_row_data()
                        if row[2] == "2":
                            nm.setdefault(row[0].replace(".", ""), row[1])
            finally:
                bs.logout()
    except Exception as e:
        # baostock 不可用：返回空（仅能按代码搜索）
        nm = {}

    if nm:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(NAME_FILE, "w", encoding="utf-8") as f:
            json.dump({"name_map": nm}, f, ensure_ascii=False, indent=2)
    _name_cache = nm
    return nm


def get_stock_name(code: str) -> str:
    code = _normalize_code(code)
    return ensure_name_cache(get_config()["vipdoc_root"]).get(code, "")


def list_local_stocks(root: str = None) -> list:
    """返回 vipdoc 下可用股票代码列表（排序）"""
    root = root or get_config()["vipdoc_root"]
    global _scanned_codes
    if _scanned_codes is None:
        _scanned_codes = {c for c, _ in scan_stocks(root)}
    return sorted(_scanned_codes)


def invalidate_scan_cache():
    global _scanned_codes
    _scanned_codes = None


# ─────────────────────────────────────────────
# 搜索（代码 / 名称 / 拼音首字母）
# ─────────────────────────────────────────────
def search_stocks(keyword: str, limit: int = 10, root: str = None) -> list:
    if not keyword:
        return []
    kw = keyword.lower().strip()
    root = root or get_config()["vipdoc_root"]
    name_cache = ensure_name_cache(root)
    local_codes = set(list_local_stocks(root))

    initials_cache = {}
    try:
        from pypinyin import pinyin, Style
        for code, name in name_cache.items():
            try:
                initials_cache[code] = "".join(p[0][0].lower() for p in pinyin(name, style=Style.FIRST_LETTER))
            except Exception:
                initials_cache[code] = ""
    except ImportError:
        pass

    results = []
    for code, name in name_cache.items():
        if code not in local_codes:
            continue
        initials = initials_cache.get(code, "")
        if (kw in code.lower() or kw in name or (initials and kw in initials)):
            results.append({"code": code, "name": name, "pinyin": initials, "local": True})
            if len(results) >= limit:
                break
    return results


# ─────────────────────────────────────────────
# 主入口：获取 K 线
# ─────────────────────────────────────────────
def get_kline(
    code: str,
    adjust: str = "qfq",
    root: str = None,
    start_date: str = None,
    end_date: str = None,
    limit: int = 750,
    online: bool = True,
) -> pd.DataFrame:
    """
    从 vipdoc 实时解析并复权，返回 K 线 DataFrame。
    列: date, open, high, low, close, volume, pctChg（date 为普通列，datetime 类型）
    指数强制不复权；adjust 支持 qfq / hfq / noright(bfq)。
    """
    code = _normalize_code(code)
    root = root or get_config()["vipdoc_root"]

    if _is_index(code):
        adjust = "noright"

    bfq = parse_day_file(code, root)
    if bfq is None or bfq.empty:
        return pd.DataFrame()

    # 计算复权
    if adjust == "noright":
        df = bfq.copy()
    else:
        last_date = bfq.index.max().strftime("%Y-%m-%d")
        factor_df = fetch_adjust_factors(code, last_date, online=online)
        qfq, hfq = apply_adjustment(bfq, factor_df)
        if adjust == "qfq":
            df = qfq
        elif adjust == "hfq":
            df = hfq
        else:
            df = bfq.copy()
        # 复权失败（无因子）时优雅降级为不复权
        if factor_df.empty and adjust in ("qfq", "hfq"):
            df = bfq.copy()

    # date 转为普通列
    df = df.reset_index()
    df["date"] = pd.to_datetime(df["date"])

    # pctChg
    if "pctChg" not in df.columns and "close" in df.columns:
        df["pctChg"] = df["close"].pct_change() * 100

    # 日期过滤（过滤后为空则忽略该条件，返回全部）
    if start_date:
        sd_ts = pd.Timestamp(start_date)
        filtered = df[df["date"] >= sd_ts]
        if not filtered.empty:
            df = filtered
    if end_date:
        ed_ts = pd.Timestamp(end_date)
        # 纯日期（无时分）→ 视为当天末，避免分钟线最后一天被截掉
        # （分钟线 bar 带时分，如 15:00；若按零点比较会把当天全部分钟 bar 排除）
        if ed_ts == ed_ts.normalize():
            ed_ts = ed_ts + pd.Timedelta(days=1) - pd.Timedelta(minutes=1)
        filtered = df[df["date"] <= ed_ts]
        if not filtered.empty:
            df = filtered

    # 取最后 limit 行，按日期升序
    if limit is not None:
        df = df.tail(limit)
    df = df.sort_values("date").reset_index(drop=True)

    # 只保留需要的列（顺序与离线源一致）
    cols = ["date", "open", "high", "low", "close", "volume", "pctChg"]
    cols = [c for c in cols if c in df.columns]
    return df[cols]


# ─────────────────────────────────────────────
# 分钟线（.lc5）解析 / 聚合 / 复权 / 二进制缓存
# ─────────────────────────────────────────────
def parse_minute_file(code: str, root: str, reader=None) -> Optional[pd.DataFrame]:
    """解析单只股票的 .lc5（5 分钟）文件，返回 datetime 索引的 BFQ DataFrame。无文件返回 None。"""
    code = _normalize_code(code)
    mkt = code[:2]
    fpath = os.path.join(root, mkt, "fzline", code + ".lc5")
    if not os.path.exists(fpath):
        return None
    try:
        from pytdx.reader import TdxLCMinBarReader
        if reader is None:
            reader = TdxLCMinBarReader()
        df = reader.get_df(fpath)
    except Exception:
        return None
    if df is None or len(df) == 0:
        return None
    # get_df 返回 index=date(datetime64)，列 open/high/low/close/amount/volume
    df = df.reset_index()
    if "date" not in df.columns:
        # 兼容 index 名不是 'date' 的情况
        first = df.columns[0]
        df.rename(columns={first: "date"}, inplace=True)
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values("date").reset_index(drop=True)
    keep = [c for c in ["date", "open", "high", "low", "close", "amount", "volume"] if c in df.columns]
    return df[keep]


def aggregate_minute(bfq_df: pd.DataFrame, target_min: int) -> pd.DataFrame:
    """
    将 5 分钟 BFQ 聚合为 target_min（15/30/60）分钟。
    按交易日分组，组内顺序每 K=target/5 根合成一根；顺序分组天然规避午休断点。
    """
    K = target_min // 5
    df = bfq_df.sort_values("date").reset_index(drop=True)
    df["_day"] = df["date"].dt.floor("D")
    out = []
    for _day, g in df.groupby("_day"):
        g = g.reset_index(drop=True)
        n = len(g)
        i = 0
        while i < n:
            chunk = g.iloc[i:i + K]
            last = chunk.iloc[-1]
            out.append({
                "date": last["date"],
                "open": chunk.iloc[0]["open"],
                "high": chunk["high"].max(),
                "low": chunk["low"].min(),
                "close": last["close"],
                "amount": chunk["amount"].sum(),
                "volume": chunk["volume"].sum(),
            })
            i += K
    res = pd.DataFrame(out).sort_values("date").reset_index(drop=True)
    return res[["date", "open", "high", "low", "close", "amount", "volume"]]


def apply_adjust_minute(bfq_df: pd.DataFrame, factor_df: pd.DataFrame):
    """分钟线复权：每根 bar 按其交易日查因子乘 OHLC，返回 (qfq_df, hfq_df)。"""
    if factor_df is None or len(factor_df) == 0:
        d = bfq_df.copy()
        return d, d
    f = factor_df.sort_values("dividOperateDate").reset_index(drop=True)
    f_dates = f["dividOperateDate"].values
    f_fore = f["foreAdjustFactor"].values
    f_back = f["backAdjustFactor"].values
    bar_day = bfq_df["date"].dt.floor("D").values
    idx = np.clip(np.searchsorted(f_dates, bar_day, side="right") - 1, 0, len(f_dates) - 1)
    qfq = bfq_df.copy()
    hfq = bfq_df.copy()
    for col in ("open", "high", "low", "close"):
        qfq[col] = (bfq_df[col].values * f_fore[idx]).round(4)
        hfq[col] = (bfq_df[col].values * f_back[idx]).round(4)
    return qfq, hfq


# ── 二进制缓存容器（每股票一个 .bin，内含多 (周期×复权) 分块）─────────────────
def _df_to_records(df: pd.DataFrame) -> np.ndarray:
    n = len(df)
    arr = np.empty(n, dtype=_REC_DTYPE)
    dt = df["date"]
    arr["date"] = (dt.dt.year * 10000 + dt.dt.month * 100 + dt.dt.day).astype("<i4")
    arr["minute"] = (dt.dt.hour * 60 + dt.dt.minute).astype("<i4")
    for col in ("open", "high", "low", "close"):
        arr[col] = df[col].values.astype("<f4")
    arr["amount"] = df["amount"].values.astype("<f8")
    arr["volume"] = df["volume"].values.astype("<f8")
    return arr


def _records_to_df(arr: np.ndarray) -> pd.DataFrame:
    ymd = arr["date"].astype("int64")
    minute = arr["minute"].astype("int64")
    dates = pd.to_datetime(ymd.astype(str), format="%Y%m%d") + pd.to_timedelta(minute, unit="m")
    return pd.DataFrame({
        "date": dates,
        "open": arr["open"].astype(float),
        "high": arr["high"].astype(float),
        "low": arr["low"].astype(float),
        "close": arr["close"].astype(float),
        "amount": arr["amount"].astype(float),
        "volume": arr["volume"].astype(float),
    })


class MinCacheContainer:
    MAGIC = b"TDM1"
    VERSION = 2
    HEADER = 32
    TOC_ENTRY = 16

    def __init__(self, code: str):
        self.code = _normalize_code(code)
        self.path = os.path.join(MIN_CACHE_DIR, self.code + ".bin")
        self.entries = {}          # (pcode, acode) -> numpy 结构化数组
        self._loaded = False
        self._src_mtime = None     # 构建时源 .lc5 的 mtime（用于失效判断）
        self._src_size = None      # 构建时源 .lc5 的 size

    def _ensure_loaded(self):
        if self._loaded:
            return
        self._loaded = True
        self.entries = {}
        self._src_mtime = None
        self._src_size = None
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, "rb") as f:
                raw = f.read()
        except Exception:
            return
        if len(raw) < self.HEADER:
            return
        if raw[0:4] != self.MAGIC or raw[4] != self.VERSION:
            return
        # v2 头: [8:16]=src_mtime(int64) [16:24]=src_size(int64)
        if raw[4] == 2:
            self._src_mtime, self._src_size = struct.unpack_from("<qq", raw, 8)
        nent = struct.unpack_from("<H", raw, 6)[0]
        for e in range(nent):
            base = self.HEADER + e * self.TOC_ENTRY
            if base + self.TOC_ENTRY > len(raw):
                break
            pcode, acode, _, cnt, off = struct.unpack_from("<BBHIQ", raw, base)
            if off + cnt * _REC_SIZE > len(raw):
                break
            try:
                arr = np.frombuffer(raw[off:off + cnt * _REC_SIZE],
                                    dtype=_REC_DTYPE, count=cnt).copy()
                self.entries[(pcode, acode)] = arr
            except Exception:
                continue

    def get(self, period: str, adjust: str) -> Optional[pd.DataFrame]:
        pcode = PERIOD_CODE.get(period, 1)
        acode = ADJ_CODE.get(adjust, 0)
        self._ensure_loaded()
        arr = self.entries.get((pcode, acode))
        if arr is None:
            return None
        return _records_to_df(arr)

    def get_source_meta(self):
        """返回 (src_mtime, src_size)。老格式 bin 为 (None, None) → 触发重建。"""
        return (self._src_mtime, self._src_size)

    def set_source_meta(self, mtime, size):
        self._src_mtime = mtime
        self._src_size = size

    def put(self, period: str, adjust: str, df: pd.DataFrame):
        pcode = PERIOD_CODE.get(period, 1)
        acode = ADJ_CODE.get(adjust, 0)
        self._ensure_loaded()
        self.entries[(pcode, acode)] = _df_to_records(df)
        self._save()

    def _save(self):
        os.makedirs(MIN_CACHE_DIR, exist_ok=True)
        items = sorted(self.entries.items(), key=lambda kv: (kv[0][0], kv[0][1]))
        total_toc = len(items) * self.TOC_ENTRY
        toc = bytearray()
        body = bytearray()
        for (pcode, acode), arr in items:
            # body 区实际位于 header + 整个 toc 之后，故 off 用 total_toc（非累积 len(toc)）
            off = self.HEADER + total_toc + len(body)
            body += arr.tobytes()
            toc += struct.pack("<BBHIQ", pcode, acode, 0, len(arr), off)
        header = (self.MAGIC + bytes([self.VERSION, 0])
                   + struct.pack("<H", len(items))
                   + struct.pack("<q", int(self._src_mtime or 0))
                   + struct.pack("<q", int(self._src_size or 0))
                   + b"\x00" * 8)
        raw = header + bytes(toc) + bytes(body)
        self._save_atomic(raw)

    def _save_atomic(self, raw):
        """原子写 bin：先写 .tmp 再 os.replace。
        Windows 下若目标 .bin 正被另一进程(或本进程其他线程)打开，os.replace 会抛
        [WinError 5] 拒绝访问。这里对“权限/被占用”类错误重试若干次；仍失败则放弃落盘
        (内存中已算好的结果照常返回给调用方，不影响本次请求)，避免向前端抛“拒绝访问”。
        """
        tmp = self.path + ".tmp"
        last_err = None
        for _ in range(30):
            try:
                with open(tmp, "wb") as f:
                    f.write(raw)
                os.replace(tmp, self.path)
                return
            except PermissionError as e:          # 含 Windows [WinError 5]
                last_err = e
                _cleanup_tmp(tmp)
                time.sleep(0.05)
            except OSError as e:
                if e.errno in (errno.EACCES, errno.EPERM):
                    last_err = e
                    _cleanup_tmp(tmp)
                    time.sleep(0.05)
                else:
                    raise                       # 其他 OSError(如磁盘满)立即上抛
        # 重试耗尽：降级——本次不落盘，但内存结果已返回，下次请求会重试写入
        try:
            _logger.warning("分钟线缓存写盘降级跳过(并发占用): %s -> %s", self.path, last_err)
        except Exception:
            pass


def _cleanup_tmp(tmp):
    try:
        if os.path.exists(tmp):
            os.remove(tmp)
    except OSError:
        pass


def get_kline_minute(
    code: str,
    period: str = "min5",
    adjust: str = "qfq",
    root: str = None,
    start_date: str = None,
    end_date: str = None,
    limit: int = 750,
    online: bool = True,
) -> pd.DataFrame:
    """
    获取分钟线 K 线（5/15/30/60 分钟）。返回列：date, open, high, low, close, volume, pctChg
    date 输出为 "YYYY-MM-DD HH:MM" 字符串。
    指数（_is_index 命中）强制不复权，且归一化在查缓存前完成（保证缓存键永远是 noright）。
    """
    code = _normalize_code(code)
    root = root or get_config()["vipdoc_root"]
    if _is_index(code):
        adjust = "noright"
    if period not in PERIOD_CODE:
        period = "min5"
    minutes = {"min5": 5, "min15": 15, "min30": 30, "min60": 60}[period]

    cont = MinCacheContainer(code)
    # 0) 缓存失效检查（稳健版）：
    #    旧逻辑只用「源 .lc5 的 mtime > 缓存 .bin 的 mtime」判断，极易失效——
    #    任意一次重建都会用 os.replace 把 .bin 的 mtime 刷成"现在"，此后只要
    #    新 .lc5 的 mtime 不比它新（复制工具保留旧 mtime、或更新瞬间时间序错位），
    #    就永远不重建，分钟线卡在旧数据（这正是反复出现的 bug）。
    #    改为：在 .bin 头里记录「构建时源文件的 mtime + size」，每次请求比较
    #    当前 .lc5 的 (mtime, size) 是否都一致；任一不同即重建。size 能兜住
    #    "mtime 不变但追加了新 bar" 的情况，彻底消除复发。
    _mkt = "sh" if code.startswith("sh") else "sz"
    _lc5 = os.path.join(root, _mkt, "fzline", code + ".lc5")
    need_rebuild = False
    if os.path.exists(_lc5):
        if not os.path.exists(cont.path):
            need_rebuild = True                      # 无缓存 → 构建
        else:
            sm, ss = cont.get_source_meta()          # 老格式 bin → (None,None) → 触发重建
            cm, cs = os.path.getmtime(_lc5), os.path.getsize(_lc5)
            if sm is None or ss is None or sm != cm or ss != cs:
                need_rebuild = True
    # 无源文件：若有旧缓存则继续用，否则下方返回空
    cached = cont.get(period, adjust)
    if need_rebuild or cached is None:
        # 全量重建：一次把 min5/min15/min30/min60 x {noright,qfq,hfq} 全部算齐写回
        # 旧逻辑只补当前请求的 (period,adjust)，os.replace 覆盖时会抹掉其他周期，导致
        # 切换周期反复重建、互相清空、偶发 500。这里一次性补齐全部组合、仅写回一次。
        try:
            os.remove(cont.path)   # 尽量清掉；失败也无妨，下面用 os.replace 覆盖
        except OSError:
            pass
        cont = MinCacheContainer(code)
        bfq5 = parse_minute_file(code, root)
        if bfq5 is None or len(bfq5) == 0:
            return pd.DataFrame()
        last_date = bfq5["date"].max().strftime("%Y-%m-%d")
        factor_df = fetch_adjust_factors(code, last_date, online=online)
        cont.entries[(PERIOD_CODE["min5"], ADJ_CODE["noright"])] = _df_to_records(bfq5)
        q5, h5 = apply_adjust_minute(bfq5, factor_df)
        cont.entries[(PERIOD_CODE["min5"], ADJ_CODE["qfq"])] = _df_to_records(q5)
        cont.entries[(PERIOD_CODE["min5"], ADJ_CODE["hfq"])] = _df_to_records(h5)
        for _p, _m in (("min15", 15), ("min30", 30), ("min60", 60)):
            _agg = aggregate_minute(bfq5, _m)
            if _agg is None or len(_agg) == 0:
                continue
            cont.entries[(PERIOD_CODE[_p], ADJ_CODE["noright"])] = _df_to_records(_agg)
            _q, _h = apply_adjust_minute(_agg, factor_df)
            cont.entries[(PERIOD_CODE[_p], ADJ_CODE["qfq"])] = _df_to_records(_q)
            cont.entries[(PERIOD_CODE[_p], ADJ_CODE["hfq"])] = _df_to_records(_h)
        # 记录构建时源文件指纹，供下次请求做失效判断（mtime+size 双校验）
        try:
            _cm, _cs = os.path.getmtime(_lc5), os.path.getsize(_lc5)
        except OSError:
            _cm, _cs = 0, 0
        cont.set_source_meta(_cm, _cs)
        cont._save()  # 一次性原子覆盖写回（os.replace，不受安全钩子拦截）
        df = cont.get(period, adjust)
        if df is None:
            return pd.DataFrame()
    else:
        # 命中缓存（零计算）
        df = cached

    # 5) 后处理：pctChg / 日期过滤 / limit / 字符串化
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    if "pctChg" not in df.columns and "close" in df.columns:
        df["pctChg"] = df["close"].pct_change() * 100
    if start_date:
        sd_ts = pd.Timestamp(start_date)
        filtered = df[df["date"] >= sd_ts]
        if not filtered.empty:
            df = filtered
    if end_date:
        ed_ts = pd.Timestamp(end_date)
        # 纯日期（无时分）→ 视为当天末，避免分钟线最后一天被截掉
        # （分钟线 bar 带时分，如 15:00；若按零点比较会把当天全部分钟 bar 排除）
        if ed_ts == ed_ts.normalize():
            ed_ts = ed_ts + pd.Timedelta(days=1) - pd.Timedelta(minutes=1)
        filtered = df[df["date"] <= ed_ts]
        if not filtered.empty:
            df = filtered
    if limit is not None and limit > 0:
        df = df.tail(limit)
    df = df.sort_values("date").reset_index(drop=True)
    df["date"] = df["date"].dt.strftime("%Y-%m-%d %H:%M")
    cols = ["date", "open", "high", "low", "close", "volume", "pctChg"]
    cols = [c for c in cols if c in df.columns]
    return df[cols]
