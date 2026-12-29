#!/usr/bin/env bash
# Bandi FDE 跨平台一键安装与构建脚本（macOS Apple Silicon/Intel & Linux）
# 用法：
#   bash scripts/install.sh                # 完整安装 Python 锁依赖 + 双前端构建 + 可选 Rust bandi-edge + 体检
#   bash scripts/install.sh --skip-ui      # 跳过双前端构建（仅后端与 Rust）
#   bash scripts/install.sh --skip-rust    # 跳过 Rust 编译（使用纯 Python 回退）
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

# macOS Apple Silicon / Intel 常见工具链路径补齐（非交互 shell 经常缺失）
for p in "/opt/homebrew/bin" "/usr/local/bin" "${HOME}/.local/bin" "${HOME}/.cargo/bin" "${HOME}/.orbstack/bin"; do
  if [ -d "${p}" ] && [[ ":${PATH}:" != *":${p}:"* ]]; then
    export PATH="${p}:${PATH}"
  fi
done

SKIP_UI=0
SKIP_RUST=0
WITH_POSTGRES=0
for arg in "$@"; do
  case "${arg}" in
    --skip-ui) SKIP_UI=1 ;;
    --skip-rust) SKIP_RUST=1 ;;
    --postgres) WITH_POSTGRES=1 ;;
    -h|--help)
      echo "Usage: bash scripts/install.sh [--skip-ui] [--skip-rust] [--postgres]"
      exit 0
      ;;
    *)
      echo "[bandi-install] Unknown option: ${arg}" >&2
      exit 2
      ;;
  esac
done

OS_NAME="$(uname -s)"
ARCH_NAME="$(uname -m)"
echo "============================================================"
echo "  班底 Bandi FDE · 跨平台一键安装 (${OS_NAME}/${ARCH_NAME})"
echo "  仓库路径: ${REPO_ROOT}"
echo "============================================================"

cd "${REPO_ROOT}"

# 1. Python 锁依赖安装（优先 uv，缺失时回退 python3 venv）
if command -v uv >/dev/null 2>&1; then
  echo "[1/4] 使用 uv sync --locked 同步 Python 环境..."
  if [ "${WITH_POSTGRES}" -eq 1 ]; then
    uv sync --locked --extra postgres
  else
    uv sync --locked
  fi
  PY_BIN="${REPO_ROOT}/.venv/bin/python"
else
  echo "[1/4] 未检测到 uv，尝试使用 python3 建设本地 .venv（建议安装 uv 以获得锁版本加速）..."
  if ! command -v python3 >/dev/null 2>&1; then
    echo "[ERROR] 未找到 uv 或 python3（要求 Python >= 3.12）" >&2
    exit 1
  fi
  python3 -m venv "${REPO_ROOT}/.venv"
  PY_BIN="${REPO_ROOT}/.venv/bin/python"
  "${PY_BIN}" -m pip install --upgrade pip >/dev/null
  if [ "${WITH_POSTGRES}" -eq 1 ]; then
    "${PY_BIN}" -m pip install -e ".[postgres]"
  else
    "${PY_BIN}" -m pip install -e .
  fi
fi

# 2. 双前端构建（fde-ui + fde-portal）
if [ "${SKIP_UI}" -eq 0 ]; then
  if ! command -v npm >/dev/null 2>&1; then
    echo "[ERROR] 未检测到 Node.js / npm（要求 Node >= 22）；如仅跑后端可传 --skip-ui" >&2
    exit 1
  fi
  echo "[2/4] 安装并构建内部工作台 fde-ui..."
  (cd "${REPO_ROOT}/fde-ui" && npm ci --no-audit --no-fund && npm run build)
  echo "[2/4] 安装并构建客户门户 fde-portal..."
  (cd "${REPO_ROOT}/fde-portal" && npm ci --no-audit --no-fund && npm run build)
  node "${REPO_ROOT}/scripts/check_frontend_budgets.mjs"
else
  echo "[2/4] 已跳过双前端构建 (--skip-ui)"
fi

# 3. 零依赖原生 Rust bandi-edge 离线编译（可选，缺失 cargo 自动退化至纯 Python 同构回退）
if [ "${SKIP_RUST}" -eq 0 ]; then
  if command -v cargo >/dev/null 2>&1; then
    echo "[3/4] 离线编译原生零依赖 Rust bandi-edge..."
    (cd "${REPO_ROOT}/rust/bandi-edge" && cargo test --offline -q && cargo build --release --offline)
    "${REPO_ROOT}/rust/bandi-edge/target/release/bandi-edge" version
  else
    echo "[3/4] 未检测到 Rust cargo：已自动跳过原生加速编译（运行时将 100% 透明回退纯 Python 引擎）"
  fi
else
  echo "[3/4] 已跳过 Rust 编译 (--skip-rust)"
fi

# 4. 宿主机与边缘运行时体检（预先初始化默认 solo 数据目录，确保全新克隆目录 data_dir_rw 检查为绿）
echo "[4/4] 执行跨平台环境体检 (bandi doctor)..."
mkdir -p "${REPO_ROOT}/var/bandi-solo"
"${PY_BIN}" "${REPO_ROOT}/scripts/bandi.py" doctor --no-probe-llm

echo "============================================================"
echo "  安装完成！启动命令："
echo "    ${REPO_ROOT}/.venv/bin/bandi up --profile solo"
echo "  或："
echo "    ${PY_BIN} scripts/bandi.py up --profile solo"
echo "============================================================"
