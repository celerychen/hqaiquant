"""
FastAPI 后端主入口
"""
import sys
import os
import re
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
from backend.api.labels import router as labels_router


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
    period: "day"(默认) / min5 / min15 / min30 / min60
    adjust: "qfq" 前复权(默认) / "hfq" 后复权 / "noright" 不复权
    """
    from backend.core.data_fetcher import _normalize_code
    code = _normalize_code(code)
    is_index = _is_index(code)
    try:
        # limit=None 或 limit<=0 时返回全量数据
        actual_limit = None if (start_date or end_date or not limit or limit <= 0) else limit
        if source == "tdx" and period and period != "day":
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
        # 指数无复权概念：前端据此隐藏复权按钮
        adjust_applied = "noright" if is_index else adjust
        if df.empty:
            raise HTTPException(status_code=404, detail=f"股票 {code} 无数据")
        cols = ["date", "open", "high", "low", "close", "volume", "pctChg"]
        cols = [c for c in cols if c in df.columns]
        records = df[cols].copy()
        if period and period != "day":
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
    period: str = "day"      # day / min5 / min15 / min30 / min60
    adjust: str = "qfq"      # qfq 前复权 / hfq 后复权 / noright 不复权


@app.post("/api/indicator")
async def get_indicator(req: IndicatorRequest):
    """
    计算技术指标并返回结果（日线 / 分钟线 / 前后复权 均支持）
    """
    try:
        period = req.period or "day"
        adjust = req.adjust or "qfq"

        # 1. 加载数据：所有指标（含 CHAN 缠论）均在「全量数据（第一根 K 线起）」
        #    上计算，再按日期/limit 切片返回可见窗口。缠论为递归结构，起点对
        #    笔/线段/中枢/买卖点划分极敏感，必须全量算再截取。
        #    - tdx + 非日线：走分钟线缓存/聚合，支持复权
        #    - 其余：日线（load_stock 已支持 adjust 复权）
        if req.source == "tdx" and period != "day":
            from backend.core.tdx_source import get_kline_minute
            df = get_kline_minute(req.code, period=period, adjust=adjust, limit=None)
            df["date"] = pd.to_datetime(df["date"])   # 还原 datetime 供指标计算
        else:
            df = load_stock(req.code, limit=None, source=req.source, adjust=adjust)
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
        if period == "day":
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


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.api.main:app", host="0.0.0.0", port=8888, reload=True)
