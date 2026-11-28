#!/usr/bin/env bash
# ============================================================
# 本地开发环境体检（Windows + WSL2 专用）
#
# 只读检查，不修改任何系统状态。生产 Linux 服务器不需要跑这个，
# 直接用 scripts/bootstrap.sh / quickstart.sh。
#
# 用法（在 WSL 的 Ubuntu 里执行）：
#   bash scripts/wsl-check.sh
#   bash scripts/wsl-check.sh /home/gxf/movie-rec    # 指定项目路径
# ============================================================
set -uo pipefail

RED=$'\033[31m'; GRN=$'\033[32m'; YEL=$'\033[33m'; DIM=$'\033[2m'; RST=$'\033[0m'
ok()   { printf '%s  OK  %s %s\n' "$GRN" "$RST" "$*"; }
warn() { printf '%s WARN %s %s\n' "$YEL" "$RST" "$*"; }
bad()  { printf '%s FAIL %s %s\n' "$RED" "$RST" "$*"; }
info() { printf '%s       %s\n' "$DIM" "$*"; }

FAILS=0
PROJ="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"

echo "============================================================"
echo " MovieRec 本地环境体检"
echo " 项目路径: $PROJ"
echo " 时间: $(date '+%F %T %Z')"
echo "============================================================"
echo

# ---------- 1. 是否在 WSL ----------
echo "[1/8] 运行环境"
if grep -qiE 'microsoft|wsl' /proc/version 2>/dev/null; then
  ok "WSL2 环境（$(. /etc/os-release 2>/dev/null && echo "$PRETTY_NAME")）"
  IS_WSL=1
else
  ok "原生 Linux（$(. /etc/os-release 2>/dev/null && echo "$PRETTY_NAME")）"
  IS_WSL=0
fi
info "内核 $(uname -r)"

# ---------- 2. Docker 引擎 ----------
echo
echo "[2/8] Docker 引擎"
if ! command -v docker >/dev/null 2>&1; then
  bad "未安装 docker CLI"
  info "Ubuntu: sudo apt install -y docker.io docker-compose-plugin"
  FAILS=$((FAILS+1))
elif docker info >/dev/null 2>&1; then
  ok "daemon 可达，Server $(docker version --format '{{.Server.Version}}' 2>/dev/null)"
elif [ -S /var/run/docker.sock ]; then
  bad "socket 存在（docker 服务在跑）但当前用户 '$USER' 不在 docker 组"
  info "修复: sudo usermod -aG docker \$USER  然后 wsl --shutdown 再重新进入"
  FAILS=$((FAILS+1))
else
  bad "daemon 不可达（服务未启动且 socket 不存在）"
  info "修复: sudo systemctl enable --now docker"
  info "     sudo usermod -aG docker \$USER && wsl --shutdown"
  FAILS=$((FAILS+1))
fi

# ---------- 3. Compose ----------
echo
echo "[3/8] Docker Compose"
if docker compose version >/dev/null 2>&1; then
  ok "$(docker compose version 2>/dev/null | head -1)"
  # 没有 .env 时用 .env.example 占位校验，否则 mem_limit 会因变量为空而报 invalid size
  ENVF=""
  [ -f "$PROJ/.env" ] || ENVF="--env-file $PROJ/.env.example"
  if (cd "$PROJ" && docker compose $ENVF config -q 2>/dev/null); then
    ok "配置校验通过${ENVF:+（用 .env.example 占位，.env 尚未创建）}"
  else
    bad "docker compose config 校验未通过"
    info "手工排查: cd $PROJ && docker compose $ENVF config | head -30"
    FAILS=$((FAILS+1))
  fi
else
  bad "docker compose 插件缺失"
  info "sudo apt install -y docker-compose-plugin"
  FAILS=$((FAILS+1))
fi

# ---------- 4. 项目路径是否在跨文件系统挂载点 ----------
echo
echo "[4/8] 项目路径文件系统"
FS_TYPE=$(df -T "$PROJ" 2>/dev/null | awk 'NR==2{print $2}')
MOUNT=$(df "$PROJ" 2>/dev/null | awk 'NR==2{print $6}')
case "$PROJ" in
  /mnt/*)
    bad "项目位于 $PROJ（$FS_TYPE 挂载在 $MOUNT —— Windows 盘）"
    info "HDFS/MySQL/PG 数据卷走 9p 会权限异常、性能极差，DataNode 常起不来"
    info "修复: cp -a \"$PROJ\" ~/movie-rec && cd ~/movie-rec"
    FAILS=$((FAILS+1))
    ;;
  *)
    ok "ext4 原生路径（$FS_TYPE @ $MOUNT）"
    ;;
esac
AVAIL_GB=$(df -BG "$PROJ" 2>/dev/null | awk 'NR==2{gsub("G","",$4); print $4}')
if [ -n "${AVAIL_GB:-}" ] && [ "$AVAIL_GB" -lt 40 ] 2>/dev/null; then
  warn "剩余 ${AVAIL_GB} GB，镜像 + 数据卷建议 ≥ 40 GB"
else
  ok "剩余 ${AVAIL_GB:-?} GB"
fi

# ---------- 5. 内存 ----------
echo
echo "[5/8] 内存"
MEM_TOTAL_GB=$(awk '/MemTotal/{printf "%.1f", $2/1024/1024}' /proc/meminfo)
MEM_AVAIL_GB=$(awk '/MemAvailable/{printf "%.1f", $2/1024/1024}' /proc/meminfo)
if awk "BEGIN{exit !($MEM_TOTAL_GB >= 8)}"; then
  ok "总量 ${MEM_TOTAL_GB} GB（建议 8~16 GB，稳态占用 6~8 GB）"
else
  bad "总量 ${MEM_TOTAL_GB} GB，低于 8 GB 最低要求"
  FAILS=$((FAILS+1))
fi
if awk "BEGIN{exit !($MEM_AVAIL_GB >= 6)}"; then
  ok "可用 ${MEM_AVAIL_GB} GB"
else
  warn "可用仅 ${MEM_AVAIL_GB} GB，启动前先关掉占内存的程序"
fi
if [ "$IS_WSL" = 1 ] && awk "BEGIN{exit !($MEM_TOTAL_GB < 20)}"; then
  info "WSL 默认取物理内存的 50%。想调大在 Windows 侧建 %USERPROFILE%\\.wslconfig："
  info "  [wsl2]"
  info "  memory=20GB"
  info "  processors=8"
  info "  然后 PowerShell 里执行 wsl --shutdown 再重进"
fi

# ---------- 6. CPU ----------
echo
echo "[6/8] CPU"
CORES=$(nproc)
if [ "$CORES" -ge 4 ]; then
  ok "${CORES} 核"
else
  warn "${CORES} 核，Hive on MR 建议 ≥ 4 核"
fi

# ---------- 7. 端口 ----------
echo
echo "[7/8] 端口占用（8080 / 8000）"
port_check() {
  local p=$1
  if command -v ss >/dev/null 2>&1; then
    if ss -ltn 2>/dev/null | awk '{print $4}' | grep -qE "[:.]${p}$"; then
      bad "端口 $p 已被占用"; info "$(ss -ltnp 2>/dev/null | grep -E "[:.]${p}\b" | head -1)"; return 1
    fi
  elif command -v netstat >/dev/null 2>&1; then
    if netstat -ltn 2>/dev/null | awk '{print $4}' | grep -qE "[:.]${p}$"; then
      bad "端口 $p 已被占用"; return 1
    fi
  fi
  ok "端口 $p 空闲"; return 0
}
port_check 8080 || FAILS=$((FAILS+1))
port_check 8000 || FAILS=$((FAILS+1))
info "冲突时改 .env 的 WEB_PORT / API_PORT"

# ---------- 8. 项目文件完整性 ----------
echo
echo "[8/8] 项目文件"
for f in docker-compose.yml .env.example app/Dockerfile conf/app/config.yaml \
         sql/01_schema.hql scripts/quickstart.sh scripts/fetch_data.sh; do
  if [ -f "$PROJ/$f" ]; then ok "$f"; else bad "缺文件 $f"; FAILS=$((FAILS+1)); fi
done
if [ -f "$PROJ/.env" ]; then
  ok ".env 已存在"
  if grep -qE '^(JWT_SECRET|USER_HASH_SALT)=change-me' "$PROJ/.env"; then
    warn ".env 里 JWT_SECRET / USER_HASH_SALT 还是模板默认值"
    info "bash scripts/deploy.sh 会自动生成，或手工 openssl rand -hex 32"
  fi
else
  warn ".env 不存在（quickstart.sh 会提示，或先 cp .env.example .env）"
fi

# ---------- 汇总 ----------
echo
echo "============================================================"
if [ "$FAILS" -eq 0 ]; then
  printf '%s全部通过，可以启动：%s\n' "$GRN" "$RST"
  echo "  cd $PROJ"
  echo "  bash scripts/quickstart.sh"
else
  printf '%s有 %d 项需要处理（见上方 FAIL）%s\n' "$RED" "$FAILS" "$RST"
fi
echo "============================================================"
exit "$FAILS"
