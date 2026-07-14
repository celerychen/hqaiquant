import sys
sys.path.insert(0, ".")

from backend.core.data_fetcher import load_stock
from backend.core.indicators.chan import ChanIndicator

for code in ["sh600000"]:
    df = load_stock(code, limit=750, adjust="qfq")
    print(f"=== {code} | K线条数={len(df)} | 首={df['date'].iloc[0]} 尾={df['date'].iloc[-1]} ===")
    ind = ChanIndicator()
    out = ind.compute(df, {"zhongshu_combine": True, "show_signals": True})

    cl = out[out["chan_line"].notna()]
    zs_sid = out[out["zhongshu_sid"].notna()]
    zs_eid = out[out["zhongshu_eid"].notna()]
    sig = out[out["signal"].notna()]
    print(f"线段转折点={len(cl)}  中枢起点标记={len(zs_sid)} 中枢终点标记={len(zs_eid)}  买卖点={len(sig)}")

    # 还原中枢区间（按 sid/eid 配对）
    s = out[out["zhongshu_sid"].notna()][["date", "zhongshu_sid", "zhongshu_slow", "zhongshu_shigh"]]
    e = out[out["zhongshu_eid"].notna()][["date", "zhongshu_eid", "zhongshu_elow", "zhongshu_ehigh"]]
    sm = {r.zhongshu_sid: (r.date, r.zhongshu_slow, r.zhongshu_shigh) for r in s.itertuples()}
    em = {r.zhongshu_eid: (r.date, r.zhongshu_elow, r.zhongshu_ehigh) for r in e.itertuples()}
    ids = sorted(set(sm) & set(em))
    print(f"\n--- 共 {len(ids)} 个中枢（起~止 | ZD~ZG） ---")
    for i in ids:
        sd, slo, shi = sm[i]
        ed, elo, ehi = em[i]
        print(f"  #{i}: [{sd} ~ {ed}] ZD={slo} ZG={shi} 高={round(shi-slo,4)}")

    # 用户曾抱怨的 2025-04-25~2025-07-07 是否还被画成中枢？
    print(f"\n--- 检查 2025-04-25~2025-07-07 是否仍被标记为中枢 ---")
    hit = [i for i in ids if not (em[i][0] < "2025-04-25" or sm[i][0] > "2025-07-07")]
    print("  仍为中枢的区间:", [(sm[i][0], em[i][0]) for i in hit] or "  ✅ 已不再成中枢（被正确识别为趋势段）")

    # 买卖点分布
    print(f"\n--- 买卖点（code>0 买, <0 卖） ---")
    from collections import Counter
    c = Counter(int(v) for v in sig["signal"].tolist())
    print("  分布:", dict(sorted(c.items())))
    print("  样例:", [(r.date, int(r.signal)) for r in sig.head(8).itertuples()])
