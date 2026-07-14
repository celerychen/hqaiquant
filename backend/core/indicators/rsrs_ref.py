import numpy as np
import pandas as pd

# ==============================================
# 版本 1：矩阵版（先滚动 → 逐窗口 + 正则 + solve）
# ==============================================
def regress_matrix(low, high, window=18):
    x = low.values
    y = high.values
    x_win = np.lib.stride_tricks.sliding_window_view(x, window)
    y_win = np.lib.stride_tricks.sliding_window_view(y, window)
    lam = 1e-6
    betas = []
    
    for xi, yi in zip(x_win, y_win):
        X = np.c_[np.ones(window), xi]
        XTX = X.T @ X
        XTy = X.T @ yi
        XTX_reg = XTX + lam * np.eye(2)
        beta = np.linalg.solve(XTX_reg, XTy)
        betas.append(beta[1])  # 只取斜率
    return np.array(betas)

# ==============================================
# 版本 2：闭式解版（无逆、无矩阵、纯公式）
# ==============================================
def regress_closed(low, high, window=18):
    x = low.values
    y = high.values
    
    sum_x = np.convolve(x, np.ones(window), mode='valid')
    sum_y = np.convolve(y, np.ones(window), mode='valid')
    sum_xy = np.convolve(x*y, np.ones(window), mode='valid')
    sum_x2 = np.convolve(x*x, np.ones(window), mode='valid')
    
    numer = window * sum_xy - sum_x * sum_y
    denom = window * sum_x2 - sum_x ** 2
    denom = np.where(denom == 0, 1e-8, denom)
    
    beta = numer / denom
    return beta

# ==============================================
# 造数据 + 运行 + 对比
# ==============================================
np.random.seed(42)  # 固定随机数，保证可复现
data = pd.DataFrame({
    'low': np.random.randn(100).cumsum(),
    'high': np.random.randn(100).cumsum()
})

beta_matrix = regress_matrix(data.low, data.high)
beta_closed = regress_closed(data.low, data.high)

# 打印对比
print("==== 矩阵版前10个beta ====")
print(np.round(beta_matrix[:10], 6))

print("\n==== 闭式解版前10个beta ====")
print(np.round(beta_closed[:10], 6))

print("\n==== 最大绝对差异 ====")
print(np.max(np.abs(beta_matrix - beta_closed)))

print("\n==== 两个版本是否几乎完全一致？ ====")
print(np.allclose(beta_matrix, beta_closed, atol=1e-6))