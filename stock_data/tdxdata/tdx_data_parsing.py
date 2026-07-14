import os
import struct
import json
import pandas as pd
from datetime import datetime, timedelta
from pypinyin import lazy_pinyin

# ================== 1. 解析通达信日线 .day 文件 ==================
def parse_tdx_day_file_all(file_path):
    records = []
    try:
        with open(file_path, 'rb') as f:
            while True:
                buf = f.read(32)
                if len(buf) < 32:
                    break
                unpacked = struct.unpack('IIIIIIII', buf)
                date_int = unpacked[0]
                if date_int == 0 or len(str(date_int)) != 8:
                    continue
                date = datetime.strptime(str(date_int), '%Y%m%d')
                records.append({
                    'date': date,
                    'open': unpacked[1] / 100.0,
                    'high': unpacked[2] / 100.0,
                    'low': unpacked[3] / 100.0,
                    'close': unpacked[4] / 100.0,
                    'amount': unpacked[5],
                    'volume': unpacked[6]
                })
    except Exception as e:
        print(f"读取文件 {file_path} 出错: {e}")
        return pd.DataFrame()
    if not records:
        return pd.DataFrame()
    df = pd.DataFrame(records)
    df.set_index('date', inplace=True)
    return df

def find_day_files(data_root, market):
    base_dir = os.path.join(data_root, market)
    lday_dir = os.path.join(base_dir, 'lday')
    search_dir = lday_dir if os.path.exists(lday_dir) else base_dir
    if not os.path.exists(search_dir):
        return []
    files = [f for f in os.listdir(search_dir) if f.endswith('.day')]
    files.sort()
    return [os.path.join(search_dir, f) for f in files]

# ================== 2. baostock 获取名称映射（带缓存） ==================
def get_latest_trade_date_from_baostock():
    """获取最近一个交易日，用于判断缓存是否过期"""
    import baostock as bs
    bs.login()
    # 查询最近30天内的交易日
    end = datetime.now().strftime('%Y-%m-%d')
    start = (datetime.now() - timedelta(days=30)).strftime('%Y-%m-%d')
    rs = bs.query_trade_dates(start_date=start, end_date=end)
    trade_dates = []
    while rs.next():
        row = rs.get_row_data()
        if row[1] == '1':          # 1表示交易日
            trade_dates.append(row[0])
    bs.logout()
    if trade_dates:
        return trade_dates[-1]
    else:
        return datetime.now().strftime('%Y-%m-%d')  # 回退到今天

def fetch_name_map_from_baostock():
    """直接调用baostock获取股票+指数名称映射（不缓存）"""
    import baostock as bs
    name_map = {}
    bs.login()
    # 股票基本资料
    rs = bs.query_stock_basic()
    while rs.next():
        row = rs.get_row_data()
        code_bs = row[0]        # sh.600000
        name = row[1]
        if '.' in code_bs:
            prefix, num = code_bs.split('.')
            num = num.zfill(6)
            tdx_code = f"{prefix}{num}"
            name_map[tdx_code] = name
    # 补充指数
    rs_idx = bs.query_all_stock(day=datetime.now().strftime('%Y-%m-%d'))
    if rs_idx.error_code == '0':
        while rs_idx.next():
            row = rs_idx.get_row_data()
            code_bs = row[0]
            name = row[1]
            typ = row[2]
            if typ == '2' and '.' in code_bs:   # 指数
                prefix, num = code_bs.split('.')
                num = num.zfill(6)
                tdx_code = f"{prefix}{num}"
                if tdx_code not in name_map:
                    name_map[tdx_code] = name
    bs.logout()
    return name_map

def get_stock_name_map(cache_file='stock_name_cache.json'):
    """
    智能获取名称映射：
    - 有缓存且缓存日期 == 最新交易日 → 直接加载
    - 否则从 baostock 重新获取，并更新缓存
    """
    latest_date = get_latest_trade_date_from_baostock()
    print(f"最新交易日: {latest_date}")

    if os.path.exists(cache_file):
        with open(cache_file, 'r', encoding='utf-8') as f:
            cache = json.load(f)
        if cache.get('update_date') == latest_date:
            print("使用缓存名称映射（已是最新）")
            return cache['name_map']
        else:
            print("缓存过期，重新获取...")
    else:
        print("无缓存，重新获取...")

    # 重新获取
    name_map = fetch_name_map_from_baostock()
    cache_data = {
        'update_date': latest_date,
        'name_map': name_map
    }
    with open(cache_file, 'w', encoding='utf-8') as f:
        json.dump(cache_data, f, ensure_ascii=False, indent=2)
    print(f"已缓存 {len(name_map)} 条名称映射，日期 {latest_date}")
    return name_map

# ================== 3. 拼音缩写辅助 ==================
def get_pinyin_abbr(chinese_name):
    if not chinese_name:
        return ''
    return ''.join([lazy_pinyin(char)[0][0].upper() for char in chinese_name if lazy_pinyin(char)[0]])

# ================== 4. 批量转换 + 统计 ==================
def batch_convert_all(tdx_data_root, output_root, name_map):
    stats = {
        'total_stocks': 0,
        'reuse_type': '不复权',
        'stocks_info': []
    }

    for market in ['sh', 'sz']:
        print(f"\n处理市场: {market}")
        day_files = find_day_files(tdx_data_root, market)
        if not day_files:
            print(f"{market} 无 .day 文件")
            continue
        print(f"找到 {len(day_files)} 个文件，开始全部转换...")
        out_dir = os.path.join(output_root, market)
        os.makedirs(out_dir, exist_ok=True)

        for file_path in day_files:   # 全部转换
            code = os.path.basename(file_path).replace('.day', '')
            df = parse_tdx_day_file_all(file_path)
            if df.empty:
                print(f"  {code} 无数据，跳过")
                continue

            stock_name = name_map.get(code, '未知')
            pinyin_abbr = get_pinyin_abbr(stock_name)

            earliest = df.index.min().strftime('%Y-%m-%d')
            latest = df.index.max().strftime('%Y-%m-%d')
            count = len(df)

            stats['total_stocks'] += 1
            stats['stocks_info'].append({
                'code': code,
                'name': stock_name,
                'pinyin_abbr': pinyin_abbr,
                'earliest_date': earliest,
                'latest_date': latest,
                'bar_count': count
            })

            df['name'] = stock_name
            csv_path = os.path.join(out_dir, f"{code}.csv")
            df.to_csv(csv_path, encoding='utf-8-sig')
            print(f"  已保存 {code} - {stock_name} ({count} 条)")

    # 保存统计 JSON
    stats_file = os.path.join(output_root, 'data_statistics.json')
    with open(stats_file, 'w', encoding='utf-8') as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)
    print(f"\n统计信息已保存至: {stats_file}")
    return stats

def print_statistics(stats):
    print("\n" + "=" * 90)
    print(f"总股票/指数数量: {stats['total_stocks']}   复权类型: {stats['reuse_type']}")
    print("-" * 90)
    print(f"{'代码':<12} {'名称':<12} {'拼音缩写':<10} {'最早日期':<12} {'最新日期':<12} {'K线数量':<8}")
    print("-" * 90)
    for info in stats['stocks_info']:
        print(f"{info['code']:<12} {info['name']:<12} {info['pinyin_abbr']:<10} "
              f"{info['earliest_date']:<12} {info['latest_date']:<12} {info['bar_count']:<8}")
    print("=" * 90)

# ================== 5. 主程序 ==================
if __name__ == '__main__':
    TDX_DATA_ROOT = r'.\hsjday'                     # 修改为你的 .day 根目录
    OUTPUT_DIR = os.path.join(os.getcwd(), 'csv_output')

    # 获取名称映射（自动缓存）
    name_map = get_stock_name_map(cache_file='stock_name_cache.json')

    # 转换全部股票
    stats = batch_convert_all(TDX_DATA_ROOT, OUTPUT_DIR, name_map)

    # 打印统计
    print_statistics(stats)