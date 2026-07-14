"""
绩效统计类（独立）
====================

职责：
  1. 接收信号 DataFrame
  2. 使用不复权价格执行交易（计算手数）
  3. 计算绩效指标

关键设计：
  - 信号生成使用：前复权价格
  - 交易执行使用：不复权价格（计算手数）
  - A股最小交易单位：100股 = 1手
"""
import pandas as pd
import numpy as np
from typing import Optional


class PerformanceStatistics:
    """绩效统计类（独立）"""

    def __init__(self, 
                 init_cash: float = 1000000, 
                 commission: float = 0.0003, 
                 slippage: float = 0.001,
                 lot_size: int = 100):  # A股：100股 = 1手
        """
        初始化
        
        Args:
            init_cash:  初始资金（元）
            commission: 佣金比例（默认 0.03%）
            slippage:   滑点比例（默认 0.1%）
            lot_size:   每手股数（A股默认 100）
        """
        self.init_cash = init_cash
        self.commission = commission
        self.slippage = slippage
        self.lot_size = lot_size

    def run(self, 
            signals: pd.DataFrame, 
            df_unadjusted: pd.DataFrame) -> dict:
        """
        执行回测
        
        Args:
            signals:          信号 DataFrame（由策略生成）
            df_unadjusted:   不复权K线数据（用于计算手数）
        
        Returns:
            回测结果字典
        """
        cash = self.init_cash
        shares = 0
        position = 0  # 0=空仓，1=持仓
        buy_price = 0
        buy_date = None
        trades = []
        equity_curve = []

        for i in range(len(df_unadjusted)):
            date = df_unadjusted.iloc[i]["date"]
            close_unadjusted = float(df_unadjusted.iloc[i]["close"])

            # 检查是否有信号
            signal_row = signals[signals["date"] == date]

            if position == 0:
                # 空仓，检查买入信号
                if len(signal_row) > 0 and signal_row.iloc[0]["signal"] == 1:
                    # 买入（尾盘收盘买入）
                    buy_price_unadjusted = close_unadjusted * (1 + self.slippage)
                    
                    # 计算可买手数（A股：100股 = 1手）
                    max_lots = int(cash // (buy_price_unadjusted * self.lot_size))
                    if max_lots == 0:
                        continue  # 钱不够买1手
                    
                    # 全仓买入（取整手）
                    actual_shares = max_lots * self.lot_size
                    cost = actual_shares * buy_price_unadjusted * (1 + self.commission)
                    
                    if cost > cash:
                        continue  # 钱不够
                    
                    cash -= cost
                    shares = actual_shares
                    position = 1
                    buy_date = date
                    
                    trades.append({
                        "date": date,
                        "action": "BUY",
                        "price": buy_price_unadjusted,
                        "shares": shares,
                        "lots": max_lots,
                        "cash_after": cash
                    })

            elif position == 1:
                # 持仓，检查卖出信号
                if len(signal_row) > 0 and signal_row.iloc[0]["signal"] == -1:
                    # 卖出（尾盘收盘卖出）
                    sell_price_unadjusted = close_unadjusted * (1 - self.slippage)
                    revenue = shares * sell_price_unadjusted * (1 - self.commission)
                    cash += revenue
                    
                    # 计算收益（考虑交易成本）
                    net_buy_price = buy_price_unadjusted * (1 + self.commission)
                    net_sell_price = sell_price_unadjusted * (1 - self.commission)
                    profit = (net_sell_price - net_buy_price) / net_buy_price * 100
                    
                    trades.append({
                        "date": date,
                        "action": "SELL",
                        "price": sell_price_unadjusted,
                        "shares": shares,
                        "profit": profit,
                        "reason": signal_row.iloc[0].get("reason", "信号触发")
                    })
                    
                    shares = 0
                    position = 0
                    buy_date = None

            # 记录权益
            current_equity = cash + shares * close_unadjusted
            equity_curve.append(current_equity)

        # 强制平仓（如果最后一天还持仓）
        if position == 1 and shares > 0:
            last_close = float(df_unadjusted.iloc[-1]["close"]) * (1 - self.slippage)
            revenue = shares * last_close * (1 - self.commission)
            cash += revenue
            equity_curve[-1] = cash  # 修复：更新权益曲线

        # 计算绩效指标
        final_equity = equity_curve[-1] if equity_curve else self.init_cash
        total_return = (final_equity - self.init_cash) / self.init_cash * 100

        # 最大回撤
        peak = equity_curve[0] if equity_curve else self.init_cash
        max_dd = 0.0
        for equity in equity_curve:
            if equity > peak:
                peak = equity
            dd = (peak - equity) / peak * 100
            if dd > max_dd:
                max_dd = dd

        # 胜率（考虑交易成本）
        sell_trades = [t for t in trades if t["action"] == "SELL"]
        win_count = sum(1 for t in sell_trades if t["profit"] > 0)
        win_rate = win_count / len(sell_trades) * 100 if sell_trades else 0

        # 年化收益
        days = (df_unadjusted.iloc[-1]["date"] - df_unadjusted.iloc[0]["date"]).days
        annual_return = (1 + total_return / 100) ** (365 / days) * 100 - 100 if days > 0 else 0

        # 平均持仓天数
        hold_days_list = []
        buy_date = None
        for t in trades:
            if t["action"] == "BUY":
                buy_date = t["date"]
            elif t["action"] == "SELL" and buy_date:
                sell_date = t["date"]
                hold_days_list.append((sell_date - buy_date).days)
                buy_date = None
        avg_hold_days = np.mean(hold_days_list) if hold_days_list else 0

        return {
            "收益": total_return,
            "回撤": -max_dd,
            "年化": annual_return,
            "胜率": win_rate,
            "交易次数": len(sell_trades),
            "平均持仓天数": avg_hold_days,
            "交易记录": trades,
            "权益曲线": equity_curve
        }
