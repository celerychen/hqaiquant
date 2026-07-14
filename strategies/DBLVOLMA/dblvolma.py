"""
DBLVOLMA 策略类（Strategy 模式）
重构自 strategies/DBLVOLMA/search_strategy.py

策略逻辑：
  买入：倍量（成交量是前3日均量的1.4倍）+ 涨幅≥3% + 未涨停 + 均线斜率为正
  卖出：止损（-4%）/ 止盈（按开盘或最高价）/ 强制卖出（满5天）
"""
import sys
from pathlib import Path
from typing import Dict, List, Any

import pandas as pd
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from backend.core.data_fetcher import load_stock, _normalize_code
from backend.core.indicators import IndicatorRegistry
from strategies.base import TradingStrategy, BacktestContext


# ── 默认配置 ──────────────────────────────────────────────────────────────────
INIT_CASH = 1_000_000.0    # 初始资金
COMMISSION = 0.0003          # 单边佣金
VOLUME_RATIO = 1.4           # 倍量定义：当日成交量 / 前3日均量
BUY_MIN_RISE = 0.03          # 买入最低涨幅（3%）
STOP_LOSS = 0.04              # 止损线（收盘价亏损≥4%）
MAX_HOLD_DAYS = 5             # 最大持有天数


def round2(x):
    return round(float(x), 2)


def get_slope_col_name(ma_type, ma_period):
    """根据 MA_SLOPE 指标的命名规则，返回斜率列名"""
    prefix = ma_type if ma_type != "MA" else "SLOPE"
    return f"{prefix}_{ma_period}"


def is_limit_up(close_price, pre_close):
    """判断是否涨停（涨幅≥9.5%视为涨停）"""
    if pre_close <= 0:
        return False
    rise = (close_price - pre_close) / pre_close
    return rise >= 0.095


def check_volume_surge(volumes, i, volume_ratio=VOLUME_RATIO):
    """检查是否倍量（当日成交量 ≥ 前3日均量的 volume_ratio 倍）"""
    if i < 3:
        return False
    vol_today = volumes[i]
    vol_avg = (volumes[i-1] + volumes[i-2] + volumes[i-3]) / 3
    if vol_avg <= 0:
        return False
    return vol_today >= vol_avg * volume_ratio


def is_consecutive_surge(volumes, i, volume_ratio=VOLUME_RATIO):
    """检查是否是连续倍量（昨天也是倍量）"""
    if i < 4:
        return False
    vol_yesterday = volumes[i-1]
    vol_avg_yesterday = (volumes[i-2] + volumes[i-3] + volumes[i-4]) / 3
    if vol_avg_yesterday <= 0:
        return False
    return vol_yesterday >= vol_avg_yesterday * volume_ratio


class DBLVOLMAStrategy(TradingStrategy):
    """
    DBLVOLMA 策略（ConcreteStrategy）

    买入：倍量 + 涨幅≥3% + 未涨停 + 均线斜率为正
    卖出：止损（-4%）/ 止盈（开盘/最高价）/ 强制卖出（满5天）
    """

    def __init__(self, name: str = "DBLVOLMA"):
        super().__init__(name)

    def get_default_params(self) -> Dict[str, Any]:
        return {
            "ma_type": "EMA",
            "ma_period": 20,
            "take_profit_trigger": 0.031,   # 止盈触发（最高价/开盘价涨幅≥此值）
            "take_profit_exec": 0.03,       # 止盈执行（按此收益率卖出）
            "slope_threshold": 0,            # 斜率阈值（度），>此值才买入
            "volume_ratio": VOLUME_RATIO,
            "buy_min_rise": BUY_MIN_RISE,
            "stop_loss": STOP_LOSS,
            "max_hold_days": MAX_HOLD_DAYS,
        }

    def get_param_grid(self) -> List[Dict[str, Any]]:
        return [
            {"ma_type": mt, "ma_period": mp, "take_profit_exec": tp,
             "slope_threshold": st,
             "take_profit_trigger": tp + 0.001,
             "volume_ratio": VOLUME_RATIO,
             "buy_min_rise": BUY_MIN_RISE,
             "stop_loss": STOP_LOSS,
             "max_hold_days": MAX_HOLD_DAYS}
            for mt in ["EMA", "IIR"]
            for mp in [5, 10, 15, 20, 30, 40]
            for tp in [0.03, 0.04, 0.05, 0.06]
            for st in [0, 5]
        ]

    def calculate_indicators(self, df: pd.DataFrame, params: Dict[str, Any]) -> pd.DataFrame:
        """
        计算策略所需指标：均线 + 均线斜率
        """
        df = df.copy()
        ma_type = params.get("ma_type", "EMA")
        ma_period = params.get("ma_period", 20)

        # 1. 计算均线
        ma_params = {"periods": [ma_period]}
        ma_df = IndicatorRegistry.create(ma_type, df, ma_params)
        if ma_type in ["MA", "EMA"]:
            ma_col = f"{ma_type}{ma_period}"
        else:
            ma_col = f"{ma_type}_{ma_period}"
        df["MA"] = ma_df[ma_col]

        # 2. 计算均线斜率
        slope_params = {"periods": [ma_period], "ma_type": ma_type}
        slope_df = IndicatorRegistry.create("MA_SLOPE", df, slope_params)
        slope_col = get_slope_col_name(ma_type, ma_period)
        df["SLOPE"] = slope_df[slope_col]

        return df

    def generate_signals(self, df: pd.DataFrame, params: Dict[str, Any]) -> pd.Series:
        """
        生成买卖信号（0=无，1=买入，-1=卖出）
        注意：DBLVOLMA 的卖出依赖日内价格，这里只标记买入信号，
        卖出信号在实际回测中动态判断。
        返回：signal Series（1=买入，0=无操作）
        """
        df = df.copy()
        slope_threshold = params.get("slope_threshold", 0)
        volume_ratio = params.get("volume_ratio", VOLUME_RATIO)
        buy_min_rise = params.get("buy_min_rise", BUY_MIN_RISE)

        signals = pd.Series(0, index=df.index)
        volumes = df["volume"].values

        for i in range(3, len(df)):
            # 条件1：倍量
            if not check_volume_surge(volumes, i, volume_ratio):
                continue

            # 条件2：非连续倍量
            if is_consecutive_surge(volumes, i, volume_ratio):
                continue

            # 条件3：涨幅≥3%
            pre_close = df.iloc[i-1]["close"]
            day_rise = (df.iloc[i]["close"] - pre_close) / pre_close if pre_close > 0 else 0
            if day_rise < buy_min_rise:
                continue

            # 条件4：未涨停
            if is_limit_up(df.iloc[i]["close"], pre_close):
                continue

            # 条件5：均线斜率 > 阈值
            slope = df.iloc[i]["SLOPE"]
            if pd.isna(slope) or slope <= slope_threshold:
                continue

            # 生成买入信号
            signals.iloc[i] = 1

        return signals

    def backtest(self, df: pd.DataFrame, signals: pd.Series,
                 params: Dict[str, Any], init_cash: float = INIT_CASH) -> Dict[str, Any]:
        """
        自定义回测引擎（DBLVOLMA 专用）
        卖出条件依赖日内价格，需要特殊处理。
        """
        commission = COMMISSION
        take_profit_trigger = params.get("take_profit_trigger", 0.031)
        take_profit_exec = params.get("take_profit_exec", 0.03)
        slope_threshold = params.get("slope_threshold", 0)
        stop_loss = params.get("stop_loss", STOP_LOSS)
        max_hold_days = params.get("max_hold_days", MAX_HOLD_DAYS)
        volume_ratio = params.get("volume_ratio", VOLUME_RATIO)

        cash = init_cash
        position = 0
        buy_price = 0.0
        buy_date = None
        hold_days = 0

        trades = []
        equity_curve = [init_cash]

        for i in range(1, len(df)):
            row = df.iloc[i]
            pre_row = df.iloc[i-1]
            date = row["date"]
            close = row["close"]
            open_price = row["open"]
            high = row["high"]

            pre_close = pre_row["close"]
            day_rise = (close - pre_close) / pre_close if pre_close > 0 else 0
            day_high_rise = (high - pre_close) / pre_close if pre_close > 0 else 0
            day_open_rise = (open_price - pre_close) / pre_close if pre_close > 0 else 0

            if position == 0:
                # ── 空仓：检查买入条件 ──────────────────────────────────────
                if signals.iloc[i] != 1:
                    continue
                
                # 调试输出（前5个买入信号）
                if len(trades) < 5:
                    print(f"        [DEBUG] 买入：i={i}, date={date}, close={close}")

                # 执行买入（尾盘收盘买入）
                buy_price = close * (1 + commission)
                shares = cash / buy_price
                position = 1
                buy_date = date
                hold_days = 0
                equity_curve.append(cash)  # 当日权益（买入前）
                continue

            elif position == 1:
                # ── 持仓：检查卖出条件 ──────────────────────────────────────
                hold_days += 1
                
                current_loss = (close - buy_price) / buy_price if buy_price > 0 else 0
                
                # 调试输出（前5次持仓）
                if len(trades) < 5:
                    print(f"        [DEBUG] 持仓：i={i}, date={date}, hold_days={hold_days}, loss={current_loss:.4f}")
                
                # 条件1：止损（收盘价亏损≥4%）

                # 条件1：止损（收盘价亏损≥4%）
                if current_loss <= -stop_loss:
                    sell_price = close * (1 - commission)
                    profit = (sell_price - buy_price) / buy_price
                    cash = cash * (1 + profit)
                    trades.append({
                        "buy_date": buy_date,
                        "sell_date": date,
                        "buy_price": round2(buy_price),
                        "sell_price": round2(close),
                        "profit": round2(profit * 100),
                        "reason": "stop_loss"
                    })
                    equity_curve.append(cash)
                    position = 0
                    buy_price = 0.0
                    buy_date = None
                    hold_days = 0
                    continue

                # 条件2：开盘涨幅≥止盈触发
                if day_open_rise >= take_profit_trigger:
                    sell_price = open_price * (1 - commission)
                    profit = (sell_price - buy_price) / buy_price
                    cash = cash * (1 + profit)
                    trades.append({
                        "buy_date": buy_date,
                        "sell_date": date,
                        "buy_price": round2(buy_price),
                        "sell_price": round2(open_price),
                        "profit": round2(profit * 100),
                        "reason": "open_rise"
                    })
                    equity_curve.append(cash)
                    position = 0
                    buy_price = 0.0
                    buy_date = None
                    hold_days = 0
                    continue

                # 条件3：最高价涨幅≥止盈触发
                if day_high_rise >= take_profit_trigger:
                    sell_price = buy_price * (1 + take_profit_exec)
                    actual_sell = min(high, sell_price / (1 - commission))
                    actual_sell = actual_sell * (1 - commission)
                    profit = (actual_sell - buy_price) / buy_price
                    cash = cash * (1 + profit)
                    trades.append({
                        "buy_date": buy_date,
                        "sell_date": date,
                        "buy_price": round2(buy_price),
                        "sell_price": round2(actual_sell),
                        "profit": round2(profit * 100),
                        "reason": "take_profit"
                    })
                    equity_curve.append(cash)
                    position = 0
                    buy_price = 0.0
                    buy_date = None
                    hold_days = 0
                    continue

                # 条件4：持有满5天
                if hold_days >= max_hold_days:
                    if check_volume_surge(df["volume"].values, i, volume_ratio):
                        hold_days = 0
                        continue

                    sell_price = close * (1 - commission)
                    profit = (sell_price - buy_price) / buy_price
                    cash = cash * (1 + profit)
                    trades.append({
                        "buy_date": buy_date,
                        "sell_date": date,
                        "buy_price": round2(buy_price),
                        "sell_price": round2(close),
                        "profit": round2(profit * 100),
                        "reason": "force_sell"
                    })
                    equity_curve.append(cash)
                    position = 0
                    buy_price = 0.0
                    buy_date = None
                    hold_days = 0
                    continue

        # 强制平仓
        if position == 1:
            last_close = df.iloc[-1]["close"]
            sell_price = last_close * (1 - commission)
            profit = (sell_price - buy_price) / buy_price
            cash = cash * (1 + profit)
            trades.append({
                "buy_date": buy_date,
                "sell_date": df.iloc[-1]["date"],
                "buy_price": round2(buy_price),
                "sell_price": round2(last_close),
                "profit": round2(profit * 100),
                "reason": "end_of_backtest"
            })
            equity_curve[-1] = cash

        # 计算绩效指标
        eq = np.array(equity_curve)
        total_return = (cash / init_cash - 1) * 100
        
        print(f"        [DEBUG] 回测完成：trades={len(trades)}, cash={cash:.2f}, return={total_return:.2f}%")
        
        rolling_max = pd.Series(eq).cummax().values
        drawdown = (eq - rolling_max) / rolling_max
        max_drawdown = drawdown.min() * 100

        n_days = len(eq)
        annual_return = ((cash / init_cash) ** (252 / max(n_days - 1, 1)) - 1) * 100

        win_count = sum(1 for t in trades if t["profit"] > 0)
        win_rate = (win_count / len(trades) * 100) if trades else 0

        return {
            "total_return": round2(total_return),
            "max_drawdown": round2(max_drawdown),
            "annual_return": round2(annual_return),
            "win_rate": round2(win_rate),
            "trade_count": len(trades),
            "trades": trades,
            "equity_curve": equity_curve,
        }

    def search(self, code: str,
              param_grid: List[Dict[str, Any]] = None,
              backtest_start: str = "2023-01-01") -> Dict[str, Any]:
        """
        参数搜索（得到最优参数）
        """
        code_norm = _normalize_code(code)
        df_full = load_stock(code_norm, limit=None)
        df_bt = df_full[df_full["date"] >= backtest_start].reset_index(drop=True)

        if len(df_bt) < 50:
            return {"error": "数据不足"}

        if param_grid is None:
            param_grid = self.get_param_grid()

        results = []
        for params in param_grid:
            try:
                df_ind = self.calculate_indicators(df_bt.copy(), params)
                signals = self.generate_signals(df_ind, params)
                result = self.backtest(df_ind, signals, params)
                result["策略参数"] = params
                results.append(result)
            except Exception as e:
                print(f"参数 {params} 出错: {e}")
                continue

        results.sort(key=lambda x: x["total_return"], reverse=True)

        return {
            "最优参数": results[0]["策略参数"] if results else None,
            "最优结果": results[0] if results else None,
            "所有结果": results,
        }
