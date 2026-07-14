# HQAIQuant 量化交易平台

## 项目结构

```
hqaiquant/
├── backend/
│   ├── api/
│   │   └── main.py          # FastAPI 入口，REST API
│   ├── core/
│   │   ├── data_fetcher.py  # BaoStock 数据获取与本地缓存
│   │   └── indicators.py    # 技术指标计算 (MA/EMA/MACD/RSI/BOLL/KDJ/VOL)
│   └── strategies/
│       └── ma_cross.py      # 金叉/死叉策略 + 回测引擎
├── frontend/
│   └── index.html           # 前端可视化页面 (ECharts)
├── data/
│   └── raw/                 # 本地 CSV 缓存
├── scripts/
│   └── download_demo.py     # 演示数据下载
└── start.sh                 # 一键启动脚本
```

## 快速开始

### 1. 激活虚拟环境

```bash
conda activate hqaiquant
```

### 2. 下载演示数据（首次运行）

```bash
python scripts/download_demo.py
```

下载以下演示股票（2015-2024）：
- sh.600000 浦发银行
- sh.600036 招商银行
- sh.600519 贵州茅台
- sz.000001 平安银行
- sz.000651 格力电器
- sz.300750 宁德时代

### 3. 启动服务

```bash
bash start.sh
```

或直接运行：

```bash
/opt/miniconda3/envs/hqaiquant/bin/python -m uvicorn backend.api.main:app --host 0.0.0.0 --port 8888 --reload
```

浏览器访问：**http://localhost:8888**

## API 接口说明

| 方法 | 路径 | 说明 |
|------|------|------|
| GET  | `/api/kline/{code}` | 获取 K 线数据 |
| GET  | `/api/stocks/download` | 下载/刷新股票数据 |
| GET  | `/api/stocks/local` | 列出本地已缓存股票 |
| POST | `/api/indicator` | 计算技术指标 |
| POST | `/api/backtest` | 运行金叉/死叉回测 |
| GET  | `/api/health` | 健康检查 |

## 支持的技术指标

| 指标 | 参数 |
|------|------|
| MA   | periods: [5,10,20,60] |
| EMA  | periods: [12,26] |
| MACD | fast=12, slow=26, signal=9 |
| RSI  | periods: [6,12,24] |
| BOLL | period=20, std_dev=2.0 |
| KDJ  | period=9 |
| VOL  | periods: [5,10] |

## 前端功能

- **左侧面板**：选择技术指标 → 弹出参数配置 → 点击添加 → 后端计算返回 → 图表实时更新
- **右侧图表**：
  - K 线图（蜡烛图，叠加 MA/EMA/BOLL）
  - 成交量柱状图
  - 技术指标图（MACD/RSI/KDJ 等）
  - 策略净值曲线（回测后显示）
- **鼠标缩放**：滚轮缩放 + 拖拽选区，三图联动
- **时间周期**：1M / 3M / 6M / 1Y / 全部
