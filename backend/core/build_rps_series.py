"""离线构建个股每日 N 日 RPS 时间序列缓存。

用法：
    python -m backend.core.build_rps_series            # 增量（默认）：仅对新交易日追加 RPS
    python -m backend.core.build_rps_series --full     # 强制全量重建横截面
"""
import sys
import time

sys.path.insert(0, r"C:\work\hqaiquant")

from backend.core import rps_series_cache as m

if __name__ == "__main__":
    t = time.time()
    incremental = "--full" not in sys.argv
    stats = m.build_all(
        progress_cb=lambda s, d, tot: print(f"  {s}: {d}/{tot}", flush=True),
        incremental=incremental,
    )
    print("完成:", stats, "模式=", "增量" if incremental else "全量", "耗时", round(time.time() - t, 1), "s")
