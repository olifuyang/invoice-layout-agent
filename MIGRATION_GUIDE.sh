#!/usr/bin/env bash
# ============================================================================
# 报销凭据 A4 智能布局打印智能体 - 正式环境迁移部署脚本
# ============================================================================
# 本脚本用于在"无网络"的正式环境中从离线包安装并启动服务。
#
# 前置条件：
#   1. 正式环境已安装 Python 3.12+（与打包环境一致）
#   2. 正式环境已安装 uv（如未安装，见下方说明）
#   3. 已将整个 invoice-layout-agent/ 目录拷贝到正式环境
#
# uv 安装（如正式环境无 uv 且无网络）：
#   可从 https://github.com/astral-sh/uv/releases 下载对应平台的 uv 二进制
#   放到 PATH 中即可。或在有网络的环境下载后随包一起拷贝。
#
# 用法：
#   chmod +x MIGRATION_GUIDE.sh
#   ./MIGRATION_GUIDE.sh install   # 安装依赖（离线）
#   ./MIGRATION_GUIDE.sh test      # 运行全模块测试
#   ./MIGRATION_GUIDE.sh serve     # 启动 API 服务
#   ./MIGRATION_GUIDE.sh smoke     # 冒烟测试（启动后另开终端运行）
# ============================================================================
set -e

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"

OFFLINE_DIR="$PROJECT_DIR/offline_wheels"
REQ_FILE="$PROJECT_DIR/requirements.txt"

# 颜色
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m'

info()  { echo -e "${CYAN}[INFO]${NC} $1"; }
ok()    { echo -e "${GREEN}[OK]${NC} $1"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $1"; }

# ----------------------------------------------------------------------------
# 安装依赖（离线）
# ----------------------------------------------------------------------------
do_install() {
    info "离线安装依赖到 uv 虚拟环境..."

    if [ ! -d "$OFFLINE_DIR" ]; then
        echo "错误：离线包目录不存在: $OFFLINE_DIR"
        exit 1
    fi

    if [ ! -f "$REQ_FILE" ]; then
        echo "错误：requirements.txt 不存在: $REQ_FILE"
        exit 1
    fi

    # 创建虚拟环境（如不存在）—— 必须用 Python 3.12，离线 wheels 按 cp312 编译
    if [ ! -d ".venv" ]; then
        info "创建虚拟环境 .venv (Python 3.12)..."
        if command -v python3.12 &>/dev/null; then
            uv venv --python 3.12
        else
            warn "未找到 python3.12，尝试用默认 Python 创建..."
            warn "注意：离线 wheels 按 Python 3.12 (cp312) 编译，其他版本可能安装失败"
            uv venv
        fi
    fi

    # 离线安装分两步：
    #   1) 先装 setuptools+wheel（rectpack 是源码包，需要 setuptools 来构建）
    #   2) 再装其余依赖（--no-build-isolation 复用上一步的 setuptools）
    info "步骤 1/3：安装构建工具（setuptools/wheel）..."
    uv pip install --no-index --find-links "$OFFLINE_DIR" setuptools wheel

    info "步骤 2/3：从 $OFFLINE_DIR 安装依赖（--no-build-isolation）..."
    uv pip install --no-index --find-links "$OFFLINE_DIR" --no-build-isolation -r "$REQ_FILE"

    # 安装项目本身（editable 模式，--no-build-isolation 复用已装的 setuptools）
    info "步骤 3/3：安装项目本身（editable）..."
    uv pip install --no-index --find-links "$OFFLINE_DIR" --no-build-isolation -e .

    ok "依赖安装完成"
    echo
    info "已安装的包："
    uv pip list 2>/dev/null | head -40
}

# ----------------------------------------------------------------------------
# 运行测试
# ----------------------------------------------------------------------------
do_test() {
    info "运行全模块综合测试..."
    uv run python run_all_tests.py
}

# ----------------------------------------------------------------------------
# 启动 API 服务
# ----------------------------------------------------------------------------
do_serve() {
    info "启动 FastAPI 服务..."
    echo
    echo "  API 文档：http://localhost:8000/docs"
    echo "  健康检查：http://localhost:8000/api/health"
    echo "  按 Ctrl+C 停止"
    echo
    uv run uvicorn src.api.server:app --host 0.0.0.0 --port 8000
}

# ----------------------------------------------------------------------------
# 冒烟测试（服务启动后调用）
# ----------------------------------------------------------------------------
do_smoke() {
    info "冒烟测试（要求服务已启动在 localhost:8000）..."
    echo "  GET /api/health"
    curl -s http://localhost:8000/api/health | python3 -m json.tool 2>/dev/null || curl -s http://localhost:8000/api/health
    echo
    echo "  GET /api/printers"
    curl -s http://localhost:8000/api/printers | python3 -m json.tool 2>/dev/null || curl -s http://localhost:8000/api/printers
    echo
    echo "  GET / (根路径)"
    curl -s http://localhost:8000/ | python3 -m json.tool 2>/dev/null || curl -s http://localhost:8000/
    echo
    ok "冒烟测试完成"
}

# ----------------------------------------------------------------------------
# 主入口
# ----------------------------------------------------------------------------
case "${1:-}" in
    install) do_install ;;
    test)    do_test ;;
    serve)   do_serve ;;
    smoke)   do_smoke ;;
    *)
        echo "用法: $0 {install|test|serve|smoke}"
        echo
        echo "  install  离线安装依赖"
        echo "  test     运行全模块测试"
        echo "  serve    启动 API 服务"
        echo "  smoke    冒烟测试（需先启动 serve）"
        echo
        echo "典型流程:"
        echo "  1. $0 install   # 一次性安装"
        echo "  2. $0 test      # 验证安装"
        echo "  3. $0 serve     # 启动服务"
        echo "  4. $0 smoke     # 另开终端冒烟测试"
        exit 1
        ;;
esac
