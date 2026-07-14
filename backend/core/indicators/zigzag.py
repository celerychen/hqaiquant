"""
ZigZag 之字转向指标
"""
import pandas as pd
from typing import List, Dict

from .base import BaseIndicator, IndicatorRegistry


@IndicatorRegistry.register("ZIGZAG")
class ZigZagIndicator(BaseIndicator):
    """ZigZag 指标计算器"""

    @property
    def display_name(self) -> str:
        return "ZigZag（之字转向）"

    def compute(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        """
        计算 ZigZag 指标

        Args:
            df:     原始K线数据（含 date/open/high/low/close）
            params: 参数字典
                - depth:     深度（默认12）
                - deviation: 偏差（默认5，单位：%）
                - backstep:  回溯步长（默认3）

        Returns:
            包含 ZigZag 转折点的 DataFrame
        """
        depth = params.get("depth", 12)
        deviation = params.get("deviation", 5)
        backstep = params.get("backstep", 3)

        # 计算 ZigZag 转折点
        zigzag_points = self._calculate_zigzag(df, depth, deviation, backstep)

        # 构建结果 DataFrame
        result = df[["date"]].copy()
        result["zigzag"] = None  # 非转折点为 None，转折点为价格
        result["tentative"] = False  # 是否未确认
        result["direction"] = None  # 线段方向：'up' 或 'down'

        for i, point in enumerate(zigzag_points):
            idx = point["index"]
            result.at[idx, "zigzag"] = point["price"]
            if point.get("tentative", False):
                result.at[idx, "tentative"] = True

            # 标记线段方向（当前点到下一个点）
            if i < len(zigzag_points) - 1:
                next_point = zigzag_points[i + 1]
                direction = "up" if next_point["price"] > point["price"] else "down"
                result.at[idx, "direction"] = direction

        return result

    def _calculate_zigzag(self, df: pd.DataFrame, depth: int, deviation: float, backstep: int) -> List[Dict]:
        """
        计算 ZigZag 转折点（核心算法）

        算法步骤：
        1. 找到所有候选的 Pivot High 和 Pivot Low
        2. 用 Depth 参数过滤（需要左右各 Depth 根 K 线确认）
        3. 用 Deviation 参数确认转折点（价格变动超过设定百分比）
        4. 用 Backstep 参数修正（回溯 N 根 K 线，过滤小波动）
        5. 按顺序连接转折点，形成 ZigZag 线段
        6. 添加起始点和终点（修复开头和结尾的空缺）
        """
        highs = df["high"].values
        lows = df["low"].values
        closes = df["close"].values
        dates = df["date"].values

        # 第一步：找到所有 Pivot High 和 Pivot Low
        pivot_highs = []
        pivot_lows = []

        for i in range(depth, len(df) - depth):
            # 检查是否是 Pivot High
            if highs[i] >= max(highs[i-depth:i+depth+1]):
                pivot_highs.append({
                    "index": i,
                    "date": dates[i],
                    "price": highs[i],
                    "type": "high"
                })

            # 检查是否是 Pivot Low
            if lows[i] <= min(lows[i-depth:i+depth+1]):
                pivot_lows.append({
                    "index": i,
                    "date": dates[i],
                    "price": lows[i],
                    "type": "low"
                })

        # 第二步：合并并按索引排序
        all_pivots = sorted(pivot_highs + pivot_lows, key=lambda x: x["index"])

        if not all_pivots:
            return []

        # 第三步：用 Deviation 参数过滤，确认转折点
        zigzag_points = []
        last_point = None

        for pivot in all_pivots:
            if last_point is None:
                # 第一个转折点，直接添加
                last_point = pivot
                zigzag_points.append(last_point)
                continue

            # 计算价格变动百分比
            if last_point["type"] == "high" and pivot["type"] == "low":
                # 从上一个高点寻找低点
                change_pct = (last_point["price"] - pivot["price"]) / last_point["price"] * 100
                if change_pct >= deviation:
                    # 确认转折点
                    last_point = pivot
                    zigzag_points.append(last_point)

            elif last_point["type"] == "low" and pivot["type"] == "high":
                # 从上一个低点寻找高点
                change_pct = (pivot["price"] - last_point["price"]) / last_point["price"] * 100
                if change_pct >= deviation:
                    # 确认转折点
                    last_point = pivot
                    zigzag_points.append(last_point)

            elif pivot["type"] == last_point["type"]:
                # 同一方向，检查是否更极端（用于 Backstep 修正）
                if pivot["type"] == "high" and pivot["price"] > last_point["price"]:
                    # 更高的高点，替换最后一个点
                    zigzag_points[-1] = pivot
                    last_point = pivot
                elif pivot["type"] == "low" and pivot["price"] < last_point["price"]:
                    # 更低的低点，替换最后一个点
                    zigzag_points[-1] = pivot
                    last_point = pivot

        # 第四步：用 Backstep 参数修正
        if backstep > 1 and len(zigzag_points) > 1:
            zigzag_points = self._apply_backstep(zigzag_points, backstep)

        # 第五步：修复开头空缺 - 添加起始极值点
        if zigzag_points:
            first_point = zigzag_points[0]
            # 在第一个转折点之前，找到极值点作为起始点
            start_idx = 0
            end_idx = first_point["index"]

            if first_point["type"] == "high":
                # 第一个转折点是高点，那么起始点应该是低点
                min_low = min(lows[start_idx:end_idx+1])
                min_idx = start_idx + lows[start_idx:end_idx+1].argmin()
                zigzag_points.insert(0, {
                    "index": min_idx,
                    "date": dates[min_idx],
                    "price": min_low,
                    "type": "low"
                })
            elif first_point["type"] == "low":
                # 第一个转折点是低点，那么起始点应该是高点
                max_high = max(highs[start_idx:end_idx+1])
                max_idx = start_idx + highs[start_idx:end_idx+1].argmax()
                zigzag_points.insert(0, {
                    "index": max_idx,
                    "date": dates[max_idx],
                    "price": max_high,
                    "type": "high"
                })

        # 第六步：修复结尾空缺 - 添加当前价格作为暂定终点
        if zigzag_points:
            last_point = zigzag_points[-1]
            current_idx = len(df) - 1
            current_price = closes[current_idx]
            current_date = dates[current_idx]

            # 添加当前价格作为暂定终点
            # 用特殊标记 "tentative" 表示未确认
            tentative_point = {
                "index": current_idx,
                "date": current_date,
                "price": current_price,
                "type": "tentative",
                "tentative": True
            }

            # 检查是否需要替换最后一个点（如果当前价格更极端）
            if last_point["type"] == "high" and current_price > last_point["price"]:
                # 当前价格更高，替换最后一个点
                zigzag_points[-1] = tentative_point
            elif last_point["type"] == "low" and current_price < last_point["price"]:
                # 当前价格更低，替换最后一个点
                zigzag_points[-1] = tentative_point
            else:
                # 添加为新点
                zigzag_points.append(tentative_point)

        return zigzag_points

    def _apply_backstep(self, zigzag_points: List[Dict], backstep: int) -> List[Dict]:
        """
        应用 Backstep 修正逻辑

        Backstep 参数用于过滤小波动：
        - 如果两个转折点的距离小于等于 Backstep，保留更极端的那个
        """
        if len(zigzag_points) <= 1:
            return zigzag_points

        filtered = [zigzag_points[0]]

        for i in range(1, len(zigzag_points)):
            current = zigzag_points[i]
            last = filtered[-1]

            # 计算距离
            distance = current["index"] - last["index"]

            if distance <= backstep:
                # 距离太近，保留更极端的那个
                if current["type"] == "high" and current["price"] > last["price"]:
                    filtered[-1] = current
                elif current["type"] == "low" and current["price"] < last["price"]:
                    filtered[-1] = current
                # 否则保留原来的点
            else:
                # 距离足够，添加新点
                filtered.append(current)

        return filtered
