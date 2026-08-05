import numpy as np
import pandas as pd
from scipy.stats import norm

from .base import BaseIndicator, IndicatorRegistry

VALID_MA_TYPES = ("MA", "EMA", "IIR", "ONE_EURO", "JMA")
# 分位映射方式：
#   GAUSS    高斯（正态）分布假设：对 ratio 做 z-score → 标准正态 CDF
#   LOGGAUSS 对数高斯分布假设：先对 ratio 取自然对数，再做 z-score → 标准正态 CDF
#   NONPARAM 非参（经验分布）：滚动窗口内的百分位排名，无任何分布假设
VALID_DISTS = ("GAUSS", "LOGGAUSS", "NONPARAM")
# 分位曲线平滑方式（对最终输出曲线做 5 日因果平滑，供附图叠加对比）：
#   JMA / ONE_EURO / IIR  三种可选平滑器（窗口固定 5）
#   NONE                  不输出平滑线（默认，保持旧行为）
VALID_SMOOTH = ("JMA", "ONE_EURO", "IIR", "NONE")


def compute_ma(close, ma_type: str, N: int, beta: float = 0.25, phase: float = 0.0) -> pd.Series:
    """
    统一均线计算分发。复用项目内已实现的 MA / EMA / IIR / ONE_EURO / JMA，
    保证与 MACD / MA_SLOPE 等指标的均线数学完全一致。

    返回与 close 等长的 pd.Series（前若干点为 NaN），索引与 close 对齐。

    ma_type:
        MA      简单移动平均 (SMA)
        EMA     指数移动平均
        IIR     2 阶低通 IIR 滤波（额外参数 beta∈[0,1)，默认 0.25）
        ONE_EURO One Euro 自适应低通（额外参数 beta∈[0,0.1]，默认 0.05）
        JMA     Jurik 自适应均线（额外参数 phase∈[-100,100]，默认 0）
    """
    s = pd.Series(np.asarray(close, dtype=np.float64), index=getattr(close, "index", None))
    mt = (ma_type or "MA").upper()
    N = int(N)

    if mt == "MA":
        return s.rolling(N).mean()

    if mt == "EMA":
        return s.ewm(span=N, adjust=False).mean()

    if mt == "IIR":
        from .iir import apply_iir_filter
        alpha = np.float32(2.0 / (N + 1))
        arr = apply_iir_filter(s.to_numpy(), alpha=alpha, beta=float(beta))
        return pd.Series(np.asarray(arr, dtype=np.float64), index=s.index)

    if mt == "ONE_EURO":
        from .one_euro import OneEuroFilter
        f = OneEuroFilter.filter_with_days(N=N, beta=float(beta), freq=1.0)
        vals = [float(f.filter(float(x))) for x in s.to_numpy()]
        return pd.Series(vals, index=s.index)

    if mt == "JMA":
        from .jma import JMAIndicator
        arr = JMAIndicator._calc_jma(s.to_numpy(dtype=np.float64), N, float(phase))
        return pd.Series(np.asarray(arr, dtype=np.float64), index=s.index)

    raise ValueError(f"未知均线类型 ma_type={ma_type}，可选 {VALID_MA_TYPES}")


def ma_inverse_quantile(close: pd.Series, ma_type: str = "MA", N: int = 20, M: int = 60,
                        beta: float = 0.25, phase: float = 0.0, ma=None,
                        dist: str = "GAUSS") -> "tuple[pd.Series, pd.Series]":
    """
    均线偏离标准化分位指标（ma_inverse_quantile）
    计算价格与指定类型 N 日均线的比值，并把它在过去 M 根窗口内的相对位置映射到 [0,1] 分位。

    计算步骤：
    1. 按 ma_type 计算 close 的 N 日指定均线（支持 MA/EMA/IIR/ONE_EURO/JMA）
    2. 计算比值 = close / 均线（价均比，恒 > 0）
    3. 按 dist 指定的方式把价均比映射为分位：
       - GAUSS（高斯分布假设）：
           对 ratio 用过去 M 根滚动均值与滚动标准差做 z-score 标准化（M 必须大于 N）
           分位 = 标准正态分布累计分布函数 CDF(z-score)
       - LOGGAUSS（对数高斯分布假设）：
           先对 ratio 取自然对数（ratio 恒 > 0，故 log 恒有定义），再在 log 空间做
           与 GAUSS 相同的 z-score → 正态 CDF。对数变换可压缩右偏、让"价均比"这类
           下界为 0 的变量更接近正态，对大涨/大跌的相对偏离更对称。
       - NONPARAM（非参 / 经验分布，无分布假设）：
           分位 = 当前比值在过去 M 根窗口内的百分位排名 rolling(M).rank(pct=True)
           即"排名 / 窗口有效样本数"，天然落在 (0,1]，对肥尾与偏态更稳健

    参数
    ----------
    close : pd.Series    收盘价序列
    ma_type: str         均线类型（MA/EMA/IIR/ONE_EURO/JMA）
    N : int             均线周期
    M : int             统计窗口长度，必须满足 M > N
    beta: float         IIR / ONE_EURO 的额外参数
    phase: float        JMA 的额外参数
    dist: str           分位映射方式（GAUSS 高斯 / LOGGAUSS 对数高斯 / NONPARAM 非参经验分布）

    返回
    -------
    (pd.Series, pd.Series)  (分位序列∈[0,1] 与 close 等长, 对应的均线序列)
    """
    if int(M) <= int(N):
        raise ValueError(f"统计窗口M必须大于均线周期N，当前 N={N}, M={M}")

    dist = str(dist or "GAUSS").upper()
    if dist not in VALID_DISTS:
        raise ValueError(f"dist 必须是 {list(VALID_DISTS)} 之一，收到 {dist}")

    ma = ma if ma is not None else compute_ma(close, ma_type, N, beta=beta, phase=phase)

    # 2. 价格与均线的比值（ratio=1 表示价格恰好等于均线；价格与均线均 > 0，故 ratio 恒 > 0）
    price_ma_ratio = close / ma

    if dist == "NONPARAM":
        # 3'. 滚动窗口内计算经验分位（核心逻辑，无分布假设）
        #     用滚动 rank 实现：当前值在窗口内的排名 / 窗口长度
        rolling_rank = price_ma_ratio.rolling(window=int(M)).rank(pct=True)
        return rolling_rank, ma

    # GAUSS 与 LOGGAUSS 都走 z-score → 正态 CDF，区别仅在是否先对 ratio 取对数
    base = price_ma_ratio
    if dist == "LOGGAUSS":
        # 对数高斯：先对 price_ma_ratio 取自然对数（ratio 恒 > 0，log 恒有定义）。
        # 对数空间更接近正态，对右偏且下界为 0 的"价均比"更稳健。
        base = np.log(price_ma_ratio)

    # 3. 过去 M 根 base 的滚动均值与滚动标准差
    roll_mean = base.rolling(window=int(M)).mean()
    roll_std = base.rolling(window=int(M)).std(ddof=0)  # 总体标准差

    # 4. z-score标准化（以近 M 根 base 的滚动均值为中枢）
    z_score = (base - roll_mean) / roll_std

    # 5. 高斯累计分布得到分位数（核心指标）
    return norm.cdf(z_score), ma


def smooth_quantile(q, smooth: str = "JMA", N: int = 5,
                    beta: float = None, phase: float = 0.0) -> pd.Series:
    """
    对分位曲线 q 做因果平滑（JMA / ONE_EURO / IIR），返回与 q 等长的 Series。

    用途：把 MA_INVERSE 的最终输出曲线（norm.cdf(z_score) 等）再做 5 日平滑，
    在附图上叠加一条更缓的参考线。平滑器只使用"当前及过去"的分位值，不引入未来
    信息（JMA / ONE_EURO / IIR 均为因果递归滤波器）。

    实现要点：q 前 M-1 根为 NaN（滚动窗口预热期），不能直接喂给递归滤波器，
    否则 NaN 会污染滤波器状态。因此先 dropna 只对有效段滤波，再按原索引回填，
    开头 NaN 保持 NaN。
    输出裁剪：递归滤波器（尤其 JMA/IIR）可能过冲，平滑结果强制裁剪到 [0,1]，
    与分位语义一致（不越出 0~1）。
    """
    smooth = str(smooth or "NONE").upper()
    if smooth == "NONE":
        return pd.Series(np.asarray(q, dtype=float))
    if smooth not in VALID_SMOOTH:
        raise ValueError(f"smooth 必须是 {list(VALID_SMOOTH)} 之一，收到 {smooth}")

    qs = pd.Series(np.asarray(q, dtype=np.float64))
    valid = qs.dropna()
    out = pd.Series(np.nan, index=qs.index)
    if len(valid) < 2:
        return out

    # 平滑器专用默认参数（与主均线解耦，固定 5 日窗口）
    if beta is None:
        beta = 0.05 if smooth == "ONE_EURO" else 0.25
    sm = compute_ma(valid.reset_index(drop=True), smooth, int(N), beta=float(beta), phase=float(phase))
    sm = pd.Series(np.clip(np.asarray(sm, dtype=np.float64), 0.0, 1.0), index=valid.index)
    out.loc[valid.index] = sm
    return out


@IndicatorRegistry.register("MA_INVERSE")
class MaInverseIndicator(BaseIndicator):
    """均线偏离分位（MA Inverse）

    将价格对 N 日指定类型均线的偏离，按过去 M 日的滚动 z-score 标准化后用正态 CDF
    压成 [0,1] 分位。值越接近 1 表示价格相对均线偏高（偏离上轨），越接近 0 偏低。
    在界面因子库中以独立附图的一条线呈现，并叠加 95% / 5% 两条水平虚线。

    可选参数：
        ma_type: MA(默认) / EMA / IIR / ONE_EURO / JMA
        N      : 均线周期（所有类型共有）
        M      : 滚动统计窗口（所有类型共有，须 > N）
        beta   : IIR / ONE_EURO 额外参数
        phase  : JMA 额外参数
        dist   : GAUSS(默认，正态 CDF) / LOGGAUSS(先对价均比取对数再正态 CDF)
                / NONPARAM(滚动经验分位，无分布假设)
        smooth : 对最终输出曲线做 5 日因果平滑并作为附加线输出：
                JMA / ONE_EURO / IIR（窗口固定 5）；NONE=不输出（默认）
    """
    @property
    def display_name(self) -> str:
        return "均线偏离分位 (MA Inverse)"

    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        ma_type = str(params.get("ma_type", "MA")).upper()
        if ma_type not in VALID_MA_TYPES:
            raise ValueError(f"ma_type 必须是 {list(VALID_MA_TYPES)} 之一，收到 {ma_type}")

        N = int(params.get("N", 20))
        M = int(params.get("M", 60))
        if N <= 0 or M <= 0:
            raise ValueError(f"N 与 M 必须为正整数，当前 N={N}, M={M}")
        if M <= N:
            raise ValueError(f"统计窗口 M 必须大于均线周期 N，当前 N={N}, M={M}")

        # beta 默认值因类型而异
        if ma_type == "ONE_EURO":
            beta = float(params.get("beta", 0.05))
        else:
            beta = float(params.get("beta", 0.25))
        if beta <= 0:
            raise ValueError(f"beta 必须 > 0，当前 {beta}")

        phase = float(params.get("phase", 0.0))
        if phase < -100 or phase > 100:
            raise ValueError(f"JMA phase 必须在 [-100,100]，当前 {phase}")

        dist = str(params.get("dist", "GAUSS")).upper()
        if dist not in VALID_DISTS:
            raise ValueError(
                f"dist 必须是 {list(VALID_DISTS)} 之一"
                f"（GAUSS 高斯 / LOGGAUSS 对数高斯 / NONPARAM 非参），收到 {dist}")

        smooth = str(params.get("smooth", "NONE")).upper()
        if smooth not in VALID_SMOOTH:
            raise ValueError(
                f"smooth 必须是 {list(VALID_SMOOTH)} 之一"
                f"（JMA / ONE_EURO / IIR / NONE），收到 {smooth}")

        q, ma = ma_inverse_quantile(df["close"], ma_type, N, M, beta=beta, phase=phase, dist=dist)

        # 列名自描述，便于同一附图叠加多种均线 / 多种分布对比
        suffix = ma_type
        if ma_type in ("IIR", "ONE_EURO"):
            suffix += f"_b{beta:g}"
        elif ma_type == "JMA":
            suffix += f"_p{phase:g}"
        # 高斯 → MAQ_*，对数高斯 → MAQLOG_*，非参经验分位 → MAQNP_*
        prefix = {"GAUSS": "MAQ", "LOGGAUSS": "MAQLOG", "NONPARAM": "MAQNP"}[dist]
        col = f"{prefix}_{suffix}_{N}_{M}"

        out = pd.DataFrame({
            "date": df["date"],
            "close": df["close"],
            col: np.asarray(q, dtype=np.float64),
            # 选择的均线本身（与 close 等长），供前端叠加到 K 线主图；
            # 固定列名 MA_LINE，副图渲染时会被 buildIndicatorSeries 过滤掉。
            "MA_LINE": np.asarray(ma, dtype=np.float64),
        })
        # 分位曲线的 5 日因果平滑线（固定列名 SMOOTH_LINE，画在同一副图）
        if smooth != "NONE":
            out["SMOOTH_LINE"] = np.asarray(
                smooth_quantile(q, smooth, N=5, beta=None, phase=0.0), dtype=np.float64)
        return out


# ====================== 示例运行 ======================
if __name__ == '__main__':
    # 生成测试数据
    np.random.seed(42)
    dates = pd.date_range(start='2024-01-01', periods=250, freq='B')
    prices = 100 + np.cumsum(np.random.randn(250) * 0.8)
    close_series = pd.Series(prices, index=dates, name='close')

    # 对比不同均线类型 × 不同分位映射方式（默认 N=20, M=60）
    for dist in VALID_DISTS:
        print(f"--- dist={dist} ---")
        for mt in VALID_MA_TYPES:
            kwargs = {}
            if mt == "ONE_EURO":
                kwargs["beta"] = 0.05
            elif mt == "JMA":
                kwargs["phase"] = 0.0
            else:
                kwargs["beta"] = 0.25
            q, _ = ma_inverse_quantile(close_series, ma_type=mt, N=20, M=60, dist=dist, **kwargs)
            q = pd.Series(np.asarray(q, dtype=np.float64))
            print(f"{mt:9s} -> min={q.min():.3f} max={q.max():.3f} last={q.iloc[-1]:.3f}")

    # 分位曲线平滑线对比（GAUSS/MA20 基准，三种平滑器各输出一行）
    print("\n--- smooth (GAUSS/MA20/M60 的分位曲线再做 5 日平滑) ---")
    q, _ = ma_inverse_quantile(close_series, ma_type="MA", N=20, M=60, dist="GAUSS")
    q = pd.Series(np.asarray(q, dtype=np.float64))
    for sm in ("JMA", "ONE_EURO", "IIR"):
        s = smooth_quantile(q, smooth=sm, N=5)
        print(f"{sm:9s} -> 有效点 {s.notna().sum()}  末值={s.iloc[-1]:.4f}  "
              f"与原始末值差={abs(s.iloc[-1] - q.iloc[-1]):.4f}")
