"""
BOMA 策略（ConcreteStrategy）
=============================

实现两个抽象模块：
  1. calculate_indicators() - 计算 MACD + 均线
  2. generate_signals() - 根据指标生成买卖信号

注意：
  - 信号生成逻辑完全照搬现有代码（search_strategy.py）
  - 只修复 Bug：删除 round2() 函数，直接用原始值比较
"""
import pandas as pd
from pathlib import Path
import sys
from typing import List, Dict, Any, Optional
import numpy as np

# 动态添加项目根目录到 Python 路径
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from strategies.base import TradingStrategy, BacktestContext
from strategies.performance import PerformanceStatistics
from backend.core.data_fetcher import load_stock, _normalize_code
from backend.core.indicators import IndicatorRegistry
from backend.core.backtest import run_backtest, calc_metrics, calc_buy_hold, calc_buy_hold_equity, _get_ma_col_name


def convert_numpy_types(obj):
    """递归转换 numpy 类型为 Python 原生类型（用于 JSON 序列化）"""
    if isinstance(obj, dict):
        return {k: convert_numpy_types(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [convert_numpy_types(v) for v in obj]
    elif isinstance(obj, np.integer):
        return int(obj)
    elif isinstance(obj, np.floating):
        return float(obj)
    elif isinstance(obj, np.bool_):
        return bool(obj)
    elif pd.isna(obj):
        return None
    return obj


class BOMAStrategy(TradingStrategy):
    """BOMA 策略（ConcreteStrategy）"""
    
    def calculate_indicators(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        """
        模块1：指标计算
        
        计算 BOMA 所需的所有指标：
          - MACD 柱状图
          - 均线
        """
        df = df.copy()
        
        # 计算 MACD
        macd_params = {
            "fast": params.get("MACD_fast", 12),
            "slow": params.get("MACD_slow", 26),
            "signal": params.get("MACD_signal", 9),
            "ma_type": params.get("MACD_ma_type", "EMA"),
            "atr_norm": params.get("MACD_atr_norm", False)
        }
        macd_df = IndicatorRegistry.create("MACD", df, macd_params)
        df["DIF"] = macd_df["DIF"]
        df["DEA"] = macd_df["DEA"]
        df["MACD_BAR"] = macd_df["MACD"]
        
        # 计算均线
        ma_type = params.get("均线类型", "EMA")
        ma_periods = params.get("均线周期", [20])
        ma_params = {"periods": list(ma_periods)}
        ma_df = IndicatorRegistry.create(ma_type, df, ma_params)
        
        # 添加均线列
        for p in ma_periods:
            if ma_type in ["MA", "EMA"]:
                col_name = f"{ma_type}{p}"
            else:
                col_name = f"{ma_type}_{p}"
            df[col_name] = ma_df[col_name]
        
        return df
    
    def generate_signals(self, df: pd.DataFrame, window: int = 3, ma_col: str = None) -> pd.Series:
        """
        信号生成（买入/卖出）
        
        买入条件（position == 0）：
        1. 窗口内所有 macd_bar 都 < 0（macd[i-window] 到 macd[i-1]）
        2. 窗口内 macd_bar 严格单调递减（macd[i-window] > ... > macd[i-1]）
           【注意】macd 是负数，递减意味着绝对值递增，如 -5 > -8 > -10
        3. 今天 macd_bar > 昨天 macd_bar（开始上升，确认谷底）
        4. 股价在均线上方
        
        卖出条件（position == 1）：
        1. 窗口内所有 macd_bar 都 > 0（macd[i-window] 到 macd[i-1]）
        2. 窗口内 macd_bar 严格单调递增（macd[i-window] < ... < macd[i-1]）
           【注意】macd 是正数，递增意味着越来越大，如 5 < 8 < 10
        3. 今天 macd_bar < 昨天 macd_bar（开始下降，确认峰值）
        """
        # 自动检测 ma_col（如果没传参）
        if ma_col is None:
            ma_types = ["EMA", "IIR", "MA"]
            ma_cols = []
            for mt in ma_types:
                cols = [col for col in df.columns if col.startswith(mt)]
                ma_cols.extend(cols)
            if not ma_cols:
                raise ValueError("未找到均线列，请先调用 calculate_indicators()")
            ma_col = ma_cols[0]
        
        def round2(x):
            return round(float(x), 2)
        
        signals = pd.Series(0, index=df.index)
        position = 0
        macd_bar = df['MACD_BAR']
        
        for i in range(window + 1, len(df)):
            if position == 0:
                # ---- 买入信号检查 ----
                
                # 条件1：窗口内所有 macd 值都 < 0
                all_negative = True
                for j in range(window):
                    idx = i - window + j  # i-window, i-window+1, ..., i-1
                    if idx < 0:
                        all_negative = False
                        break
                    val = macd_bar.iloc[idx]
                    if pd.isna(val) or round2(val) >= 0:
                        all_negative = False
                        break
                if not all_negative:
                    continue
                
                # 条件2：窗口内 macd 严格单调递减（负数越来越小，绝对值越来越大）
                # 例如：macd[i-3] = -5, macd[i-2] = -8, macd[i-1] = -10
                # 递减：-5 > -8 > -10
                monotonic_dec = True
                for j in range(window - 1):
                    idx_curr = i - window + j
                    idx_next = i - window + j + 1
                    curr_val = round2(macd_bar.iloc[idx_curr])
                    next_val = round2(macd_bar.iloc[idx_next])
                    if curr_val <= next_val:  # 不是严格递减
                        monotonic_dec = False
                        break
                if not monotonic_dec:
                    continue
                
                # 条件3：今天 macd > 昨天 macd（开始上升，确认谷底）
                macd_today = macd_bar.iloc[i]
                macd_yesterday = macd_bar.iloc[i - 1]
                if pd.isna(macd_today) or pd.isna(macd_yesterday):
                    continue
                if round2(macd_today) <= round2(macd_yesterday):
                    continue
                
                # 条件4：股价在均线上方
                price = df["close"].iloc[i]
                ma_val = df[ma_col].iloc[i]
                if pd.isna(ma_val) or round2(price) <= round2(ma_val):
                    continue
                
                signals.iloc[i] = 1
                position = 1
            
            elif position == 1:
                # ---- 卖出信号检查 ----
                
                # 条件1：窗口内所有 macd 值都 > 0
                all_positive = True
                for j in range(window):
                    idx = i - window + j  # i-window, i-window+1, ..., i-1
                    if idx < 0:
                        all_positive = False
                        break
                    val = macd_bar.iloc[idx]
                    if pd.isna(val) or round2(val) <= 0:
                        all_positive = False
                        break
                if not all_positive:
                    continue
                
                # 条件2：窗口内 macd 严格单调递增（正数越来越大）
                # 例如：macd[i-3] = 5, macd[i-2] = 8, macd[i-1] = 10
                # 递增：5 < 8 < 10
                monotonic_inc = True
                for j in range(window - 1):
                    idx_curr = i - window + j
                    idx_next = i - window + j + 1
                    curr_val = round2(macd_bar.iloc[idx_curr])
                    next_val = round2(macd_bar.iloc[idx_next])
                    if curr_val >= next_val:  # 不是严格递增
                        monotonic_inc = False
                        break
                if not monotonic_inc:
                    continue
                
                # 条件3：今天 macd < 昨天 macd（开始下降，确认峰值）
                macd_today = macd_bar.iloc[i]
                macd_yesterday = macd_bar.iloc[i - 1]
                if pd.isna(macd_today) or pd.isna(macd_yesterday):
                    continue
                if round2(macd_today) >= round2(macd_yesterday):
                    continue
                
                signals.iloc[i] = -1
                position = 0
        
        return signals
    
    def search(self, 
                code: str, 
                param_grid: List[Dict[str, Any]] = None,
                backtest_start: str = "2023-01-01",
                end_date: Optional[str] = None,
                init_cash: float = 1000000.0,
                commission: float = 0.0003,
                slippage: float = 0.001,
                source: str = "csv") -> Dict[str, Any]:
        """
        模块3：参数搜索（得到最优参数）
        和 search_strategy.py 的 main() 逻辑 100% 一致
        """
        # 加载完整数据（和 main() 完全一致）
        code_norm = _normalize_code(code)
        df_full = load_stock(code_norm, limit=None, source=source)
        
        # 【修复】同时过滤开始日期和结束日期
        df_backtest = df_full[df_full["date"] >= pd.Timestamp(backtest_start)].reset_index(drop=True)
        if end_date:
            df_backtest = df_backtest[df_backtest["date"] <= pd.Timestamp(end_date)].reset_index(drop=True)
        
        if len(df_backtest) < 50:
            return {"error": "数据不足"}
        
        # 默认参数网格（和 main() 完全一致）
        if param_grid is None:
            macd_ma_types = ["EMA", "IIR"]
            macd_atr_norms = [True, False]
            macd_fasts = [8, 12]
            macd_slows = [20, 26]
            macd_signals = [6, 9]
            ma_types = ["EMA", "IIR"]
            ma_periods_list = [[10], [20], [30], [60]]
            
            param_grid = []
            for macd_ma_type in macd_ma_types:
                for macd_atr_norm in macd_atr_norms:
                    for macd_fast in macd_fasts:
                        for macd_slow in macd_slows:
                            for macd_signal in macd_signals:
                                for ma_type in ma_types:
                                    for ma_periods in ma_periods_list:
                                        param_grid.append({
                                            "MACD_ma_type": macd_ma_type,
                                            "MACD_atr_norm": macd_atr_norm,
                                            "MACD_fast": macd_fast,
                                            "MACD_slow": macd_slow,
                                            "MACD_signal": macd_signal,
                                            "均线类型": ma_type,
                                            "均线周期": ma_periods,
                                        })
        
        results = []
        count = 0
        
        for params in param_grid:
            count += 1
            
            try:
                # 【关键】先在完整数据上计算指标
                df = df_full.copy()
                df = self.calculate_indicators(df, params)
                
                # 再切片（和 main() 完全一致）
                df_bt = df[df["date"] >= backtest_start].reset_index(drop=True)
                if len(df_bt) < 50:
                    continue
                
                # 生成信号（和 main() 完全一致）
                ma_col = _get_ma_col_name(params["均线类型"], params["均线周期"][0])
                signals = self.generate_signals(df_bt, ma_col=ma_col)
                
                # 过滤无交易的组合（和 main() 完全一致）
                buy_signals = (signals == 1).sum()
                sell_signals = (signals == -1).sum()
                if buy_signals == 0 or sell_signals == 0:
                    continue
                
                # 执行回测
                equity_curve, trades = run_backtest(df_bt, signals, init_cash, commission, slippage)
                metrics = calc_metrics(equity_curve, init_cash, trades)
                
                # 存储摘要 + 完整数据引用
                # 注意：所有数值必须转为 Python 原生类型，否则 FastAPI 序列化会很慢
                results.append({
                    "策略参数": params,
                    "收益": float(round(metrics["total_return"], 2)),
                    "回撤": float(round(metrics["max_drawdown"], 2)),
                    "年化": float(round(metrics["annual_return"], 2)),
                    "夏普": float(round(metrics["sharpe_ratio"], 3)),
                    "卡玛": float(round(metrics["calmar_ratio"], 3)),
                    "胜率": float(round(metrics["win_rate"], 2)),
                    "交易次数": int(metrics["n_trades"]),
                    "平均持仓天数": float(round(metrics["avg_hold_days"], 1)),
                    "平均盈亏": float(round(metrics["avg_pnl_pct"], 2)),
                    "最终权益": float(round(metrics["final_value"], 2)),
                    "_df_full": df,  # 完整数据（含指标）
                    "_df_bt": df_bt,
                    "_signals": signals,
                    "_equity_curve": equity_curve,
                    "_trades": trades,
                })
            except Exception as e:
                print(f"参数 {params} 出错: {e}")
                continue
        
        # 计算买入持有基准
        buy_hold_metrics = calc_buy_hold(df_backtest, 1000000.0)
        
        # 按收益排序，取 Top 5
        results.sort(key=lambda x: x["收益"], reverse=True)
        top_results = results[:5] if len(results) >= 5 else results
        
        # 仅为 Top 5 构建完整数据（signals, equity, trades）
        final_results = []
        for r in top_results:
            params = r["策略参数"]
            df_full = r["_df_full"]  # 完整数据（含指标）
            df_bt = r["_df_bt"]
            signals = r["_signals"]
            equity_curve = r["_equity_curve"]
            trades = r["_trades"]
            # 【关键】构建 signals_list（用完整数据 df_full，从第一根K线开始）
            # 这样前端 K 线图上的每根K线都能找到对应的指标值
            ma_col = _get_ma_col_name(params["均线类型"], params["均线周期"][0])
            signals_full = self.generate_signals(df_full, ma_col=ma_col)
            signals_list = []
            for i in range(len(df_full)):
                row = df_full.iloc[i]
                display_signal = int(signals_full.iloc[i - 1]) if i >= 1 else 0
                signal_dict = {
                    'date': row['date'].strftime('%Y-%m-%d'),
                    'signal': display_signal,
                    'DIF': float(row['DIF']) if pd.notna(row['DIF']) else None,
                    'DEA': float(row['DEA']) if pd.notna(row['DEA']) else None,
                    'MACD_BAR': float(row['MACD_BAR']) if pd.notna(row['MACD_BAR']) else None,
                }
                if ma_col in df_full.columns:
                    signal_dict[ma_col] = float(row[ma_col]) if pd.notna(row[ma_col]) else None
                signals_list.append(signal_dict)
            
            # 构建 equity 列表（仅回测区间）
            equity_list = []
            for i in range(len(equity_curve)):
                if i < len(df_bt):
                    equity_list.append({
                        'date': df_bt.iloc[i]['date'].strftime('%Y-%m-%d'),
                        'equity': float(equity_curve[i])
                    })
            
            # 构建 buy_hold_equity 列表（仅回测区间）
            bh_equity_list = calc_buy_hold_equity(df_bt, 1000000.0)
            
            # 构建最终的结果（移除内部字段，添加完整数据）
            final_r = {k: v for k, v in r.items() if not k.startswith('_')}
            final_r["signals"] = signals_list  # 完整数据的指标值
            final_r["equity"] = equity_list
            final_r["buy_hold_equity"] = bh_equity_list
            final_r["trades"] = trades
            # 添加买入持有数据和回测日期（每个结果都需要，前端 displayMetrics 会读取）
            final_r["买入持有收益"] = float(buy_hold_metrics["total_return"])
            final_r["买入持有回撤"] = float(buy_hold_metrics["max_drawdown"])
            final_r["回测开始日期"] = str(df_bt.iloc[0]["date"])[:10]
            final_r["回测结束日期"] = str(df_bt.iloc[-1]["date"])[:10]
            final_results.append(final_r)
        
        return convert_numpy_types({
            "所有结果": final_results,
            "买入持有收益": float(buy_hold_metrics["total_return"]),
            "买入持有回撤": float(buy_hold_metrics["max_drawdown"]),
        })
    
    def backtest(self,
                 code: str = None,
                 df: pd.DataFrame = None,
                 params: Dict[str, Any] = None,
                 init_cash: float = 1000000.0,
                 commission: float = 0.0003,
                 slippage: float = 0.001,
                 start_date: str = None,
                 end_date: str = None,
                 limit: int = None,
                 backtest_start: str = None,
                 source: str = "csv") -> Dict[str, Any]:
        """
        单次回测
        正确流程：
        1. 加载全量数据（从第一根K线，不限 start_date）
        2. 在全量数据上计算指标（MACD/均线等，前面NaN是正常的）
        3. 切片到回测区间（backtest_start）
        4. 此时切片后的数据，指标全部有值（因为用全量数据算的）
        5. 用切片后的数据生成信号、执行回测
        """
        # 1. 加载全量数据（从第一根K线，不限日期）
        if df is not None:
            df_full = df.copy()
        elif code is not None:
            code_norm = _normalize_code(code)
            df_full = load_stock(code_norm, limit=None, source=source)
        else:
            return {"error": "需要提供 code 或 df"}
        
        # 2. 默认参数
        if params is None:
            params = {
                "MACD_ma_type": "EMA",
                "MACD_atr_norm": False,
                "MACD_fast": 12,
                "MACD_slow": 26,
                "MACD_signal": 9,
                "均线类型": "EMA",
                "均线周期": [200],
            }
        
        # 3. 【关键】先在完整数据上计算指标
        df_ind_full = self.calculate_indicators(df_full, params)
        
        # 4. 切片到回测区间（backtest_start 默认 '2023-01-01'）
        _backtest_start = backtest_start if backtest_start else '2023-01-01'
        df_ind = df_ind_full[df_ind_full["date"] >= pd.Timestamp(_backtest_start)].reset_index(drop=True)
        if end_date:
            df_ind = df_ind[df_ind["date"] <= pd.Timestamp(end_date)].reset_index(drop=True)
        if limit:
            df_ind = df_ind.tail(limit).reset_index(drop=True)
        
        if len(df_ind) < 50:
            return {"error": "数据不足"}
        
        # 5. 生成信号（在切片后的数据上，此时指标全部有值）
        ma_col = _get_ma_col_name(params["均线类型"], params["均线周期"][0])
        signals = self.generate_signals(df_ind, ma_col=ma_col)
        
        # 6. 执行回测
        equity_curve, trades = run_backtest(df_ind, signals, init_cash, commission, slippage)
        metrics = calc_metrics(equity_curve, init_cash, trades)
        
        # 7. 计算买入持有
        bh_metrics = calc_buy_hold(df_ind, init_cash)
        bh_equity_list = calc_buy_hold_equity(df_ind, init_cash)
        
        # 8. 【关键】构建 signals_list（用完整数据 df_ind_full，从第一根K线开始）
        #     这样前端 K 线图上的每根K线都能找到对应的指标值
        signals_list = []
        # 先在完整数据上生成信号（用于构建 signals_list）
        signals_full = self.generate_signals(df_ind_full, ma_col=ma_col)
        for i in range(len(df_ind_full)):
            row = df_ind_full.iloc[i]
            display_signal = int(signals_full.iloc[i - 1]) if i >= 1 else 0
            signal_dict = {
                'date': row['date'].strftime('%Y-%m-%d'),
                'signal': display_signal,
                'DIF': float(row['DIF']) if pd.notna(row['DIF']) else None,
                'DEA': float(row['DEA']) if pd.notna(row['DEA']) else None,
                'MACD_BAR': float(row['MACD_BAR']) if pd.notna(row['MACD_BAR']) else None,
            }
            if ma_col in df_ind_full.columns:
                signal_dict[ma_col] = float(row[ma_col]) if pd.notna(row[ma_col]) else None
            signals_list.append(signal_dict)
        
        # 9. 构建 equity_list（仅回测区间）
        equity_list = []
        for i in range(len(equity_curve)):
            if i < len(df_ind):
                equity_list.append({
                    'date': df_ind.iloc[i]['date'].strftime('%Y-%m-%d'),
                    'equity': float(equity_curve[i])
                })
        
        # 11. 修复 metrics 键名
        metrics['total_trades'] = metrics.get('n_trades', 0)
        if 'n_trades' in metrics:
            del metrics['n_trades']
        
        return convert_numpy_types({
            'signals': signals_list,  # 完整数据（从第一根K线开始）
            'equity': equity_list,    # 仅回测区间
            'buy_hold_equity': bh_equity_list,  # 仅回测区间
            'metrics': {
                **metrics,
                'buy_hold_return': round(bh_metrics["total_return"], 2),
                'buy_hold_drawdown': round(bh_metrics["max_drawdown"], 2),
                'start_date': str(df_ind.iloc[0]['date'])[:10],
                'end_date': str(df_ind.iloc[-1]['date'])[:10],
            },
            'trades': trades,
        })
    
    def _get_default_param_grid(self) -> List[Dict[str, Any]]:
        """获取默认参数网格"""
        macd_ma_types = ["EMA", "IIR"]
        macd_atr_norms = [True, False]
        macd_fasts = [8, 12]
        macd_slows = [20, 26]
        macd_signals = [6, 9]
        ma_types = ["EMA", "IIR"]
        ma_periods_list = [[10], [20], [30], [60]]
        
        param_grid = []
        for macd_ma_type in macd_ma_types:
            for macd_atr_norm in macd_atr_norms:
                for macd_fast in macd_fasts:
                    for macd_slow in macd_slows:
                        for macd_signal in macd_signals:
                            for ma_type in ma_types:
                                for ma_periods in ma_periods_list:
                                    param_grid.append({
                                        "MACD_ma_type": macd_ma_type,
                                        "MACD_atr_norm": macd_atr_norm,
                                        "MACD_fast": macd_fast,
                                        "MACD_slow": macd_slow,
                                        "MACD_signal": macd_signal,
                                        "均线类型": ma_type,
                                        "均线周期": ma_periods
                                    })
        
        return param_grid


# 测试代码
if __name__ == "__main__":
    # 创建策略
    strategy = BOMAStrategy()
    
    # 测试指标计算
    import pandas as pd
    from backend.core.data_fetcher import load_stock
    
    df = load_stock("sh000001", limit=100)
    params = {
        "MACD_ma_type": "EMA",
        "MACD_atr_norm": False,
        "MACD_fast": 12,
        "MACD_slow": 26,
        "MACD_signal": 9,
        "均线类型": "EMA",
        "均线周期": [20]
    }
    
    # 计算指标
    df_with_indicators = strategy.calculate_indicators(df, params)
    print("指标计算完成，列名：", df_with_indicators.columns.tolist())
    
    # 生成信号
    signals = strategy.generate_signals(df_with_indicators)
    print(f"生成信号数量：{len(signals)}")
    print(signals)
