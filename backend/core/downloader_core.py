"""
HQAI Quant — 数据下载引擎
策略模式：BaoStockStrategy 实现 DataDownloadStrategy 接口
HaiqDataDownloader 负责下载流程编排

目录结构:
  data/
  ├── stock_list.csv          ← 股票列表（每次从数据源刷新）
  ├── {adjust}/
  │   └── d/
  │       └── history/
  │           └── {code}.csv  ← 每股一个文件
"""

from __future__ import annotations

import json
import time
from abc import ABC, abstractmethod
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional

import pandas as pd


# ────────────────────────────────────────
# 常量
# ────────────────────────────────────────
HISTORY_START = "1990-12-19"

ADJUST_MAP = {
    "qfq":     "2",
    "hfq":     "1",
    "noright": "3",
}

# 非股票（指数/ETF/LOF）：不复权
NON_STOCK_PREFIXES = {
    "sh": ("000", "51", "52", "53", "54", "55", "56", "57", "58"),
    "sz": ("399", "159"),
}


def _is_stock(code: str) -> bool:
    """判断是否股票（需要复权）"""
    parts = code.split(".")
    if len(parts) != 2:
        return False
    market, num = parts
    for prefix in NON_STOCK_PREFIXES.get(market, ()):
        if num.startswith(prefix):
            return False
    return True


# ════════════════════════════════════════════
# 抽象策略
# ════════════════════════════════════════════
class DataDownloadStrategy(ABC):
    """数据源接口"""

    @abstractmethod
    def login(self) -> bool: ...

    @abstractmethod
    def logout(self) -> None: ...

    @abstractmethod
    def get_stock_list(self) -> pd.DataFrame:
        """返回 ['code', 'name'] 的 DataFrame"""

    @abstractmethod
    def download_kline(
        self, code: str, start: str, end: str,
        adjust: str, freq: str = "d",
    ) -> pd.DataFrame:
        """下载K线，返回 ['date','code','open','high','low','close','volume','amount','turn','pctChg']"""


# ════════════════════════════════════════════
# BaoStock 策略
# ════════════════════════════════════════════
class BaoStockStrategy(DataDownloadStrategy):
    """BaoStock 数据源实现"""

    def __init__(self):
        self._bs = None
        self._logged_in = False

    def login(self) -> bool:
        import baostock as bs
        self._bs = bs
        result = bs.login()
        if result.error_code != "0":
            return False
        self._logged_in = True
        # 设置 socket 超时，防止网络异常时无限阻塞
        try:
            import baostock.common.context as ctx
            sock = getattr(ctx, "default_socket", None)
            if sock:
                sock.settimeout(15)
        except Exception:
            pass
        return True

    def logout(self) -> None:
        if self._logged_in and self._bs:
            self._bs.logout()
            self._logged_in = False

    def get_stock_list(self, data_root: str = "data", force_refresh: bool = False) -> pd.DataFrame:
        """获取股票列表。优先从缓存读取，工作日且缓存不存在或强制刷新时才联网。"""
        cache_path = Path(data_root) / "stock_list.csv"

        # 读取缓存
        if not force_refresh and cache_path.exists():
            return pd.read_csv(cache_path, dtype={"code": str})

        # 联网获取（仅工作日）
        if not self._logged_in:
            raise RuntimeError("未登录")
        wd = datetime.now().weekday()
        if wd >= 5:
            raise RuntimeError(f"今天是周末({['一','二','三','四','五','六','日'][wd]})，baostock 不可用，且 stock_list.csv 缓存不存在。请在工作日首次下载。")

        rs = self._bs.query_all_stock()
        if rs.error_code != "0":
            raise RuntimeError(f"获取股票列表失败: {rs.error_msg}")
        df = rs.get_data()
        df = df.rename(columns={"code_name": "name"})[["code", "name"]]

        # 保存缓存
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(cache_path, index=False, encoding="utf-8-sig")
        return df

    def download_kline(
        self, code: str, start: str, end: str,
        adjust: str, freq: str = "d",
    ) -> pd.DataFrame:
        if not self._logged_in:
            raise RuntimeError("未登录")
        fields = "date,code,open,high,low,close,volume,amount,turn,pctChg"
        flag = ADJUST_MAP.get(adjust, "3")
        rs = self._bs.query_history_k_data_plus(
            code, fields,
            start_date=start, end_date=end,
            frequency=freq, adjustflag=flag,
        )
        if rs.error_code != "0":
            raise RuntimeError(f"{code}: {rs.error_msg}")
        return rs.get_data()


# ════════════════════════════════════════════
# 下载引擎
# ════════════════════════════════════════════
class HaiqDataDownloader:
    """
    下载引擎。

    使用方式:
        dl = HaiqDataDownloader(strategy, data_root="data",
                                progress_cb=callback, cancel_event=evt)
        dl.login()
        dl.run(adjust="qfq")
        dl.close()

    进度回调签名: cb(current, total, message, code=None, name=None)
      - current: 已处理的股票序号（含跳过的）→ 进度 current = i+1
      - total: 股票总数
      - message: 描述信息
      - code: 当前处理的股票代码
      - name: 当前处理的股票名称
    """

    MAX_RETRIES = 2        # 单股票最多重试次数
    RETRY_BASE  = 2.0      # 指数退避基数（秒）

    def __init__(
        self,
        strategy: DataDownloadStrategy,
        data_root: str = "data",
        progress_cb: Optional[Callable] = None,
        cancel_event=None,
    ):
        self.strategy = strategy
        self.data_root = Path(data_root)
        self.progress_cb = progress_cb
        self.cancel_event = cancel_event

        self._stock_list: Optional[pd.DataFrame] = None
        self._success = 0
        self._failed: List[Dict] = []

    # ── 登录 / 登出 ──────────────────────────

    def login(self) -> None:
        ok = self.strategy.login()
        if not ok:
            raise RuntimeError("BaoStock 登录失败")

    def close(self) -> None:
        self.strategy.logout()

    # ── 主流程 ────────────────────────────────

    def run(self, adjust: str = "qfq", freq: str = "d") -> None:
        """
        执行下载（自动增量：已下载的跳过）。

        Args:
            adjust: qfq / hfq / noright
            freq: d / w / m / 5m / ...
        """
        if adjust not in ADJUST_MAP:
            raise ValueError(f"不支持的复权类型: {adjust}")

        # 1. 获取股票列表（优先读缓存，周末不走网络）
        self._emit(0, 0, "正在获取股票列表...")
        self._stock_list = self.strategy.get_stock_list(data_root=str(self.data_root))

        # 2. 确定需要处理的股票（qfq/hfq 只处理股票，noright 处理全部）
        if adjust in ("qfq", "hfq"):
            target = self._stock_list[self._stock_list["code"].apply(_is_stock)].copy()
        else:
            target = self._stock_list.copy()

        total = len(target)
        codes = target["code"].tolist()
        names = dict(zip(target["code"], target["name"]))

        # 3. 扫描已下载的 CSV
        history_dir = self.data_root / adjust / freq / "history"
        history_dir.mkdir(parents=True, exist_ok=True)
        existing = self._scan_existing(history_dir)

        self._emit(0, total, f"扫描完成: 已缓存 {len(existing)} 只, 共 {total} 只待处理")
        self._success = 0
        self._failed = []

        # 4. 逐只处理
        for i, code in enumerate(codes):
            self._check_cancel()

            name = names.get(code, "")

            # 已缓存 → 跳过，但推进进度
            if code in existing:
                self._emit(i + 1, total, f"已缓存，跳过", code=code, name=name)
                continue

            # 下载
            try:
                df = self._download_one(code, adjust, freq)
                if df is None or df.empty:
                    self._emit(i + 1, total, f"无数据", code=code, name=name)
                    continue

                self._save_csv(history_dir, code, df)
                self._success += 1
                self._emit(i + 1, total, f"已下载", code=code, name=name)

            except InterruptedError:
                raise
            except Exception as e:
                self._failed.append({"code": code, "name": name, "error": str(e)})
                self._emit(i + 1, total, f"失败: {e}", code=code, name=name)

        # 5. 补录失败
        self._retry_failed(history_dir, adjust, freq, names)

        # 6. 完成
        self._emit(total, total, f"下载完成: 成功 {self._success}, 失败 {len(self._failed)}")

    # ── 内部方法 ──────────────────────────────

    def _download_one(self, code: str, adjust: str, freq: str) -> Optional[pd.DataFrame]:
        """带重试的单股票下载"""
        last_err = None
        for attempt in range(self.MAX_RETRIES + 1):
            self._check_cancel()
            try:
                df = self.strategy.download_kline(
                    code,
                    start=HISTORY_START,
                    end=datetime.now().strftime("%Y-%m-%d"),
                    adjust=adjust,
                    freq=freq,
                )
                if df is not None and not df.empty:
                    df = df.copy()
                    df["date"] = pd.to_datetime(df["date"])
                    num_cols = [c for c in df.columns if c not in ("date", "code")]
                    for c in num_cols:
                        df[c] = pd.to_numeric(df[c], errors="coerce")
                return df
            except InterruptedError:
                raise
            except Exception as e:
                last_err = e
                if attempt < self.MAX_RETRIES:
                    wait = self.RETRY_BASE ** (attempt + 1)
                    self._interruptible_sleep(wait)
        raise last_err

    def _save_csv(self, history_dir: Path, code: str, df: pd.DataFrame) -> None:
        """保存单股票 CSV（去重、排序、去 code 列）"""
        path = history_dir / f"{code}.csv"
        df_out = df.drop(columns=["code"], errors="ignore")

        if path.exists():
            old = pd.read_csv(path, parse_dates=["date"])
            df_out = pd.concat([old, df_out], ignore_index=True)

        df_out.drop_duplicates(subset=["date"], keep="last", inplace=True)
        df_out.sort_values("date", inplace=True)
        df_out.reset_index(drop=True, inplace=True)
        df_out.to_csv(path, index=False)

    def _scan_existing(self, history_dir: Path) -> set:
        """扫描已存在的 CSV 文件，返回已下载代码集合"""
        if not history_dir.exists():
            return set()
        return {f.stem for f in history_dir.glob("*.csv")}

    def _retry_failed(self, history_dir: Path, adjust: str, freq: str, names: dict) -> None:
        """对 _failed 列表补录一次"""
        if not self._failed:
            return
        still_failed = []
        for item in self._failed:
            code = item["code"]
            self._check_cancel()
            try:
                df = self._download_one(code, adjust, freq)
                if df is not None and not df.empty:
                    self._save_csv(history_dir, code, df)
                    self._success += 1
                    continue
            except InterruptedError:
                raise
            except Exception as e:
                item["error"] = str(e)
            still_failed.append(item)
        self._failed = still_failed

    def _emit(self, current: int, total: int, msg: str, code: str = None, name: str = None) -> None:
        """发送进度回调"""
        if self.progress_cb:
            self.progress_cb(current, total, msg, code=code, name=name)

    def _check_cancel(self) -> None:
        """检查取消信号"""
        if self.cancel_event and self.cancel_event.is_set():
            raise InterruptedError("用户取消")

    def _interruptible_sleep(self, seconds: float) -> None:
        """可中断 sleep"""
        elapsed = 0.0
        while elapsed < seconds:
            if self.cancel_event and self.cancel_event.is_set():
                raise InterruptedError("用户取消")
            time.sleep(0.5)
            elapsed += 0.5

    # ── 对外属性 ──────────────────────────────

    @property
    def success_count(self) -> int:
        return self._success

    @property
    def failed_list(self) -> list:
        return self._failed

    @property
    def stock_list(self) -> Optional[pd.DataFrame]:
        return self._stock_list
