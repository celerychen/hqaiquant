"""
缠论指标（Chan Theory）— 基于 backend/chan.py-main 成熟的缠论框架实现
=================================================================
通过 CChan 完成 分型→笔→线段→中枢→买卖点 的完整递归计算，
对外输出与前端渲染完全兼容的 DataFrame：

  - chan_line       : 笔(bi)转折点价格（金线，connectNulls=false）
  - seg_line        : 线段(seg)转折点价格（蓝线，connectNulls=false）
                      笔与线段分两条不同颜色的线，便于区分级别；
                      二者均与中枢（笔中枢）同级别，保证图形自洽
  - zhongshu_sid / zhongshu_slow / zhongshu_shigh : 中枢起点（日期 + 区间下/上沿），sid 为该中枢唯一 id
                        slow/shigh = 正统 [ZD,ZG]（构成中枢各笔：最低点的最大值 / 最高点的最小值）
  - zhongshu_eid / zhongshu_elow / zhongshu_ehigh : 中枢终点（日期 + 区间下/上沿），eid 为该中枢唯一 id
  - zhongshu_plow / zhongshu_phigh             : 中枢波动极值 [DD,GG]（中枢内所有笔触及的最低 / 最高），
                        用于"震荡带"画法，视觉上明显宽于正统 [ZD,ZG]，更适合低波动股
    （sid/eid 分列，slow/shigh 与 elow/ehigh 分列，避免共享日期时高低值被另一中枢覆盖；前端按 id 分组画矩形）
  - signal          : 买卖点类型（1=一买, 4=类一买, 2=二买, 5=类二买, 3=三买,
                       -1=一卖, -4=类一卖, -2=二卖, -5=类二卖, -3=三卖；否则 None）
                       注：框架区分严格买卖点(1/2/3)与"类"买卖点(1p/2s 等)；
                       此处把 1p→4、2s→5（卖点镜像 -4/-5），便于前端区分显示。

说明：本实现为单级别（仅日线）。线段由日线笔直接生成；若日后需要更严谨的
次级别递归（日线 + 60 分钟），只需为 CChan 增加 lv_list 子级别并在
data_fetcher 提供对应周期数据即可，对外列结构不变。
"""
import os
import sys

import pandas as pd
from typing import Dict, Optional

from .base import BaseIndicator, IndicatorRegistry

# ── 接入成熟的缠论库（纯标准库，无第三方依赖） ──
_LIB_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "chan.py-main",
)
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

from Chan import CChan                                     # noqa: E402
from ChanConfig import CChanConfig                         # noqa: E402
from Common.CEnum import KL_TYPE, AUTYPE, DATA_FIELD     # noqa: E402
from Common.CTime import CTime                           # noqa: E402
from KLine.KLine_Unit import CKLine_Unit                  # noqa: E402


# 周期 -> 缠论 KL_TYPE（分钟线按级别计算笔/线段/中枢）
_KL_MAP = {
    "day": KL_TYPE.K_DAY,
    "min5": KL_TYPE.K_5M,
    "min15": KL_TYPE.K_15M,
    "min30": KL_TYPE.K_30M,
    "min60": KL_TYPE.K_60M,
}
# 复权 -> 缠论 AUTYPE
_AU_MAP = {
    "qfq": AUTYPE.QFQ,
    "hfq": AUTYPE.HFQ,
    "noright": AUTYPE.NONE,
}


def _fmt_date(s, period: str = "day") -> str:
    """把 date 列（Timestamp）规整成字符串。日线 "YYYY-MM-DD"，分钟线带时分。"""
    ts = pd.to_datetime(s)
    if period == "day":
        return ts.strftime("%Y-%m-%d")
    return ts.strftime("%Y-%m-%d %H:%M")


def _fmt_time(t, period: str = "day") -> str:
    """CTime -> 字符串。日线 "YYYY-MM-DD"，分钟线带时分。"""
    if period == "day":
        return f"{t.year:04d}-{t.month:02d}-{t.day:02d}"
    return f"{t.year:04d}-{t.month:02d}-{t.day:02d} {t.hour:02d}:{t.minute:02d}"


def _row_to_klu(r, period: str = "day") -> CKLine_Unit:
    """DataFrame 的一行 -> CKLine_Unit。分钟线解析时分写入 CTime。"""
    d = _fmt_date(getattr(r, "date"), period)
    y, mo, da = int(d[0:4]), int(d[5:7]), int(d[8:10])
    hh, mm = 0, 0
    if period != "day":
        parts = d.split(" ")
        if len(parts) > 1:
            ph, pm = parts[1].split(":")
            hh, mm = int(ph), int(pm)
    t = CTime(y, mo, da, hh, mm)
    kl_dict = {
        DATA_FIELD.FIELD_TIME: t,
        DATA_FIELD.FIELD_OPEN: float(getattr(r, "open")),
        DATA_FIELD.FIELD_HIGH: float(getattr(r, "high")),
        DATA_FIELD.FIELD_LOW: float(getattr(r, "low")),
        DATA_FIELD.FIELD_CLOSE: float(getattr(r, "close")),
    }
    # autofix=True：若个别数据 high/low 与 ohlc 不完全自洽，自动修正避免框架抛异常
    return CKLine_Unit(kl_dict, autofix=True)


_BSP_CODE_MAP = {
    # 买点：严格(1/2/3) 与 类(1p/2s) 区分码，便于前端区分显示
    ("1", True): 1, ("1p", True): 4,
    ("2", True): 2, ("2s", True): 5,
    ("3a", True): 3, ("3b", True): 3,
    # 卖点：镜像
    ("1", False): -1, ("1p", False): -4,
    ("2", False): -2, ("2s", False): -5,
    ("3a", False): -3, ("3b", False): -3,
}


def _bsp_code(bsp) -> Optional[int]:
    """买卖点类型 -> 与前端约定一致的整数码。"""
    key = (bsp.type[0].value, bsp.is_buy)
    return _BSP_CODE_MAP.get(key)


@IndicatorRegistry.register("CHAN")
class ChanIndicator(BaseIndicator):
    """缠论指标计算器（基于成熟缠论框架）"""

    @property
    def display_name(self) -> str:
        return "缠论（分型/笔/线段/中枢/买卖点）"

    # ─────────────────────────────────────────
    # 对外主入口
    # ─────────────────────────────────────────
    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        zhongshu_combine = bool(params.get("zhongshu_combine", True))
        show_signals = bool(params.get("show_signals", True))
        period = params.get("period", "day")
        adjust = params.get("adjust", "qfq")
        kl_type = _KL_MAP.get(period, KL_TYPE.K_DAY)
        au_type = _AU_MAP.get(adjust, AUTYPE.QFQ)

        # 1) DataFrame -> CKLine_Unit 列表（分钟线解析时分）
        klus = [_row_to_klu(r, period) for r in df.itertuples(index=False)]
        if not klus:
            raise ValueError("缠论计算失败：输入 K 线为空")

        # 2) 构造 CChan（单级别，按 period 选 KL_TYPE / 按 adjust 选 autype）。
        #    trigger_step=True 避免触发网络数据获取；随后用 trigger_load
        #    直接喂入内存中的 K 线，并手动调用 cal_seg_and_zs() 完成
        #    线段 / 中枢 / 买卖点的计算。
        conf = CChanConfig({
            "trigger_step": True,
            "zs_combine": zhongshu_combine,
        })
        chan = CChan(
            code=str(params.get("code", "CHAN")),
            lv_list=[kl_type],
            config=conf,
            autype=au_type,
        )
        chan.trigger_load({kl_type: klus})
        chan[0].cal_seg_and_zs()

        kl = chan[0]

        # 3) 组装结果 DataFrame（列结构与前端渲染完全兼容）
        result = pd.DataFrame({
            "date": [_fmt_date(d, period) for d in df["date"].tolist()],
        })
        result["chan_line"] = None
        result["seg_line"] = None
        result["zhongshu_sid"] = None
        result["zhongshu_slow"] = None
        result["zhongshu_shigh"] = None
        result["zhongshu_eid"] = None
        result["zhongshu_elow"] = None
        result["zhongshu_ehigh"] = None
        result["zhongshu_plow"] = None
        result["zhongshu_phigh"] = None
        result["signal"] = None

        date_to_idx = {d: i for i, d in enumerate(result["date"])}
        sorted_dates = sorted(date_to_idx.keys())

        def _row_for(date_str):
            if date_str in date_to_idx:
                return date_to_idx[date_str]
            if date_str < sorted_dates[0]:
                return date_to_idx[sorted_dates[0]]
            if date_str > sorted_dates[-1]:
                return date_to_idx[sorted_dates[-1]]
            return None

        # 3.1) 笔(bi)转折点 -> chan_line（金线）
        for bi in kl.bi_list:
            try:
                bk = bi.get_begin_klu()
                ek = bi.get_end_klu()
            except Exception:
                continue
            for d, p in ((_fmt_time(bk.time, period), bi.get_begin_val()),
                         (_fmt_time(ek.time, period), bi.get_end_val())):
                ri = _row_for(d)
                if ri is None:
                    continue
                result.at[ri, "chan_line"] = round(float(p), 4)

        # 3.1.1) 线段(seg)转折点 -> seg_line（蓝线，与笔区分颜色）
        for seg in kl.seg_list:
            try:
                bk = seg.get_begin_klu()
                ek = seg.get_end_klu()
            except Exception:
                continue
            for d, p in ((_fmt_time(bk.time, period), seg.get_begin_val()),
                         (_fmt_time(ek.time, period), seg.get_end_val())):
                ri = _row_for(d)
                if ri is None:
                    continue
                result.at[ri, "seg_line"] = round(float(p), 4)

        # 3.2) 中枢 -> 起止日期标记（按 id 分组，前端据此画矩形）
        for idx, zs in enumerate(kl.zs_list):
            if zs.low >= zs.high:
                continue  # 退化中枢（零高度）跳过
            zs_begin = _fmt_time(zs.begin.time, period)
            zs_end = _fmt_time(zs.end.time, period)
            # 单笔退化中枢（start==end，非标准缠论中枢）跳过，
            # 否则其 sid 与相邻中枢的 sid 可能落在同一天被覆盖，产生孤儿矩形
            if zs_begin == zs_end:
                continue
            # 注意：不再丢弃"起点早于可见窗口"的中枢。
            # 本指标在全量数据上计算、再切片返回可见窗口；越界端点由 _row_for
            # 自动 anchor 到窗口首/尾行，前端 markArea 再 clamp 到图表边缘，
            # 因此跨越窗口左/右边界的中枢能完整渲染（不会丢、不会成孤儿矩形）。
            bi = _row_for(zs_begin)
            ei = _row_for(zs_end)
            if bi is None or ei is None:
                continue
            lo = round(float(zs.low), 4)
            hi = round(float(zs.high), 4)
            plo = round(float(zs.peak_low), 4)
            phi = round(float(zs.peak_high), 4)
            result.at[bi, "zhongshu_sid"] = idx
            result.at[bi, "zhongshu_slow"] = lo
            result.at[bi, "zhongshu_shigh"] = hi
            result.at[bi, "zhongshu_plow"] = plo
            result.at[bi, "zhongshu_phigh"] = phi
            result.at[ei, "zhongshu_eid"] = idx
            result.at[ei, "zhongshu_elow"] = lo
            result.at[ei, "zhongshu_ehigh"] = hi
            result.at[ei, "zhongshu_plow"] = plo
            result.at[ei, "zhongshu_phigh"] = phi

        # 3.3) 买卖点 -> signal（买点正、卖点负，与前端颜色约定一致）
        if show_signals:
            for bsp in kl.bs_point_lst.getSortedBspList():
                ri = _row_for(_fmt_time(bsp.klu.time, period))
                if ri is None:
                    continue
                code = _bsp_code(bsp)
                if code is not None:
                    result.at[ri, "signal"] = code

        return result
