# MovieRec · 基于 Hadoop + Hive 的单机电影推荐系统

一套在**一台 Linux 主机**上用 Docker Compose 完整落地的电影推荐系统：
真实数据接入 → HDFS/Hive 四层数仓 → ItemCF + 内容相似 + 热度融合 → MySQL/Redis 在线服务 → FastAPI → Web。

> **数据全部来自真实可用的公开数据源**：TMDB 官方 API（实时榜单/元数据）与 GroupLens MovieLens（真实用户评分）。
> 仓库内不存在任何虚构片单、硬编码样例数据或"生成假数据"的脚本。
> 所有推荐结果都能追溯到具体的影片 ID、评分记录与数据来源。

![架构](docs/architecture.svg)

---

## 1. 数据来源

| 数据源 | 提供什么 | 是否需 Key | 更新方式 | 许可 |
|---|---|---|---|---|
| **TMDB API v3** | 片名/原名/上映日期/片长/类型/国家/语言、导演/编剧/演员、IMDb ID、海报、简介、评分与评分人数 | ✅ 免费申请 | 官方 `trending` / `now_playing` / `popular` 榜单，每日同步即"实时更新" | 遵守 [TMDB 使用条款](https://www.themoviedb.org/documentation/api/terms-of-use)，需署名 |
| **MovieLens**（GroupLens） | 真实用户-影片-评分矩阵（默认 ml-latest-small：610 用户 / 9.7k 影片 / 10 万条评分） | ❌ 无需 | 官方数据包，按需重新下载 | 研究用途，禁止商用/再分发 |
| **豆瓣页面爬虫**（可选，默认不启用） | 中文片名、豆瓣评分、短评星级 | ❌ | 遵守 `robots.txt`，限速 1 req/3s | 仅在确认目标站点条款允许时使用 |

**为什么必须组合两个源**：协同过滤需要"谁给哪部片打了多少分"的矩阵，站点页面不提供逐用户评分，只能靠 MovieLens；
而海报、简介、演职员、实时新片只能靠 TMDB。两者通过 `links.csv` 的 `tmdbId` 天然对齐，无需人工映射。

数据流：

```
TMDB API ─┐                                ┌─→ ads.rec_result ─→ MySQL ─┐
          ├─→ datasource.sync ─→ ODS TSV ─→ HDFS ─→ Hive ODS ─→ ETL ─→ DWD/DWS ─→ rec.train ─→ Redis ─→ FastAPI ─→ Web
MovieLens ┘        (WebHDFS)                          │                                     │
                                                      └──────────── crawler（可选）──────────┘
```

---

## 2. 架构与容器

```
                       ┌──────────────── 单台 Linux 主机 ────────────────┐
   浏览器 ──:8080─────► │ web(nginx) ──► api(fastapi) ──┬─► mysql        │
          ──:8000─────► │                              ├─► redis        │
                       │                              └─► hive-server  │
                       │  crawler / etl / recommender ──► HDFS + Hive   │
                       │  namenode · datanode · metastore · postgres     │
                       └────────────────────────────────────────────────┘
```

| 端口 | 服务 | 暴露范围 |
|---|---|---|
| `8080` | Web（Nginx + SPA） | 公网 |
| `8000` | REST API（FastAPI，`/docs` 可交互） | 公网 |
| 9870 / 9000 / 9864 | HDFS NameNode UI / RPC / DataNode UI | 仅 `127.0.0.1` |
| 10000 / 10002 / 9083 / 5432 | HiveServer2 / Web UI / Metastore / PostgreSQL | 仅 `127.0.0.1` |
| 3306 / 6379 | MySQL / Redis | 仅 `127.0.0.1` |

常驻容器 10 个：`namenode`、`datanode`、`hive-metastore-postgresql`、`hive-metastore`、`hive-server`、`mysql`、`redis`、`api`、`crawler`、`web`。
任务容器 2 个（`profiles: ["jobs"]`，默认不启动）：`etl`、`recommender`。

---

## 3. 目录结构

```
movie-rec/
├── docker-compose.yml              # 全部编排（本地 build 与 GHCR 镜像共用）
├── .env.example                    # 本地构建部署变量模板
├── .env.ghcr.example               # GHCR 镜像一键部署变量模板
├── Makefile                        # make init / build / up / data / health
├── FILE-MANIFEST.md                # 交付清单：逐文件职责 + 需替换的配置项汇总
├── conf/
│   ├── hadoop.env                  # HDFS 配置（WebHDFS、副本数=1、权限）
│   ├── app/config.yaml             # 爬虫/推荐/API/数据源可调参数（唯一配置源）
│   └── nginx/default.conf          # 反向代理、SPA 回退、gzip
├── sql/
│   ├── 01_schema.hql               # ODS/DWD/DWS/ADS 四层建表（18 张表）
│   ├── 02_etl.hql                  # 清洗、去重、贝叶斯加权、DQ 报告
│   ├── 03_ads_load.hql             # Staging → ADS
│   └── mysql/init.sql              # 业务库建表 + 演示账号表结构
├── app/                            # 应用镜像（Python 3.11）
│   ├── Dockerfile                  # 构建上下文=仓库根
│   ├── requirements.txt
│   ├── datasource/                 # ★ 真实数据源：tmdb.py / movielens.py / sync.py
│   ├── crawler/                    # 可选抓取源：parser.py / run.py / scheduler.py
│   ├── etl/run.py                  # 通过 HiveServer2 执行 HQL
│   ├── rec/                        # features.py / model.py / train.py / warm_cache.py
│   ├── api/                        # main.py / routes.py / services.py / schemas.py
│   └── common/                     # config/hive/mysql/redis/client/webhdfs/security/schema/tasks
├── web/                            # Web 镜像（Nginx + 原生 SPA，无构建步骤）
├── scripts/
│   ├── quickstart.sh               # 一键：构建→初始化→真实数据→自检
│   ├── deploy.sh                   # ★ 一键：GHCR 镜像部署（自动生成 .env）
│   ├── wsl-check.sh                # Windows + WSL2 本地环境体检（8 项）
│   ├── fetch_data.sh               # 拉真实数据 + 跑通 ETL→推荐→缓存
│   ├── bootstrap.sh                # HDFS 目录 + Hive 建表 + 启动全部服务
│   ├── load_partitions.sh          # 为 ODS/Staging 挂 dt 分区
│   ├── pipeline_daily.sh           # 日调度流水线
│   ├── rerun.sh                    # 按 dt 重跑 fetch/etl/rec/ads/cache
│   ├── healthcheck.sh / backup.sh
├── tests/                          # 单元测试（数据源映射、解析、模型、SQL、安全）
├── docs/                           # 需求文档 / 部署文档 / 架构图
└── .github/workflows/
    ├── ci.yml                      # 编译 + 单测 + compose 校验
    └── publish.yml                 # 构建并推送 app/web 镜像到 GHCR
```

---

## 4. 需要你提前配置的参数

复制模板后**必须修改**的项（其余保持默认即可）：

```bash
cp .env.example .env && chmod 600 .env
```

| 变量 | 必填 | 说明 | 生成方式 |
|---|:--:|---|---|
| `MYSQL_ROOT_PASSWORD` | ✅ | MySQL root 口令，**首次启动后不可改** | `openssl rand -hex 16` |
| `MYSQL_PASSWORD` | ✅ | 业务账号 `movie` 的口令 | 同上 |
| `REDIS_PASSWORD` | ✅ | Redis 口令 | 同上 |
| `JWT_SECRET` | ✅ | 登录 Token 签名密钥，建议 ≥32 字符 | `openssl rand -hex 32` |
| `USER_HASH_SALT` | ✅ | 用户标识哈希盐，**上线后不可更换**（换了历史评分全部对不上） | `openssl rand -hex 16` |
| `TMDB_API_KEY` | 二选一 | 用 `DATA_SOURCE=movielens` 时可不填；要用实时榜单/海报则必填 | [申请地址](https://www.themoviedb.org/settings/api) |
| `DATA_SOURCE` | 建议 | `movielens`（默认，无 Key 可用）/ `tmdb` / `both` | — |
| `APP_IMAGE` / `WEB_IMAGE` | GHCR 部署必填 | `ghcr.io/<用户名>/movie-rec-app:latest` 等 | 见第 6 节 |
| `WEB_PORT` / `API_PORT` | 可选 | 默认 8080 / 8000，冲突时改这里 | — |
| `MOVIELENS_MIN_RATINGS` | 可选 | 影片至少被评分多少次才入库，默认 20 | — |

> 最小可运行配置 = 填好 5 个口令/盐 + 保持 `DATA_SOURCE=movielens`。
> `scripts/deploy.sh` 会自动为这 5 项生成随机值，无需手工填。

---

## 5. 部署方式 A：本地构建镜像

### 5.0 Windows 本地开发（WSL2）

不想买 Linux 服务器，可以在 Windows 上用 WSL2 跑整套。要求 WSL2 + Ubuntu 22.04+，
**不需要 Docker Desktop**——直接在 Ubuntu 里装 Docker Engine 更轻：

```powershell
wsl --install -d Ubuntu-22.04          # 已装可跳过
```

```bash
# 以下在 WSL 的 Ubuntu 里执行
sudo apt update && sudo apt install -y docker.io docker-compose-plugin openssl
sudo systemctl enable --now docker
sudo usermod -aG docker $USER
```

然后在 **PowerShell 里执行 `wsl --shutdown`**，重新进入 WSL 让 docker 组生效。

```bash
# 关键：项目必须在 ext4 上，不能留在 /mnt/c
cp -a /mnt/c/Users/<你>/path/to/movie-rec ~/movie-rec
cd ~/movie-rec
bash scripts/wsl-check.sh        # 环境体检，8 项全 OK 再往下
bash scripts/quickstart.sh
```

访问 `http://localhost:8080/`（WSL2 会自动把端口映射到 Windows 的 localhost）。

WSL 特有注意点：

| 项 | 说明 |
|---|---|
| 项目位置 | **必须在 `~/` 下**。`/mnt/c` 是 9p 挂载，HDFS/PG/MySQL 数据卷会权限错乱、DataNode 起不来 |
| 内存 | WSL 默认只给物理内存的 50%。在 `%USERPROFILE%\.wslconfig` 里加 `[wsl2]` + `memory=20GB`，然后 `wsl --shutdown` |
| 系统盘 | `docker compose down -v` 才能释放 HDFS 数据卷；WSL 的 `ext4.vhdx` 只增不减，必要时 `wsl --manage Ubuntu-22.04 --resize` 或 `Optimize-VHD` |
| 开机自启 | WSL 不会自启，每次开机后进 WSL 跑 `docker compose up -d` |

### 5.1 环境要求（Linux 服务器）

- Linux（Ubuntu 22.04/24.04、CentOS Stream 9 均可），**内存 ≥ 8 GB（推荐 16 GB）**，磁盘 ≥ 40 GB
- Docker Engine ≥ 24 + Docker Compose Plugin v2
- 仅放行 `8080`、`8000`

```bash
sudo apt update && sudo apt install -y docker.io docker-compose-plugin git openssl
sudo systemctl enable --now docker
sudo usermod -aG docker $USER    # 重新登录生效
```

### 5.2 三步启动

```bash
git clone https://github.com/<你的用户名>/movie-rec.git && cd movie-rec
cp .env.example .env && chmod 600 .env
vim .env                          # 改 5 个口令/盐，可选填 TMDB_API_KEY
bash scripts/quickstart.sh
```

`quickstart.sh` 会依次：构建镜像 → 启动 HDFS/Hive 并建表 → 启动业务服务 → 拉取真实数据并跑通 ETL/推荐/缓存 → 健康自检。

### 5.3 等价的分步命令

```bash
docker compose build                      # 构建 app + web 镜像
bash scripts/bootstrap.sh                 # HDFS 目录 + Hive 建表 + 启动全部服务
bash scripts/fetch_data.sh "" movielens   # 真实数据：MovieLens
# 或 bash scripts/fetch_data.sh "" both    # TMDB 元数据 + MovieLens 评分（需 Key）
bash scripts/healthcheck.sh
```

首次启动 Hive 需要 2~3 分钟（Metastore 建 schema），属正常现象。

---

## 6. 部署方式 B：GHCR 镜像一键部署

### 6.1 先让 GitHub 构建镜像

推送到 `main` 或打 `v*` 标签都会触发 `.github/workflows/publish.yml`：

```bash
git tag v1.0.0 && git push origin v1.0.0
```

在仓库 **Actions → Publish images to GHCR** 查看进度，产物为：

```
ghcr.io/<用户名>/movie-rec-app:v1.0.0   （同时打 latest、1.0、sha-xxxx）
ghcr.io/<用户名>/movie-rec-web:v1.0.0
```

> 私有包需授权：GitHub → Packages → 该包 → Package settings → 关联仓库，或在服务器执行
> `echo $PAT | docker login ghcr.io -u <用户名> --password-stdin`（PAT 需 `read:packages`）。
> 想免登录拉取，把 Package 可见性改为 public。

### 6.2 一条命令部署

```bash
git clone https://github.com/<你的用户名>/movie-rec.git && cd movie-rec
bash scripts/deploy.sh --owner <你的用户名> --source movielens
```

`deploy.sh` 自动完成：校验环境 → 生成 `.env`（随机口令）→ 拉 GHCR 镜像 → 启动 → 初始化 HDFS/Hive → 拉真实数据 → 健康自检。

常用参数：

```bash
bash scripts/deploy.sh --owner gxfdev --source both --tmdb-key <KEY>   # TMDB+MovieLens
bash scripts/deploy.sh --owner gxfdev --tag v1.0.0                     # 指定镜像版本
bash scripts/deploy.sh --owner gxfdev --skip-data                      # 只起服务，稍后再灌数据
```

### 6.3 手动等价步骤（不想用脚本时）

```bash
cp .env.ghcr.example .env && chmod 600 .env
sed -i "s|OWNER|<你的用户名>|g" .env
vim .env                                  # 改口令/盐
docker compose pull && docker compose up -d
bash scripts/bootstrap.sh
bash scripts/fetch_data.sh "" movielens
```

---

## 7. 镜像构建与使用

### 7.1 构建

```bash
docker compose build                      # 一次构建 app 与 web 两个镜像
docker images | grep movie-rec
# movie-rec/app:1.0   movie-rec/web:1.0
```

> **注意构建上下文**：app 镜像需要同时打包 `app/` 与 `conf/app/config.yaml`，
> 因此 context 必须是仓库根、Dockerfile 为 `app/Dockerfile`（compose 与 CI 已如此配置）。
> 直接 `docker build ./app` 会缺少默认配置。

手动构建等价命令：

```bash
docker build -f app/Dockerfile -t movie-rec/app:1.0 .
docker build -f web/Dockerfile -t movie-rec/web:1.0 ./web
```

### 7.2 推送到自己的镜像仓库

```bash
docker tag movie-rec/app:1.0 registry.example.com/movie-rec/app:1.0
docker push registry.example.com/movie-rec/app:1.0
```

### 7.3 单独运行 API 容器（复用已启动的中间件）

```bash
docker run -d --name mr-api-test --network movie-rec_movie-net -p 8001:8000 \
  -e MYSQL_HOST=mysql -e MYSQL_USER=movie -e MYSQL_PASSWORD=<口令> -e MYSQL_DB=movie_rec \
  -e REDIS_HOST=redis -e REDIS_PASSWORD=<口令> \
  -e HIVE_HOST=hive-server -e HIVE_PORT=10000 \
  -e JWT_SECRET=<密钥> -e USER_HASH_SALT=<盐> \
  movie-rec/app:1.0 uvicorn api.main:app --host 0.0.0.0 --port 8000
```

> 网络名默认是 `<compose项目名>_movie-net`，本仓库固定为 `movie-net`（`name: movie-rec` 时会变成 `movie-rec_movie-net`），可用 `docker network ls` 确认。

### 7.4 离线/内网分发

```bash
docker save movie-rec/app:1.0 movie-rec/web:1.0 -o movie-rec-images.tar
# 目标机
docker load -i movie-rec-images.tar
```

### 7.5 镜像 tag 规则

| 触发 | 产物 tag |
|---|---|
| push `main` | `latest`、`sha-<短哈希>` |
| push tag `v1.2.3` | `1.2.3`、`1.2`、`v1.2.3`、`latest`、`sha-<短哈希>` |
| PR | 仅构建校验，不推送 |

---

## 8. 运行验证

### 8.1 容器与中间件

```bash
docker compose ps                                  # 10 个常驻服务 Up，api/mysql/redis healthy
curl -s http://127.0.0.1:9870/ -o /dev/null -w '%{http_code}\n'   # 200
docker exec mr-namenode hdfs dfsadmin -report | grep Live         # Live datanodes (1)
```

### 8.2 数据是真的

```bash
# 抽样看真实片名/年份/评分（不是 test movie 这类占位）
docker exec -it mr-hive-server beeline \
  -u 'jdbc:hive2://localhost:10000/default;auth=noSasl' -n root -e "
  select subject_id, title, release_year, douban_score, score_count
  from dwd.dim_movie order by score_count desc limit 10;"

# 评分矩阵规模
docker exec -it mr-hive-server beeline \
  -u 'jdbc:hive2://localhost:10000/default;auth=noSasl' -n root -e "
  select count(*) ratings, count(distinct user_hash) users from dwd.fact_user_rating;"

# 数据质量报告（应全部 PASS/WARN，无 FAIL）
docker exec -it mr-hive-server beeline \
  -u 'jdbc:hive2://localhost:10000/default;auth=noSasl' -n root -e "
  select rule_name, bad_rate, status from dwd.dq_report;"
```

### 8.3 接口

```bash
curl -s http://127.0.0.1:8000/api/v1/health | jq .
curl -s 'http://127.0.0.1:8000/api/v1/hot?size=5' | jq '.data.items[].title'
curl -s 'http://127.0.0.1:8000/api/v1/movies/search?genre=动画&year_from=2010&size=5' | jq '.data.total'
```

### 8.4 个性化推荐（用真实活跃用户）

```bash
# 1) 取一个评分记录最多的真实用户
docker exec -it mr-hive-server beeline \
  -u 'jdbc:hive2://localhost:10000/default;auth=noSasl' -n root -e "
  select user_hash, count(*) c from dwd.fact_user_rating
  group by user_hash order by c desc limit 5;"

# 2) 用该 user_hash 请求推荐（应返回 reason=cf/content 的影片，而非全是 cold）
curl -s 'http://127.0.0.1:8000/api/v1/recommend?user_id=<上一步的 user_hash>&size=10' | jq '.data.items[] | {title, score, reason}'
```

### 8.5 Web

浏览器打开 `http://<服务器IP>:8080/`：首页热门榜、搜索筛选、详情页相似推荐；
点「游客体验」会调用 `/api/v1/auth/guest` 生成真实游客身份并展示推荐（游客无历史行为，`reason=cold` 属正常）。

---

## 9. 数据更新与实时性

| 场景 | 命令 | 说明 |
|---|---|---|
| 每日更新（推荐） | `crontab`: `0 3 * * * cd /path/movie-rec && bash scripts/pipeline_daily.sh >> logs/pipeline.log 2>&1` | 采集/同步 → ETL → 推荐 → 缓存 |
| 手动拉最新榜单 | `bash scripts/fetch_data.sh "" tmdb` | 拉取 `trending/day` + `now_playing`，即"实时新片" |
| 更新评分矩阵 | 删除 `data/movielens/` 后重跑 `fetch_data.sh "" movielens` | 换 `ml-25m` 只需改 `MOVIELENS_URL` |
| 只跑增量 | `docker compose run --rm crawler python -m datasource.sync --source tmdb --pages 1` | 单页 20 部，适合每小时跑 |
| 按天重跑 | `bash scripts/rerun.sh etl 2026-11-27` | 支持 `fetch/etl/rec/ads/cache` |

ODS 按 `dt` 分区保留每日快照，DWD 每次取 `crawl_time` 最新记录做全量覆盖，因此重复执行**幂等**，不会产生重复行。

---

## 10. API 速查

统一响应：`{"code":0,"message":"ok","data":{...},"trace_id":"..."}`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/health` | 组件健康（Hive/MySQL/Redis） |
| GET | `/api/v1/hot?size=20` | 热门榜（贝叶斯加权） |
| GET | `/api/v1/recommend?user_id=&size=&algo=&exclude_seen=` | 个性化推荐 |
| GET | `/api/v1/movies/search?q=&genre=&year_from=&year_to=&min_score=&page=&size=` | 搜索筛选 |
| GET | `/api/v1/movies/{subject_id}` | 详情（含相似推荐） |
| GET | `/api/v1/movies/{subject_id}/similar?size=10` | 相似影片 |
| POST | `/api/v1/auth/register` `/login` `/guest` | 注册/登录/游客 |
| POST | `/api/v1/feedback` | 点击/收藏/评分（需 Bearer Token） |
| GET | `/api/v1/stats` `/tasks` `/eval/latest` | 运行统计/任务台账/离线评估 |
| GET | `/metrics` | Prometheus 指标 |

```bash
# 注册 → 登录 → 反馈 → 推荐
curl -s -X POST http://127.0.0.1:8000/api/v1/auth/register \
  -H 'Content-Type: application/json' -d '{"username":"alice","password":"secret123"}'
TOKEN=$(curl -s -X POST http://127.0.0.1:8000/api/v1/auth/login \
  -H 'Content-Type: application/json' -d '{"username":"alice","password":"secret123"}' | jq -r '.data.token')
UID_=$(curl -s http://127.0.0.1:8000/api/v1/auth/me -H "Authorization: Bearer $TOKEN" | jq -r '.data.user_id')
curl -s -X POST http://127.0.0.1:8000/api/v1/feedback -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d "{\"user_id\":\"$UID_\",\"subject_id\":\"862\",\"action\":\"favorite\",\"value\":1}"
curl -s "http://127.0.0.1:8000/api/v1/recommend?user_id=$UID_&size=10" | jq '.data.items[].title'
```

`reason` 取值：`cf` / `content` / `hot` / `cold`。降级链路：Redis → MySQL 快照 → Hive 兜底。

---

## 11. 日常运维

```bash
docker compose ps                          # 状态
docker compose logs -f api hive-server     # 日志
docker compose restart hive-server         # 单服务重启
docker compose down                        # 停止（保留数据）
bash scripts/healthcheck.sh                # 全栈自检
bash scripts/backup.sh                     # 备份 PG + MySQL 到 data/exports/backup/<日期>
bash scripts/pipeline_daily.sh             # 手动跑一次日流水线
docker stats --no-stream                   # 资源占用（稳态约 6~8 GB）
```

扩容方向：内存不足时下调 `DN_MEM`/`HS2_MEM`；HDFS 吃紧把 `dn_data` 卷迁到大盘；查询变慢可按 `user_hash` 对 `fact_user_rating` 分桶。

---

## 12. 测试与 CI

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r app/requirements.txt -r app/requirements-dev.txt
PYTHONPATH=app pytest -q tests
```

| 工作流 | 触发 | 内容 |
|---|---|---|
| `ci.yml` | push / PR | `compileall`、单元测试、`docker compose config` 校验 |
| `publish.yml` | push main / tag / PR | 构建并推送 `movie-rec-app`、`movie-rec-web` 到 GHCR（PR 只构建不推） |

---

## 13. 常见问题

| 现象 | 原因与处理 |
|---|---|
| `services[x].mem_limit invalid size: ''` + 几十行 `variable is not set` | **没有 `.env` 就直接 `docker compose up`**。compose 不会 fail fast，而是把变量当空串再报错。先 `cp .env.example .env` |
| `permission denied ... unix:///var/run/docker.sock` | 当前用户不在 `docker` 组：`sudo usermod -aG docker $USER` 后**必须 `wsl --shutdown`（WSL）或重新登录（Linux）** 才生效 |
| WSL 里 DataNode 起不来、HDFS 写入报权限错 | 项目放在了 `/mnt/c` 上。HDFS/PG/MySQL 数据卷必须落 ext4：`cp -a /mnt/c/.../movie-rec ~/movie-rec` 后再跑 |
| `fetch_data.sh` 报 `未配置 TMDB_API_KEY` | `DATA_SOURCE=movielens` 即可无需 Key；要用 TMDB 需在 `.env` 填 Key 并 `docker compose up -d crawler` 使其生效 |
| TMDB 401 | Key 无效或复制带了空格；v3 Key 与 v4 Token 都支持，但不要混用 |
| MovieLens 下载失败 | 内网环境可手动下载 `ml-latest-small.zip` 放到 `data/movielens/`，脚本会自动解压 |
| 推荐全是 `cold` | 该用户评分 <5 条。用第 8.4 节的方法换一个真实活跃 `user_hash`，或先通过 `/feedback` 产生行为再跑 `rec.train` |
| 海报显示占位图 | 用了纯 MovieLens 数据（无海报字段）。切到 `DATA_SOURCE=both` 并配 TMDB Key 即可 |
| Hive 一直 unhealthy | 首次需 2~3 分钟；确认内存 ≥8G；`docker compose logs hive-metastore hive-server` |
| GHCR 拉取 401 | `docker login ghcr.io`，PAT 需 `read:packages`；或把 Package 设为 public |
| 端口冲突 | 改 `.env` 的 `WEB_PORT`/`API_PORT`，`docker compose up -d` |
| 想清空重来 | `docker compose down -v`（**会删所有数据**）后重跑 `quickstart.sh` |

---

## 14. 数据许可与合规

- **TMDB**：使用其 API 与图片需遵守 [TMDB Terms of Use](https://www.themoviedb.org/documentation/api/terms-of-use)，页脚保留 "This product uses the TMDB API but is not endorsed or certified by TMDB." 署名。
- **MovieLens**：GroupLens 研究许可，仅用于学习/研究，不得商用或再分发原始评分数据。
- **抓取模块**：默认启用 `robots.txt` 校验与 1 请求/3 秒限速，连续失败会熔断冷却；请勿在未获授权的情况下对目标站点提高频率。
- 本项目代码采用 MIT 许可；数据版权归各数据源所有。
