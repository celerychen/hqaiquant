# HQAIQuant · 好芹 AI 量化回测平台

一个面向 A 股的本地量化研究平台：直接解析**通达信（vipdoc）**本地行情，提供
K 线、技术指标、缠论（笔/线段/中枢/买卖点）、策略回测、以及**横截面相对强弱（RPS）**
的离线条形缓存与每日 RPS 序列计算。

> 红涨绿跌（A 股惯例）。所有可视化遵循此配色。

---

## 1. 技术栈

| 层 | 技术 |
|----|------|
| 后端 | Python 3.13 · FastAPI · uvicorn · numpy · pandas · pytdx · pypinyin · baostock |
| 前端 | 原生 HTML/JS · [ECharts](https://echarts.apache.org/)（本地 `frontend/echarts.min.js`，**无需打包/构建**） |
| 数据 | 通达信 `vipdoc` 本地日线（周线由日线聚合）/ 分钟线（**当前唯一支持的数据源**） |
| 缓存 | 二进制 `.bin`（分钟线 / N 日涨幅 / 每日 RPS 序列），位于 `backend/core/tdx_cache/` |

---

## 2. 环境要求

- **Python 3.13**（推荐用 conda 隔离环境 `tdx2026`）
- Windows / Linux / macOS 均可（路径已做跨平台兼容）
- 一份通达信行情目录（`vipdoc`）—— 含 `sh/sz/bj` 下的 `lday` 日线子目录

---

## 3. 安装依赖

项目已导出 `requirements.txt`（含精确版本）。推荐先建一个 conda 环境：

```bash
# 创建并激活环境（一次性）
conda create -n tdx2026 python=3.13 -y
conda activate tdx2026

# 安装依赖
cd /path/to/hqaiquant
pip install -r requirements.txt
```

> 若不想用 conda，直接用任意 Python 3.13 虚拟环境 `pip install -r requirements.txt` 即可。
> `matplotlib` / `xgboost` / `akshare` / `PyQt6` 为**可选**依赖，仅部分策略/指标/桌面工具用到，
> 启动服务端**不需要**它们，用到对应功能时再装。

---

## 4. 数据准备

> **前置条件（使用通达信数据源时必做）**：本项目默认对接**通达信（TDX）行情客户端**的
> 本地数据目录 `vipdoc`。在跑本项目之前，需要：
> 1. **下载并安装通达信客户端**（Windows 版，官网或券商提供的行情终端均可）；
> 2. **在通达信内下载 / 刷新行情数据**：
>    - 打开通达信 → 菜单「系统」→「盘后数据下载」（或「下载数据」），勾选
>      **日线** 与 **分钟线**（5/15/30/60 分钟，按需），选择市场（上海 / 深圳 / 北交所），
>      点击「开始下载」；
>    - 盘后例行更新：每天收盘后重复一次，数据才会进入 `vipdoc` 供本项目解析；
> 3. **确认 vipdoc 目录存在**：默认位于通达信安装目录下，例如
>    `C:\new_tdx64\vipdoc`（含 `sh/lday`、`sz/lday` 子目录）。
>    Linux / macOS 可把 Windows 下的 `vipdoc` 目录拷过去，或挂到等效路径。
>
> 只有完成了上面的「安装 + 下载数据」，`vipdoc` 里才有真实的 `.day` / `.lc5` 文件，
> 本项目才能读到行情。

### 行情数据源：通达信 vipdoc（**唯一支持的数据源**）

> ⚠ **当前版本仅支持通达信（vipdoc）这一个数据源**。离线 CSV 源（`source=csv`）已不再维护、
> 不再支持，请勿使用；历史代码里残留的 `source=csv` 入参可忽略。

把行情目录指到本机通达信安装路径下的 `vipdoc`：

- **默认路径**（Windows）：`C:\new_tdx64\vipdoc`
- 也可在界面「数据管理 → 通达信数据源」里填路径，后端会校验并写入
  `backend/core/tdx_cache/tdx_config.json`；或调用接口 `POST /api/tdx/config`。

要求该目录下至少存在 `sh/lday`、`sz/lday`（或 `bj/lday`）子目录。

> **实操提示**：仓库根目录的 `stock_data/tdxdata/tdx_output/` 是历史遗留的离线 CSV 目录，
> 现已为空且不再使用。K 线 / 指标接口通过 `source` 参数选择数据源，**当前仅 `source=tdx`
> 有效**（`source=csv` 为历史遗留、不再支持）。请确保已配置通达信 vipdoc 路径（见上）。

> **前/后复权**通过复权因子计算：不复权（BFQ）完全离线；
> 前复权（QFQ）/ 后复权（HFQ）首次会从 baostock 拉取因子并缓存到
> `backend/core/tdx_cache/adjust_factors.json`（历史不可变，7 天内无需重复拉取）。

---

## 5. 启动后端服务

```bash
cd /path/to/hqaiquant

# 方式一：直接启动（端口 8888）
python -m uvicorn backend.api.main:app --host 0.0.0.0 --port 8888

# 方式二：Windows —— 直接双击 start.bat
#   自动定位 tdx2026 环境 → 停掉 8888 旧进程 → 后台启动 → 就绪后自动打开浏览器

# 方式三：Linux / macOS / Git Bash
bash start.sh          # 同上，日志写到 /tmp/hqaiquant.log
```

> 两个脚本都会：自动挑 `tdx2026` 环境、占用端口时先停旧进程、后台启动带 `--reload`、
> 轮询等待服务就绪。`start.bat` 把服务放在**独立的最小化窗口**里，关闭启动窗口不会停服
> （要停就关掉那个最小化窗口）；日志落在项目根的 `backend.log`。

> ⚠ 方式一里的 `python` 必须是装了依赖的那个环境（即 `tdx2026`）。若终端中的 `python`
> 指向别处会报 `No module named 'fastapi'`，此时改用该环境的解释器绝对路径，例如：
> ```bash
> /c/Users/<你>/miniconda3/envs/tdx2026/python.exe -m uvicorn backend.api.main:app --host 0.0.0.0 --port 8888
> ```

- 后端日志：`start.sh` 模式写到 `/tmp/hqaiquant.log`；手动启动时自行重定向即可。
- **改了任意 `.py` 后必须手动重启 uvicorn**；前端 `index.html` / `main.js` 改动只需浏览器硬刷新（Ctrl+Shift+R）。
- 健康检查：`GET /api/health` → `{"status":"ok",...}`

---

## 6. 访问前端

启动后直接用浏览器打开：

```
http://localhost:8888
```

- 根路由 `/` 由后端返回 `frontend/index.html`，ECharts 等静态资源挂载在 `/static`。
- 顶部五个导航：数据管理 / 因子库 / AI 模型构建 / 策略回测 / 当日大盘分析。
- **左侧面板可独立折叠**：每个导航对应一个左侧面板，面板左缘的竖条把手可折叠/展开该面板。
  折叠后 K 线铺满整个窗口（右边界固定、左边界向左拉伸），再点一次还原。
  五个面板的折叠状态**各自独立记忆**，切换导航后按该面板自己的状态还原。

---

## 7. 核心功能

| 模块 | 说明 |
|------|------|
| K 线 | 日线 / **周线** / 分钟线（5/15/30/60），前/后/不复权；分钟线自动缓存为二进制 |
| 技术指标 | 20 个常规指标 + **缠论**：MA / EMA / MACD / RSI / BOLL / KDJ / VOL / ATR / DMX / CHOP / DONCHIAN / IIR / JMA / ONE_EURO / MA_SLOPE / MA_INVERSE / RSRS / YZ_VOLATILITY / SUPERTREND / ZIGZAG，以及缠论（笔/线段/中枢/买卖点） |
| 策略回测 | BOMA 策略单次回测 + 参数寻优（Top N），返回净值曲线与绩效指标 |
| RPS 相对强弱 | 横截面百分位排名，支持「全市场 / 行业 / 概念」多口径与每日 RPS 时间序列 |
| 板块 | 行业 / 概念成分股等权合成 K 线、板块 RPS |
| 界面布局 | 五个左侧面板各自可折叠，折叠后图表区铺满窗口；K 线与所有副图共享同一缩放视窗 |

---

## 8. RPS 离线条形缓存（关键离线计算）

RPS 依赖的 N 日涨幅与每日 RPS 序列**预先算好落盘为二进制**，避免每次请求全量重算。

- N 集合固定：`[5,10,20,30,40,50,60,70,80,100,120,150,200,250]`（共 14 个窗口）。
- 个股 = 后复权口径；行业 / 概念 = 直接读通达信 88x 板块指数（指数天然不复权）。
- 数据不足（如前 N 日不足 / 上市不足 N 天）对应列记为 `NaN`，不参与排名、不补 0。

### 8.1 构建 N 日涨幅缓存

```bash
python -m backend.core.build_return_cache [--only stock|industry|concept] [--full]
```

- 默认**增量**：仅对源 `.day` 比缓存 `.bin` 新的标的追加新交易日，历史行复用。
- `--full` 强制全量重建（首次构建或人为重置时用）。
- 落盘目录：`backend/core/tdx_cache/ret_cache/{stocks,industries,concepts}/*.bin`（`RTR1` 格式）。

### 8.2 构建每日 RPS 序列

```bash
python -m backend.core.build_rps_series [--full]
```

- 对全 A 横截面，计算每只个股最近 100 个交易日的每日 N 日 RPS，存为时间序列。
- 默认**增量**（无新数据秒回、有新数据只追加）；`--full` 强制全量。
- 落盘目录：`backend/core/tdx_cache/rps_daily/stocks/*.bin`（`RPS1` 格式）。
- 内部 `_meta.json` 记录 `last_date`；若检测到 `last_date` 超前于真实最大日期（脏值），
  会自动钳回真实末端并走正常增量，不会误触发全量重算。

> 刷新了通达信数据后，依次跑一遍上面的两条命令（默认增量即可）即可更新缓存。

---

## 9. API 接口一览

| 方法 | 路径 | 说明 |
|------|------|------|
| GET  | `/` | 前端页面 |
| GET  | `/api/health` | 健康检查 |
| GET  | `/api/stocks/local` | 本地已缓存股票列表（含名称） |
| GET  | `/api/stocks/search` | 搜索（代码 / 名称 / 拼音首字母） |
| GET  | `/api/tdx/config` · `POST /api/tdx/config` | 读取 / 设置 vipdoc 根目录 |
| GET  | `/api/tdx/stocks` | 该 vipdoc 下可用股票数量与示例 |
| POST | `/api/tdx/cache-factors` · `/status` | 批量预拉取复权因子（后台任务） |
| GET  | `/api/kline/{code}` | K 线 OHLCV，`period` = `day`(默认)/`week`/`min5`/`min15`/`min30`/`min60`，支持前/后复权 |
| POST | `/api/indicator` | 技术指标 / 缠论计算（`period` 同上；周线先由日线聚合再计算） |
| POST | `/api/rps` | RPS 横截面相对强弱排名（多 scope） |
| GET  | `/api/sector-kline` | 板块（成分股等权）合成 K 线 |
| POST | `/api/backtest/boma` | BOMA 策略单次回测 |
| POST | `/api/backtest/boma/optimize` | BOMA 参数寻优（Top N） |
| POST | `/api/download/start` · `/progress` · `/cancel` | 盘后数据下载（前/后复权） |
| POST | `/api/build-return-cache` · GET `/api/return-cache-status` | 构建 N 日涨幅缓存 / 查进度 |
| （labels 路由） | `/api/labels/*` | 用户标注存储 |

> 完整交互式文档：启动后访问 `http://localhost:8888/docs`（FastAPI Swagger UI）。

---

## 10. 目录结构

```
hqaiquant/
├── backend/
│   ├── api/
│   │   ├── main.py            # FastAPI 入口 / REST API
│   │   └── labels.py          # 用户标注 API
│   ├── core/
│   │   ├── tdx_source.py      # 通达信 vipdoc 解析、复权、分钟线缓存
│   │   ├── data_fetcher.py    # 行情加载（CSV 加载器已废弃，现仅取 tdx_source）
│   │   ├── kline_agg.py       # 日线聚合为周线（ISO 周分组，处理节假日/停牌）
│   │   ├── indicators/        # 20 个指标 + 缠论，每指标一个 .py，装饰器注册
│   │   ├── sector_source.py   # 行业 / 概念成分
│   │   ├── return_cache.py    # N 日涨幅二进制缓存（RTR1）
│   │   ├── rps_series_cache.py# 每日 RPS 序列二进制缓存（RPS1）
│   │   ├── build_return_cache.py  # CLI：构建 N 日涨幅缓存
│   │   ├── build_rps_series.py    # CLI：构建每日 RPS 序列
│   │   ├── downloader.py / downloader_core.py  # 盘后下载
│   │   └── tdx_cache/         # 所有二进制缓存（gitignore 忽略）
│   └── strategies/BOMA/       # BOMA 策略回测引擎
├── frontend/
│   ├── index.html · main.js · main.css
│   └── echarts.min.js         # 本地 ECharts，无需联网
├── stock_data/tdxdata/tdx_output/  # 历史遗留离线 CSV 目录（已废弃，不再使用）
├── start.bat                  # 一键启动（Windows 双击）
├── start.sh                   # 一键启动（Linux / macOS / Git Bash）
└── requirements.txt           # 依赖清单
```

---

## 11. 配置说明

所有运行时配置与缓存都落在 `backend/core/tdx_cache/`：

| 文件 / 目录 | 作用 |
|-------------|------|
| `tdx_config.json` | `{"vipdoc_root": "..."}`，通达信行情根目录 |
| `stock_name_cache.json` | 股票代码→名称缓存 |
| `adjust_factors.json` | 聚合复权因子（单文件，避免数千小文件） |
| `min_cache/` | 分钟线二进制缓存（每票一个容器，以源 `.lc5` 的 mtime+size 指纹判失效） |
| `ret_cache/` | N 日涨幅二进制（stocks / industries / concepts） |
| `rps_daily/` | 每日 RPS 序列二进制 + `_meta.json` |

> 这些缓存目录已被 `.gitignore` 忽略，不会进仓库；刷新行情后按 §8 重建即可。

---

## 12. 常见问题

- **启动报 `No module named 'backend'`**：请在项目根目录（`hqaiquant/`）下运行 `uvicorn`，
  后端已把根目录加入 `sys.path`。
- **K 线返回 404**：确认通达信 vipdoc 路径已正确配置（见 §4），且已下载行情数据。仅支持通达信数据源。
- **改了后端代码不生效**：`.py` 改动必须手动重启 uvicorn；`start.sh` 默认带 `--reload` 会自动重载。
- **RPS 数据停在旧日期**：刷新通达信后，重新运行 §8 的两条 `build_*` 命令（默认增量即可）。
- **K 线 404 / 无数据**：当前仅支持通达信源；确认 vipdoc 路径已配置且已下载行情（见 §4）。
  `stock_data/tdxdata/tdx_output/` 为历史遗留的离线 CSV 目录，已废弃不再使用。
- **分钟线停在旧日期**：分钟线缓存以源 `.lc5` 文件的 `(mtime, size)` 指纹判断失效，
  通达信更新数据后指纹变化会自动重建，正常无需手工干预。若确需强制重建，在文件管理器中
  删除 `backend/core/tdx_cache/min_cache/` 下对应标的的 `.bin` 后重新请求即可。
- **复权数据拉取慢 / 受限流**：baostock 有请求间隔限制；拉一次后本地缓存 7 天，期间无需重复。
