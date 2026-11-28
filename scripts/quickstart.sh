#!/usr/bin/env bash
# 一键部署（本地构建镜像）：初始化 → 启动 → 拉取真实数据 → 健康检查
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
  echo "[quickstart] 已生成 .env。"
  echo "[quickstart] 请先修改 MYSQL_ROOT_PASSWORD / MYSQL_PASSWORD / REDIS_PASSWORD /"
  echo "             JWT_SECRET / USER_HASH_SALT，然后重新执行本脚本。"
  echo "[quickstart] 可选：填入 TMDB_API_KEY 启用实时榜单与海报；不填则使用 MovieLens 真实评分集。"
  exit 0
fi

set -a; source .env; set +a

echo "[quickstart] 1/4 构建应用镜像（首次约 3~6 分钟）"
docker compose build api crawler web

echo "[quickstart] 2/4 启动基础设施并初始化 HDFS / Hive"
bash scripts/bootstrap.sh

echo "[quickstart] 3/4 拉取真实数据并跑通流水线"
bash scripts/fetch_data.sh "" "${DATA_SOURCE:-movielens}"

echo "[quickstart] 4/4 健康检查"
bash scripts/healthcheck.sh

echo ""
echo "[quickstart] 完成。"
echo "  Web      http://localhost:${WEB_PORT:-8080}/"
echo "  API 文档  http://localhost:${API_PORT:-8000}/docs"
echo "  热门榜    curl -s 'http://127.0.0.1:${API_PORT:-8000}/api/v1/hot?size=5'"
