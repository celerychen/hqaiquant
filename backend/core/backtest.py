"""
通用回测引擎
包含回测相关的通用函数，可以被任何策略调用
"""
import pandas as pd
import numpy as np
from datetime import datetime


def round2(x):
    """四舍五入到2位小数"""
    return round(float(x), 2)


def _get_ma_col_name(ma_type, period):
    """根据均线类型和周期生成列名"""
    if ma_type in ["MA", "EMA"]:
        return f"{ma_type}{period}"
    else:
        return f"{ma_type}_{period}"


def run_backtest(df, signals, init_cash=1000000.0, commission=0.0003, slippage=0.001):
    """回测引擎（i+1日开盘执行 - 最真实）
    
    信号在第i天收盘后生成（用i, i-1, i-2, i-3天的数据）
    交易在第i+1天开盘时执行（避免未来数据）
    """
    cash = init_cash
    shares = 0.0
    position = 0
    equity_curve = []
    trades = []

    for i in range(len(df)):
        row = df.iloc[i]
        date = str(row["date"])[:10]
        open_price = float(row["open"])
        close_price = float(row["close"])

        # 检查第i-1天生成的信号，今天（第i天）开盘执行
        if i >= 1:
            signal = signals.iloc[i-1]

            if signal == 1 and position == 0:
                buy_price = open_price * (1 + slippage)
                shares = cash / (buy_price * (1 + commission))
                cost = shares * buy_price * (1 + commission)
                cash -= cost
                position = 1
                trades.append({
                    "date": date,
                    "action": "BUY",
                    "price": round(buy_price, 2),
                    "cash_after": round(cash, 2),
                    "shares": round(shares, 2),
                })

            elif signal == -1 and position == 1:
                sell_price = open_price * (1 - slippage)
                revenue = shares * sell_price * (1 - commission)
                cash += revenue
                position = 0
                trades.append({
                    "date": date,
                    "action": "SELL",
                    "price": round(sell_price, 2),
                    "cash_after": round(cash, 2),
                })
                shares = 0.0

        # 计算当日权益
        total_value = cash + shares * close_price
        equity_curve.append(total_value)

    # 强制平仓
    if position == 1 and shares > 0:
        last_open = float(df.iloc[-1]["open"])
        sell_price = last_open * (1 - slippage)
        revenue = shares * sell_price * (1 - commission)
        cash += revenue
        position = 0
        trades.append({
            "date": str(df.iloc[-1]["date"])[:10],
            "action": "SELL(FORCE)",
            "price": round(sell_price, 2),
            "cash_after": round(cash, 2),
        })
        equity_curve[-1] = cash

    return equity_curve, trades


def calc_metrics(equity_curve, init_cash, trades):
    """计算绩效指标"""
    eq = np.array(equity_curve)
    if len(eq) == 0:
        return {}

    final_val = eq[-1]
    total_return = (final_val - init_cash) / init_cash * 100

    rolling_max = pd.Series(eq).cummax().values
    drawdown = (eq - rolling_max) / rolling_max
    max_drawdown = drawdown.min() * 100

    n_days = len(eq)
    annual_return = ((final_val / init_cash) ** (252 / n_days) - 1) * 100

    # 计算夏普比率（假设无风险利率=2%）
    daily_returns = np.diff(eq) / eq[:-1]
    if len(daily_returns) > 0 and np.std(daily_returns) > 0:
        sharpe_ratio = (annual_return / 100 - 0.02) / (np.std(daily_returns) * np.sqrt(252))
    else:
        sharpe_ratio = 0.0

    # 计算卡玛比率
    if max_drawdown != 0:
        calmar_ratio = annual_return / abs(max_drawdown)
    else:
        calmar_ratio = 0.0

    # 计算胜率
    win_count = 0
    loss_count = 0
    for i in range(1, len(trades), 2):
        if i < len(trades):
            buy_trade = trades[i-1]
            sell_trade = trades[i]
            if sell_trade["action"] == "SELL":
                buy_price = buy_trade["price"]
                sell_price = sell_trade["price"]
                if sell_price > buy_price:
                    win_count += 1
                else:
                    loss_count += 1

    win_rate = win_count / (win_count + loss_count) * 100 if (win_count + loss_count) > 0 else 0

    # 平均持仓天数
    hold_days = []
    for i in range(1, len(trades), 2):
        if i < len(trades) and trades[i]["action"] == "SELL":
            buy_date = pd.to_datetime(trades[i-1]["date"])
            sell_date = pd.to_datetime(trades[i]["date"])
            hold_days.append((sell_date - buy_date).days)

    avg_hold_days = np.mean(hold_days) if hold_days else 0

    # 平均盈亏百分比
    pnl_pcts = []
    for i in range(1, len(trades), 2):
        if i < len(trades) and trades[i]["action"] == "SELL":
            buy_price = trades[i-1]["price"]
            sell_price = trades[i]["price"]
            pnl_pcts.append((sell_price - buy_price) / buy_price * 100)
    avg_pnl_pct = np.mean(pnl_pcts) if pnl_pcts else 0

    return {
        "total_return": round(total_return, 2),
        "max_drawdown": round(max_drawdown, 2),
        "annual_return": round(annual_return, 2),
        "sharpe_ratio": round(sharpe_ratio, 3),
        "calmar_ratio": round(calmar_ratio, 3),
        "win_rate": round(win_rate, 2),
        "avg_hold_days": round(avg_hold_days, 1),
        "avg_pnl_pct": round(avg_pnl_pct, 2),
        "n_trades": len(trades),
        "final_value": round(final_val, 2),
    }


def calc_buy_hold(df_bt, init_cash=1000000.0):
    """计算买入持有策略的收益和回撤"""
    if len(df_bt) < 2:
        return {"收益": 0, "回撤": 0}
    
    # 第一天开盘买入，最后一天收盘卖出
    buy_price = float(df_bt.iloc[0]["open"])
    sell_price = float(df_bt.iloc[-1]["close"])
    
    # 计算收益
    shares = init_cash / buy_price
    final_value = shares * sell_price
    total_return = (final_value - init_cash) / init_cash * 100
    
    # 计算最大回撤（每日收盘价）
    close_prices = df_bt["close"].values
    equity = shares * close_prices
    rolling_max = pd.Series(equity).cummax().values
    drawdown = (equity - rolling_max) / rolling_max
    max_drawdown = drawdown.min() * 100
    
    return {
        "total_return": round(total_return, 2),
        "max_drawdown": round(max_drawdown, 2)
    }


def calc_buy_hold_equity(df_bt, init_cash=1000000.0):
    """
    计算买入持有策略的权益曲线
    逻辑：第一天开盘买入，持有至最后一天，用每日收盘价计算权益
    """
    if len(df_bt) < 1:
        return []
    
    # 第一天开盘买入
    buy_price = float(df_bt.iloc[0]["open"])
    shares = init_cash / buy_price
    
    # 用每日收盘价计算权益曲线
    equity_list = []
    for i in range(len(df_bt)):
        close = float(df_bt.iloc[i]["close"])
        equity = shares * close
        equity_list.append({
            'date': str(df_bt.iloc[i]["date"])[:10],
            'equity': round(equity, 2)
        })
    
    return equity_list
