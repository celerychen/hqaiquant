#!/usr/bin/env python3
"""
小规模测试：验证 TDX 解析 + 复权计算 + 与 baostock 交叉验证
测试 sh600xxx A股（这些一定有复权因子）
"""

import os, sys, struct, json, time
import pandas as pd
import numpy as np
from datetime import datetime

TDX_DATA_ROOT = os.path.join(os.path.dirname(__file__), 'hsjday2026522')
BS_QFQ_DIR = os.path.join(os.path.dirname(__file__), '..', 'bs_data_test', 'qfq')
BS_BFQ_DIR = os.path.join(os.path.dirname(__file__), '..', 'bs_data_test', 'bfq')
TEST_COUNT = 10

import baostock as bs

def parse_tdx_day_file(file_path):
    records = []
    with open(file_path, 'rb') as f:
        while True:
            buf = f.read(32)
            if len(buf) < 32:
                break
            unpacked = struct.unpack('IIIIIIII', buf)
            date_int = unpacked[0]
            if date_int == 0 or len(str(date_int)) != 8:
                continue
            dt = datetime.strptime(str(date_int), '%Y%m%d')
            records.append({
                'date': dt, 'open': unpacked[1] / 100.0,
                'high': unpacked[2] / 100.0, 'low': unpacked[3] / 100.0,
                'close': unpacked[4] / 100.0,
                'amount': unpacked[5], 'volume': unpacked[6]
            })
    df = pd.DataFrame(records)
    if df.empty:
        return df
    df.set_index('date', inplace=True)
    df.sort_index(inplace=True)
    return df

def test():
    # 找 sh600xxx 股票（A股主板）
    sh_dir = os.path.join(TDX_DATA_ROOT, 'sh', 'lday')
    day_files = sorted([f for f in os.listdir(sh_dir) if f.startswith('sh600') and f.endswith('.day')])
    test_files = day_files[:TEST_COUNT]
    
    # 再加一只 sz 的票
    sz_dir = os.path.join(TDX_DATA_ROOT, 'sz', 'lday')
    sz_stocks = sorted([f for f in os.listdir(sz_dir) if f.startswith('sz000') and f.endswith('.day')])
    if sz_stocks:
        test_sz = sz_stocks[0]
        test_files.append(('sz', test_sz))
    
    print(f"测试股票数: {len(test_files)}")
    print("=" * 90)
    
    bs.login()
    
    results = []
    bfq_pass = bfq_total = 0
    qfq_pass = qfq_total = 0
    
    for item in test_files:
        if isinstance(item, tuple):
            market, fname = item
            file_path = os.path.join(TDX_DATA_ROOT, market, 'lday', fname)
        else:
            fname = item
            market = 'sh'
            file_path = os.path.join(sh_dir, fname)
        
        tdx_code = fname.replace('.day', '')
        bs_code = f"{tdx_code[:2]}.{tdx_code[2:]}"
        
        print(f"\n{'='*60}")
        print(f"测试: {tdx_code} → {bs_code}")
        
        # 1. 解析 TDX
        tdx_df = parse_tdx_day_file(file_path)
        if tdx_df.empty:
            print("  无数据，跳过")
            continue
        print(f"  TDX BFQ: {len(tdx_df)} 条, "
              f"{tdx_df.index.min().strftime('%Y-%m-%d')} ~ {tdx_df.index.max().strftime('%Y-%m-%d')}")
        
        # 2. 名称
        rs_name = bs.query_stock_basic(code=bs_code)
        stock_name = '未知'
        if rs_name.error_code == '0':
            while rs_name.next():
                stock_name = rs_name.get_row_data()[1]
        print(f"  名称: {stock_name}")
        
        # 3. 复权因子
        last_date = tdx_df.index.max().strftime('%Y-%m-%d')
        rs_factor = bs.query_adjust_factor(code=bs_code, start_date='1990-01-01', end_date=last_date)
        factors = []
        if rs_factor.error_code == '0':
            while rs_factor.next():
                row = rs_factor.get_row_data()
                factors.append({'date': row[1], 'fore': float(row[2]), 'back': float(row[3])})
        print(f"  复权因子: {len(factors)} 条")
        
        if factors:
            factor_df = pd.DataFrame(factors)
            factor_df['date'] = pd.to_datetime(factor_df['date'])
            factor_df.sort_values('date', inplace=True)
            
            f_dates = factor_df['date'].values
            f_fore = factor_df['fore'].values
            f_back = factor_df['back'].values
            latest_back = f_back[-1]
            
            bfq_dates = tdx_df.index.values
            indices = np.searchsorted(f_dates, bfq_dates, side='right') - 1
            indices = np.clip(indices, 0, len(f_dates) - 1)
            
            qfq_df = tdx_df.copy()
            for col in ['open', 'high', 'low', 'close']:
                qfq_df[col] = tdx_df[col].values * f_fore[indices]
            
            hfq_df = tdx_df.copy()
            for col in ['open', 'high', 'low', 'close']:
                hfq_df[col] = tdx_df[col].values * f_back[indices] / latest_back
            
            print(f"  QFQ close: {qfq_df['close'].min():.4f} ~ {qfq_df['close'].max():.4f}")
            print(f"  HFQ close: {hfq_df['close'].min():.4f} ~ {hfq_df['close'].max():.4f}")
        else:
            qfq_df = tdx_df.copy()
            hfq_df = tdx_df.copy()
        
        # 4. 验证 BFQ
        bs_bfq_path = os.path.join(BS_BFQ_DIR, f'{bs_code}.csv')
        if os.path.exists(bs_bfq_path):
            bs_bfq = pd.read_csv(bs_bfq_path, encoding='utf-8-sig')
            bs_bfq['date'] = pd.to_datetime(bs_bfq['date'])
            bs_bfq.set_index('date', inplace=True)
            common = tdx_df.index.intersection(bs_bfq.index)
            if len(common) > 0:
                n_sample = min(10, len(common))
                samples = np.linspace(0, len(common)-1, n_sample, dtype=int)
                diffs = [abs(tdx_df.loc[common[i], 'close'] - float(bs_bfq.loc[common[i], 'close']))
                         for i in samples]
                max_diff = max(diffs)
                ok = 'PASS' if max_diff < 0.01 else 'FAIL'
                bfq_total += 1
                if ok == 'PASS':
                    bfq_pass += 1
                print(f"  BFQ 验证: {ok} (max_diff={max_diff:.6f})")
            else:
                print(f"  BFQ 验证: 无共同日期")
        else:
            print(f"  BFQ 验证: 无 baostock 数据")
        
        # 5. 验证 QFQ
        bs_qfq_path = os.path.join(BS_QFQ_DIR, f'{bs_code}.csv')
        if os.path.exists(bs_qfq_path) and factors:
            bs_qfq = pd.read_csv(bs_qfq_path, encoding='utf-8-sig')
            bs_qfq['date'] = pd.to_datetime(bs_qfq['date'])
            bs_qfq.set_index('date', inplace=True)
            common = qfq_df.index.intersection(bs_qfq.index)
            if len(common) > 0:
                n_sample = min(10, len(common))
                samples = np.linspace(0, len(common)-1, n_sample, dtype=int)
                diffs = [abs(qfq_df.loc[common[i], 'close'] - float(bs_qfq.loc[common[i], 'close']))
                         for i in samples]
                max_diff = max(diffs)
                ok = 'PASS' if max_diff < 0.01 else 'FAIL'
                qfq_total += 1
                if ok == 'PASS':
                    qfq_pass += 1
                print(f"  QFQ 验证: {ok} (max_diff={max_diff:.6f})")
            else:
                print(f"  QFQ 验证: 无共同日期")
        elif not factors:
            print(f"  QFQ 验证: 无复权因子")
        else:
            print(f"  QFQ 验证: 无 baostock QFQ 数据")
        
        results.append({
            'code': tdx_code, 'name': stock_name, 'bars': len(tdx_df),
            'factors': len(factors)
        })
        
        time.sleep(0.3)
    
    bs.logout()
    
    # 汇总
    print("\n" + "=" * 90)
    print(f"{'代码':<14} {'名称':<12} {'K线':<8} {'因子':<6}")
    print("-" * 90)
    for r in results:
        print(f"{r['code']:<14} {r['name']:<12} {r['bars']:<8} {r['factors']:<6}")
    
    print(f"\n╔═══════════════════════════════════════════╗")
    print(f"║  BFQ 验证: {bfq_pass}/{bfq_total} 通过" + " " * (20 - len(f'{bfq_pass}/{bfq_total} 通过')) + "║")
    print(f"║  QFQ 验证: {qfq_pass}/{qfq_total} 通过" + " " * (20 - len(f'{qfq_pass}/{qfq_total} 通过')) + "║")
    print(f"╚═══════════════════════════════════════════╝")
    
    return results

if __name__ == '__main__':
    test()
