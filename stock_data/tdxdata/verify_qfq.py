#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
对比 TDX 生成的前复权数据 vs baostock 前复权数据
"""
import os
import pandas as pd
import numpy as np

BS_DIR  = '/Users/celerychen2024/hqaiquant/stock_data/bs_data_test/qfq'
TDX_DIR = '/Users/celerychen2024/hqaiquant/stock_data/tdxdata/tdx_output/qfq'

# 找交集
bs_files = {f.replace('sh.', 'sh').replace('sz.', 'sz').replace('.csv', '')
            for f in os.listdir(BS_DIR) if f.endswith('.csv')}

results = []
BS_COLS = ['date', 'open', 'high', 'low', 'close']
TDX_COLS = ['date', 'open', 'high', 'low', 'close']

for code in sorted(bs_files):
    mkt = code[:2]
    bs_path  = os.path.join(BS_DIR,  f'{code}.csv'.replace(mkt, mkt+'.'))
    tdx_path = os.path.join(TDX_DIR, mkt, code + '.csv')

    if not os.path.exists(tdx_path):
        results.append((code, 'MISSING_TDX', np.nan, 0))
        continue

    try:
        bs_df  = pd.read_csv(bs_path,  usecols=BS_COLS, encoding='utf-8-sig')
        tdx_df = pd.read_csv(tdx_path, usecols=TDX_COLS, encoding='utf-8-sig')
    except Exception as e:
        results.append((code, f'READ_ERROR:{e}', np.nan, 0))
        continue

    # 对齐日期
    bs_df['date']  = pd.to_datetime(bs_df['date'])
    tdx_df['date'] = pd.to_datetime(tdx_df['date'])
    bs_df.set_index('date', inplace=True)
    tdx_df.set_index('date', inplace=True)

    common_dates = bs_df.index.intersection(tdx_df.index)
    if len(common_dates) == 0:
        results.append((code, 'NO_COMMON_DATES', np.nan, 0))
        continue

    bs_common  = bs_df.loc[common_dates]
    tdx_common = tdx_df.loc[common_dates]

    # 计算最大差异
    max_diff = 0.0
    max_diff_pct = 0.0
    bad_days = 0
    for col in ('open', 'high', 'low', 'close'):
        diff = np.abs(bs_common[col].values - tdx_common[col].values)
        max_diff = max(max_diff, diff.max())
        # 百分比差异（以 bs 为基准）
        pct = np.abs(bs_common[col].values - tdx_common[col].values) / (bs_common[col].values + 1e-8) * 100
        max_diff_pct = max(max_diff_pct, pct.max())
        bad_days += (diff > 0.001).sum()

    results.append((code, 'OK', max_diff, max_diff_pct, len(common_dates), bad_days))

# 汇总
print('=' * 70)
print(f'对比报告: TDX QFQ vs baostock QFQ')
print('=' * 70)
print(f'共对比: {len(results)} 只股票')
print()

ok    = [r for r in results if r[1] == 'OK']
error = [r for r in results if r[1] != 'OK']

print(f'✅ 正常: {len(ok)} 只')
print(f'❌ 异常: {len(error)} 只')
print()

if ok:
    max_diffs = [r[2] for r in ok]
    max_pcts  = [r[3] for r in ok]
    print(f'最大价差（绝对值）: {max(max_diffs):.6f}')
    print(f'最大价差（百分比）: {max(max_pcts):.4f}%')
    print(f'平均最大价差:      {np.mean(max_diffs):.6f}')
    print()

    # 找出差异最大的 10 只
    ok_sorted = sorted(ok, key=lambda x: -x[3])
    print('价差百分比最大的 10 只:')
    for r in ok_sorted[:10]:
        print(f"  {r[0]}: max_diff={r[2]:.6f} ({r[3]:.4f}%), 共同日期={r[4]}天, 差异天数={r[5]}")
    print()

if error:
    print('异常股票:')
    for r in error[:20]:
        print(f"  {r[0]}: {r[1]}")

# 保存详细报告
report = {
    'total': len(results),
    'ok': len(ok),
    'error': len(error),
    'max_abs_diff': max([r[2] for r in ok]) if ok else None,
    'max_pct_diff': max([r[3] for r in ok]) if ok else None,
    'details': [{'code': r[0], 'status': r[1],
                 'max_diff': r[2] if len(r) > 2 else None,
                 'max_pct':  r[3] if len(r) > 3 else None} for r in results]
}

import json
with open('/Users/celerychen2024/hqaiquant/stock_data/tdxdata/tdx_output/verify_bs_tdx_qfq.json', 'w', encoding='utf-8') as f:
    json.dump(report, f, ensure_ascii=False, indent=2)

print(f'\n详细报告已保存: tdx_output/verify_bs_tdx_qfq.json')
