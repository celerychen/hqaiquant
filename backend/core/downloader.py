"""
盘后数据下载 — FastAPI 适配层

对接 downloader_core.HaiqDataDownloader，
管理进度 JSON、后台线程、取消信号。
"""

import json
import os
import re
from datetime import datetime
from pathlib import Path
from threading import Event, Lock
from typing import Callable, Dict, Optional

import pandas as pd

from backend.core.downloader_core import (
    BaoStockStrategy,
    HaiqDataDownloader,
)


# ────────────────────────────────────────
# 路径
# ────────────────────────────────────────
ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"
PROGRESS_FILE = ROOT / "download_progress.json"

# 股票代码正则：匹配 sh.600000 / sz.000001 等
_CODE_RE = re.compile(r"\b([a-z]{2}\.\d{6})\b")

# 扫描消息正则：匹配 "扫描完成: 已缓存 2498 只, 共 5207 只待处理"
_SCAN_RE = re.compile(r"已缓存\s*(\d+)\s*只.*共\s*(\d+)\s*只")


# ────────────────────────────────────────
# 进度 JSON 读写
# ────────────────────────────────────────

def _default_progress() -> dict:
    return {
        "status": "idle",
        "adjust": "",
        "total": 0,
        "current": 0,
        "percent": 0,
        "current_code": "",
        "current_name": "",
        "message": "",
        "scanned_csv": 0,
        "downloaded_count": 0,
        "failed_count": 0,
        "errors": [],
        "start_time": "",
        "last_update": "",
    }


def load_progress() -> dict:
    """读取进度 JSON"""
    if PROGRESS_FILE.exists():
        data = json.loads(PROGRESS_FILE.read_text(encoding="utf-8"))
        defaults = _default_progress()
        for k, v in defaults.items():
            data.setdefault(k, v)
        return data
    return _default_progress()


def save_progress(data: dict) -> None:
    """原子写入进度 JSON"""
    tmp = PROGRESS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(PROGRESS_FILE))


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ────────────────────────────────────────
# 进度回调工厂
# ────────────────────────────────────────

def make_progress_callback(progress_lock: Lock, adjust: str) -> Callable:
    """
    创建进度回调函数，将引擎回调转换为 progress JSON。

    引擎回调签名: cb(current, total, message, code=None, name=None)
    """
    batch_size = 10
    call_count = [0]

    def callback(current: int, total: int, message: str,
                 code: str = None, name: str = None):
        p = load_progress()

        p["current"] = current
        p["total"] = total
        p["percent"] = round(current / total * 100, 1) if total > 0 else 0
        p["message"] = message[:200] if message else ""
        p["last_update"] = _now()

        if code:
            p["current_code"] = code
            p["current_name"] = name or ""

        # 从消息中提取扫描统计
        m = _SCAN_RE.search(message)
        if m:
            p["scanned_csv"] = int(m.group(1))

        call_count[0] += 1
        should_save = (
            call_count[0] == 1
            or m  # 扫描消息立即保存
            or call_count[0] % batch_size == 0
            or current >= total > 0
        )
        if should_save:
            with progress_lock:
                save_progress(p)

    return callback


# ────────────────────────────────────────
# 下载主函数（后台线程入口）
# ────────────────────────────────────────

def run_download(
    adjust: str,
    cancel_event: Event,
    progress_lock: Lock,
    log_fn: Optional[Callable] = None,
):
    """
    后台下载线程入口。

    Args:
        adjust: "qfq" | "hfq" | "noright"
        cancel_event: threading.Event，set 后取消
        progress_lock: threading.Lock，保护进度文件写入
        log_fn: 日志回调
    """
    if log_fn is None:
        log_fn = print

    # 初始化进度
    p = load_progress()
    p.update({
        "status": "running",
        "adjust": adjust,
        "current": 0,
        "total": 0,
        "percent": 0,
        "current_code": "",
        "current_name": "",
        "message": "正在登录...",
        "scanned_csv": 0,
        "downloaded_count": 0,
        "failed_count": 0,
        "errors": [],
        "start_time": _now(),
        "last_update": _now(),
    })
    with progress_lock:
        save_progress(p)

    # 创建引擎
    strategy = BaoStockStrategy()
    dl = HaiqDataDownloader(
        strategy=strategy,
        data_root=str(DATA_DIR),
        progress_cb=make_progress_callback(progress_lock, adjust),
        cancel_event=cancel_event,
    )

    # 登录
    log_fn(f"[{adjust}] 正在登录 baostock...")
    try:
        dl.login()
    except Exception as e:
        p = load_progress()
        p["status"] = "error"
        p["message"] = f"登录失败: {e}"
        p["last_update"] = _now()
        with progress_lock:
            save_progress(p)
        log_fn(f"[{adjust}] 登录失败: {e}")
        return
    log_fn(f"[{adjust}] 登录成功")

    # 运行
    try:
        dl.run(adjust=adjust)

        # 成功完成
        p = load_progress()
        p["status"] = "done"
        p["percent"] = 100
        p["message"] = "下载完成"
        p["downloaded_count"] = dl.success_count
        p["failed_count"] = len(dl.failed_list)
        p["errors"] = dl.failed_list
        p["last_update"] = _now()
        with progress_lock:
            save_progress(p)
        log_fn(f"[{adjust}] 完成: 成功 {dl.success_count}, 失败 {len(dl.failed_list)}")

    except InterruptedError:
        p = load_progress()
        p["status"] = "cancelled"
        p["message"] = "用户取消"
        p["downloaded_count"] = dl.success_count
        p["failed_count"] = len(dl.failed_list)
        p["errors"] = dl.failed_list
        p["last_update"] = _now()
        with progress_lock:
            save_progress(p)
        log_fn(f"[{adjust}] 已取消: 成功 {dl.success_count}, 失败 {len(dl.failed_list)}")

    except Exception as e:
        p = load_progress()
        p["status"] = "error"
        p["message"] = f"异常: {e}"
        p["downloaded_count"] = dl.success_count
        p["failed_count"] = len(dl.failed_list)
        p["errors"] = dl.failed_list
        p["last_update"] = _now()
        with progress_lock:
            save_progress(p)
        log_fn(f"[{adjust}] 异常: {e}")

    finally:
        dl.close()
        log_fn(f"[{adjust}] 已登出")
