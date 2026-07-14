import baostock as bs
import pandas as pd
import os
import time
import json
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, TimeoutError

try:
    from pypinyin import lazy_pinyin, Style
    PINYIN_AVAILABLE = True
except ImportError:
    PINYIN_AVAILABLE = False

# ---------- 配置 ----------
QFQ_DIR = "qfq"          # 前复权数据目录（仅股票）
BFQ_DIR = "bfq"          # 不复权数据目录（股票+指数）
DELAY = 0.5              # 下载间隔（秒）
MAX_RETRIES = 3          # 单只最大重试次数
QUERY_TIMEOUT = 60       # 单次查询超时秒数
JSON_FILE = "stock_info.json"

os.makedirs(QFQ_DIR, exist_ok=True)
os.makedirs(BFQ_DIR, exist_ok=True)

def get_pinyin_abbr(name):
    if not PINYIN_AVAILABLE:
        return name[:4].upper()
    pinyin_list = lazy_pinyin(name, style=Style.FIRST_LETTER)
    return ''.join(pinyin_list).upper()

def _download_core(code, start_date, end_date, adjustflag):
    """在独立线程中执行下载，避免长时间无响应"""
    rs = bs.query_history_k_data_plus(
        code,
        "date,code,open,high,low,close,preclose,volume,amount,adjustflag,turn,tradestatus,pctChg,isST",
        start_date=start_date,
        end_date=end_date,
        frequency="d",
        adjustflag=adjustflag
    )
    if rs.error_code != '0':
        return None, rs.error_msg
    data_list = []
    while (rs.error_code == '0') & rs.next():
        data_list.append(rs.get_row_data())
    df = pd.DataFrame(data_list, columns=rs.fields)
    return df, None

def download_one(code, name, start_date, end_date, adjustflag, save_dir):
    """带超时和重试的下载函数，成功返回 DataFrame，否则返回 None"""
    for attempt in range(MAX_RETRIES):
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(_download_core, code, start_date, end_date, adjustflag)
            try:
                df, error_msg = future.result(timeout=QUERY_TIMEOUT)
                if error_msg:
                    print(f"  {code} 查询失败 (attempt {attempt+1}): {error_msg}")
                    time.sleep(2)
                    continue
                if df is None or df.empty:
                    print(f"  {code} {name} 无数据")
                    return None
                csv_path = os.path.join(save_dir, f"{code}.csv")
                df.to_csv(csv_path, index=False, encoding='utf-8-sig')
                print(f"  {code} {name} 下载成功，K线数: {len(df)}")
                return df
            except TimeoutError:
                print(f"  {code} 查询超时 (attempt {attempt+1})，{QUERY_TIMEOUT}秒未响应")
                time.sleep(2)
            except Exception as e:
                print(f"  {code} 下载异常 (attempt {attempt+1}): {e}")
                time.sleep(2)
    print(f"  {code} 重试{MAX_RETRIES}次后仍失败，跳过。")
    return None

def scan_downloaded_codes():
    """扫描 qfq 和 bfq 目录，返回所有已下载 CSV 文件的代码集合"""
    codes = set()
    for directory in [QFQ_DIR, BFQ_DIR]:
        if os.path.exists(directory):
            for filename in os.listdir(directory):
                if filename.endswith('.csv'):
                    code = filename[:-4]  # 去掉 .csv 后缀
                    codes.add(code)
    return codes

def load_existing_progress():
    """加载现有进度：以实际 CSV 文件为准，同时读取旧 JSON 以备合并"""
    # 1. 扫描实际已下载的代码
    scanned_codes = scan_downloaded_codes()
    print(f"扫描到已下载的 CSV 文件: {len(scanned_codes)} 个")

    # 2. 读取 JSON（若存在）
    old_json = None
    if os.path.exists(JSON_FILE):
        try:
            with open(JSON_FILE, "r", encoding="utf-8") as f:
                old_json = json.load(f)
            json_stocks = len(old_json.get("stocks", []))
            json_indices = len(old_json.get("indices", []))
            print(f"JSON 中记录: 股票 {json_stocks} 只，指数 {json_indices} 只")
        except Exception as e:
            print(f"读取 JSON 失败: {e}")

    return scanned_codes, old_json

def save_json(last_trade_date, new_stocks_info, new_indices_info, old_json=None, existing_downloaded_codes=None):
    """保存进度，清除 JSON 中实际文件不存在的记录，确保一致性"""
    if existing_downloaded_codes is None:
        existing_downloaded_codes = set()

    # 从旧 JSON 中保留仍然存在 CSV 文件的条目
    stock_dict = {}
    index_dict = {}
    if old_json:
        for s in old_json.get("stocks", []):
            if s["code"] in existing_downloaded_codes:
                stock_dict[s["code"]] = s
        for i in old_json.get("indices", []):
            if i["code"] in existing_downloaded_codes:
                index_dict[i["code"]] = i

    # 合并本次新下载的数据
    for s in new_stocks_info:
        stock_dict[s["code"]] = s
    for i in new_indices_info:
        index_dict[i["code"]] = i

    json_output = {
        "download_date": datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        "last_trade_date": last_trade_date,
        "total_stocks": len(stock_dict),
        "total_indices": len(index_dict),
        "stocks": list(stock_dict.values()),
        "indices": list(index_dict.values())
    }
    with open(JSON_FILE, "w", encoding="utf-8") as f:
        json.dump(json_output, f, ensure_ascii=False, indent=2)
    print(f"JSON 已更新: 股票 {len(stock_dict)} 只, 指数 {len(index_dict)} 只")

def main():
    # 1. 以实际 CSV 文件为基准，加载进度
    downloaded_codes, old_json = load_existing_progress()

    # 2. 登录
    print("\n正在登录...")
    lg = bs.login()
    if lg.error_code != '0':
        print(f"登录失败: {lg.error_msg}")
        return
    print("登录成功")

    new_stocks_info = []
    new_indices_info = []
    last_trade_date = datetime.now().strftime('%Y-%m-%d')

    try:
        # 3. 获取全部证券列表
        print("\n正在获取全部证券列表...")
        stock_rs = bs.query_stock_basic()
        if stock_rs.error_code != '0':
            print(f"获取证券列表失败: {stock_rs.error_msg}")
            return

        data_list = []
        while (stock_rs.error_code == '0') & stock_rs.next():
            data_list.append(stock_rs.get_row_data())
        df_all = pd.DataFrame(data_list, columns=stock_rs.fields)
        print(f"共获取 {len(df_all)} 条记录")

        stocks_df = df_all[(df_all['type'] == '1') & (df_all['status'] == '1')]
        indices_df = df_all[df_all['type'] == '2']
        print(f"全部股票: {len(stocks_df)}， 全部指数: {len(indices_df)}")

        # 过滤掉已下载的代码（无论类型，只要 CSV 存在就跳过）
        stocks_to_download = stocks_df[~stocks_df['code'].isin(downloaded_codes)]
        indices_to_download = indices_df[~indices_df['code'].isin(downloaded_codes)]
        total_tasks = len(stocks_to_download) + len(indices_to_download)
        print(f"待下载股票: {len(stocks_to_download)}， 待下载指数: {len(indices_to_download)}")

        if total_tasks == 0:
            print("所有数据已是最新，无需下载。")
            return

        # 4. 获取最新交易日
        print("\n正在获取最新交易日...")
        trade_rs = bs.query_trade_dates(start_date="2020-01-01", end_date=datetime.now().strftime('%Y-%m-%d'))
        if trade_rs.error_code != '0':
            print(f"获取交易日失败: {trade_rs.error_msg}")
            return

        trade_dates = []
        while (trade_rs.error_code == '0') & trade_rs.next():
            trade_dates.append(trade_rs.get_row_data())
        df_trade = pd.DataFrame(trade_dates, columns=trade_rs.fields)
        df_trade = df_trade[df_trade['is_trading_day'] == '1']
        last_trade_date = df_trade['calendar_date'].max()
        print(f"最新交易日: {last_trade_date}")

        # 5. 开始下载
        counter = 0
        print("\n===== 开始下载数据 =====")

        # 下载股票
        for _, row in stocks_to_download.iterrows():
            code = row['code']
            name = row['code_name']
            ipo_date = row['ipoDate']
            counter += 1
            print(f"\n[{counter}/{total_tasks}] 股票 {code} {name}")

            # 不复权
            df_bfq = download_one(code, name, ipo_date, last_trade_date, '3', BFQ_DIR)
            time.sleep(DELAY)

            # 前复权（仅股票）
            df_qfq = download_one(code, name, ipo_date, last_trade_date, '2', QFQ_DIR)
            time.sleep(DELAY)

            # 提取信息
            df_info = df_bfq if df_bfq is not None else df_qfq
            if df_info is not None and not df_info.empty:
                first_date = df_info['date'].iloc[0]
                last_date = df_info['date'].iloc[-1]
                kline_count = len(df_info)
            else:
                first_date = None
                last_date = None
                kline_count = 0

            new_stocks_info.append({
                "code": code,
                "name": name,
                "pinyin_abbr": get_pinyin_abbr(name),
                "first_trade_date": first_date,
                "last_trade_date": last_date,
                "kline_count": kline_count,
                "has_qfq": df_qfq is not None
            })

        # 下载指数
        for _, row in indices_to_download.iterrows():
            code = row['code']
            name = row['code_name']
            ipo_date = row['ipoDate']
            counter += 1
            print(f"\n[{counter}/{total_tasks}] 指数 {code} {name}")

            df_bfq = download_one(code, name, ipo_date, last_trade_date, '3', BFQ_DIR)
            time.sleep(DELAY)

            if df_bfq is not None and not df_bfq.empty:
                first_date = df_bfq['date'].iloc[0]
                last_date = df_bfq['date'].iloc[-1]
                kline_count = len(df_bfq)
            else:
                first_date = None
                last_date = None
                kline_count = 0

            new_indices_info.append({
                "code": code,
                "name": name,
                "first_trade_date": first_date,
                "last_trade_date": last_date,
                "kline_count": kline_count
            })

        print(f"\n本次新增股票: {len(new_stocks_info)} 只, 指数: {len(new_indices_info)} 只")

    except KeyboardInterrupt:
        print("\n用户中断，正在保存当前进度...")
    except Exception as e:
        print(f"下载过程中发生异常: {e}")
    finally:
        # 再次扫描所有已下载的文件，作为最终基准
        final_downloaded_codes = scan_downloaded_codes()
        if 'last_trade_date' not in locals() or last_trade_date is None:
            last_trade_date = datetime.now().strftime('%Y-%m-%d')
        save_json(last_trade_date, new_stocks_info, new_indices_info, old_json, final_downloaded_codes)
        bs.logout()
        print("已登出")

if __name__ == "__main__":
    main()