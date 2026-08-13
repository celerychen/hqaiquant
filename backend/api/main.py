"""
FastAPI 后端主入口
"""
import sys
import os
import re
import json
import math
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

import numpy as np
import pandas as pd
import threading
from threading import Thread, Event, Lock
from datetime import datetime

from fastapi import FastAPI, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel
from typing import Optional

from backend.core.data_fetcher import (
    load_stock,
    list_local_stocks,
    search_stocks,
    get_stock_name,
    _is_index,
)
from backend.core.indicators import IndicatorRegistry
from backend.core import downloader
from backend.core.kline_agg import aggregate_daily_to_weekly
from backend.api.labels import router as labels_router
from backend.core import tdx_source
from backend.core.tdx_source import (
    get_kline as tdx_get_kline, scan_stocks, _is_stock, ensure_name_cache,
    get_config, CACHE_DIR, parse_day_file,
)
from backend.core.sector_source import get_sectors
from backend.core import return_cache as rc


# ── 工具函数 ────────────────────────────────────────────────────────────────────
def convert_numpy_types(obj):
    """递归转换 numpy 类型为 Python 原生类型（解决 FastAPI JSON 序列化问题）"""
    if isinstance(obj, dict):
        return {k: convert_numpy_types(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [convert_numpy_types(v) for v in obj]
    elif hasattr(obj, 'item'):  # numpy 标量类型
        return obj.item()
    else:
        return obj


def _convert_conditions(conditions):
    """
    将前端条件格式（indicator + condition）转换为 engine.py 支持的 type 格式
    前端格式: {"indicator": "MA", "params": {"period": 5}, "condition": "cross_up", "target": {...}}
    引擎格式: {"type": "ma_cross_golden", "fast_period": 5, "slow_period": 10}
    """
    if not conditions:
        return []
    result = []
    for c in conditions:
        indicator = c.get("indicator", "")
        condition = c.get("condition", "")
        params = c.get("params", {})
        value = c.get("value", 0)

        if indicator == "MA" and condition == "cross_up":
            target = c.get("target", {})
            target_params = target.get("params", {})
            result.append({
                "type": "ma_cross_golden",
                "fast_period": params.get("period", 5),
                "slow_period": target_params.get("period", 10),
            })
        elif indicator == "MA" and condition == "cross_down":
            target = c.get("target", {})
            target_params = target.get("params", {})
            result.append({
                "type": "ma_cross_dead",
                "fast_period": params.get("period", 5),
                "slow_period": target_params.get("period", 10),
            })
        elif indicator == "MA_SLOPE" and condition == "gt":
            result.append({
                "type": "ma_slope_gt",
                "period": params.get("period", 20),
                "threshold": value,
            })
        elif indicator == "MA_SLOPE" and condition == "lt":
            result.append({
                "type": "ma_slope_lt",
                "period": params.get("period", 20),
                "threshold": value,
            })
        elif indicator == "MACD" and condition == "cross_up":
            result.append({
                "type": "macd_cross_golden",
                "fast": params.get("fast", 12),
                "slow": params.get("slow", 26),
                "signal": params.get("signal", 9),
            })
        elif indicator == "MACD" and condition == "cross_down":
            result.append({
                "type": "macd_cross_dead",
                "fast": params.get("fast", 12),
                "slow": params.get("slow", 26),
                "signal": params.get("signal", 9),
            })
        elif indicator == "MACD" and condition == "gt":
            result.append({
                "type": "macd_bar_gt",
                "threshold": value,
                "fast": params.get("fast", 12),
                "slow": params.get("slow", 26),
                "signal": params.get("signal", 9),
            })
        else:
            # 未知格式，原样保留
            result.append(c)
    return result

app = FastAPI(title="HQAIQuant API", version="1.0.0")

# CORS - 允许前端本地开发跨域
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# 挂载前端静态文件
FRONTEND_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "frontend")


class NoCacheStaticFiles(StaticFiles):
    """静态文件也禁用缓存，避免 main.js 更新后用户拿到旧版（之前只有 index.html 加了 no-cache）"""
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        return response


app.mount("/static", NoCacheStaticFiles(directory=FRONTEND_DIR), name="static")

# 注册用户标注API路由
app.include_router(labels_router)


# ─────────────────────────────────────────────
# 根路由 → 前端页面
# ─────────────────────────────────────────────

@app.get("/")
async def index():
    html_path = os.path.join(FRONTEND_DIR, "index.html")
    with open(html_path, "r", encoding="utf-8") as f:
        html = f.read()
    # 用 main.js 的「修改时间戳」作为缓存破坏 token：每次改 main.js，
    # 注入的 ?v= 自动变化 → 浏览器必然重新拉取，永不拿到旧版。
    # （单纯 no-store 只能阻止「未来」缓存，清不掉此前已存在的旧缓存项；
    #  只要 URL 不变，浏览器就一直给那条旧缓存。改 token 换 URL 才是根治。）
    try:
        mtime = int(os.path.getmtime(os.path.join(FRONTEND_DIR, "main.js")))
    except OSError:
        mtime = 0
    html = re.sub(r"main\.js\?v=[0-9A-Za-z_-]+", f"main.js?v={mtime}", html)
    resp = HTMLResponse(html)
    # 禁用浏览器缓存：避免 main.js / index.html 改完后用户拿到旧版
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


# ─────────────────────────────────────────────
# 股票列表
# ─────────────────────────────────────────────

@app.get("/api/stocks/local")
async def get_local_stocks(source: Optional[str] = Query("csv")):
    """获取本地已缓存的股票列表（含名称）"""
    from backend.core.data_fetcher import get_stock_name
    stocks = list_local_stocks(source=source)
    data = [{"code": c, "name": get_stock_name(c, source=source)} for c in stocks]
    return {"stocks": data, "count": len(data)}


@app.get("/api/stocks/search")
async def search_stocks_endpoint(q: str = Query(..., min_length=1, description="拼音缩写/代码/名称"),
                                  source: Optional[str] = Query("csv")):
    """搜索股票：匹配代码、名称、拼音首字母"""
    from backend.core.data_fetcher import search_stocks as search_fn
    results = search_fn(q, limit=10, source=source)
    return {"results": results}


# ─────────────────────────────────────────────
# 通达信数据源配置
# ─────────────────────────────────────────────
@app.get("/api/tdx/config")
async def get_tdx_config():
    """返回当前 vipdoc 根目录配置"""
    from backend.core.tdx_source import get_config
    return get_config()


@app.post("/api/tdx/config")
async def set_tdx_config(payload: dict):
    """设置 vipdoc 根目录（校验后写入）"""
    from backend.core.tdx_source import set_config, invalidate_scan_cache
    root = (payload or {}).get("root", "")
    try:
        res = set_config(root)
        invalidate_scan_cache()
        return res
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/tdx/stocks")
async def get_tdx_stocks(root: Optional[str] = Query(None)):
    """返回该 vipdoc 根目录下的可用股票数量与示例列表"""
    from backend.core.tdx_source import scan_stocks, get_config
    import os
    r = root or get_config().get("vipdoc_root")
    if not r or not os.path.isdir(r):
        raise HTTPException(status_code=400, detail=f"无效目录: {r}")
    stocks = scan_stocks(r)
    sample = [c for c, _ in stocks[:50]]
    return {"root": r, "count": len(stocks), "sample": sample}


@app.post("/api/tdx/cache-factors")
async def cache_factors(payload: dict = {}):
    """
    批量预拉取复权因子（后台任务），写聚合单文件，彻底离线用。
    可选 body: {"codes": ["sh600000", ...]}；不传则默认 vipdoc 全部本地股票。
    """
    from backend.core.tdx_source import batch_cache_factors, get_batch_state, is_factors_cache_fresh
    import threading
    if get_batch_state().get("running"):
        return {"ok": False, "msg": "已有批量缓存任务在进行中", "state": get_batch_state()}
    # 缓存 7 天内已完整则提示，无需重复启动（因子稀疏、历史不可变）
    st = is_factors_cache_fresh()
    if st["fresh"]:
        return {"ok": False,
                "msg": f"复权因子已于 {st['updated_at']} 缓存（{st['age_days']}天前），7天内无需重复",
                "state": st}
    codes = (payload or {}).get("codes")
    t = threading.Thread(target=batch_cache_factors, args=(codes,), daemon=True)
    t.start()
    return {"ok": True, "msg": "已启动批量缓存", "total": get_batch_state().get("total")}


@app.get("/api/tdx/cache-factors/status")
async def cache_factors_status():
    """批量缓存任务进度"""
    from backend.core.tdx_source import get_batch_state
    return get_batch_state()


# ─────────────────────────────────────────────
# K 线数据
# ─────────────────────────────────────────────

@app.get("/api/kline/{code}")
async def get_kline(
    code: str,
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    limit: Optional[int] = Query(None),
    source: Optional[str] = Query("csv"),
    period: Optional[str] = Query("day"),
    adjust: Optional[str] = Query("qfq"),
):
    """
    返回 K 线 OHLCV 数据
    格式: [{date, open, high, low, close, volume, pctChg}, ...]
    source: "csv" 离线CSV源（默认）/ "tdx" 通达信vipdoc实时源
    period: "day"(默认) / week(周线) / min5 / min15 / min30 / min60
    adjust: "qfq" 前复权(默认) / "hfq" 后复权 / "noright" 不复权
    """
    from backend.core.data_fetcher import _normalize_code
    code = _normalize_code(code)
    is_index = _is_index(code)
    try:
        # limit=None 或 limit<=0 时返回全量数据
        actual_limit = None if (start_date or end_date or not limit or limit <= 0) else limit
        if source == "tdx" and period and period not in ("day", "week"):
            from backend.core.tdx_source import get_kline_minute
            df = await run_in_threadpool(
                get_kline_minute,
                code, period=period, adjust=adjust,
                start_date=start_date, end_date=end_date, limit=actual_limit,
            )
        else:
            df = await run_in_threadpool(
                load_stock,
                code, start_date=start_date, end_date=end_date,
                limit=actual_limit, adjust=adjust, source=source,
            )
            # 周线：在已复权的日线之上聚合成周 K（指数由 load_stock 强制不复权）
            if period == "week":
                df = aggregate_daily_to_weekly(df)
        # 指数无复权概念：前端据此隐藏复权按钮
        adjust_applied = "noright" if is_index else adjust
        if df.empty:
            raise HTTPException(status_code=404, detail=f"股票 {code} 无数据")
        cols = ["date", "open", "high", "low", "close", "volume", "pctChg"]
        cols = [c for c in cols if c in df.columns]
        records = df[cols].copy()
        if period and period not in ("day", "week"):
            records["date"] = records["date"].astype(str)        # 已是 "YYYY-MM-DD HH:MM"
        else:
            records["date"] = records["date"].astype(str).str[:10]
        for col in ["open", "high", "low", "close", "pctChg"]:
            if col in records.columns:
                records[col] = records[col].round(3)
        records = records.replace({np.nan: None})
        stock_name = get_stock_name(code, source=source)
        return {
            "code": code,
            "name": stock_name,
            "data": records.to_dict(orient="records"),
            "is_index": is_index,
            "adjust_applied": adjust_applied,
            "period": period or "day",
            "source": source,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ─────────────────────────────────────────────
# 技术指标
# ─────────────────────────────────────────────

class IndicatorRequest(BaseModel):
    code: str
    indicator: str          # MA / MACD / RSI / BOLL / KDJ / EMA / VOL / CHAN / ZIGZAG ...
    params: dict = {}
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    limit: int = 500
    source: str = "csv"      # csv / tdx
    period: str = "day"      # day / week / min5 / min15 / min30 / min60
    adjust: str = "qfq"      # qfq 前复权 / hfq 后复权 / noright 不复权


@app.post("/api/indicator")
async def get_indicator(req: IndicatorRequest):
    """
    计算技术指标并返回结果（日线 / 周线 / 分钟线 / 前后复权 均支持）
    """
    try:
        period = req.period or "day"
        adjust = req.adjust or "qfq"

        # 1. 加载数据：所有指标（含 CHAN 缠论）均在「全量数据（第一根 K 线起）」
        #    上计算，再按日期/limit 切片返回可见窗口。缠论为递归结构，起点对
        #    笔/线段/中枢/买卖点划分极敏感，必须全量算再截取。
        #    - tdx + 非日线：走分钟线缓存/聚合，支持复权
        #    - 其余：日线（load_stock 已支持 adjust 复权）
        if req.source == "tdx" and period not in ("day", "week"):
            from backend.core.tdx_source import get_kline_minute
            df = get_kline_minute(req.code, period=period, adjust=adjust, limit=None)
            df["date"] = pd.to_datetime(df["date"])   # 还原 datetime 供指标计算
        else:
            df = load_stock(req.code, limit=None, source=req.source, adjust=adjust)
            # 周线：在已复权的日线之上聚合成周 K，再供各指标计算
            if period == "week":
                df = aggregate_daily_to_weekly(df)
                df["date"] = pd.to_datetime(df["date"])  # 还原 datetime 供指标计算
        if df.empty:
            raise HTTPException(status_code=404, detail=f"股票 {req.code} 无数据")

        # 2. 基于全量数据计算指标；注入 period/adjust/code 供缠论按级别选
        #    KL_TYPE / autype（其它指标忽略这些额外参数）
        params = dict(req.params or {})
        params.setdefault("period", period)
        params.setdefault("adjust", adjust)
        params.setdefault("code", req.code)
        result = IndicatorRegistry.create(req.indicator, df, params)

        # 3. 按日期过滤（统一用 datetime 比较，分钟线含时分）
        sd = pd.to_datetime(result["date"])
        mask = pd.Series(True, index=result.index)
        if req.start_date:
            mask &= (sd >= pd.Timestamp(req.start_date))
        if req.end_date:
            _end = pd.Timestamp(req.end_date)
            # 纯日期（无时分）→ 视为当天末，避免分钟线最后一天被截掉
            if _end == _end.normalize():
                _end = _end + pd.Timedelta(days=1) - pd.Timedelta(minutes=1)
            mask &= (sd <= _end)
        result = result[mask]

        # 4. 截断到 limit（仅在没有指定日期范围时使用）
        #    limit<=0（分钟视图的 currentLimit=0）视为「不截断，返回全量计算结果」，
        #    与 K 线接口 limit<=0→全量 的语义保持一致；否则 tail(0) 会返回空数据。
        result = result.sort_values("date").reset_index(drop=True)
        if not (req.start_date or req.end_date) and (req.limit or 0) > 0:
            result = result.tail(req.limit)

        # 5. 日期格式化：分钟线保留时分，日线仅日期
        if period in ("day", "week"):
            result["date"] = result["date"].astype(str).str[:10]
        else:
            result["date"] = pd.to_datetime(result["date"]).dt.strftime("%Y-%m-%d %H:%M")

        # 数值列保留 4 位小数
        for col in result.select_dtypes(include="number").columns:
            result[col] = result[col].round(4)
            result[col] = result[col].where(np.isfinite(result[col]), None)
        result = result.replace({np.nan: None})
        return {
            "code": req.code,
            "indicator": req.indicator,
            "period": period,
            "adjust": adjust,
            "params": req.params,
            "data": result.to_dict(orient="records"),
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ─────────────────────────────────────────────
# 回测
# ─────────────────────────────────────────────





# ─────────────────────────────────────────────
# RPS 分析（横截面相对强弱）
# ─────────────────────────────────────────────
RPS_CANONICAL_DAYS = [5, 10, 20, 30, 60, 100]
RPS_CACHE_FILE = os.path.join(CACHE_DIR, "rps_cache.json")
RPS_MEM_CACHE = {}   # key f"{scope}|{as_of}|{days}" -> 完整 RPS 行列表（canonical days）
_RPS_CACHE_LOCK = threading.Lock()


def _load_rps_disk():
    global RPS_MEM_CACHE
    with _RPS_CACHE_LOCK:
        if RPS_MEM_CACHE:
            return
        if os.path.exists(RPS_CACHE_FILE):
            try:
                with open(RPS_CACHE_FILE, "r", encoding="utf-8") as f:
                    RPS_MEM_CACHE = json.load(f)
            except Exception:
                RPS_MEM_CACHE = {}


def _save_rps_disk():
    with _RPS_CACHE_LOCK:
        try:
            os.makedirs(CACHE_DIR, exist_ok=True)
            with open(RPS_CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump(RPS_MEM_CACHE, f, ensure_ascii=False)
        except Exception:
            pass


def _get_as_of(root):
    """基准交易日 = 最新交易日（用每日交易的上证指数最后一根近似，单次文件读取）。"""
    try:
        df = parse_day_file("sh000001", root)
        if df is not None and not df.empty:
            return pd.Timestamp(df.index.max())
    except Exception:
        pass
    return None


def _compute_stock_returns(codes, days, root):
    """
    返回 (ret_map, as_of)。ret_map: code -> (last_date, {N: ret})。
    后复权(hfq)口径；as_of 锚定全市场最新交易日，仅保留当日有交易的标的。
    """
    max_days = max(days)
    ret_map = {}
    last_dates = []
    for code in codes:
        try:
            df = tdx_get_kline(code, adjust="hfq", root=root, limit=max_days + 5, online=False)
        except Exception:
            continue
        if df is None or df.empty or "close" not in df.columns or len(df) < 2:
            continue
        closes = df["close"].values.astype(float)
        dates = df["date"].values
        last = pd.Timestamp(dates[-1])
        last_dates.append(last)
        idx = len(closes) - 1
        row = {}
        for N in days:
            j = idx - N
            if j < 0:
                row[N] = np.nan
            else:
                row[N] = closes[idx] / closes[j] - 1.0
        ret_map[code] = (last, row)
    if not last_dates:
        return {}, None
    as_of = max(last_dates)
    # 只保留在 as_of 当天有交易的标的（锚定基准日；当天停牌则排除，复牌自动回归）
    ret_map = {c: (last, row) for c, (last, row) in ret_map.items() if last == as_of}
    return ret_map, as_of


def _build_entities(scope, ret_map, days, root):
    """返回 [(code, name, {N: ret})]。all_stock 用个股；industry/concept 用成分股等权聚合。"""
    if scope == "all_stock":
        name_map = ensure_name_cache(root)
        return [(code, name_map.get(code, code), row) for code, (_, row) in ret_map.items()]
    # 行业/概念：成分股后复权收益等权聚合得到板块相对强弱
    sec = get_sectors().get(scope, {})
    entities = []
    for sname, sinfo in sec.items():
        members = [m for m in sinfo.get("members", []) if m[:2] in ("sh", "sz")]
        per_n = {N: [] for N in days}
        for m in members:
            if m in ret_map:
                _, row = ret_map[m]
                for N in days:
                    v = row.get(N)
                    if v is not None and not (isinstance(v, float) and np.isnan(v)):
                        per_n[N].append(v)
        agg = {}
        ok = False
        for N in days:
            if per_n[N]:
                agg[N] = float(np.mean(per_n[N]))
                ok = True
        if ok:
            entities.append((sinfo.get("code", sname), sname, agg))
    return entities


def _rank_full(rows_data, days):
    """对 ret_N 做横截面百分位排名 -> rps_N（RPS 标准定义，*100，非 min-max/z-score）。"""
    df = pd.DataFrame(rows_data)
    for N in days:
        df[f"rps_{N}"] = df[f"ret_{N}"].rank(pct=True, method="average") * 100
    out = []
    for _, r in df.iterrows():
        rec = {"code": r["code"], "name": r["name"]}
        for N in days:
            v = r[f"rps_{N}"]
            rec[f"rps_{N}"] = None if pd.isna(v) else round(float(v), 2)
        out.append(rec)
    return out


def _stock_within_group_entities(groups, ret_map, days, root):
    """
    组内百分位排名（个股 RPS）：每只票的 N 日收益，在其所属行业/概念成员内的百分位排名。
    返回 [{code, name, group, rps_N...}]。
    - 行业：每票归属唯一行业 -> 每票一行（group=行业名）。
    - 概念：一票可多概念 -> 每票按所属概念各一行。
    组内样本不足 2 不排名（rps 置 None）。
    """
    name_map = ensure_name_cache(root)
    rows = []
    for gname, members in groups.items():
        data = []
        for m in members:
            if m in ret_map:
                _, row = ret_map[m]
                data.append({"code": m, "group": gname,
                             **{f"ret_{N}": row.get(N, np.nan) for N in days}})
        if not data:
            continue
        gdf = pd.DataFrame(data)
        if len(gdf) >= 2:
            for N in days:
                gdf[f"rps_{N}"] = gdf[f"ret_{N}"].rank(pct=True, method="average") * 100
            for _, r in gdf.iterrows():
                rows.append({
                    "code": r["code"], "name": name_map.get(r["code"], r["code"]), "group": gname,
                    **{f"rps_{N}": (None if pd.isna(r[f"rps_{N}"]) else round(float(r[f"rps_{N}"]), 2)) for N in days},
                })
        else:
            for d in data:
                rows.append({"code": d["code"], "name": name_map.get(d["code"], d["code"]), "group": gname,
                             **{f"rps_{N}": None for N in days}})
    return rows


def _compute_rps_full(scope, days, root):
    """
    计算完整 RPS 矩阵（按 days），返回 (full_rows, as_of, breadth)。
    scope ∈ {all_stock, stock_industry, stock_concept, industry_index, concept_index}。

    两族含义：
    - 个股 RPS（stock_industry/stock_concept）：每只票 N 日收益，在"同行业/同概念"内的百分位排名。
    - 板块指数 RPS（industry_index/concept_index）：每个板块（成分股等权合成）N 日收益，在"所有板块"间的百分位排名。
    - all_stock：全市场个股排名。
    """
    name_map = ensure_name_cache(root)
    if scope == "all_stock":
        codes = [c for c, _ in scan_stocks(root) if _is_stock(c)]
        ret_map, as_of = _compute_stock_returns(codes, days, root)
        if as_of is None:
            return [], None, None
        rows_data = [{"code": code, "name": name_map.get(code, code),
                      **{f"ret_{N}": row.get(N, np.nan) for N in days}}
                     for code, (_, row) in ret_map.items()]
        return _rank_full(rows_data, days), as_of, _compute_breadth(pd.DataFrame(rows_data), days)
    if scope in ("industry_index", "concept_index"):
        # 板块指数 RPS：复用成分股等权聚合（即"行业指数/概念指数"的载体，无需另寻指数文件）
        inner = "industry" if scope == "industry_index" else "concept"
        sec = get_sectors().get(inner, {})
        codes = list({m for info in sec.values() for m in info.get("members", []) if m[:2] in ("sh", "sz")})
        ret_map, as_of = _compute_stock_returns(codes, days, root)
        if as_of is None:
            return [], None, None
        entities = _build_entities(inner, ret_map, days, root)  # [(code, name, agg)]
        rows_data = [{"code": c, "name": n, **{f"ret_{N}": agg.get(N, np.nan) for N in days}} for c, n, agg in entities]
        return _rank_full(rows_data, days), as_of, _compute_breadth(pd.DataFrame(rows_data), days)
    if scope in ("stock_industry", "stock_concept"):
        inner = "industry" if scope == "stock_industry" else "concept"
        sec = get_sectors().get(inner, {})
        groups = {name: [m for m in info.get("members", []) if m[:2] in ("sh", "sz")] for name, info in sec.items()}
        allm = list({m for ms in groups.values() for m in ms})
        ret_map, as_of = _compute_stock_returns(allm, days, root)
        if as_of is None:
            return [], None, None
        rows = _stock_within_group_entities(groups, ret_map, days, root)
        # 组内排名无全局市场宽度意义，breadth 置 None（前端宽度卡仅对全市场/板块指数口径显示）
        return rows, as_of, None
    raise ValueError("未知 scope: " + scope)


def _compute_breadth(df, days):
    """
    市场宽度（breadth）摘要：基于 N 日涨幅(ret_N)的真实分布，而非 RPS 百分位
    （RPS 是群体内百分位，分布天然近似均匀，用它做宽度无意义）。
    返回 {N: {...}}，前端按所选天数取用。
    """
    out = {}
    # 固定收益档位（左跌→右涨），绿→红配色在前端映射
    edges = [-1e9, -0.15, -0.10, -0.05, 0.0, 0.05, 0.10, 0.15, 1e9]
    labels = ["≤-15%", "-15~-10", "-10~-5", "-5~0", "0~+5", "+5~+10", "+10~+15", "≥+15"]
    for N in days:
        col = f"ret_{N}"
        if col not in df.columns:
            out[N] = {"total": 0}
            continue
        s = df[col].dropna().astype(float)
        n = len(s)
        if n == 0:
            out[N] = {"total": 0}
            continue
        up = int((s > 0).sum())
        down = int((s < 0).sum())
        flat = n - up - down
        counts = [int(((s >= edges[i]) & (s < edges[i + 1])).sum()) for i in range(len(edges) - 1)]
        pcts = [round(c / n * 100, 1) for c in counts]
        out[N] = {
            "total": n,
            "up_count": up, "up_pct": round(up / n * 100, 1),
            "down_count": down, "down_pct": round(down / n * 100, 1),
            "flat_count": flat, "flat_pct": round(flat / n * 100, 1),
            "avg_ret": round(float(s.mean()) * 100, 2),
            "median_ret": round(float(s.median()) * 100, 2),
            "bracket_labels": labels,
            "bracket_counts": counts,
            "bracket_pct": pcts,
        }
    return out


def _select_rows(full, days, top_pct, as_of):
    sb = f"rps_{max(days)}"
    rows = [r for r in full if r.get(sb) is not None]
    rows.sort(key=lambda r: r[sb], reverse=True)
    n = len(rows)
    k = max(1, math.ceil(n * top_pct / 100.0))
    rows = rows[:k]
    out = []
    for r in rows:
        rec = {"code": r["code"], "name": r["name"]}
        if "group" in r and r["group"]:
            rec["group"] = r["group"]
        for d in days:
            rec[f"rps_{d}"] = r.get(f"rps_{d}")
        out.append(rec)
    return {
        "as_of_date": as_of.strftime("%Y-%m-%d") if as_of else None,
        "scope": None, "top_pct": top_pct, "days": list(days),
        "rows": out,
    }


def compute_rps(days, scope, top_pct):
    """RPS 主流程：N 日涨幅 -> 横截面百分位排名 -> 取 Top%。结果落盘缓存。"""
    VALID = ("all_stock", "stock_industry", "stock_concept", "industry_index", "concept_index")
    if scope not in VALID:
        raise ValueError("scope 必须是 " + " / ".join(VALID))
    root = get_config()["vipdoc_root"]
    _load_rps_disk()
    as_of = _get_as_of(root)
    key = None
    if as_of is not None:
        key = f"{scope}|{as_of.strftime('%Y-%m-%d')}|{','.join(map(str, sorted(days)))}"
        with _RPS_CACHE_LOCK:
            entry = RPS_MEM_CACHE.get(key)
        if entry is not None:
            full = entry["full"] if isinstance(entry, dict) else entry
            breadth = entry.get("breadth") if isinstance(entry, dict) else None
            res = _select_rows(full, days, top_pct, as_of)
            res["scope"] = scope
            res["breadth"] = breadth
            return res
    # 缓存未命中 -> 全量计算（耗时，hfq 历史不可变故落盘复用）
    full, as_of, breadth = _compute_rps_full(scope, list(days), root)
    if as_of is None:
        raise ValueError("无法确定基准交易日，无法计算 RPS")
    if key is None:
        key = f"{scope}|{as_of.strftime('%Y-%m-%d')}|{','.join(map(str, sorted(days)))}"
    with _RPS_CACHE_LOCK:
        RPS_MEM_CACHE[key] = {"full": full, "breadth": breadth}
    _save_rps_disk()
    res = _select_rows(full, days, top_pct, as_of)
    res["scope"] = scope
    res["breadth"] = breadth
    return res


def compute_sector_kline(scope, name, adjust, period, limit):
    """板块合成 K 线：成分股等权 O/H/L/C 均值（用于点击板块行显示 K 线）。"""
    sec = get_sectors().get(scope, {})
    sinfo = sec.get(name)
    if not sinfo:
        return pd.DataFrame()
    members = [m for m in sinfo.get("members", []) if m[:2] in ("sh", "sz")]
    minute = bool(period) and period != "day"
    frames = []
    for m in members:
        try:
            if minute:
                from backend.core.tdx_source import get_kline_minute
                df = get_kline_minute(m, period=period, adjust=adjust, limit=limit or 750, online=False)
            else:
                df = tdx_get_kline(m, adjust=adjust, limit=limit or 750, online=False)
        except Exception:
            continue
        if df is None or df.empty:
            continue
        sub = df[["date", "open", "high", "low", "close", "volume"]].copy()
        sub["date"] = pd.to_datetime(sub["date"])
        sub = sub.set_index("date")
        frames.append(sub)
    if not frames:
        return pd.DataFrame()
    all_df = pd.concat(frames)
    grp = all_df.groupby(level=0).mean(numeric_only=True).reset_index()
    if "close" in grp.columns and "pctChg" not in grp.columns:
        grp["pctChg"] = grp["close"].pct_change() * 100
    return grp


class RpsRequest(BaseModel):
    days: list = [5, 10, 20, 30, 60, 100]
    scope: str = "all_stock"
    top_pct: int = 20


@app.post("/api/rps")
async def api_rps(req: RpsRequest):
    """RPS 横截面相对强弱排名。"""
    try:
        return await run_in_threadpool(
            compute_rps, list(req.days), req.scope, int(req.top_pct)
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/sector-kline")
async def api_sector_kline(
    scope: str = Query("industry"),
    name: str = Query(""),
    adjust: str = Query("hfq"),
    period: str = Query("day"),
    limit: int = Query(500),
):
    """板块合成 K 线（成分股等权），形状同 /api/kline，用于点击板块行显示 K 线。"""
    try:
        df = await run_in_threadpool(compute_sector_kline, scope, name, adjust, period, limit)
        if df is None or df.empty:
            raise HTTPException(status_code=404, detail=f"板块 {name} 无数据")
        cols = ["date", "open", "high", "low", "close", "volume", "pctChg"]
        cols = [c for c in cols if c in df.columns]
        records = df[cols].copy()
        if period != "day":
            records["date"] = records["date"].astype(str)
        else:
            records["date"] = records["date"].astype(str).str[:10]
        for col in ["open", "high", "low", "close", "pctChg"]:
            if col in records.columns:
                records[col] = records[col].round(3)
        records = records.replace({np.nan: None})
        return {
            "code": name, "name": name,
            "data": records.to_dict(orient="records"),
            "is_index": True, "adjust_applied": "noright",
            "period": period or "day", "source": "tdx",
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ─────────────────────────────────────────────
# ─────────────────────────────────────
# BOMA 策略回测
# ─────────────────────────────────────

class BomaBacktestRequest(BaseModel):
    code: str
    # MACD 参数
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9
    macd_ma_type: str = "EMA"
    macd_atr_norm: bool = False
    # 均线参数（BOMA 只用一根均线）
    ma_type: str = "EMA"
    ma_period: int = 200
    # 回测参数
    init_cash: float = 1000000.0
    commission: float = 0.0003
    slippage: float = 0.001
    backtest_start: str = "2023-01-01"  # 回测起始日期（和 BomaOptimizeRequest 一致）
    start_date: Optional[str] = None  # K线数据起始日期（可选）
    end_date: Optional[str] = None
    limit: Optional[int] = None
    adjust: str = "qfq"
    source: str = "csv"            # csv / tdx


class BomaOptimizeRequest(BaseModel):
    code: str
    backtest_start: str = "2023-01-01"
    end_date: Optional[str] = None  # 回测结束日期（可选）
    top_n: int = 5
    # 交易参数（和 BomaBacktestRequest 一致）
    init_cash: float = 1000000.0
    commission: float = 0.0003
    slippage: float = 0.001
    source: str = "csv"            # csv / tdx


@app.post("/api/backtest/boma")
async def run_boma_backtest(req: BomaBacktestRequest):
    """BOMA 策略单次回测"""
    import logging
    logger = logging.getLogger("uvicorn")
    try:
        logger.info(f"[BOMA回测] 收到请求: code={req.code}, macd=({req.macd_fast},{req.macd_slow},{req.macd_signal}), ma={req.ma_type}_{req.ma_period}")

        from strategies.BOMA.boma import BOMAStrategy
        strategy = BOMAStrategy()
        result = strategy.backtest(
            code=req.code,
            params={
                "MACD_ma_type": req.macd_ma_type,
                "MACD_atr_norm": req.macd_atr_norm,
                "MACD_fast": req.macd_fast,
                "MACD_slow": req.macd_slow,
                "MACD_signal": req.macd_signal,
                "均线类型": req.ma_type,
                "均线周期": [req.ma_period],
            },
            init_cash=req.init_cash,
            commission=req.commission,
            slippage=req.slippage,
            backtest_start=req.backtest_start,  # 回测起始日期（切片用）
            # 注意：不传 start_date，强制加载完整数据计算指标
            end_date=req.end_date,
            limit=req.limit,
            source=req.source,
        )

        if result.get("error"):
            raise HTTPException(status_code=400, detail=result["error"])

        logger.info(f"[BOMA回测] 结果: trades={result.get('metrics',{}).get('total_trades',0)}, return={result.get('metrics',{}).get('total_return')}%")
        
        # 修复 np.float64 序列化问题（使用全局函数）
        result = convert_numpy_types(result)
        
        return {"code": req.code, "name": get_stock_name(req.code), **result}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[BOMA回测] 异常: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/backtest/boma/optimize")
async def run_boma_optimize(req: BomaOptimizeRequest):
    """BOMA 最优参数搜索（Top N）"""
    import logging
    logger = logging.getLogger("uvicorn")
    try:
        logger.info(f"[BOMA优化] 收到请求: code={req.code}, start={req.backtest_start}")

        from strategies.BOMA.boma import BOMAStrategy
        strategy = BOMAStrategy()
        search_result = strategy.search(
            code=req.code,
            backtest_start=req.backtest_start,
            end_date=req.end_date,  # 回测结束日期
            init_cash=req.init_cash,
            commission=req.commission,
            slippage=req.slippage,
            source=req.source,
        )

        if search_result.get("error"):
            raise HTTPException(status_code=400, detail=search_result["error"])

        # boma.py 已返回 Python 原生类型，直接返回（避免 convert_numpy_types 慢）
        top_results = search_result.get("所有结果", [])

        logger.info(f"[BOMA优化] 完成: top={len(top_results)}, buy_hold={search_result.get('买入持有收益')}%")
        return {
            "code": req.code,
            "name": get_stock_name(req.code),
            "top_results": top_results,
            "buy_hold_return": search_result.get("买入持有收益", 0),
            "buy_hold_drawdown": search_result.get("买入持有回撤", 0),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[BOMA优化] 异常: {e}")
        raise HTTPException(status_code=500, detail=str(e))



@app.get("/api/health")
async def health():
    return {"status": "ok", "version": "1.0.0"}


# ─────────────────────────────────────────────
# 盘后数据下载 API
# ─────────────────────────────────────────────
# 全局下载状态（按 adjust 管理线程和取消信号）
_download_threads: dict[str, Thread] = {}
_download_cancel: dict[str, Event] = {}
_download_lock = Lock()


def _log_to_file(message: str):
    """简单日志写入 data/download.log"""
    log_path = downloader.ROOT / "download.log"
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(f"[{ts}] {message}\n")


@app.post("/api/download/start")
async def start_download(adjust: str = Query(..., pattern="^(qfq|noright)$")):
    """启动盘后数据下载（后台线程）"""
    with _download_lock:
        # 检查是否已有同类型下载在运行
        t = _download_threads.get(adjust)
        if t and t.is_alive():
            raise HTTPException(status_code=400, detail=f"{adjust} 下载任务正在运行中")

        # 清理上次可能残留的状态
        _download_cancel.pop(adjust, None)

        # 创建取消信号和线程
        cancel_event = Event()
        _download_cancel[adjust] = cancel_event

        t = Thread(
            target=downloader.run_download,
            args=(adjust, cancel_event, _download_lock),
            kwargs={"log_fn": _log_to_file},
            daemon=True,
        )
        _download_threads[adjust] = t
        t.start()

    return {"status": "started", "adjust": adjust}


@app.get("/api/download/progress")
async def get_download_progress():
    """查询下载进度（读全局 download_progress.json）"""
    progress = downloader.load_progress()
    return progress


@app.post("/api/download/cancel")
async def cancel_download(adjust: str = Query(..., pattern="^(qfq|noright)$")):
    """取消正在进行的下载任务"""
    with _download_lock:
        event = _download_cancel.get(adjust)
        if event is None:
            raise HTTPException(status_code=400, detail="没有正在运行的下载任务")
        # 防止重复取消：如果已经 set 过，直接返回
        if event.is_set():
            return {"status": "already_cancelling", "adjust": adjust}
        event.set()  # 通知线程取消

    return {"status": "cancelling", "adjust": adjust}


# ─────────────────────────────────────────────
# N 日涨幅二进制缓存构建 API
# ─────────────────────────────────────────────
_ret_cache_state: dict = {
    "running": False,
    "only": None,
    "started_at": None,
    "finished_at": None,
    "stats": {},
    "last_error": None,
}
_ret_cache_lock = Lock()


def _run_build_return_cache(only):
    with _ret_cache_lock:
        _ret_cache_state["running"] = True
        _ret_cache_state["only"] = only
        _ret_cache_state["started_at"] = datetime.now().isoformat(timespec="seconds")
        _ret_cache_state["finished_at"] = None
        _ret_cache_state["stats"] = {}
        _ret_cache_state["last_error"] = None
    try:
        def _cb(scope, done, total, stats):
            with _ret_cache_lock:
                _ret_cache_state["stats"] = {
                    "running": dict(stats),
                    "progress": {scope: {"done": done, "total": total}},
                }
        rc.build_all(root=get_config()["vipdoc_root"], progress_cb=_cb, only=only)
        # 重新统计落盘文件数
        import os
        def _count(d):
            return len([f for f in os.listdir(d) if f.endswith(".bin")]) if os.path.isdir(d) else 0
        final = {
            "stock": _count(rc.STOCK_DIR),
            "industry": _count(rc.IND_DIR),
            "concept": _count(rc.CONCEPT_DIR),
        }
        with _ret_cache_lock:
            _ret_cache_state["stats"] = {"files": final}
    except Exception as e:
        with _ret_cache_lock:
            _ret_cache_state["last_error"] = str(e)
    finally:
        with _ret_cache_lock:
            _ret_cache_state["running"] = False
            _ret_cache_state["finished_at"] = datetime.now().isoformat(timespec="seconds")


@app.post("/api/build-return-cache")
async def build_return_cache(only: Optional[str] = Query(None)):
    """后台构建 N 日涨幅二进制缓存（每标的一个 .bin）。only=stock|industry|concept，不传=全部。"""
    if only not in (None, "stock", "industry", "concept"):
        raise HTTPException(status_code=400, detail="only 必须是 stock|industry|concept 之一")
    with _ret_cache_lock:
        if _ret_cache_state["running"]:
            return {"ok": False, "msg": "构建任务进行中", "state": dict(_ret_cache_state)}
    t = Thread(target=_run_build_return_cache, args=(only,), daemon=True)
    t.start()
    return {"ok": True, "msg": "已启动 N 日涨幅缓存构建", "only": only}


@app.get("/api/return-cache-status")
async def return_cache_status():
    """查询 N 日涨幅缓存构建进度 / 落盘文件数。"""
    with _ret_cache_lock:
        return dict(_ret_cache_state)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.api.main:app", host="0.0.0.0", port=8888, reload=True)
