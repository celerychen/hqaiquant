#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
小规模验证：TDX 解析 + 复权计算 vs baostock 基准
只验证 6 只已有 baostock QFQ 数据的票
"""

import os, sys, struct, time
import pandas as pd
import numpy as np
from datetime import datetime

TDX_ROOT  = os.path.join(os.path.dirname(__file__), 'hsjday2026522')
BS_QFQ   = os.path.join(os.path.dirname(__file__), '..', 'bs_data_test', 'qfq')
BS_BFQ   = os.path.join(os.path.dirname(__file__), '..', 'bs_data_test', 'bfq')

# 只验证这 6 只（都有 baostock QFQ 数据）
VERIFY = ['sh600000', 'sh600004', 'sh600006', 'sh600007', 'sh600008', 'sh600009']

import baostock as bs

# ── 1. 解析 TDX ─────────────────────────────────────────────────
def parse_tdx(tdx_code):
    mkt = tdx_code[:2]
    fpath = os.path.join(TDX_ROOT, mkt, 'lday', tdx_code + '.day')
    if not os.path.exists(fpath):
        return None
    recs = []
    with open(fpath, 'rb') as f:
        while True:
            buf = f.read(32)
            if len(buf) < 32:
                break
            u = struct.unpack('IIIIIIII', buf)
            di = u[0]
            if di == 0 or len(str(di)) != 8:
                continue
            dt = datetime.strptime(str(di), '%Y%m%d')
            recs.append({'date': dt,
                         'open': u[1]/100.0, 'high': u[2]/100.0,
                         'low': u[3]/100.0, 'close': u[4]/100.0,
                         'amount': u[5], 'volume': u[6]})
    if not recs:
        return None
    return pd.DataFrame(recs).set_index('date').sort_index()


# ── 2. 计算 QFQ/HFQ ───────────────────────────────────────────
def calc_qfq(bfq_df, factor_df):
    f_dates = factor_df['date'].values
    f_fore  = factor_df['fore'].values
    f_back  = factor_df['back'].values
    bfq_d   = bfq_df.index.values
    idx = np.clip(np.searchsorted(f_dates, bfq_d, side='right') - 1,
                   0, len(f_dates) - 1)
    qfq = bfq_df.copy()
    hfq = bfq_df.copy()
    for c in ('open', 'high', 'low', 'close'):
        qfq[c] = (bfq_df[c].values * f_fore[idx]).round(4)
        hfq[c] = (bfq_df[c].values * f_back[idx]).round(4)
    return qfq, hfq


# ── 3. 验证 ─────────────────────────────────────────────────────
def verify(tdx_df, ref_path, label, n=10):
    if not os.path.exists(ref_path):
        return 'N/A', 0, '无参考文件'
    ref = pd.read_csv(ref_path, encoding='utf-8-sig')
    ref['date'] = pd.to_datetime(ref['date']).set_index('date')
    common = tdx_df.index.intersection(ref.index)
    if len(common) == 0:
        return 'N/A', 0, '无共同日期'
    idx = np.linspace(0, len(common)-1, min(n, len(common)), dtype=int)
    diffs = [abs(float(tdx_df.loc[common[i], 'close']) -
                 float(ref.loc[common[i], 'close']))
             for i in idx]
    mx = max(diffs)
    ok = '✅' if mx < 0.02 else '❌'
    return ok, len(common), f'max_diff={mx:.6f}'


# ── 主流程 ───────────────────────────────────────────────────────
def main():
    print('=' * 70)
    print('TDX 解析 + 复权计算 验证（6 只票）')
    print('=' * 70)

    bs.login()

    # 获取名称
    names = {}
    for code in VERIFY:
        rs = bs.query_stock_basic(code=code[:2] + '.' + code[2:])
        if rs.error_code == '0':
            while rs.next():
                names[code] = rs.get_row_data()[1]
    print(f'名称获取完成: {len(names)} 只\n')

    bfq_pass = bfq_total = 0
    qfq_pass = qfq_total = 0
    rows = []

    for tdx_code in VERIFY:
        bs_code = tdx_code[:2] + '.' + tdx_code[2:]
        name = names.get(tdx_code, '?')
        print(f'── {tdx_code}  {name}')

        # 解析
        tdx_df = parse_tdx(tdx_code)
        if tdx_df is None:
            print('  TDX 解析失败，跳过')
            continue
        print(f'  TDX: {len(tdx_df)} 条  '
              f'{tdx_df.index.min().strftime("%Y-%m-%d")} ~ '
              f'{tdx_df.index.max().strftime("%Y-%m-%d")}')

        # 复权因子
        last_dt = tdx_df.index.max().strftime('%Y-%m-%d')
        rs = bs.query_adjust_factor(code=bs_code,
                                    start_date='1990-01-01',
                                    end_date=last_dt)
        factors = []
        if rs.error_code == '0':
            while rs.next():
                r = rs.get_row_data()
                factors.append({'date': pd.to_datetime(r[1]),
                               'fore': float(r[2]),
                               'back': float(r[3])})
        print(f'  复权因子: {len(factors)} 条')

        # 计算 QFQ/HFQ
        if factors:
            fdf = pd.DataFrame(factors).sort_values('date')
            qfq_df, hfq_df = calc_qfq(tdx_df, fdf)
        else:
            qfq_df = tdx_df.copy()
            hfq_df = tdx_df.copy()

        # 验证 BFQ
        ok, n, msg = verify(tdx_df,
                              os.path.join(BS_BFQ, bs_code + '.csv'),
                              'BFQ')
        bfq_total += 1
        if ok == '✅':
            bfq_pass += 1
        print(f'  BFQ 验证: {ok}  ({msg}, 共同日期:{n})')

        # 验证 QFQ
        if factors:
            ok2, n2, msg2 = verify(qfq_df,
                                     os.path.join(BS_QFQ, bs_code + '.csv'),
                                     'QFQ')
            qfq_total += 1
            if ok2 == '✅':
                qfq_pass += 1
            print(f'  QFQ 验证: {ok2}  ({msg2}, 共同日期:{n2})')
        else:
            print('  QFQ 验证: 无复权因子，跳过')

        rows.append({'code': tdx_code, 'name': name,
                     'bars': len(tdx_df), 'factors': len(factors)})
        time.sleep(0.2)

    bs.logout()

    # 汇总
    print('\n' + '=' * 70)
    print('验证汇总')
    for r in rows:
        print(f'  {r["code"]}  {r["name"]:8s}  K线:{r["bars"]}  因子:{r["factors"]}')
    print(f'  BFQ: {bfq_pass}/{bfq_total} 通过')
    print(f'  QFQ: {qfq_pass}/{qfq_total} 通过')
    if bfq_pass == bfq_total and qfq_pass == qfq_total and bfq_total > 0:
        print('\n✅ 验证全部通过！可以执行全量生成。')
    else:
        print('\n❌ 验证未全部通过，请检查。')
    print('=' * 70)


if __name__ == '__main__':
    main()
