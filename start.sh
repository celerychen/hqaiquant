#!/bin/bash
# 启动 HQAIQuant 量化交易平台
# 使用 tdx2026 环境（已含 fastapi / baostock / pytdx / pypinyin / pandas / numpy / uvicorn）

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# 自动选择 conda 环境（优先 tdx2026），并兼容 Windows / Linux 路径
CONDA_BASE="$HOME/miniconda3"
if [ -d "$CONDA_BASE/envs/tdx2026" ]; then
    ENV_NAME="tdx2026"
elif [ -d "$CONDA_BASE/envs/hqaiquant" ]; then
    ENV_NAME="hqaiquant"
else
    echo "❌ 错误: 未找到 tdx2026 或 hqaiquant conda 环境!"
    exit 1
fi

UVC_BIN="$CONDA_BASE/envs/$ENV_NAME/bin/uvicorn"      # Linux / macOS
UVC_WIN="$CONDA_BASE/envs/$ENV_NAME/Scripts/uvicorn.exe"  # Windows (Git Bash)

if [ -f "$UVC_WIN" ]; then
    UVICORN="$UVC_WIN"
elif [ -f "$UVC_BIN" ]; then
    UVICORN="$UVC_BIN"
else
    echo "❌ 错误: 环境 $ENV_NAME 中未找到 uvicorn!"
    exit 1
fi

LOG_FILE="/tmp/hqaiquant.log"
PORT=8888

echo ""
echo "================================================"
echo "  HQAIQuant 量化交易平台"
echo "================================================"
echo ""
echo "  环境: $ENV_NAME"
echo "  后端: http://localhost:$PORT"
echo "  前端: http://localhost:$PORT  (同域)"
echo "  日志: $LOG_FILE"
echo ""
echo "  按 Ctrl+C 停止服务"
echo "================================================"
echo ""

# 停止旧服务（如果端口被占用）—— 兼容 Windows(Git Bash) / Linux
if command -v lsof >/dev/null 2>&1; then
    if lsof -ti:$PORT > /dev/null 2>&1; then
        echo "⚠️  端口 $PORT 已被占用，正在停止旧服务..."
        lsof -ti:$PORT | xargs kill -9 2>/dev/null || true
        sleep 1
        echo "✅ 旧服务已停止"
    fi
elif command -v netstat >/dev/null 2>&1; then
    PID=$(netstat -ano 2>/dev/null | grep ":$PORT " | awk '{print $5}' | head -1)
    if [ -n "$PID" ]; then
        echo "⚠️  端口 $PORT 已被占用 (PID=$PID)，正在停止旧服务..."
        taskkill //F //PID "$PID" 2>/dev/null || true
        sleep 1
        echo "✅ 旧服务已停止"
    fi
fi

# 启动后端服务（后台运行）
echo "🚀 正在启动后端服务..."
nohup "$UVICORN" backend.api.main:app \
    --host 0.0.0.0 \
    --port $PORT \
    --reload \
    > "$LOG_FILE" 2>&1 &

PID=$!
echo "   进程 PID: $PID"

# 等待服务启动（最多 15 秒）
echo "⏳ 等待服务启动..."
for i in $(seq 1 15); do
    sleep 1
    if curl -s "http://localhost:$PORT/docs" > /dev/null 2>&1; then
        echo ""
        echo "✅ 后端服务启动成功!"
        echo ""
        echo "   API 文档: http://localhost:$PORT/docs"
        echo "   前端页面: http://localhost:$PORT"
        echo ""
        echo "📋 实时日志（按 Ctrl+C 退出）:"
        echo "================================================"
        tail -f "$LOG_FILE"
        exit 0
    fi
    echo -n "."
done

# 超时：检查日志是否有错误
echo ""
echo "❌ 服务启动超时，检查日志..."
tail -20 "$LOG_FILE"
exit 1
