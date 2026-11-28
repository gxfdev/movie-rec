#!/usr/bin/env bash
# ============================================================
# MovieRec 单机一键部署（使用 GitHub Actions 构建好的 GHCR 镜像）
#
# 用法：
#   bash scripts/deploy.sh --owner <你的GitHub用户名>
#   bash scripts/deploy.sh --owner gxfdev --source movielens
#   bash scripts/deploy.sh --owner gxfdev --limit 500
#   bash scripts/deploy.sh --owner gxfdev --skip-data
#
# 做的事：生成 .env（随机口令）→ 拉镜像 → 启动 → 初始化 HDFS/Hive
#         → 拉取真实数据并跑通流水线 → 健康自检
# ============================================================
set -euo pipefail
cd "$(dirname "$0")/.."

OWNER="${GHCR_OWNER:-}"
SOURCE="${DATA_SOURCE:-douban}"
TMDB_KEY="${TMDB_API_KEY:-}"
LIMIT="${DOUBAN_LIMIT:-60}"
SKIP_DATA=0
TAG="${IMAGE_TAG:-latest}"

while [ $# -gt 0 ]; do
  case "$1" in
    --owner)     OWNER="${2:-}"; shift 2 ;;
    --source)    SOURCE="${2:-douban}"; shift 2 ;;
    --tmdb-key)  TMDB_KEY="${2:-}"; shift 2 ;;
    --limit)     LIMIT="${2:-60}"; shift 2 ;;
    --tag)       TAG="${2:-latest}"; shift 2 ;;
    --skip-data) SKIP_DATA=1; shift ;;
    -h|--help)
      sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'
      exit 0 ;;
    *) echo "未知参数：$1"; exit 1 ;;
  esac
done

log() { printf '\033[1;32m[deploy]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[deploy]\033[0m %s\n' "$*"; }
die() { printf '\033[1;31m[deploy] %s\033[0m\n' "$*" >&2; exit 1; }

# ---------- 0. 前置检查 ----------
command -v docker >/dev/null || die "未安装 docker，请先安装 Docker Engine 24+"
docker compose version >/dev/null 2>&1 || die "未安装 docker compose v2 插件"
docker info >/dev/null 2>&1 || die "当前用户无 docker 权限，请执行 sudo usermod -aG docker $USER 后重新登录"

if [ -z "$OWNER" ]; then
  # 尝试从 git remote 推断
  OWNER="$(git config --get remote.origin.url 2>/dev/null | sed -n 's#.*[:/]\([^/]*\)/[^/]*\.git#\1#p' | head -1 || true)"
fi
[ -n "$OWNER" ] || die "缺少 --owner 参数，例如：bash scripts/deploy.sh --owner your-github-name"

OWNER="$(printf '%s' "$OWNER" | tr '[:upper:]' '[:lower:]')"

# ---------- 1. 生成 .env ----------
gen_secret() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 16
  else
    od -An -tx1 -N16 /dev/urandom | tr -d ' \n'
  fi
}

if [ -f .env ]; then
  warn ".env 已存在，保留现有口令，仅更新镜像地址"
else
  log "生成 .env（随机口令）"
  cp .env.ghcr.example .env
  chmod 600 .env
  sed -i "s|^MYSQL_ROOT_PASSWORD=.*|MYSQL_ROOT_PASSWORD='$(gen_secret)'|" .env
  sed -i "s|^MYSQL_PASSWORD=.*|MYSQL_PASSWORD='$(gen_secret)'|" .env
  sed -i "s|^REDIS_PASSWORD=.*|REDIS_PASSWORD='$(gen_secret)'|" .env
  sed -i "s|^JWT_SECRET=.*|JWT_SECRET=$(gen_secret)$(gen_secret)|" .env
  sed -i "s|^USER_HASH_SALT=.*|USER_HASH_SALT=$(gen_secret)|" .env
fi

sed -i "s|^APP_IMAGE=.*|APP_IMAGE=ghcr.io/${OWNER}/movie-rec-app:${TAG}|" .env
sed -i "s|^WEB_IMAGE=.*|WEB_IMAGE=ghcr.io/${OWNER}/movie-rec-web:${TAG}|" .env
[ -n "$TMDB_KEY" ] && sed -i "s|^TMDB_API_KEY=.*|TMDB_API_KEY=${TMDB_KEY}|" .env
sed -i "s|^DOUBAN_LIMIT=.*|DOUBAN_LIMIT=${LIMIT}|" .env
sed -i "s|^DATA_SOURCE=.*|DATA_SOURCE=${SOURCE}|" .env

set -a; source .env; set +a

# ---------- 2. 拉镜像 ----------
log "拉取镜像 ${APP_IMAGE}"
if ! docker compose pull api web 2>/dev/null; then
  die "拉取失败。若是私有 Package，请先执行：
    echo \$GITHUB_PAT | docker login ghcr.io -u ${OWNER} --password-stdin
  或到 GitHub → Packages → 该包 → Package settings 将可见性改为 public"
fi

# ---------- 3. 启动 ----------
log "启动容器"
docker compose up -d --no-build

log "等待 HDFS / Hive 就绪（首次 2~3 分钟）"
bash scripts/bootstrap.sh

# ---------- 4. 真实数据 ----------
if [ "$SKIP_DATA" -eq 1 ]; then
  warn "已跳过数据初始化（--skip-data）。系统可启动，但推荐结果为空。"
else
  log "拉取真实数据：source=$SOURCE"
  bash scripts/fetch_data.sh "" "$SOURCE"
fi

# ---------- 5. 自检 ----------
log "健康检查"
bash scripts/healthcheck.sh || warn "部分检查项未通过，请查看上面的 [FAIL] 行"

echo ""
log "部署完成"
echo "  Web      http://<服务器IP>:${WEB_PORT}/"
echo "  API 文档  http://<服务器IP>:${API_PORT}/docs"
echo "  常用命令  docker compose ps / docker compose logs -f api / bash scripts/healthcheck.sh"
