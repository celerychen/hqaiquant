import time
import pandas as pd
import baostock as bs
from datetime import datetime, timedelta
from typing import List
from download_base import DownloadBase

# ==================== 全局只登录 1 次（正确姿势） ====================
print("[INFO] 全局登录 BaoStock...")
login_result = bs.login()
if login_result.error_code == "0":
    print("[INFO] 登录成功 ✅")
else:
    print("[ERROR] 登录失败 ❌")

# =====================================================================

class BaoStockDownload(DownloadBase):
    def login(self):
        # 空实现，因为已经在全局登录过了
        pass

    def logout(self):
        # 空实现，绝对不主动 logout！
        pass

    def download_k_data(self, code, start_date, end_date, adjust, freq):
        adjust_map = {"qfq": 2, "hfq": 1, "noright": 0}
        flag = adjust_map.get(adjust, 0)

        try:
            rs = bs.query_history_k_data_plus(
                code=code,
                start_date=start_date,
                end_date=end_date,
                frequency=freq,
                adjustflag=str(flag),
                fields="date,open,high,low,close,volume,amount"
            )
            data = []
            while rs.next():
                data.append(rs.get_row_data())

            df = pd.DataFrame(data, columns=["date","open","high","low","close","volume","amount"])
            for col in ["open","high","low","close","volume","amount"]:
                df[col] = pd.to_numeric(df[col], errors="coerce")
            df = df.dropna(subset=["date"])
            df["date"] = pd.to_datetime(df["date"])
            return df
        except Exception as e:
            print(f"[{code}] 下载异常:", e)
            return pd.DataFrame()

    def get_all_stocks(self) -> List[str]:
        current_date = datetime.now().strftime("%Y-%m-%d")
        rs = bs.query_all_stock(current_date)
        data = []
        while rs.next():
            data.append(rs.get_row_data())

        df = pd.DataFrame(data, columns=["code", "code_name", "trade_status"])
        return sorted(list(set(df["code"].dropna())))

    def get_last_trade_day(self) -> str:
        for i in range(30):
            try:
                d = datetime.now() - timedelta(days=i)
                date_str = d.strftime("%Y-%m-%d")
                rs = bs.query_trade_dates(date_str, date_str)
                while rs.next():
                    if rs.get_row_data()[1] == "1":
                        return date_str
            except:
                continue
        return "2025-01-01"

    def get_stock_name(self, code: str) -> str:
        try:
            rs = bs.query_stock_basic(code)
            data = []
            while rs.next():
                data.append(rs.get_row_data())
            return data[0][1] if data else code
        except:
            return code