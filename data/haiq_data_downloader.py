import json
import time
from pathlib import Path
from datetime import datetime, timedelta
from typing import Optional, Dict, List
import pandas as pd
from pypinyin import lazy_pinyin

from download_base import DownloadBase
from baostock_download import BaoStockDownload

# ==================== 强制输出，不被吞日志 ====================
print("="*50)
print("        启动 A 股数据下载器")
print("="*50)

DATA_ROOT = Path("./data")
HISTORY_DIR = DATA_ROOT / "history"
MANIFEST_PATH = DATA_ROOT / "manifest.json"
HISTORY_START = "1990-12-19"

HISTORY_DIR.mkdir(parents=True, exist_ok=True)

class HaiqDataDownloader:
    def __init__(self, downloader: DownloadBase, data_root: str = "./data"):
        self.downloader = downloader
        self.data_root = Path(data_root)
        self.history_dir = self.data_root / "history"
        self.manifest_path = self.data_root / "manifest.json"
        self.manifest = self._load_manifest()

    def _load_manifest(self) -> Dict:
        if MANIFEST_PATH.exists():
            with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        return {}

    def _save_manifest(self):
        with open(MANIFEST_PATH, "w", encoding="utf-8") as f:
            json.dump(self.manifest, f, ensure_ascii=False, indent=2)

    def _name_to_abbr(self, name: str) -> str:
        if not name:
            return ""
        try:
            return "".join([p[0] for p in lazy_pinyin(name)]).upper()
        except:
            return name

    def _get_local_last_date(self, code: str, adjust: str, freq: str) -> Optional[str]:
        file = self.history_dir / f"{code}_{adjust}_{freq}.parquet"
        if not file.exists():
            return None
        try:
            df = pd.read_parquet(file)
            return str(df["date"].max())[:10] if not df.empty else None
        except:
            return None

    def _get_local_count(self, code: str, adjust: str, freq: str) -> int:
        file = self.history_dir / f"{code}_{adjust}_{freq}.parquet"
        if not file.exists():
            return 0
        try:
            return len(pd.read_parquet(file))
        except:
            return 0

    def _append_data(self, code: str, df: pd.DataFrame, adjust: str, freq: str):
        if df.empty:
            return
        file = self.history_dir / f"{code}_{adjust}_{freq}.parquet"
        if file.exists():
            old_df = pd.read_parquet(file)
            df = pd.concat([old_df, df], ignore_index=True)
            df = df.drop_duplicates(subset=["date"]).sort_values(by="date")
        df.to_parquet(file, index=False)

    def _sync_single(self, code: str, adjust: str, freq: str, last_td: str):
        key = f"{code}_{adjust}_{freq}"
        local_last = self._get_local_last_date(code, adjust, freq)
        stock_name = self.downloader.get_stock_name(code)
        name_abbr = self._name_to_abbr(stock_name)

        if local_last is None:
            print(f"👉 [{code}] 无数据，全量下载")
            df = self.downloader.download_k_data(code, HISTORY_START, last_td, adjust, freq)
            self._append_data(code, df, adjust, freq)
            self.manifest[key] = {
                "count": len(df), "last_date": last_td,
                "name": stock_name, "abbr": name_abbr, "source": "baostock"
            }
            self._save_manifest()
            return

        real_cnt = self._get_local_count(code, adjust, freq)
        if local_last >= last_td:
            print(f"✅ [{code}] 已是最新")
            return

        start_date = (datetime.strptime(local_last, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
        df = self.downloader.download_k_data(code, start_date, last_td, adjust, freq)

        if not df.empty:
            self._append_data(code, df, adjust, freq)
            self.manifest[key] = {
                "count": real_cnt + len(df), "last_date": last_td,
                "name": stock_name, "abbr": name_abbr, "source": "baostock"
            }
            self._save_manifest()
            print(f"✅ [{code}] 新增 {len(df)} 条")

    def update_data(self, adjust_list: List[str] = None, freq: str = "d"):
        if adjust_list is None:
            adjust_list = ["qfq"]

        self.downloader.login()
        last_td = self.downloader.get_last_trade_day()
        code_list = self.downloader.get_all_stocks()

        for code in code_list[:10]:  # 先只下10只测试！！！
            for adj in adjust_list:
                try:
                    self._sync_single(code, adj, freq, last_td)
                except Exception as e:
                    print(f"❌ [{code}] 失败: {e}")
                time.sleep(0.1)

        self.downloader.logout()
        print("\n🎉 下载任务完成！")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass

if __name__ == "__main__":
    download_impl = BaoStockDownload()
    with HaiqDataDownloader(download_impl) as downloader:
        downloader.update_data(adjust_list=["qfq"], freq="d")