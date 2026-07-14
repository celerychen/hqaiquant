#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
通达信离线数据 → 复权K线数据集（QFQ/BFQ/HFQ）+ 增量更新

功能：
  1. 解析通达信 .day 文件（numpy 批量加速）
  2. 通过 baostock 建立股票代码→中文名称映射
  3. 下载复权因子 → 计算前复权(QFQ) / 后复权(HFQ)，可选存 BFQ
  4. 验证：与 baostock 已有 QFQ 数据对比（开发模式）
  5. stock_info.json 记录进度，支持增量更新（跳过已处理且未过期的票）
  6. 以通达信数据的最后交易日为准，对齐复权因子

用法：
  conda activate hqaiquant

  # 默认：存 QFQ（前复权）+ BFQ（不复权）
  python tdx_full_pipeline.py

  # 同时存 QFQ + BFQ + HFQ（后复权），有复权因子的股票输出 3 份
  python tdx_full_pipeline.py --save-hfq

  # 只存 QFQ（不存不复权 BFQ）
  python tdx_full_pipeline.py --no-save-bfq

  # 只存 QFQ + HFQ（不存不复权 BFQ）
  python tdx_full_pipeline.py --no-save-bfq --save-hfq

  # 验证模式：与 baostock 已有数据对比检查
  python tdx_full_pipeline.py --verify
"""

import os
import sys
import struct
import json
import time
import socket
import argparse
import pandas as pd
import numpy as np
from datetime import datetime, timedelta

# 全局 socket 超时，防止 baostock 查询挂死
socket.setdefaulttimeout(60)

try:
    from pypinyin import lazy_pinyin, Style
    PINYIN_OK = True
except ImportError:
    PINYIN_OK = False

# ========================= 配置 =========================
SCRIPT_DIR  = os.path.dirname(os.path.abspath(__file__))
TDX_ROOT    = os.path.join(SCRIPT_DIR, 'hsjday2026522')
OUT_ROOT    = os.path.join(SCRIPT_DIR, 'tdx_output')
BS_QFQ_DIR  = os.path.join(SCRIPT_DIR, '..', 'bs_data_test', 'qfq')
BS_BFQ_DIR  = os.path.join(SCRIPT_DIR, '..', 'bs_data_test', 'bfq')

INFO_FILE  = os.path.join(OUT_ROOT, 'stock_info.json')
NAME_FILE  = os.path.join(OUT_ROOT, 'stock_name_cache.json')
ADJ_DIR    = os.path.join(OUT_ROOT, 'adjust_factors')   # 复权因子缓存
RPT_FILE   = os.path.join(OUT_ROOT, 'verify_report.json')

SAVE_EVERY  = 200    # 每处理 N 只票保存一次进度
BS_INTERVAL = 0.15   # baostock 请求间隔


# ========================= 1. TDX 解析 =========================
def parse_tdx(tdx_code):
    """解析 .day 文件（numpy 批量），返回 DataFrame"""
    mkt = tdx_code[:2]
    fpath = os.path.join(TDX_ROOT, mkt, 'lday', tdx_code + '.day')
    if not os.path.exists(fpath):
        return None
    try:
        with open(fpath, 'rb') as f:
            raw = f.read()
    except Exception:
        return None
    n = len(raw) // 32
    if n == 0:
        return None
    data = np.frombuffer(raw[:n * 32], dtype=np.uint32).reshape(n, 8)
    dates = data[:, 0]
    valid = (dates >= 19900101) & (dates <= 20991231)
    if not np.any(valid):
        return None
    data = data[valid]
    df = pd.DataFrame({
        'date':   pd.to_datetime(data[:, 0].astype(str), format='%Y%m%d'),
        'open':   data[:, 1] / 100.0,
        'high':   data[:, 2] / 100.0,
        'low':    data[:, 3] / 100.0,
        'close':  data[:, 4] / 100.0,
        'amount': data[:, 5],
        'volume': data[:, 6],
    }).set_index('date').sort_index()
    return df


def scan_tdx():
    """扫描所有 .day 文件，返回 {tdx_code: file_path}"""
    fmap = {}
    for mkt in ('sh', 'sz'):
        d = os.path.join(TDX_ROOT, mkt, 'lday')
        if not os.path.isdir(d):
            d = os.path.join(TDX_ROOT, mkt)
        if not os.path.isdir(d):
            continue
        for fn in os.listdir(d):
            if fn.endswith('.day'):
                fmap[fn.replace('.day', '')] = os.path.join(d, fn)
    return fmap


# ========================= 2. 代码转换 =========================
def tdx_to_bs(code):
    return code[:2] + '.' + code[2:]


def bs_to_tdx(bs_code):
    return bs_code.replace('.', '')


# ========================= 3. 名称映射 =========================
def _get_latest_trade_date():
    import baostock as bs
    bs.login()
    end   = datetime.now().strftime('%Y-%m-%d')
    start = (datetime.now() - timedelta(days=30)).strftime('%Y-%m-%d')
    rs = bs.query_trade_dates(start_date=start, end_date=end)
    dates = []
    while rs.next():
        row = rs.get_row_data()
        if row[1] == '1':
            dates.append(row[0])
    bs.logout()
    return dates[-1] if dates else datetime.now().strftime('%Y-%m-%d')


def _fetch_names():
    """返回 (name_map, stock_code_set)"""
    import baostock as bs
    nm  = {}
    scs = set()
    bs.login()
    rs = bs.query_stock_basic()
    while rs.next():
        row = rs.get_row_data()
        bc = row[0]   # bs_code, e.g. "sh.600000"
        tdx = bs_to_tdx(bc)
        nm[tdx] = row[1]   # tdx_code -> name
        # row[4]=type(1股票/2指数), row[5]=status(1上市)
        if len(row) > 4 and row[4] == '1':
            scs.add(tdx)
    # 补充指数
    rs2 = bs.query_all_stock(day=datetime.now().strftime('%Y-%m-%d'))
    if rs2.error_code == '0':
        while rs2.next():
            row = rs2.get_row_data()
            if row[2] == '2':
                tdx = bs_to_tdx(row[0])
                nm.setdefault(tdx, row[1])
    bs.logout()
    return nm, scs


def get_name_map():
    """带缓存的名称映射"""
    latest = _get_latest_trade_date()
    if os.path.exists(NAME_FILE):
        with open(NAME_FILE, 'r', encoding='utf-8') as f:
            cache = json.load(f)
        if cache.get('update_date') == latest:
            print(f"  使用缓存名称映射（{len(cache['name_map'])} 条）")
            return cache['name_map'], set(cache.get('stock_codes', []))
    print("  正在从 baostock 获取名称映射...")
    nm, scs = _fetch_names()
    with open(NAME_FILE, 'w', encoding='utf-8') as f:
        json.dump({'update_date': latest, 'name_map': nm, 'stock_codes': list(scs)},
                  f, ensure_ascii=False, indent=2)
    print(f"  已缓存 {len(nm)} 条名称, {len(scs)} 只股票")
    return nm, scs


# ========================= 4. 复权计算 =========================
def apply_adjustment(bfq_df, factor_df):
    """
    BFQ DataFrame + 复权因子 → (qfq_df, hfq_df)
    factor_df columns: ['dividOperateDate', 'foreAdjustFactor', 'backAdjustFactor']
    """
    if factor_df is None or factor_df.empty:
        d = bfq_df.copy()
        return d, d
    f_dates = factor_df['dividOperateDate'].values
    f_fore  = factor_df['foreAdjustFactor'].values
    f_back  = factor_df['backAdjustFactor'].values
    bfq_dates = bfq_df.index.values
    idx = np.clip(np.searchsorted(f_dates, bfq_dates, side='right') - 1,
                   0, len(f_dates) - 1)
    qfq = bfq_df.copy()
    hfq = bfq_df.copy()
    for col in ('open', 'high', 'low', 'close'):
        qfq[col] = (bfq_df[col].values * f_fore[idx]).round(4)
        hfq[col] = (bfq_df[col].values * f_back[idx]).round(4)
    return qfq, hfq


def fetch_all_adjust_factors(tdx_codes, tdx_last_dates):
    """
    获取多只股票的复权因子（优先读本地缓存，增量更新）
    缓存策略：每只票存 {code}.csv + {code}.meta
      - query_end:    TDX 最后交易日（用于判断是否需要检查）
      - last_adjust:  缓存中最后一条除权日期（用于增量查询）
    增量逻辑：只查询 last_adjust 之后的新除权数据，无新数据时仅更新 meta
    返回: {tdx_code: factor_df}
    """
    import baostock as bs
    cache = {}

    def _load_cache(code, need_end):
        """尝试读缓存，返回 (df, meta_dict) 或 (None, None)"""
        fpath = os.path.join(ADJ_DIR, code + '.csv')
        mpath = os.path.join(ADJ_DIR, code + '.meta')
        if not os.path.exists(mpath):
            return None, None
        try:
            with open(mpath) as f:
                meta = json.load(f)
            if meta.get('no_factor'):
                # 检查 no_factor_since，30 天内不重新查询
                if meta.get('no_factor_since'):
                    from datetime import datetime, timedelta
                    since = datetime.strptime(meta['no_factor_since'], '%Y-%m-%d')
                    if datetime.now() - since < timedelta(days=30):
                        # 30 天内，即使 TDX 数据更新也不重新查询
                        return pd.DataFrame(columns=['dividOperateDate','foreAdjustFactor','backAdjustFactor']), meta
                # 超过 30 天或没有 no_factor_since，检查 TDX 是否更新
                if meta.get('query_end', '') >= need_end:
                    return pd.DataFrame(columns=['dividOperateDate','foreAdjustFactor','backAdjustFactor']), meta
                return None, meta   # 过期了，需要重新检查
            if meta.get('query_end', '') < need_end:
                return None, meta   # TDX 数据已更新，需要检查
            # 缓存有效
            df = pd.read_csv(fpath, parse_dates=['dividOperateDate'])
            df.sort_values('dividOperateDate', inplace=True)
            return df, meta
        except Exception:
            return None, None

    def _save_cache(code, df, query_end, meta=None):
        """写入缓存，保留 last_adjust / no_factor 字段"""
        df.to_csv(os.path.join(ADJ_DIR, code + '.csv'), index=False)
        new_meta = {'query_end': query_end}
        if not df.empty:
            # 有新数据：记录 last_adjust，不保留 no_factor 标志
            new_meta['last_adjust'] = str(df['dividOperateDate'].max().date())
        else:
            # 无新数据：保留旧 meta 中的 last_adjust 和 no_factor
            if meta and meta.get('last_adjust'):
                new_meta['last_adjust'] = meta['last_adjust']
            if meta and meta.get('no_factor'):
                new_meta['no_factor'] = True
        with open(os.path.join(ADJ_DIR, code + '.meta'), 'w') as f:
            json.dump(new_meta, f)

    def _save_cache_no_factor(code, query_end):
        """标记该股票无复权因子，记录首次发现日期"""
        from datetime import datetime
        with open(os.path.join(ADJ_DIR, code + '.meta'), 'w') as f:
            json.dump({'query_end': query_end, 'no_factor': True, 'no_factor_since': datetime.now().strftime('%Y-%m-%d')}, f)

    def _update_meta_query_end(code, query_end):
        """仅更新 meta 的 query_end（沿用旧 CSV，不重新拉取）"""
        mpath = os.path.join(ADJ_DIR, code + '.meta')
        old_meta = {}
        if os.path.exists(mpath):
            try:
                with open(mpath) as f:
                    old_meta = json.load(f)
            except Exception:
                pass
        old_meta['query_end'] = query_end
        with open(mpath, 'w') as f:
            json.dump(old_meta, f)
        # 把旧缓存加入 cache
        fpath = os.path.join(ADJ_DIR, code + '.csv')
        if os.path.exists(fpath):
            try:
                df = pd.read_csv(fpath, parse_dates=['dividOperateDate'])
                df.sort_values('dividOperateDate', inplace=True)
                cache[code] = df
            except Exception:
                pass

    # --- 第一步：读缓存，区分「缓存有效」和「需要检查」---
    valid_cache   = []   # 缓存有效，直接使用
    need_check    = []   # TDX 数据更新了，需要检查是否有新除权
    no_cache      = []   # 无缓存，首次获取

    for code in tdx_codes:
        need_end = tdx_last_dates.get(code, datetime.now().strftime('%Y-%m-%d'))
        df, meta = _load_cache(code, need_end)
        if df is not None:
            cache[code] = df
            valid_cache.append(code)
        else:
            # 有 .meta 但 TDX 更新了 → need_check；完全无缓存 → no_cache
            mpath = os.path.join(ADJ_DIR, code + '.meta')
            if os.path.exists(mpath):
                need_check.append(code)
            else:
                no_cache.append(code)

    # --- 第二步：对 need_check + no_cache 做增量获取 ---
    to_fetch = need_check + no_cache
    if to_fetch:
        bs.login()
        total = len(to_fetch)
        for i, code in enumerate(to_fetch):
            if i % 200 == 0:
                print(f"    复权因子进度: {i}/{total}")
            bs_code = tdx_to_bs(code)
            last_dt = tdx_last_dates.get(code, datetime.now().strftime('%Y-%m-%d'))

            # 读取已有缓存的 last_adjust，做增量查询
            mpath = os.path.join(ADJ_DIR, code + '.meta')
            start_date = '1990-01-01'
            if os.path.exists(mpath):
                try:
                    with open(mpath) as f:
                        meta = json.load(f)
                    if meta.get('last_adjust'):
                        # 从最后除权日期的次日开始查（避免重复）
                        last_adj = pd.to_datetime(meta['last_adjust'])
                        start_date = (last_adj + timedelta(days=1)).strftime('%Y-%m-%d')
                except Exception:
                    pass

            socket.setdefaulttimeout(10)
            try:
                rs = bs.query_adjust_factor(code=bs_code, start_date=start_date, end_date=last_dt)
                if rs.error_code == '0':
                    rows = []
                    while rs.next():
                        r = rs.get_row_data()
                        rows.append({
                            'dividOperateDate': pd.to_datetime(r[1]),
                            'foreAdjustFactor': float(r[2]),
                            'backAdjustFactor': float(r[3]),
                        })
                    if rows:
                        # 有新除权数据：合并到已有缓存
                        new_df = pd.DataFrame(rows).sort_values('dividOperateDate')
                        old_df = pd.DataFrame()
                        old_path = os.path.join(ADJ_DIR, code + '.csv')
                        if os.path.exists(old_path):
                            old_df = pd.read_csv(old_path, parse_dates=['dividOperateDate'])
                        merged = pd.concat([old_df, new_df]).drop_duplicates('dividOperateDate').sort_values('dividOperateDate')
                        cache[code] = merged
                        _save_cache(code, merged, last_dt)
                    else:
                        if start_date == '1990-01-01':
                            # 首次查询就无数据 → 标记 no_factor，cache 放空 df
                            _save_cache_no_factor(code, last_dt)
                            cache[code] = pd.DataFrame(columns=['dividOperateDate','foreAdjustFactor','backAdjustFactor'])
                        else:
                            # 增量查询无新数据 → 仅更新 query_end，cache 放旧数据
                            _update_meta_query_end(code, last_dt)
                else:
                    # API 返回错误码 → 沿用旧缓存
                    _update_meta_query_end(code, last_dt)
            except Exception:
                # 异常 → 沿用旧缓存
                _update_meta_query_end(code, last_dt)
            socket.setdefaulttimeout(60)
            time.sleep(BS_INTERVAL)
        bs.logout()

    hit = len(valid_cache)
    incr = len([c for c in (need_check + no_cache) if c in cache and not cache[c].empty])
    print(f"    复权因子: 缓存命中 {hit}, 增量更新 {incr}, 首次获取 {len(no_cache)}")
    return cache


# ========================= 5. 验证 =========================
def _sample_verify(calc_series, ref_series, common, n=10):
    """按日期对齐抽样验证，返回 (pass_count, total, max_diff)"""
    if len(common) == 0:
        return 0, 0, 0.0
    n = min(n, len(common))
    # 均匀抽样 n 个日期
    step = max(1, len(common) // n)
    sampled_dates = common[::step][:n]
    diffs = []
    for d in sampled_dates:
        try:
            v_calc = float(calc_series.loc[d])
            v_ref  = float(ref_series.loc[d])
            diffs.append(abs(v_calc - v_ref))
        except (KeyError, TypeError):
            continue
    if not diffs:
        return 0, 0, 0.0
    mc = sum(1 for d in diffs if d < 0.02)
    return mc, len(diffs), max(diffs)


def verify_bfq(tdx_df, bs_csv_path):
    if not os.path.exists(bs_csv_path):
        return 0, 0, 0.0
    ref = pd.read_csv(bs_csv_path, encoding='utf-8-sig')
    ref['date'] = pd.to_datetime(ref['date'])
    ref.set_index('date', inplace=True)
    common = tdx_df.index.intersection(ref.index)
    return _sample_verify(tdx_df['close'], ref['close'], common)


def verify_qfq(qfq_df, bs_csv_path):
    if not os.path.exists(bs_csv_path):
        return 0, 0, 0.0
    ref = pd.read_csv(bs_csv_path, encoding='utf-8-sig')
    ref['date'] = pd.to_datetime(ref['date'])
    ref.set_index('date', inplace=True)
    common = qfq_df.index.intersection(ref.index)
    return _sample_verify(qfq_df['close'], ref['close'], common)


# ========================= 6. 工具函数 =========================
def get_pinyin_abbr(name):
    if not name:
        return '????'
    if PINYIN_OK:
        try:
            return ''.join(lazy_pinyin(ch, style=Style.FIRST_LETTER)[0].upper()
                           for ch in name)
        except Exception:
            pass
    return name[:4].upper()


def is_stock(tdx_code, stock_codes, name_map):
    """
    判断是否是股票（非指数/非ETF/非债券）
    优先按代码前缀硬规则判断，再辅以名称/stock_codes 兜底
    """
    # ---- 第一优先：代码前缀硬规则 ----
    # 非股票前缀：指数 / 可转债 / ETF（直接返回 False）
    if tdx_code.startswith(('sh000', 'sz399',   # 指数
                            'sh11',  'sz12',     # 可转债
                            'sh51',  'sh58',     # 沪市 ETF
                            'sz159')):            # 深市 ETF
        return False

    # 股票前缀：沪市主板+科创板 / 深市主板+创业板（直接返回 True）
    if tdx_code.startswith(('sh60', 'sh688',     # 沪市股票
                            'sz000', 'sz001',    # 深市主板
                            'sz300', 'sz301',    # 创业板
                            'sz002', 'sz003', 'sz004')):  # 深市中小板
        return True

    # ---- 兜底：名称关键词 + stock_codes ----
    name = name_map.get(tdx_code, '')
    if any(k in name for k in ('指数', '成指', '综指', '转债', 'ETF', 'LOF')):
        return False
    if tdx_code in stock_codes:
        return True
    return False


def load_info():
    """加载已有进度"""
    if os.path.exists(INFO_FILE):
        with open(INFO_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    return {
        'created': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'stocks': {},
        'indices': {},
    }


def save_info(info):
    """保存进度"""
    info['updated'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    info['total_stocks']  = len(info['stocks'])
    info['total_indices'] = len(info['indices'])
    with open(INFO_FILE, 'w', encoding='utf-8') as f:
        json.dump(info, f, ensure_ascii=False, indent=2)


def _get_tdx_last_date(tdx_code):
    """快速读取 .day 文件最后一条记录的日期（只读最后32字节，不解析全文件）"""
    mkt = tdx_code[:2]
    fpath = os.path.join(TDX_ROOT, mkt, 'lday', tdx_code + '.day')
    if not os.path.exists(fpath):
        return None
    try:
        with open(fpath, 'rb') as f:
            f.seek(-32, 2)
            buf = f.read(32)
        if len(buf) < 32:
            return None
        u = struct.unpack('IIIIIIII', buf)
        di = u[0]
        if di == 0 or len(str(di)) != 8:
            return None
        return datetime.strptime(str(di), '%Y%m%d').strftime('%Y-%m-%d')
    except Exception:
        return None


def needs_processing(tdx_code, info, out_root, save_bfq=True):
    """
    判断是否需要处理这只票：
    1. 不在 info 里 → 需要处理
    2. 在 info 里但输出文件不存在 → 需要处理
    3. 在 info 里且输出文件存在，但 TDX 数据已更新（最后交易日更新了）→ 需要处理
    4. 在 info 里且输出文件存在，TDX 数据未更新 → 跳过
    """
    mkt = tdx_code[:2]
    # 根据输出配置选择检查的文件（优先 QFQ，若未存 QFQ 则检查 BFQ）
    if save_bfq:
        out_path = os.path.join(out_root, 'bfq', mkt, tdx_code + '.csv')
    else:
        out_path = os.path.join(out_root, 'qfq', mkt, tdx_code + '.csv')

    in_stocks  = tdx_code in info.get('stocks', {})
    in_indices = tdx_code in info.get('indices', {})

    if not (in_stocks or in_indices):
        return True   # 新票

    if not os.path.exists(out_path):
        return True   # 文件丢失，重新处理

    # 文件存在，检查 TDX 数据是否有更新
    rec = info.get('stocks', {}).get(tdx_code) or info.get('indices', {}).get(tdx_code)
    recorded_last = rec.get('last_date') if rec else None
    tdx_last = _get_tdx_last_date(tdx_code)
    if tdx_last and tdx_last > (recorded_last or ''):
        return True   # TDX 数据已更新

    return False   # 无需处理


# ========================= 7. 主流程 =========================
def main():
    t0 = datetime.now()

    # ---- 命令行参数 ----
    parser = argparse.ArgumentParser(description='通达信离线数据 → 复权K线数据集')
    parser.add_argument('--verify',   action='store_true', help='启用与 baostock 数据对比验证（慢）')
    parser.add_argument('--save-bfq', action='store_true', default=True, help='保存不复权数据到 bfq/（默认开启）')
    parser.add_argument('--no-save-bfq', action='store_true', help='不保存不复权数据')
    parser.add_argument('--save-hfq', action='store_true', help='保存后复权数据到 hfq/')
    args = parser.parse_args()

    verify   = args.verify
    save_bfq = not args.no_save_bfq   # 默认 True（no_save_bfq 默认 False）
    save_hfq = args.save_hfq

    # 创建输出目录
    dirs_to_create = ['qfq']
    if save_bfq:
        dirs_to_create.append('bfq')
    if save_hfq:
        dirs_to_create.append('hfq')
    os.makedirs(ADJ_DIR, exist_ok=True)
    for d in dirs_to_create:
        for mkt in ('sh', 'sz'):
            os.makedirs(os.path.join(OUT_ROOT, d, mkt), exist_ok=True)

    # 设为全局变量，供 needs_processing / 主循环使用
    global VERIFY, SAVE_BFQ, SAVE_HFQ
    VERIFY   = verify
    SAVE_BFQ  = save_bfq
    SAVE_HFQ  = save_hfq

    print('=' * 70)
    print('通达信离线数据 → 复权K线数据集（QFQ/HFQ）')
    print(f"启动: {t0.strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"配置: VERIFY={verify} SAVE_BFQ={save_bfq} SAVE_HFQ={save_hfq}")
    print('=' * 70)

    # ---- Step 1: 扫描文件 ----
    print('\n[1/5] 扫描 .day 文件...')
    tdx_files = scan_tdx()
    print(f"  共 {len(tdx_files)} 个文件")

    # ---- Step 2: 名称映射 ----
    print('\n[2/5] 获取名称映射...')
    name_map, stock_codes = get_name_map()
    print(f"  名称映射: {len(name_map)} 条, 股票: {len(stock_codes)} 只")

    # ---- Step 3: 加载进度 ----
    print('\n[3/5] 加载进度...')
    info = load_info()
    print(f"  已有: 股票 {len(info.get('stocks', {}))} 只, "
          f"指数 {len(info.get('indices', {}))} 只")

    # ---- Step 4: 增量解析 ----
    print('\n[4/5] 解析 TDX 数据（增量模式）...')
    bfq_data   = {}
    tdx_last   = {}
    tdx_first  = {}
    to_process  = []
    skipped     = 0

    for i, (code, fpath) in enumerate(sorted(tdx_files.items())):
        if i % 1000 == 0:
            print(f"  扫描进度: {i}/{len(tdx_files)}")

        # 增量判断：如果已记录且输出文件存在，跳过
        if not needs_processing(code, info, OUT_ROOT, save_bfq):
            skipped += 1
            continue

        df = parse_tdx(code)
        if df is None or df.empty:
            skipped += 1
            continue

        bfq_data[code] = df
        tdx_last[code]  = df.index.max().strftime('%Y-%m-%d')
        tdx_first[code] = df.index.min().strftime('%Y-%m-%d')
        to_process.append(code)

    print(f"  需处理: {len(to_process)} 只, 跳过(已存在): {skipped} 只")

    if not to_process:
        print('\n✅ 所有票均已处理，无需更新！')
        return

    # ---- Step 5: 获取复权因子 + 计算 + 保存 + 验证 ----
    print('\n[5/5] 获取复权因子并计算...')
    stock_list = [c for c in to_process if is_stock(c, stock_codes, name_map)]
    print(f"  需复权因子的股票: {len(stock_list)} 只")

    factor_cache = fetch_all_adjust_factors(stock_list, tdx_last)
    print(f"  获取到因子: {len(factor_cache)} 只")

    bfq_pass = bfq_total = 0
    qfq_pass = qfq_total = 0
    verify_details = []

    for i, code in enumerate(to_process):
        df   = bfq_data[code]
        name = name_map.get(code, '未知')
        mkt  = code[:2]
        styp = 'stock' if is_stock(code, stock_codes, name_map) else 'other'
        bs_code = tdx_to_bs(code)

        # 保存 BFQ（按需）
        if SAVE_BFQ:
            out = df.copy()
            out['name'] = name
            out['code'] = code
            out.to_csv(os.path.join(OUT_ROOT, 'bfq', mkt, code + '.csv'),
                        encoding='utf-8-sig')

        # 计算 QFQ / HFQ
        qfq_df = hfq_df = None
        if styp == 'stock' and code in factor_cache:
            qfq_df, hfq_df = apply_adjustment(df, factor_cache[code])

            # 保存 QFQ（默认必存）
            qout = qfq_df.copy()
            qout['name'] = name
            qout['code'] = code
            qout.to_csv(os.path.join(OUT_ROOT, 'qfq', mkt, code + '.csv'),
                         encoding='utf-8-sig')

            # 保存 HFQ（按需）
            if SAVE_HFQ:
                hout = hfq_df.copy()
                hout['name'] = name
                hout['code'] = code
                hout.to_csv(os.path.join(OUT_ROOT, 'hfq', mkt, code + '.csv'),
                             encoding='utf-8-sig')
        elif styp != 'stock':
            # 指数 / ETF 等：只存 BFQ（无复权），存入 bfq 目录
            out = df.copy()
            out['name'] = name
            out['code'] = code
            out.to_csv(os.path.join(OUT_ROOT, 'bfq', mkt, code + '.csv'),
                         encoding='utf-8-sig')
        else:
            # 股票但无复权因子（如新股）→ 只存 BFQ 值到 bfq 目录
            out = df.copy()
            out['name'] = name
            out['code'] = code
            out.to_csv(os.path.join(OUT_ROOT, 'bfq', mkt, code + '.csv'),
                         encoding='utf-8-sig')

        # 验证（仅开发模式）
        if VERIFY:
            mc, tc, md = verify_bfq(df, os.path.join(BS_BFQ_DIR, bs_code + '.csv'))
            bfq_total += tc
            bfq_pass  += mc
            if tc > 0 and mc < tc:
                verify_details.append({'code': code, 'type': 'bfq', 'max_diff': md})

            if qfq_df is not None:
                mc2, tc2, md2 = verify_qfq(qfq_df, os.path.join(BS_QFQ_DIR, bs_code + '.csv'))
                qfq_total += tc2
                qfq_pass  += mc2
                if tc2 > 0 and mc2 < tc2:
                    verify_details.append({'code': code, 'type': 'qfq', 'max_diff': md2})

        # 更新 info
        entry = {
            'code':       code,
            'name':       name,
            'pinyin':     get_pinyin_abbr(name),
            'market':     mkt,
            'first_date': tdx_first[code],
            'last_date':  tdx_last[code],
            'bars':       len(df),
            'has_qfq':   qfq_df is not None,
        }
        if styp == 'stock':
            info['stocks'][code] = entry
        else:
            info['indices'][code] = entry

        # 增量保存
        if (i + 1) % SAVE_EVERY == 0:
            save_info(info)
            print(f"  进度: {i+1}/{len(to_process)} (已保存进度)")

    # 最后保存一次
    save_info(info)

    # ---- 验证报告 ----
    report = {
        'time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'bfq': {
            'pass': bfq_pass,
            'total': bfq_total,
            'rate': f'{bfq_pass/bfq_total*100:.1f}%' if bfq_total else 'N/A',
        },
        'qfq': {
            'pass': qfq_pass,
            'total': qfq_total,
            'rate': f'{qfq_pass/qfq_total*100:.1f}%' if qfq_total else 'N/A',
        },
        'diffs': verify_details[:50],
    }
    with open(RPT_FILE, 'w', encoding='utf-8') as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    # ---- 汇总 ----
    elapsed = (datetime.now() - t0).total_seconds()
    print('\n' + '=' * 70)
    print(f"完成! 耗时: {elapsed:.0f}s")
    print(f"  处理: {len(to_process)} 只")
    if VERIFY:
        print(f"  BFQ 验证: {bfq_pass}/{bfq_total} 通过")
        print(f"  QFQ 验证: {qfq_pass}/{qfq_total} 通过")
    print(f"  输出目录: {OUT_ROOT}")
    print(f"  进度文件: {INFO_FILE}")
    print('=' * 70)


if __name__ == '__main__':
    main()
