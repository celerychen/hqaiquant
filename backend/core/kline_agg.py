"""日线 → 周线 聚合。

合并规则（已和用户确认）：
1. 分组：按 ISO 年周（周一~周日为一周，W-SUN）分组。
2. 周线标签：取该周「组内最后一根实际交易日」的日期。
   - 节假日 / 周五停牌：当天无日线行 → 组内 last 自动前移到前一交易日（周四或更早）。
   - 连续多日停牌：缺失行不参与，标签照常落停牌前最后交易日。
   - 整周无交易日（全周停牌/假期）：该周 0 行 → 跳过，不产 bar。K 线用的是类目轴
     （按周序号定位，非真实时间跨度），下一根周线紧接着排，视觉上连续、非空洞，
     即「日期跳过去、图保持连续」，且不会用陈旧价伪造 bar。
3. 复权：聚合发生在「已复权的日线」之上。指数由调用方 load_stock 强制 noright
   （见 data_fetcher._is_index / tdx_source._is_index），周线复权口径与日线一致；
   volume 按原值求和，pctChg 取周涨跌幅（本周收盘/上周收盘-1，首周用 收/开 兜底）。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

# 周聚合所需的列；缺失列自动跳过
_OHLCV = ["open", "high", "low", "close", "volume"]


def aggregate_daily_to_weekly(df: pd.DataFrame) -> pd.DataFrame:
    """把日线 OHLCV DataFrame 合并为周线。

    参数
    ----
    df : 含 [date, open, high, low, close, volume, pctChg] 的日线 DataFrame，
         date 可为 datetime 或 "YYYY-MM-DD" 字符串，行序任意。

    返回
    ----
    周线 DataFrame，列同输入（date 为当周最后交易日，datetime 类型）。
    """
    if df is None or df.empty:
        return df

    df = df.copy()
    if not pd.api.types.is_datetime64_any_dtype(df["date"]):
        df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values("date").reset_index(drop=True)

    # 周一~周日为一周（week ending Sunday），组内取其最后实际交易日为标签
    wk = df["date"].dt.to_period("W-SUN")

    agg_spec = {
        "date": ("date", "last"),     # 当周最后实际交易日
        "open": ("open", "first"),    # 周一开盘
        "high": ("high", "max"),
        "low": ("low", "min"),
        "close": ("close", "last"),   # 周五（或前移）收盘
    }
    if "volume" in df.columns:
        agg_spec["volume"] = ("volume", "sum")

    agg = df.groupby(wk, sort=True).agg(**agg_spec)

    # 周涨跌幅：本周收盘 / 上周收盘 - 1
    agg["pctChg"] = (agg["close"] / agg["close"].shift(1) - 1.0) * 100.0
    # 首根周线无上周收盘 → 用 本周收盘/本周开盘 - 1 兜底，避免 None
    first_mask = agg["pctChg"].isna()
    if first_mask.any():
        agg.loc[first_mask, "pctChg"] = (
            agg.loc[first_mask, "close"] / agg.loc[first_mask, "open"] - 1.0
        ) * 100.0

    agg = agg.reset_index(drop=True)
    return agg


if __name__ == "__main__":
    # 自测：构造含「正常周 / 周五假期 / 连续停牌 / 整周停牌」的合成日线
    rows = []
    base = {
        "open": 10.0, "high": 10.5, "low": 9.5, "close": 10.2, "volume": 1000, "pctChg": 0.0,
    }

    def add(d, **kw):
        r = dict(base)
        r.update(kw)
        r["date"] = d
        rows.append(r)

    # 第1周：08-03(Mon)~08-07(Fri) 全交易 → 标签应为 08-07
    for d in ["2026-08-03", "2026-08-04", "2026-08-05", "2026-08-06", "2026-08-07"]:
        add(d)
    # 第2周：周五 08-14 假期缺失 → 标签应为 08-13(Thu)
    for d in ["2026-08-10", "2026-08-11", "2026-08-12", "2026-08-13"]:
        add(d)
    # 第3周：周三~周五 08-19/20/21 停牌缺失 → 标签应为 08-18(Tue)
    for d in ["2026-08-17", "2026-08-18"]:
        add(d)
    # 第4周：08-24~08-28 整周停牌 → 无 bar（跳过，下一周连续）
    # 第5周：08-31~09-04 正常 → 标签应为 09-04(Fri)
    for d in ["2026-08-31", "2026-09-01", "2026-09-02", "2026-09-03", "2026-09-04"]:
        add(d)

    daily = pd.DataFrame(rows)
    weekly = aggregate_daily_to_weekly(daily)
    print("=== 周线结果（date 标签应为 08-07 / 08-13 / 08-18 / 09-04，跳过 08-24 那周）===")
    print(weekly[["date", "open", "high", "low", "close", "volume", "pctChg"]].to_string(index=False))
    labels = weekly["date"].dt.strftime("%Y-%m-%d").tolist()
    expect = ["2026-08-07", "2026-08-13", "2026-08-18", "2026-09-04"]
    assert labels == expect, f"标签不符: {labels}"
    assert len(weekly) == 4, f"应跳过整周停牌，得到 {len(weekly)} 根"
    print("\n✅ 自测通过：周五假期前移、连续停牌前移、整周停牌跳过且连续。")
