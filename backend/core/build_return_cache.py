"""构建 N 日涨幅二进制缓存（每标的一个 .bin）。

用法:
  python -m backend.core.build_return_cache                 # 增量（默认）：只算/追加新增交易日
  python -m backend.core.build_return_cache --full          # 强制全量重算
  python -m backend.core.build_return_cache --only stock
  python -m backend.core.build_return_cache --only industry
  python -m backend.core.build_return_cache --only concept
  python -m backend.core.build_return_cache --only stock --full
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend.core import return_cache as rc
from backend.core.tdx_source import get_config


def main():
    only = None
    if "--only" in sys.argv:
        i = sys.argv.index("--only")
        if i + 1 < len(sys.argv):
            only = sys.argv[i + 1]
    if only not in (None, "stock", "industry", "concept"):
        print("usage: build_return_cache [--only stock|industry|concept] [--full]")
        sys.exit(2)

    incremental = "--full" not in sys.argv
    root = get_config()["vipdoc_root"]
    print(f"vipdoc_root = {root}")
    print(f"N_LIST = {rc.N_LIST}")
    print(f"输出目录 = {rc.RET_CACHE_DIR}")
    print(f"范围 = {only or '全部'}  模式 = {'增量' if incremental else '全量'}")
    print("-" * 60)

    def cb(scope, done, total, stats):
        print(
            f"  {scope}: {done}/{total}  已写={stats[scope]} "
            f"跳过={stats['skip']} 追加={stats['append']} 全量={stats['full']}",
            flush=True,
        )

    stats = rc.build_all(root=root, progress_cb=cb, only=only, incremental=incremental)

    print("-" * 60)
    print("完成统计:")
    print(f"  个股  文件数 = {stats['stock']}")
    print(f"  行业  文件数 = {stats['industry']}")
    print(f"  概念  文件数 = {stats['concept']}")
    print(f"  跳过(源未变) = {stats['skip']}")
    print(f"  增量追加     = {stats['append']}")
    print(f"  全量重算     = {stats['full']}")
    if stats["errors"]:
        print(f"  错误 {len(stats['errors'])} 条(前10):")
        for e in stats["errors"][:10]:
            print("    ", e)


if __name__ == "__main__":
    main()
