#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证增量更新：第二次跑应该跳过已处理的票"""
import sys
sys.path.insert(0, '.')
from tdx_full_pipeline import *

code = 'sh600000'
mkt = code[:2]

print('=' * 60)
print('增量更新验证')
print('=' * 60)

# 检查文件是否存在
bfq_path = os.path.join(OUT_ROOT, 'bfq', mkt, code + '.csv')
print(f'BFQ 文件存在: {os.path.exists(bfq_path)}')

# 加载 info
info = load_info()
in_info = code in info.get('stocks', {})
print(f'{code} 在 stock_info.json 中: {in_info}')

# 测试 needs_processing
np_val = needs_processing(code, info, OUT_ROOT)
print(f'needs_processing 结果: {np_val} (应为 False，即跳过)')

if np_val:
    print('  ❌ 增量逻辑有问题，会重复处理！')
else:
    print('  ✅ 增量逻辑正确，会跳过已处理的票')

# 模拟 main() 的增量扫描逻辑
print()
print('模拟扫描 5 只票...')
TEST = ['sh600000', 'sh600004', 'sh600006', 'sz000001', 'sz000002']
skipped = 0
to_process = []
for c in TEST:
    if not needs_processing(c, info, OUT_ROOT):
        skipped += 1
        print(f'  {c}: 跳过（已存在）')
    else:
        to_process.append(c)
        print(f'  {c}: 需要处理')

print(f'\n结论: 跳过 {skipped} 只, 需处理 {len(to_process)} 只')
