"""生成 CSV 预览：每只样本标的一个 CSV，每天一行，列 = date + ret_5..ret_250。
缺失（历史不足 N 日）以空字段表示。供人工核对数据正确性。
"""
import sys
import os
import csv

import numpy as np

sys.path.insert(0, r"C:\work\hqaiquant")
from backend.core import return_cache as rc

root = rc.get_config()["vipdoc_root"]
OUT = r"C:\work\qaiquant\csv_ret" if False else r"C:\work\hqaiquant\csv_ret"
os.makedirs(OUT, exist_ok=True)

COLS = ["date"] + [f"ret_{n}" for n in rc.N_LIST]


def write_one(scope, name, dates, arr):
    d = os.path.join(OUT, scope)
    os.makedirs(d, exist_ok=True)
    fn = os.path.join(d, rc._safe_name(name) + ".csv")
    with open(fn, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(COLS)
        for i in range(len(dates)):
            row = [int(dates[i])]
            for j in range(rc.N_COUNT):
                v = arr[i, j]
                row.append("" if np.isnan(v) else round(float(v), 6))
            w.writerow(row)
    return fn


# 样本：3 只个股 + 前 5 行业 + 前 5 概念
sample_stocks = ["sh600519", "sz000001", "sz300750"]
secs = rc.list_sector_indices(root)
sample_ind = [s for s in secs if s[0] == "industry"][:5]
sample_con = [s for s in secs if s[0] == "concept"][:5]

written = []
for code in sample_stocks:
    res = rc.compute_stock_returns(code, root=root)
    if res:
        written.append(write_one("stocks", code, *res))
for sc, tdx_code, name in sample_ind:
    res = rc.compute_index_returns(tdx_code, root=root)
    if res:
        written.append(write_one("industries", name, *res))
for sc, tdx_code, name in sample_con:
    res = rc.compute_index_returns(tdx_code, root=root)
    if res:
        written.append(write_one("concepts", name, *res))

print("已生成 CSV 文件:")
for p in written:
    print("  ", p)
print("总计:", len(written), "个文件，目录:", OUT)
