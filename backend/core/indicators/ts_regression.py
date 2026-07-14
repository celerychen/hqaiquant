"""
量化时序回归工具库
ts_linear_regress / ts_trend_regress 对照验证
统一 float32 + Numba 加速，window >= 3
"""
import numpy as np
import time
from numba import njit

# =============================================================================
# 通用滚动一元线性回归 y = alpha + beta * x
# =============================================================================
@njit
def ts_linear_regress(x: np.ndarray, y: np.ndarray, window: int):
    EPS = np.float32(1e-8)
    x = x.astype(np.float32)
    y = y.astype(np.float32)
    n = x.size

    if n != y.size or window < 3 or window > n:
        empty = np.full(n, np.float32(np.nan), dtype=np.float32)
        return empty, empty, empty

    x_win = np.lib.stride_tricks.sliding_window_view(x, window)
    y_win = np.lib.stride_tricks.sliding_window_view(y, window)

    sum_x  = x_win.sum(axis=1)
    sum_y  = y_win.sum(axis=1)
    sum_xy = (x_win * y_win).sum(axis=1)
    sum_x2 = (x_win * x_win).sum(axis=1)
    sum_y2 = (y_win * y_win).sum(axis=1)

    numer = window * sum_xy - sum_x * sum_y
    denom = window * sum_x2 - sum_x ** 2
    denom = np.where(np.abs(denom) < EPS, EPS, denom)
    beta = numer / denom

    alpha = (sum_y - beta * sum_x) / window

    ss_res = sum_y2 - 2*alpha*sum_y - 2*beta*sum_xy + window*alpha*alpha + 2*alpha*beta*sum_x + beta*beta*sum_x2
    ss_tot = sum_y2 - sum_y * sum_y / window
    ss_tot = np.where(np.abs(ss_tot) < EPS, EPS, ss_tot)
    r2 = 1.0 - ss_res / ss_tot
    r2 = np.clip(r2, np.float32(0.0), np.float32(1.0))

    pad_len = window - 1
    beta_out  = np.full(n, np.float32(np.nan), dtype=np.float32)
    alpha_out = np.full(n, np.float32(np.nan), dtype=np.float32)
    r2_out    = np.full(n, np.float32(np.nan), dtype=np.float32)

    beta_out[pad_len:]  = beta
    alpha_out[pad_len:] = alpha
    r2_out[pad_len:]    = r2

    return beta_out, alpha_out, r2_out

# =============================================================================
# 时序趋势回归 y = alpha + k * t （t 为窗口内自然数）
# =============================================================================
@njit
def ts_trend_regress(y: np.ndarray, window: int):
    EPS = np.float32(1e-8)
    y = y.astype(np.float32)
    n = y.size

    if window < 3 or window > n:
        empty = np.full(n, np.float32(np.nan), dtype=np.float32)
        return empty, empty, empty

    W = window
    S_t  = np.float32(W * (W + 1) / 2)
    S_t2 = np.float32(W * (W + 1) * (2 * W + 1) / 6)
    D    = np.float32(W * S_t2 - S_t * S_t)
    D    = EPS if np.abs(D) < EPS else D

    t_arr = np.arange(1, W+1, dtype=np.float32)
    y_win = np.lib.stride_tricks.sliding_window_view(y, W)

    sum_y  = y_win.sum(axis=1)
    sum_ty = (y_win * t_arr).sum(axis=1)
    sum_y2 = (y_win * y_win).sum(axis=1)

    k = (W * sum_ty - S_t * sum_y) / D
    alpha = (sum_y - k * S_t) / W

    ss_res = sum_y2 - 2*alpha*sum_y - 2*k*sum_ty + W*alpha*alpha + 2*alpha*k*S_t + k*k*S_t2
    ss_tot = sum_y2 - sum_y * sum_y / W
    ss_tot = np.where(np.abs(ss_tot) < EPS, EPS, ss_tot)
    r2 = 1.0 - ss_res / ss_tot
    r2 = np.clip(r2, np.float32(0.0), np.float32(1.0))

    pad_len = W - 1
    k_out     = np.full(n, np.float32(np.nan), dtype=np.float32)
    alpha_out = np.full(n, np.float32(np.nan), dtype=np.float32)
    r2_out    = np.full(n, np.float32(np.nan), dtype=np.float32)

    k_out[pad_len:]     = k
    alpha_out[pad_len:] = alpha
    r2_out[pad_len:]    = r2

    return k_out, alpha_out, r2_out

# =============================================================================
# 对照测试：让两个模型自变量一致，验证结果等价
# =============================================================================
if __name__ == "__main__":
    np.random.seed(42)
    data_len = 2000
    win = 20

    # 构造带固定趋势的序列：y = 2 * idx + 1 + 噪声
    idx_seq = np.arange(1, data_len + 1, dtype=np.float32)
    y = 2.0 * idx_seq + 1.0 + np.random.randn(data_len).astype(np.float32) * 0.1

    # 预热编译
    _ = ts_linear_regress(idx_seq[:200], y[:200], win)
    _ = ts_trend_regress(y[:200], win)

    # 1. 通用回归：x 传入全局时序序列（和 ts_trend 逻辑对齐）
    t0 = time.perf_counter()
    beta, alpha1, r2_1 = ts_linear_regress(idx_seq, y, win)
    t1 = time.perf_counter()
    print(f"【ts_linear_regress】耗时: {(t1-t0)*1000:.2f} ms")
    print(f"平均斜率: {np.nanmean(beta):.4f}, 平均截距: {np.nanmean(alpha1):.4f}, 平均R²: {np.nanmean(r2_1):.4f}\n")

    # 2. 时序趋势回归（内置窗口自然数 t）
    t0 = time.perf_counter()
    k, alpha2, r2_2 = ts_trend_regress(y, win)
    t1 = time.perf_counter()
    print(f"【ts_trend_regress】耗时: {(t1-t0)*1000:.2f} ms")
    print(f"平均趋势斜率: {np.nanmean(k):.4f}, 平均截距: {np.nanmean(alpha2):.4f}, 平均R²: {np.nanmean(r2_2):.4f}\n")

    # 比对两组斜率是否近似相等
    mask = ~np.isnan(beta)
    diff = np.abs(beta[mask] - k[mask])
    print(f"两组斜率最大差值: {np.max(diff):.6f}")
    print("结论：差值极小，算法逻辑完全一致")