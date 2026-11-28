# MovieRec

**Hadoop + Hive 单机电影推荐系统** — Linux 单主机 / Docker Compose 编排 / 数据全部来自公开真实数据源

[![CI](https://github.com/gxfdev/movie-rec/actions/workflows/ci.yml/badge.svg)](https://github.com/gxfdev/movie-rec/actions/workflows/ci.yml)
[![Publish images](https://github.com/gxfdev/movie-rec/actions/workflows/publish.yml/badge.svg)](https://github.com/gxfdev/movie-rec/actions/workflows/publish.yml)

## 页面预览

| 首页（豆瓣实时热榜 + 热门轮播） | 影片详情（评分 / 短评 / 相似推荐） | 发现（类型 / 年代 / 排序筛选） |
|---|---|---|
| ![首页](docs/screenshots/home.png) | ![详情页](docs/screenshots/detail.png) | ![发现页](docs/screenshots/discover.png) |

部署教程直接看 **[3 部署前置](#3-部署前置) → [4 源码部署](#4-方式一源码部署) / [5 镜像部署](#5-方式二镜像部署)**，一条命令起全栈；数据实时更新配置见 [11.1](#111-热榜实时化15-分钟同步一次豆瓣)。

> 这份 README 只解决两件事：
>
> 1. **在一台 Linux 主机上把整套服务跑起来**（两种方式，任选其一）。
> 2. **部署完之后，怎么连进 Hadoop / Hive 把数据取出来用**（HDFS 目录、HiveServer2 连接参数、库表清单、常用查询）。
>
> 不涉及从零安装 Hadoop、Hive、MySQL —— 这些组件全部由现成镜像提供，你只需要装 Docker。
> 只有一台机器：没有 YARN、没有 Spark、没有 Kerberos，别按集群的思路找这些配置。

| 项 | 内容 |
|---|---|
| 存储 | Hadoop 3.2.1（1 NameNode + 1 DataNode，副本数 1） |
| 数仓 | Hive 2.3.0，Metastore 独立部署在 PostgreSQL 上，ODS/DWD/DWS/ADS 四层 |
| 计算 | Hive on MapReduce，`hive.exec.mode.local.auto=true` 本地模式，单机不开 YARN |
| 数据源 | **豆瓣移动端公开接口**（默认，零 Key）、GroupLens MovieLens（零 Key）、TMDB（可选增强） |
| 推荐 | 贝叶斯加权热度 + ItemCF 余弦相似 + TF-IDF 内容相似，融合 0.6 / 0.3 / 0.1 |
| 在线 | FastAPI + MySQL 8 + Redis 7.2 + Nginx 单页前端 |
| 编排 | 12 个 Compose 服务：10 个常驻 + 2 个 `profiles: jobs` 一次性任务 |

---

## 目录

| 章节 | 你会得到什么 |
|---|---|
| [1 系统定位](#1-系统定位) | 这套系统能干什么、边界在哪 |
| [2 架构](#2-架构) | 部署拓扑图、数据流水线图、服务与端口清单 |
| [3 部署前置](#3-部署前置) | 机器规格、Docker、端口、目录 |
| [4 方式一：源码部署](#4-方式一源码部署) | clone → 改 5 个口令 → 一条命令 |
| [5 方式二：镜像部署](#5-方式二镜像部署) | 直接用 GitHub 构建好的 GHCR 镜像 |
| [6 访问 Hadoop 数据](#6-访问-hadoop-数据hdfs) | HDFS 目录布局、`hdfs dfs`、WebHDFS REST |
| [7 部署与接入 Hive](#7-部署与接入-hive) | 连接参数、beeline / PyHive / JDBC、库表清单、分区维护 |
| [8 远程访问与安全边界](#8-远程访问与安全边界) | 只有 2 个端口对外，其余走 SSH 隧道 |
| [9 部署验证](#9-部署验证) | 9 项自检 + 3 条手工核对 |
| [10 API 速查](#10-api-速查) | 接口清单与调用示例 |
| [11 数据更新](#11-数据更新) · [12 日常运维](#12-日常运维) · [13 排错](#13-排错) · [14 数据许可](#14-数据来源与许可) | 上线之后的事 |
| [附录](#附录-a-配置项总表) | 配置项总表、目录结构 |

---

## 1 系统定位

一句话：**用 Hadoop/Hive 做离线数仓算推荐，用 MySQL/Redis 支撑在线查询，前端开箱可浏览。**

| 能力 | 实现方式 |
|---|---|
| 影片元数据入库 | 豆瓣公开接口 / MovieLens → 落 TSV → WebHDFS 写入 HDFS → Hive ODS 外部表（全程无需 API Key） |
| 清洗与建模 | `etl.run` 执行 `sql/02_etl.hql`，ODS → DWD（维度/事实）→ DWS（统计/画像），ORC + SNAPPY |
| 每日可重复跑 | 全量按 `dt` 分区、`INSERT OVERWRITE` 幂等，同一 `dt` 重跑不会产生重复行 |
| 个性化推荐 | `rec.train` 从 DWD 读评分矩阵，算 ItemCF + 内容相似 + 热度，写 `ads.rec_result` |
| 相似影片 / 热度榜 | `ads.rec_similar`、`ads.rec_hot` |
| 在线查询 | ADS 结果装载进 MySQL 快照表 + Redis 预热，FastAPI 读缓存/快照返回 |
| 冷启动 | 没有推荐结果的用户回落到热度榜，`reason=cold` |
| 反馈闭环 | `/api/v1/feedback` 记录收藏/评分，下次计算时排除已看 |

关于“实时”的准确说法：**取数是实时的（每次同步都重新拉取豆瓣「正在热映 / 热门电影」当日榜单），推荐计算是离线批处理（默认每天 03:30）**。在线请求链路里没有 Hive，见 [2.2](#22-数据流水线)。

---

## 2 架构

### 2.1 部署拓扑

单台 Linux 主机，一个 Compose 项目 `movie-rec`，一个 bridge 网络 `movie-net`（172.28.0.0/16），容器之间用服务名互访。

![MovieRec 部署拓扑](docs/architecture.svg)

> 图源文件 `docs/architecture.svg`，随代码一起维护；修改容器或端口时同步更新。

三个要点：

- 只有 `8080`（Web）和 `8000`（API）绑在 `0.0.0.0`；HDFS、Hive、MySQL、Redis 全部绑 `127.0.0.1`，本机可用、外网进不来。远程访问见 [第 8 章](#8-远程访问与安全边界)。
- `mr-etl` / `mr-rec` 带 `profiles: ["jobs"]`，`docker compose up -d` **不会**启动它们，必须显式 `docker compose --profile jobs run --rm ...`。这是刻意的：ETL 与训练要按 `dt` 一次性执行，不该常驻。
- `mr-api` 对 Hive 只做健康探测（`/api/v1/health`），不在推荐链路上。

### 2.2 数据流水线

```mermaid
flowchart LR
  S1["豆瓣公开接口<br/>默认 · 无需 Key"]
  S2["GroupLens MovieLens<br/>备选 · 无需 Key"]
  S3["TMDB API<br/>可选增强 · 需 Key"]

  SY["datasource.sync<br/>落 TSV 到 ./data/raw"]

  subgraph BD["HDFS + Hive 2.3.0"]
    direction TB
    H1["ODS 外部表<br/>/warehouse/ods/表名/dt=YYYY-MM-DD"]
    H2["DWD / DWS<br/>ORC + SNAPPY"]
    H3["ADS<br/>rec_result / rec_similar / rec_hot / chart_movie"]
  end

  M1["MySQL 8<br/>movie_snapshot / rec_result / movie_chart"]
  R1["Redis 7.2<br/>rec:user:id / rec:hot"]
  A1["FastAPI<br/>/api/v1/*"]

  S1 --> SY
  S2 --> SY
  S3 -.-> SY
  SY -->|"WebHDFS 写入"| H1
  H1 -->|"etl.run"| H2
  H2 -->|"rec.train"| H3
  H3 -->|"装载快照"| M1
  H3 -->|"warm_cache"| R1
  M1 --> A1
  R1 --> A1
```

**在线请求实际读谁** —— 这里容易记错，按代码里的真实顺序：

| 顺序 | 数据来源 | 何时命中 |
|---|---|---|
| 1 | Redis `rec:user:<user_id>` | 推荐任务刚跑完、缓存未过期（TTL 6 小时） |
| 2 | MySQL `rec_result` 快照 | 缓存失效，按最新 `dt` 读快照表 |
| 3 | MySQL 热度榜 `movie_snapshot` | 该用户没有推荐结果（新用户/游客） |

Hive 不在请求链路上：它只在 `/api/v1/health` 被探活，以及被 `etl` / `rec` 两个离线任务读写。所以“推荐接口快不快”与 Hive 无关，“推荐结果新不新”取决于最近一次 `dt` 跑没跑。

### 2.3 服务清单

| 服务 | 容器名 | 镜像 | 端口（宿主） | 启动 | 作用 |
|---|---|---|---|---|---|
| namenode | mr-namenode | bde2020/hadoop-namenode:2.0.0-hadoop3.2.1-java8 | 9870、9000 | 常驻 | HDFS 元数据、WebHDFS 入口 |
| datanode | mr-datanode | bde2020/hadoop-datanode:2.0.0-hadoop3.2.1-java8 | 9864 | 常驻 | HDFS 数据块 |
| hive-metastore-postgresql | mr-hive-pg | bde2020/hive-metastore-postgresql:2.3.0 | 5432 | 常驻 | Hive 元数据库 |
| hive-metastore | mr-hive-metastore | bde2020/hive:2.3.2-postgresql-metastore | 9083 | 常驻 | Metastore thrift 服务 |
| hive-server | mr-hive-server | bde2020/hive:2.3.2-postgresql-metastore | 10000、10002 | 常驻 | HiveServer2，SQL 入口 |
| mysql | mr-mysql | mysql:8.0 | 3306 | 常驻 | 业务库：账号、行为、快照、任务 |
| redis | mr-redis | redis:7.2-alpine | 6379 | 常驻 | 推荐缓存、已看集合 |
| api | mr-api | 本项目 app 镜像 | 8000 | 常驻 | FastAPI，2 worker |
| crawler | mr-crawler | 本项目 app 镜像 | 无 | 常驻 | 定时同步数据源 |
| web | mr-web | 本项目 web 镜像 | 8080 | 常驻 | Nginx + 单页前端 |
| etl | mr-etl | 本项目 app 镜像 | 无 | `--profile jobs` | 清洗建模 |
| recommender | mr-rec | 本项目 app 镜像 | 无 | `--profile jobs` | 训练 + ADS 装载 + 预热缓存 |

### 2.4 端口与暴露面

| 端口 | 绑定 | 用途 | 对外 |
|---|---|---|---|
| 8080 | 0.0.0.0 | Web 界面（`/api/` 反代到 api:8000） | 是 |
| 8000 | 0.0.0.0 | REST API、`/docs`、`/metrics` | 是（可只放内网） |
| 9870 | 127.0.0.1 | NameNode UI + WebHDFS | 否 |
| 9000 | 127.0.0.1 | HDFS RPC | 否 |
| 9864 | 127.0.0.1 | DataNode UI + WebHDFS 数据通道 | 否 |
| 9083 | 127.0.0.1 | Hive Metastore | 否 |
| 10000 | 127.0.0.1 | HiveServer2 | 否 |
| 10002 | 127.0.0.1 | HiveServer2 Web UI | 否 |
| 5432 | 127.0.0.1 | Metastore 的 PostgreSQL | 否 |
| 3306 | 127.0.0.1 | MySQL | 否 |
| 6379 | 127.0.0.1 | Redis | 否 |

---

## 3 部署前置

### 3.1 机器规格

| 项 | 最低 | 推荐 | 说明 |
|---|---|---|---|
| CPU | 2 核 | 4 核 | Hive 本地模式下 MapReduce 以单核为主 |
| 内存 | 8 GB | 16 GB | `mem_limit` 合计约 10.7 GB（是上限不是占用），稳态实测 6~8 GB |
| 磁盘 | 30 GB 空闲 | 60 GB | 镜像约 5 GB，另加 HDFS / MySQL 数据卷 |
| 系统 | 任一 x86_64 Linux | Ubuntu 22.04 / Debian 12 / Rocky 9 | 内核 ≥ 3.10 |
| Docker | Engine 24+ 与 Compose v2 | 同上 | `docker compose version` 能跑即可 |

8 GB 内存的机器必须下调 `mem_limit`，否则 HiveServer2 可能被 OOM killer 杀掉，见 [附录 A](#附录-a-配置项总表)。

### 3.2 安装 Docker

已装 Docker 的跳过。Debian/Ubuntu 系：

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker "$USER"      # 之后必须重新登录，组信息才生效
newgrp docker                        # 或直接退出重登
docker compose version               # 期望 v2.x
```

> 只需要 Docker。**不要**另外装 Hadoop、Hive、MySQL、Redis、JDK —— 镜像里都有，宿主机装了反而抢端口。

### 3.3 端口检查

```bash
ss -tlnp | grep -E ':(8080|8000)\s' && echo "端口被占用" || echo "8080/8000 空闲"
```

`8080` / `8000` 被占用时改 `.env` 的 `WEB_PORT` / `API_PORT`。中间件端口（9870、10000、3306、6379 等）只绑本地，若与本机已有服务冲突，改 `docker-compose.yml` 里对应 `ports` 的**左边**（例如 `127.0.0.1:19000:9000`），不影响容器间通信。

### 3.4 目录与权限

```bash
git clone https://github.com/gxfdev/movie-rec.git
cd movie-rec
mkdir -p data/{raw,failed,state,movielens,exports} logs/{api,crawler,etl,rec,nginx}
```

`data/` 与 `logs/` 是 bind mount。若之前用 `sudo` 跑过、属主变成 `root`，先 `sudo chown -R "$USER":"$USER" data logs`，否则容器写日志会失败。

---

## 4 方式一：源码部署

适合要改代码、调推荐参数，或没有外网访问 GHCR 的场景。**镜像在本机构建**，首次约 3~6 分钟。

### 4.1 准备 `.env`

```bash
cp .env.example .env
chmod 600 .env
```

五个必须替换的值（不换不会启动失败，但等于把口令公开在仓库里）：

```bash
sed -i "s|^MYSQL_ROOT_PASSWORD=.*|MYSQL_ROOT_PASSWORD='$(openssl rand -hex 16)'|" .env
sed -i "s|^MYSQL_PASSWORD=.*|MYSQL_PASSWORD='$(openssl rand -hex 16)'|" .env
sed -i "s|^REDIS_PASSWORD=.*|REDIS_PASSWORD='$(openssl rand -hex 16)'|" .env
sed -i "s|^JWT_SECRET=.*|JWT_SECRET=$(openssl rand -hex 32)|" .env
sed -i "s|^USER_HASH_SALT=.*|USER_HASH_SALT=$(openssl rand -hex 16)|" .env
```

| 变量 | 说明 |
|---|---|
| `MYSQL_ROOT_PASSWORD` | MySQL root 口令，**仅首次创建数据卷时生效**，之后改 `.env` 不会同步 |
| `MYSQL_PASSWORD` | 业务账号 `movie` 的口令，同上 |
| `REDIS_PASSWORD` | Redis 口令 |
| `JWT_SECRET` | 登录 Token 签名密钥，建议 ≥ 32 字符 |
| `USER_HASH_SALT` | 用户标识哈希盐，**上线后不要再换**，换了历史评分的 `user_hash` 全部对不上 |

> 数据源不需要任何额外配置。默认 `DATA_SOURCE=douban`，由代码直接抓取豆瓣移动端公开接口；
> 没有账号、没有 Key、没有 Token。若该 IP 被豆瓣限流，程序会自动改用 MovieLens 公开数据集，
> 部署不会因此失败（详见 [11 数据更新](#11-数据更新) 与 [13 排错](#13-排错)）。

### 4.2 一条命令启动

```bash
bash scripts/quickstart.sh
```

脚本行为：

1. 没有 `.env` → 从 `.env.example` 复制一份，提示改口令后退出（所以第一次跑会“什么都没干就结束”，正常）；
2. 有 `.env` → `docker compose build api crawler web` 构建应用镜像；
3. `bootstrap.sh`：起 HDFS → 建目录 → 起 Hive → 建四层表 → 起业务服务；
4. `fetch_data.sh`：拉真实数据 → ETL → 训练 → 预热缓存；
5. `healthcheck.sh`：9 项自检。

### 4.3 分步执行（等价，便于排错）

```bash
docker compose build api crawler web          # 1. 构建镜像
bash scripts/bootstrap.sh                     # 2. 起基础设施 + 建表（首次 2~3 分钟）
bash scripts/fetch_data.sh                    # 3. 拉数据 + 跑通流水线
bash scripts/healthcheck.sh                   # 4. 自检
```

只想起服务、暂时不要数据：

```bash
bash scripts/bootstrap.sh
docker compose up -d
```

此时 Web 能打开、热度榜为空，`/api/v1/recommend` 返回 `50302 推荐结果尚未生成`。

### 4.4 首次启动时间预期

| 阶段 | 耗时 | 期间正常现象 |
|---|---|---|
| 拉基础镜像 | 3~5 分钟 | 8 个镜像约 4~5 GB |
| 构建 app 镜像 | 3~6 分钟 | pip 装 scipy / scikit-learn 较慢 |
| HDFS 就绪 | 30~60 秒 | `mr-datanode` 短暂 unhealthy |
| Metastore 建 schema | 2~3 分钟 | `mr-hive-server` 一直 unhealthy，属正常 |
| 建表 | 2~3 分钟 | Hive 依次建 ODS/DWD/DWS/ADS 四层表 |
| 首轮榜单采集 | 30 秒~1 分钟 | 8 个榜单约 33 次请求，直接入库 1000 部左右 |
| 首轮短评采集 | 20~40 分钟 | 按评价人数取前 200 部，每部 2 页；边采边落盘，不必等它跑完 |
| ETL + 训练 + 预热 | 3~8 分钟 | 取决于片库与用户规模 |

> 采集没跑完也可以先用：`fetch_data.sh` 是采集完才串 ETL，想提前看到页面就另开一个终端
> 执行 `bash scripts/rerun.sh etl $(date +%F)` 和 `rerun.sh rec`，卡片数据此时已经落盘。

国内网络建议先给 Docker 配镜像加速，否则拉 bde2020 系列镜像会很慢。

---

## 5 方式二：镜像部署

镜像由 GitHub Actions 在推送到 `main` / 打 `v*` tag 时自动构建并推到 GHCR。**服务器上不构建任何东西**，只拉现成镜像。

### 5.1 镜像与 tag

| 镜像 | 内容 | 对应 Dockerfile |
|---|---|---|
| `ghcr.io/<owner>/movie-rec-app` | Python 3.11 + FastAPI + 数据源 / ETL / 推荐代码 | `app/Dockerfile`（构建上下文 = 仓库根） |
| `ghcr.io/<owner>/movie-rec-web` | Nginx 1.25 + 静态前端 | `web/Dockerfile`（构建上下文 = `./web`） |

| tag | 触发条件 |
|---|---|
| `latest` | 推送到默认分支 |
| `1.2.3` / `1.2` | 打 `v1.2.3` tag（semver） |
| `sha-abc1234` | 每次推送，用于回滚到具体提交 |
| `pr-12` | Pull Request，仅构建验证不推送 |

生产建议锁 `sha-xxxxxxx` 或 `v1.2.3`，不要用 `latest` 漂移。

### 5.2 一条命令部署

```bash
git clone https://github.com/gxfdev/movie-rec.git
cd movie-rec
bash scripts/deploy.sh --owner gxfdev
```

`deploy.sh` 做的事：检查 docker → 用 `.env.ghcr.example` 生成 `.env`（自动填 5 个随机口令）→ 把 `APP_IMAGE` / `WEB_IMAGE` 换成 `ghcr.io/<owner>/...` → `docker compose pull api web` → `up -d --no-build` → `bootstrap.sh` → `fetch_data.sh` → `healthcheck.sh`。

| 参数 | 默认 | 说明 |
|---|---|---|
| `--owner` | 从 `git remote` 推断 | GitHub 用户名/组织名，**自动转小写**（GHCR 要求） |
| `--source` | `douban` | `douban` / `movielens` / `tmdb` / `both`，**前两个都不需要 Key** |
| `--limit` | `60` | 豆瓣单轮采集影片数（受匿名 IP 配额限制，见 11 章） |
| `--tmdb-key` | 空 | 只在 `--source tmdb/both` 时才需要 |
| `--tag` | `latest` | 指定 `sha-xxxxxxx` 可锁定版本 |
| `--skip-data` | 关 | 只起服务，不拉数据 |

```bash
# 默认就是豆瓣真实数据，不需要任何 Key
bash scripts/deploy.sh --owner gxfdev

# 采集 500 部（约 30 分钟）
bash scripts/deploy.sh --owner gxfdev --limit 500

# 锁定某个提交的镜像，先不灌数据
bash scripts/deploy.sh --owner gxfdev --tag sha-abc1234 --skip-data
```

### 5.3 手动步骤（不用脚本）

```bash
cp .env.ghcr.example .env && chmod 600 .env
sed -i "s|OWNER|gxfdev|g" .env            # 替换两处镜像地址里的 OWNER
# 同样把 5 个口令换成随机值（见 4.1）

docker compose pull api web               # 只拉应用镜像
docker compose up -d --no-build           # 基础镜像仍从 Docker Hub 拉
bash scripts/bootstrap.sh
bash scripts/fetch_data.sh
bash scripts/healthcheck.sh
```

### 5.4 私有包需要登录

GHCR 上的包默认继承仓库可见性，仓库私有则拉取返回 401：

```bash
echo "$GITHUB_PAT" | docker login ghcr.io -u gxfdev --password-stdin
```

`GITHUB_PAT` 需要 `read:packages` 权限。或者到 GitHub → 个人头像 → Packages → 该包 → Package settings → Change visibility，改为 public。

### 5.5 两种方式怎么选

| | 源码部署 | 镜像部署 |
|---|---|---|
| 需要本机构建 | 是 | 否 |
| 首次耗时 | 10~15 分钟 | 5~8 分钟 |
| 改代码后 | `docker compose up -d --build` | 改代码 → 推送 → 等 Actions → 改 tag → `pull` |
| 依赖外网 | 只需 Docker Hub | Docker Hub + GHCR |
| 适用 | 开发调试、内网离线（可 `docker save` 导出） | 生产、多机、快速验证 |

---

## 6 访问 Hadoop 数据（HDFS）

部署完成后 HDFS 已经在跑。它不是黑盒，下面三种方式都能直接读写。

### 6.1 目录布局

`bootstrap.sh` 会建好这些目录（`hdfs dfs -chmod -R 777`，且 `dfs.permissions.enabled=false`，别指望它做权限隔离）：

| HDFS 路径 | 内容 | 谁写入 |
|---|---|---|
| `/warehouse/ods/movie/dt=YYYY-MM-DD/` | 影片 TSV（`\001` 分隔） | `datasource.sync` / `crawler.run` |
| `/warehouse/ods/movie_credit/dt=…/` | 演职员 TSV | 同上 |
| `/warehouse/ods/user_rating/dt=…/` | 用户评分 TSV | 同上 |
| `/warehouse/ods/crawl_log/dt=…/` | 采集/同步日志 | 同上 |
| `/warehouse/staging/rec_result/dt=…/` | 推荐结果 TSV，等 Hive 转入 ADS | `rec.train` |
| `/warehouse/staging/rec_similar/dt=…/` | 相似影片 TSV | `rec.train` |
| `/warehouse/staging/eval_report/dt=…/` | 离线评估 TSV | `rec.train` |
| `/user/hive/warehouse/{ods,dwd,dws,ads}.db/` | Hive 内部表数据（ORC） | Hive |
| `/backup/` | 备份落点 | `scripts/backup.sh` |
| `/tmp/hive/` | Hive 临时目录 | Hive |

为什么推荐结果要绕一圈走 staging：Python 侧算完用 WebHDFS 写成文本，再由 `sql/03_ads_load.hql` 从 staging 外部表 `INSERT OVERWRITE` 进 ORC 的 `ads.*`。这样 Python 不需要 ORC 写能力，ADS 仍然是列式存储。

### 6.2 方式一：容器内 `hdfs dfs`

最直接，不用装任何客户端：

```bash
docker exec -it mr-namenode hdfs dfs -ls /warehouse/ods
docker exec -it mr-namenode hdfs dfs -ls -R /warehouse/ods/movie
docker exec -it mr-namenode hdfs dfs -du -h /warehouse
docker exec -it mr-namenode hdfs dfs -count /warehouse/ods/movie
```

看某天的数据：

```bash
docker exec mr-namenode hdfs dfs -cat "/warehouse/ods/movie/dt=2026-11-28/"*.tsv | head -2
```

各分区行数一眼看清：

```bash
for d in $(docker exec mr-namenode hdfs dfs -ls /warehouse/ods/movie | awk '/dt=/{print $NF}'); do
  echo -n "$d  "
  docker exec mr-namenode hdfs dfs -cat "$d/*.tsv" | wc -l
done
```

### 6.3 方式二：WebHDFS REST

NameNode 已开 WebHDFS（`dfs.webhdfs.enabled=true`），9870 绑在本地，宿主机直接 curl：

```bash
# 列目录
curl -s "http://127.0.0.1:9870/webhdfs/v1/warehouse/ods?op=LISTSTATUS&user.name=root" \
  | python3 -m json.tool | head -40

# 读文件（-L 必须带：OPEN 会 307 重定向到 DataNode 9864）
curl -sL "http://127.0.0.1:9870/webhdfs/v1/warehouse/ods/movie?op=LISTSTATUS&user.name=root"

# 建目录
curl -s -X PUT "http://127.0.0.1:9870/webhdfs/v1/tmp/demo?op=MKDIRS&user.name=root"
```

取某个分区的文件名再读内容：

```bash
F=$(curl -s "http://127.0.0.1:9870/webhdfs/v1/warehouse/ods/movie?op=LISTSTATUS&user.name=root" \
    | python3 -c "import sys,json;print(json.load(sys.stdin)['FileStatuses']['FileStatus'][0]['pathSuffix'])")
curl -sL "http://127.0.0.1:9870/webhdfs/v1/warehouse/ods/movie/$F?op=OPEN&user.name=root" | head -2
```

机器上没有 `python3` 的话，把 `| python3 -m json.tool` 去掉，JSON 原样也能看。

### 6.4 写入数据的正确姿势

WebHDFS 写文件是**两步**，这是自建客户端最容易踩的坑：

1. `PUT /webhdfs/v1/<path>?op=CREATE&overwrite=true` → 返回 `307`，`Location` 指向某个 DataNode；
2. 带 `Expect: 100-continue`，把**文件内容** PUT 到那个 `Location`。

项目里 `app/common/webhdfs.py` 就是这么实现的。所以 DataNode 的 `9864` 必须可达 —— 这也是它被映射出来的原因。用 `requests` 时**不要**图省事写 `allow_redirects=True` 去传文件流：重定向会丢掉 body，最终写进 HDFS 的是 0 字节文件。

手工放一个文件进 HDFS（走容器更省事）：

```bash
docker cp ./some.tsv mr-namenode:/tmp/some.tsv
docker exec mr-namenode hdfs dfs -put -f /tmp/some.tsv /warehouse/ods/movie/dt=2026-11-28/
```

放进去之后**记得挂分区**，否则 Hive 查不到，见 [7.8](#78-分区维护)。

### 6.5 NameNode UI

浏览器打开 `http://<服务器>:9870`（远程需先建隧道，见第 8 章），Utilities → Browse the file system 可图形化浏览、下载、看副本状态。

---

## 7 部署与接入 Hive

### 7.1 Hive 由三个容器组成

| 容器 | 角色 | 说明 |
|---|---|---|
| `mr-hive-pg` | 元数据库（PostgreSQL） | 只存表结构/分区/列定义，**不存业务数据** |
| `mr-hive-metastore` | Metastore（thrift 9083） | 把元数据翻译成 HDFS 路径，供 HiveServer2 与外部客户端使用 |
| `mr-hive-server` | HiveServer2（thrift 10000） | 真正执行 SQL 的入口，Web UI 在 10002 |

执行引擎是 MapReduce，但开了 `hive.exec.mode.local.auto=true`、`inputbytes.per.reducer=134217728`，小数据量下自动本地执行。**项目没有部署 YARN，也不需要** —— 看到 `mapreduce.framework.name=local` 是预期行为，不是配置缺失。

### 7.2 连接参数

| 参数 | 值 | 备注 |
|---|---|---|
| host | `hive-server`（容器内）/ `127.0.0.1`（宿主机） | 容器间用服务名，Docker 内置 DNS |
| port | `10000` | HiveServer2 thrift |
| auth | `NOSASL` | 未启用 Kerberos/LDAP；连接串写 `auth=noSasl` 等价，大小写不敏感 |
| 用户名 | 任意（如 `root`） | NOSASL 下不校验，但参数位必须传 |
| database | `default` | 跨库查询用 `ods.` / `dwd.` / `dws.` / `ads.` 前缀 |
| metastore | `thrift://hive-metastore:9083` | 仅容器内部使用，客户端不用管 |

连不上先确认两件事：`docker compose ps` 里 `mr-hive-server` 是 `healthy`；`auth` 参数有没有漏 —— 漏了会卡在 SASL 握手然后超时，报错通常只有一句 `TSocket read 0 bytes`，很难反推原因。

### 7.3 beeline

容器内执行（最稳，不依赖宿主机环境）：

```bash
# 单条
docker exec -i mr-hive-server beeline \
  -u "jdbc:hive2://localhost:10000/default;auth=noSasl" -n root \
  -e "show databases"

# 交互式
docker exec -it mr-hive-server beeline \
  -u "jdbc:hive2://localhost:10000/default;auth=noSasl" -n root

# 跑脚本（容器内已把 ./sql 挂到 /sql）
docker exec -i mr-hive-server beeline \
  -u "jdbc:hive2://localhost:10000/default;auth=noSasl" -n root \
  -f /sql/01_schema.hql
```

宿主机装了 Hive 客户端的话也能直连映射出来的端口：

```bash
beeline -u "jdbc:hive2://127.0.0.1:10000/dwd;auth=noSasl" -n root
```

### 7.4 Python（PyHive）

```python
from pyhive import hive

conn = hive.Connection(
    host="127.0.0.1",      # 容器内改成 hive-server
    port=10000,
    username="root",
    auth="NOSASL",
    database="dwd",
)
cur = conn.cursor()
cur.execute("SELECT count(*) FROM dwd.fact_user_rating")
print(cur.fetchone())
cur.execute("SELECT title, release_year FROM dwd.dim_movie ORDER BY douban_score DESC LIMIT 5")
for row in cur.fetchall():
    print(row)
```

依赖：`pip install pyhive thrift`（走 NOSASL 不需要 sasl 包；用 Kerberos/LDAP 才需要 `pure-sasl`）。项目镜像里已经装好，最省事的写法是直接在容器里跑：

```bash
docker exec -it mr-api python -c "
from common import hive
print(hive.query('SELECT count(*) AS cnt FROM dwd.dim_movie'))
"
```

两条实践提醒：Hive 没有真正的游标流式读取，`fetchall()` 大结果会全进内存，聚合尽量在 SQL 里做完；`hive.query_df()` 返回 pandas DataFrame，适合直接喂给推荐模型（`rec/features.py` 就是这么取数的）。

### 7.5 JDBC

```
jdbc:hive2://127.0.0.1:10000/dwd;auth=noSasl
```

驱动：`hive-jdbc-2.3.0-standalone.jar`（与 HiveServer2 版本对齐，跨大版本容易 thrift 协议不兼容）。DBeaver / DataGrip 选 Apache Hive，主机填 `127.0.0.1`（远程走隧道）。

### 7.6 看元数据本身

```bash
docker exec -it mr-hive-pg psql -U hive -d metastore -c '\dt'
```

会看到 `dbs`、`tbls`、`columns_v2`、`partitions` 这类元数据表。查表清单用 Hive 更直观：`show tables in dwd;`。

### 7.7 库表清单

四层结构：ODS 是外部表（TextFile），其余是内部表（ORC + SNAPPY）。

| 库 | 表 | 粒度 / 用途 |
|---|---|---|
| `ods` | `ods_movie` | 影片原始，按 `dt` 分区，`subject_id/title/release_year/genres/douban_score/...` |
| `ods` | `ods_movie_credit` | 演职员原始，`credit_type` = director / writer / actor |
| `ods` | `ods_user_rating` | 用户评分原始，`user_hash` + `subject_id` + `rating`(1-5) |
| `ods` | `ods_crawl_log` | 采集日志：URL、状态码、耗时、重试次数 |
| `ods` | `stg_rec_result` / `stg_rec_similar` / `stg_eval_report` | Python 写出的 staging，接着被 03 脚本转进 ADS |
| `dwd` | `dim_movie` | 清洗后影片维度（全量快照），数组字段已解析成 `ARRAY<STRING>` |
| `dwd` | `dim_person` | 人员维度 |
| `dwd` | `fact_movie_credit` | 影片-人员关系事实 |
| `dwd` | `fact_user_rating` | 去重后评分事实 |
| `dwd` | `dq_report` | 数据质量报告，每条规则一行，`status` 为 PASS/WARN/FAIL |
| `dws` | `movie_stats` | 影片统计：`rating_cnt`、`avg_rating`、`bayes_score` |
| `dws` | `user_profile` | 用户画像：`rating_cnt`、`avg_rating`、`top_genres`、`active_level` |
| `ads` | `rec_result` | 个性化推荐，按 `dt` 分区，`user_id/subject_id/score/rank_no/reason/algo_ver` |
| `ads` | `rec_similar` | 相似影片，按 `dt` 分区 |
| `ads` | `rec_hot` | 热度榜，按 `dt` 分区 |
| `ads` | `eval_report` | 离线评估：指标、基线、delta |

常用查询：

```sql
-- 有哪些分区
SHOW PARTITIONS ods.ods_movie;

-- 各层规模
SELECT 'ods' AS layer, count(*) FROM ods.ods_movie WHERE dt='2026-11-28'
UNION ALL SELECT 'dwd_movie', count(*) FROM dwd.dim_movie
UNION ALL SELECT 'dwd_rating', count(*) FROM dwd.fact_user_rating
UNION ALL SELECT 'ads_rec', count(*) FROM ads.rec_result WHERE dt='2026-11-28';

-- 数据质量：有没有 FAIL
SELECT rule_name, total_cnt, bad_cnt, bad_rate, status
FROM dwd.dq_report WHERE dt='2026-11-28' ORDER BY bad_rate DESC;

-- 评分最多的真实用户（拿去调 /recommend）
SELECT user_hash, count(*) AS c FROM dwd.fact_user_rating
GROUP BY user_hash ORDER BY c DESC LIMIT 5;

-- 热度 Top10
SELECT m.title, s.bayes_score, s.rating_cnt
FROM dws.movie_stats s JOIN dwd.dim_movie m ON m.subject_id = s.subject_id
ORDER BY s.bayes_score DESC LIMIT 10;

-- 某个用户的推荐结果
SELECT r.rank_no, m.title, r.score, r.reason
FROM ads.rec_result r JOIN dwd.dim_movie m ON m.subject_id = r.subject_id
WHERE r.dt='2026-11-28' AND r.user_id='<user_hash>'
ORDER BY r.rank_no LIMIT 10;
```

### 7.8 分区维护

ODS / staging 是外部表，Hive **不会**自动发现新目录。每次新数据落地后必须挂分区，脚本已封装：

```bash
bash scripts/load_partitions.sh 2026-11-28
```

等价于对每个存在的目录执行：

```sql
ALTER TABLE ods.ods_movie ADD IF NOT EXISTS PARTITION (dt='2026-11-28')
LOCATION '/warehouse/ods/movie/dt=2026-11-28';
```

手工加也行。备选方案 `MSCK REPAIR TABLE ods.ods_movie;` 对 `.../dt=日期/` 这种规范目录同样有效，适合一次补很多天，但不如 `ALTER` 可控（`MSCK` 遇到不规范目录会静默忽略）。

### 7.9 应用侧怎么接 Hive

容器内的连接由环境变量决定，`etl` / `recommender` 已在 compose 里注入：

| 变量 | 默认 | 说明 |
|---|---|---|
| `HIVE_HOST` | `hive-server` | 容器名；宿主机跑脚本时改成 `127.0.0.1` |
| `HIVE_PORT` | `10000` | |
| `HIVE_AUTH` | `NOSASL` | 填 `NONE` 会被自动纠正为 `NOSASL` |
| `HIVE_DATABASE` | `default` | |

对应配置在 `conf/app/config.yaml` 的 `hive:` 段。`config.yaml` 是挂载进容器的，改它只需重启容器；改环境变量则要 `docker compose up -d <服务>`。

代码入口 `app/common/hive.py` 提供 `query / query_df / execute / execute_script`。`execute_script` 会做引号与注释感知的 SQL 切分 —— Hive 2.3 的 JDBC 不支持一次执行多条语句，这个坑已经处理过了。

---

## 8 远程访问与安全边界

只有 `8080` / `8000` 对外。要在本机浏览器里看 NameNode、Hive、MySQL，用 SSH 隧道把本地端口映射过去：

```bash
ssh -N \
  -L 8080:127.0.0.1:8080 \
  -L 8000:127.0.0.1:8000 \
  -L 9870:127.0.0.1:9870 \
  -L 9864:127.0.0.1:9864 \
  -L 10000:127.0.0.1:10000 \
  -L 10002:127.0.0.1:10002 \
  -L 3306:127.0.0.1:3306 \
  user@<服务器IP>
```

之后本地 `http://127.0.0.1:9870` 就是服务器上的 NameNode，PyHive 也能用 `127.0.0.1:10000` 直连。WebHDFS 需要同时映射 `9870` 与 `9864` —— 重定向目标是 DataNode。

**不要**把 `9870`、`10000`、`3306` 的绑定从 `127.0.0.1` 改成 `0.0.0.0`：Hive 的 NOSASL 模式没有认证，暴露到公网等于把数仓交给所有人；HDFS 也关了权限检查（`dfs.permissions.enabled=false`）。

生产对外开放只留 `8080` 更稳妥，`8000` 通过 Nginx 的 `/api/` 走。

---

## 9 部署验证

### 9.1 一键自检

```bash
bash scripts/healthcheck.sh
```

期望 9 行全部 `[OK]`、结尾 `failures: 0`：

| 检查 | 含义 |
|---|---|
| namenode-ui / datanode-ui | HDFS 两个组件 HTTP 可达 |
| hive-ui | HiveServer2 Web UI（10002）可达 |
| api-health | `/api/v1/health` 返回 200 |
| web | 前端首页 200 |
| hive-beeline | 能执行 `select 1` |
| mysql / redis | 口令正确、服务在线 |
| hdfs-write | 能在 HDFS 创建文件（验证写权限） |

### 9.2 三条手工核对

```bash
# 1. 数据是真的（应是真实片名与年份，不是 test movie 之类占位）
docker exec -i mr-hive-server beeline -u "jdbc:hive2://localhost:10000/default;auth=noSasl" -n root \
  -e "SELECT subject_id, title, release_year, douban_score FROM dwd.dim_movie ORDER BY douban_score DESC LIMIT 5"

# 2. 推荐结果数量（应远大于 0）
docker exec -i mr-hive-server beeline -u "jdbc:hive2://localhost:10000/default;auth=noSasl" -n root \
  -e "SELECT dt, count(*) FROM ads.rec_result GROUP BY dt"

# 3. 接口可用
curl -s "http://127.0.0.1:8000/api/v1/hot?size=3" | python3 -m json.tool
curl -s "http://127.0.0.1:8000/api/v1/stats" | python3 -m json.tool

# 4. 确认这批数据是哪个源抓的（detail_url 含 douban.com 即豆瓣源；
#    若为空且片名是英文，说明豆瓣被限流、已自动降级到 MovieLens）
docker exec -i mr-hive-server beeline -u "jdbc:hive2://localhost:10000/default;auth=noSasl" -n root \
  -e "SELECT title, detail_url FROM ods.ods_movie WHERE dt='$(date +%F)' LIMIT 3"
```

拿真实用户试个性化推荐：

```bash
# 取一个评分最多的 user_hash，替换下面的 <hash>
curl -s "http://127.0.0.1:8000/api/v1/recommend?user_id=<hash>&size=5" | python3 -m json.tool
```

结果里 `reason` 出现 `cf` / `content` 说明个性化生效；全是 `cold` 说明该用户不在评分矩阵里。

浏览器打开 `http://<服务器IP>:8080/`，应有真实海报与片单；API 文档在 `http://<服务器IP>:8000/docs`。

---

## 10 API 速查

统一响应体：`{"code":0,"message":"ok","data":{...},"trace_id":"..."}`。

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/v1/auth/register` | 注册，返回 JWT |
| POST | `/api/v1/auth/login` | 登录 |
| POST | `/api/v1/auth/guest` | 游客账号 |
| GET | `/api/v1/auth/me` | 当前用户（需 Bearer） |
| GET | `/api/v1/recommend?user_id=&size=&algo=` | 推荐，`algo` 可选 `hybrid/cf/content/hot` |
| GET | `/api/v1/movies/search?q=&genre=&year_from=&year_to=&sort=&page=&size=` | 搜索，`sort` 可选 `score/hot/new/rating` |
| GET | `/api/v1/movies/{subject_id}` | 详情（含相似 6 条、真实短评 6 条） |
| GET | `/api/v1/movies/{subject_id}/similar?size=` | 相似影片 |
| GET | `/api/v1/hot?size=` | 热度榜（贝叶斯加权，站点自身算法） |
| GET | `/api/v1/chart?key=&size=` | **豆瓣实时榜单**，`key` 取 `movie_real_time_hotest` / `movie_weekly_best` / `movie_top250` / `movie_showing` / `movie_hot_gaia` |
| GET | `/api/v1/genres?limit=` | 类型分布与片量 |
| GET | `/api/v1/me/behaviors?limit=` | 我的评分/片单记录（需 Bearer） |
| GET | `/img/{subject_id}` | 海报代理（服务端带豆瓣 Referer 取图并缓存） |
| POST | `/api/v1/feedback` | 收藏/评分（需 Bearer） |
| GET | `/api/v1/stats` · `/tasks` · `/eval/latest` | 运维观测 |
| GET | `/api/v1/health` | 组件健康（MySQL / Redis / Hive） |
| GET | `/metrics` | Prometheus 指标（经 Nginx 暴露） |

```bash
TOKEN=$(curl -s -X POST http://127.0.0.1:8000/api/v1/auth/guest | python3 -c "import sys,json;print(json.load(sys.stdin)['data']['token'])")
UID=$(curl -s http://127.0.0.1:8000/api/v1/auth/me -H "Authorization: Bearer $TOKEN" | python3 -c "import sys,json;print(json.load(sys.stdin)['data']['user_id'])")
curl -s "http://127.0.0.1:8000/api/v1/recommend?user_id=$UID&size=5" | python3 -m json.tool
```

**海报为什么不能直连豆瓣**：豆瓣图床是 Referer 白名单，实测三种情况：

| 请求头 | 结果 |
|---|---|
| `Referer: http://<你的域名>/` | `403` |
| 不带 `Referer` | `418` |
| `Referer: https://movie.douban.com/` | `200 image/jpeg` |

所以 `<img src="https://img2.doubanio.com/...">` 在浏览器里一定失败（早期版本只剩渐变占位图就是这个原因）。
现在统一走 `/img/{subject_id}`：API 带豆瓣 Referer 取图 → 原子写入 `data/posters/` → Nginx 再缓存 30 天，
第二次访问完全不出网。想清缓存直接 `rm -rf data/posters/*`。

---

## 11 数据更新

| 方式 | 命令 | 说明 |
|---|---|---|
| 自动 | 无需操作 | `mr-crawler` 每天 03:30 执行一次，时间由 `CRAWL_CRON_HOUR` / `CRAWL_CRON_MINUTE` 控制。豆瓣源每次都把 8 个榜单**整体重采一遍**（约 33 次请求），所以首页名次、评价人数、新上映影片每天都跟着豆瓣走；短评则按「补过的不再补」轮换（进度记在 `data/state/douban_seen.txt`） |
| **热榜高频同步（推荐）** | `bash scripts/sync_hot.sh` + crontab | 只采榜单卡片（`--detail-limit 0`，约 1 分钟）→ ETL → `rec.chart_sync` 刷新 MySQL 名次/快照并登记同步时间。**首页名次、评分、海报每 15 分钟跟豆瓣走**，页面右下角显示「x 分钟前同步」。见下方 crontab 配置 |
| 手动全链路 | `bash scripts/fetch_data.sh` | 参数 `<dt> <source> <limit>`，默认豆瓣 |
| 只重跑某阶段 | `bash scripts/rerun.sh etl 2026-11-28` | 阶段：`fetch / etl / rec / ads / cache` |
| 补长简介 | `docker compose run --rm --entrypoint python crawler -m datasource.backfill_intro --dt 2026-11-28` | 海报在榜单卡片里就有（见下），这个任务只补长简介；移动端 HTML 一个窗口约 240 页，超出会 403 |
| 外部 cron 托管 | `bash scripts/pipeline_daily.sh` | 挂分区 → ETL → 推荐 → 预热，日志写 `logs/pipeline_<dt>.log` |
| **旧版本升级** | `git pull && bash scripts/upgrade.sh` | 已有部署一条命令升级：更新镜像 → 补建榜单表 → 重采榜单（补全海报与名次）→ ETL → 推荐 → 重启，全流程幂等 |

### 11.1 热榜实时化：15 分钟同步一次豆瓣

榜单卡片接口是豆瓣最宽松的一档（33 次请求拿全 8 个榜），单独拎出来做成高频任务，
不动详情与短评采集。在宿主机加一条 crontab（`crontab -e`）：

```bash
# 每 15 分钟同步一次豆瓣热榜（flock 防止上一轮还没跑完就叠上来）
*/15 * * * * flock -n /tmp/mr_hot.lock bash /opt/movie-rec/scripts/sync_hot.sh >/dev/null 2>&1
```

链路：`sync_hot.sh` 采集卡片 → `etl.run` 刷新 `dim_movie`/`ads.chart_movie` →
`rec.chart_sync` 写 `movie_chart`、补新片快照、在 `sync_log` 登记完成时间。
`/api/v1/stats` 的 `updated_at` 取快照时间与同步时间的较大者，前端每分钟轮询一次、
相对时间每 30 秒自转，页面上始终显示「刚刚同步 / x 分钟前同步」。
日志按天写在 `logs/sync_hot_<dt>.log`。推荐结果（协同过滤）仍是每日全量任务更新，
高频任务只负责榜单与影片资料实时性。

`.env` 里切换数据源。**全部由代码直接抓取，没有一个需要你去申请账号**：

| `DATA_SOURCE` | 需要 Key | 得到什么 |
|---|---|---|
| `douban`（默认） | **否** | 豆瓣移动端公开接口：影片元数据 + 真实用户星级，开箱即用 |
| `movielens` | **否** | GroupLens 公开数据集，HTTP 直接下载 zip |
| `tmdb` | 是 | TMDB 海报、多语言简介、全球榜单（可选增强） |
| `both` | 是 | TMDB 元数据 + MovieLens 评分（两者用 tmdbId 对齐） |
| `crawler` | 否 | 桌面版 HTML 爬虫。**不推荐**：详情页已启 JS 风控，见 [13 排错](#13-排错) |

**关于豆瓣的匿名配额（重要，别踩坑）**：

豆瓣按**出口 IP** 限流，超了返回 `HTTP 400` + `{"code": 1309, "msg": "subject_ip_rate_limit"}`。
换 UA、换 Referer、加匿名 Cookie 都无效。但**三类接口的严苛程度差得很远**，这是实测结论：

| 接口 | 用途 | 实测状态 |
|---|---|---|
| `subject_collection/{name}/items` | 榜单卡片 | 宽松。Top250 一次 `count=250` 直接给 250 部；高分榜/经典榜一次 50 部 |
| `movie/{id}/interests` | 用户短评（真实星级） | 正常，每部 1~2 页 × 50 条随便抓 |
| `movie/{id}` | 影片详情（长简介/片长/别名） | **极严**，匿名 IP 基本一开口就 1309 |

所以采集改成了三段，把最贵的接口绕开：

1. **榜单卡片批量入库**：一次请求 250 部，卡片里已经带着片名、年份、地区、类型、
   导演、主演、豆瓣评分、评价人数。8 个榜单 33 次请求就拿到 **970 部**，
   整个过程 20 秒，落盘后立刻能跑 ETL。
2. **热门片抓短评**：按评价人数取前 `DOUBAN_DETAIL_LIMIT` 部，每部 2 页短评
   （约 100 条真实星级），这是协同过滤的原料。200 部约 400 次请求、40 分钟。
3. **海报直接来自榜单卡片，不必二次请求**：八个榜单的卡片结构并不统一，海报出现在
   三个不同位置——Top250 / 一周口碑给 `cover_url` + `pic.large`；高分榜 / 经典榜 /
   热门 / 热映 / 待映只给 `cover.url`；实时热门两处都有。采集端按
   `cover_url → pic.large → pic.normal → cover.url → photos[0]` 依次取，一网打尽。
   （早期版本只读前两种，导致非 Top250 进来的影片海报全空，页面上一大片灰块，
   这是当时最大的观感问题，现已修正。）

同一个榜单请求还会顺手产出 **榜单名次**（`ods.ods_movie_chart`）：首页的
「实时热门 No.1」和右侧排名列表读的就是豆瓣当天的真实名次，不是按评分自己排的。

实测配额（单出口 IP，2026-11）：

| 现象 | 数据 |
|---|---|
| 一个窗口内可用请求数 | 约 40~50 次 |
| 触发 1309 后恢复时间 | 7~10 分钟（连续触发会更久） |
| 0.3 req/s 持续请求 | 第 40 次左右开始 400 |
| 3.0 req/s | 立刻 400，且封禁时间明显变长 |

**瓶颈是窗口配额，不是瞬时速率**——把 `DOUBAN_QPS` 从 1.0 降到 0.3 只是让请求更平滑，
总量不会变多。程序做了五层保护，**不会让部署卡死**：

1. **令牌桶限速**：默认 0.3 req/s，允许 3 个短突发；
2. **按接口类型分配冷却预算**：榜单 100 次、短评 30 次、详情 **0 次**。
   详情被掐就整轮放弃补详情，绝不为了它空转几小时（早期版本就吃过这个亏：
   `ping()` 走的是详情接口，一启动就卡在冷却里，日志全是 cooldown）；
3. **命中 1309 原地冷却 180 秒**后重试同一请求，整轮采集不中断；
4. **边采边传**：每 200 部落盘并上传 HDFS，随时可以拿当时的数据跑 ETL；
5. **彻底不行才降级 MovieLens**：榜单接口冷却 100 次仍失败才切换。

豆瓣源的可调参数：

| 变量 | 默认 | 说明 |
|---|---|---|
| `DOUBAN_LIMIT` | `2000` | 榜单卡片上限。8 个榜单去重后实际约 970~1200 部 |
| `DOUBAN_DETAIL_LIMIT` | `200` | 抓短评（并尝试补详情）的影片数，按评价人数取前 N；`0` 表示只入卡片 |
| `DOUBAN_INTEREST_PAGES` | `2` | 每部抓多少页短评（50 条/页）。第一页不足 20 条时自动跳过第二页 |
| `DOUBAN_COLLECTIONS` | Top250 + 高分榜 + 经典榜 + 热门 + 热映 + 口碑 + 实时热门 + 即将上映 | 榜单来源，逗号分隔 |
| `DOUBAN_QPS` | `0.3` | 稳态速率。调高只会更快撞上窗口配额 |
| `DOUBAN_COOLDOWN_SECONDS` | `180` | 命中 1309 后冷却多久再试 |
| `DOUBAN_MAX_COOLDOWNS` | `100` | 榜单接口连续冷却多少次后放弃并降级 |
| `DOUBAN_SKIP_SEEN` | `1` | 第二段（详情 + 短评）是否跳过已补过的影片。榜单卡片不受它影响，始终全量重采 |

**榜单链路（首页热榜的数据来源）**：

```
datasource.sync  →  /warehouse/ods/chart/dt=YYYY-MM-DD   (ods.ods_movie_chart)
etl + ads_load   →  ads.chart_movie   (dt 分区，保留历史)
rec.train        →  MySQL movie_chart (按 chart_key + subject_id 唯一)
GET /api/v1/chart?key=movie_real_time_hotest  →  前端首屏
```

榜单**每次都是全量快照**：8 个榜单三十来次请求就能全拿到，没有理由只采新上榜的片子——
那样第二天首页就只剩几部新片有名次。`rec.train` 回看最近 45 天的分区、按 `(榜单, 影片)`
取最后一次采集到的名次，再整表覆盖 MySQL，所以某部片掉出榜单后旧名次最多保留 45 天。
`movie_chart` 为空时 `/chart` 返回空列表，前端自动退回按评价人数的热度榜，不会白屏。

**同一部片在 ODS 里会有多行**（榜单卡片行、详情行、补全任务写的行），ETL 的处理规则是：
评分、评价人数等以 `crawl_time` 最新的一行为准；简介、海报、片长、语言、IMDb 编号
在最新一行为空时回退到历史出现过的非空值。否则重采一次榜单就会把后台补好的简介冲掉。

想立刻刷新首页榜单（约 5 分钟，不含短评）：

```bash
git pull && bash scripts/upgrade.sh     # 重采 → ETL → 推荐 → 重启
```

长简介和短评是慢任务，受豆瓣配额限制，不影响页面先用，想补的时候单独跑：

```bash
# 热门片抓短评（协同过滤的原料），200 部约 40 分钟
docker compose run --rm crawler python -m datasource.sync --source douban --dt $(date +%F) --detail-limit 200
# 逐部补长简介，移动端 HTML 一个窗口约 240 页，超了会自动退避
docker compose run --rm --entrypoint python crawler -m datasource.backfill_intro --dt $(date +%F)
```

换更大的数据集：`MOVIELENS_URL` 改为 `https://files.grouplens.org/datasets/movielens/ml-25m.zip`（约 250 MB，2500 万条评分），同时把 `MOVIELENS_MIN_RATINGS` 从 20 调到 50~100，否则内存吃不住。

改完 `.env` 或 `config.yaml` 后让容器重新读取：

```bash
docker compose up -d crawler      # 或 api / etl 等受影响的服务
```

---

## 12 日常运维

```bash
docker compose ps                          # 状态
docker compose logs -f --tail=200 api      # 日志（api/crawler/etl/rec 分别看）
docker compose stop                        # 停容器，保留数据卷
docker compose down                        # 删容器与网络，保留数据卷
docker compose down -v                     # 连数据卷一起删（HDFS/MySQL 数据全没，慎用）
```

| 任务 | 操作 |
|---|---|
| 改代码后重启 | 源码部署：`docker compose up -d --build api crawler`；镜像部署：换 tag 后 `pull` + `up -d` |
| 改推荐参数 | 改 `conf/app/config.yaml` 的 `rec:` 段 → `bash scripts/rerun.sh rec` |
| 改内存上限 | 改 `.env` 的 `*_MEM` → `docker compose up -d`（会重建受影响容器） |
| 备份 | `bash scripts/backup.sh`，输出到 `data/exports/backup/<dt>/`（Metastore、MySQL、HDFS 元数据，保留 7 天） |
| 磁盘清理 | `docker image prune -f`；HDFS 历史分区 `hdfs dfs -rm -r -skipTrash /warehouse/ods/movie/dt=<旧日期>` |
| 时区不对 | 全容器 `TZ=Asia/Shanghai`，改 `.env` 后重建 |

`make` 快捷命令（源码部署场景）：

```bash
make init      # 生成 .env
make build     # 构建 app + web 镜像
make up        # 启动
make up-build  # 构建并启动
make data      # 拉数据跑流水线
make health    # 自检
make backup    # 备份
make test      # 单元测试
```

---

## 13 排错

| 现象 | 原因与处理 |
|---|---|
| `docker compose up` 刷几十行 `variable is not set`，最后 `'services[datanode].mem_limit' invalid size: ''` | 没有 `.env`。compose 把未定义变量当空串塞进 `mem_limit`。先 `cp .env.example .env` |
| `permission denied ... /var/run/docker.sock` | 当前用户不在 `docker` 组：`sudo usermod -aG docker $USER`，然后**重新登录** |
| `mr-datanode` 反复重启 | 数据卷所在文件系统不支持（NFS / 网络盘 / NTFS 挂载）。项目目录必须在本地 ext4 / xfs 上 |
| `mr-hive-server` 长时间 unhealthy | 首次启动 Metastore 建 schema 需 2~3 分钟，属正常；超过 10 分钟看 `docker compose logs hive-metastore` |
| beeline 报 `TSocket read 0 bytes` | 连接串漏了 `;auth=noSasl`，卡在 SASL 握手 |
| `SELECT` 查不到刚灌的数据 | 没挂分区：`bash scripts/load_partitions.sh <dt>`，再 `SHOW PARTITIONS ods.ods_movie` 确认 |
| `/api/v1/recommend` 返回 50302 | 推荐结果没生成：`bash scripts/fetch_data.sh` 或 `scripts/rerun.sh rec <dt>` |
| 推荐全是 `reason=cold` | 该用户不在评分矩阵里。换成 `dwd.fact_user_rating` 中真实存在的 `user_hash` |
| 前端能开但列表空 | `/api/v1/health` 看 MySQL / Redis 是否 down；再看 `docker compose logs api` |
| 豆瓣同步报 `HTTP 400` | **这不是接口坏了，是限流**。rexxar 接口超速时返回 400 而非 429。代码会自动降速重试；持续出现就把 `DOUBAN_QPS` 调到 `0.5` 或更低 |
| 豆瓣同步大量 `HTTP 400` 且降速无效 | 出口 IP 被临时限制，等 10~30 分钟再跑，或换一条出口网络 |
| `fetch_data.sh` 报需要 `TMDB_API_KEY` | 你显式指定了 `--source tmdb`。不需要 TMDB 就用默认 `douban`，它不要 Key |
| 拉镜像 401 unauthorized | GHCR 私有包：`docker login ghcr.io`，或把包可见性改 public |
| 构建时 `libgomp.so.1 not found` | 换了自定义基础镜像，缺 `libgomp1` |
| 改了口令但服务连不上 | MySQL / Redis 口令**仅首次创建数据卷时生效**。要改需 `docker compose down -v` 重建（数据会丢） |

---

## 14 数据来源与许可

**没有任何数据源需要你去注册或申请 Key**，全部由代码在运行时直接抓取。

| 源 | 获取方式 | 需要 Key | 条款与注意 |
|---|---|---|---|
| 豆瓣（默认） | `m.douban.com/rexxar/api/v2/*` 公开接口 | **否** | 受站点服务条款约束。代码内置自适应限速（基准 1.25 秒/次，被限流自动降速）。**仅限个人学习/研究，商用请自行取得授权** |
| GroupLens MovieLens | `files.grouplens.org` 直接下 zip | **否** | 仅限研究/教育用途，不得商用，不得尝试反匿名化用户 |
| TMDB（可选） | REST API | 是，[免费申请](https://www.themoviedb.org/settings/api) | 需保留 “This product uses the TMDB API but is not endorsed or certified by TMDB.” 声明 |

关于豆瓣接口的三点说明：

1. 用的是豆瓣移动版 Web 自己在用的公开 JSON 端点 —— 不需要登录态、不需要 Cookie、不需要 Token。
2. **桌面版 HTML 页面已抓不动**：`movie.douban.com/subject/xxx/` 现在返回 JS 挑战页（约 2.9 KB 空壳，标题只显示“豆瓣”），`requests` 拿到的 HTML 里没有片名。所以 `DATA_SOURCE=crawler` 这条 HTML 路径默认关闭，只在你有额外手段（如真实浏览器）时才值得启用。
3. 影片主键用豆瓣原生 `subject_id`，与 TMDB 的 ID 是两套体系，**不能混用**，因此不提供“豆瓣 + TMDB 合并”模式。需要评分驱动的推荐时，单独跑 `douban` 或 `movielens` 即可。

仓库内**不包含**任何影片数据、评分数据或虚构样例数据。所有数据在部署时从上述来源实时拉取，`data/`、`logs/` 已在 `.gitignore` 中。

`docs/01-需求文档.md`、`docs/02-部署文档.md` 是立项期的设计与部署规划，作为设计依据保留。实现上数据源已演进为“豆瓣公开接口（默认）+ MovieLens（备选）+ TMDB（可选增强）”，**以本 README 为准**；存储设计、字段定义、推荐公式、端口规划等章节仍然有效。

---

## 附录 A 配置项总表

### A.1 必须修改（`.env`）

| 变量 | 生成方式 | 备注 |
|---|---|---|
| `MYSQL_ROOT_PASSWORD` | `openssl rand -hex 16` | 首次启动后不可改 |
| `MYSQL_PASSWORD` | `openssl rand -hex 16` | 同上 |
| `REDIS_PASSWORD` | `openssl rand -hex 16` | |
| `JWT_SECRET` | `openssl rand -hex 32` | 建议 ≥ 32 字符 |
| `USER_HASH_SALT` | `openssl rand -hex 16` | 上线后不可更换 |

`scripts/deploy.sh` 会自动生成这 5 项；`scripts/quickstart.sh` 只生成模板，需要手工改。

### A.2 按需调整

| 变量 | 默认 | 何时改 |
|---|---|---|
| `WEB_PORT` / `API_PORT` | 8080 / 8000 | 端口冲突，或只想对外暴露 8080 |
| `DATA_SOURCE` | `douban` | 想换数据源才改；`douban` 与 `movielens` 都不需要 Key |
| `DOUBAN_LIMIT` | 1200 | 单轮采集量。按 0.5 req/s 算，1200 部约需 1.5 小时 |
| `DOUBAN_INTEREST_PAGES` | 2 | 调高→评分矩阵更密→协同过滤更准，但抓取更慢 |
| `DOUBAN_QPS` | 0.5 | 被限流（HTTP 400）时降到 0.3 |
| `TMDB_API_KEY` | 空 | 完全可选，留空即跳过 |
| `MOVIELENS_URL` | ml-latest-small | 换 `ml-25m.zip` 得更大评分矩阵 |
| `MOVIELENS_MIN_RATINGS` | 20 | 内存紧张时调到 50~100 |
| `APP_IMAGE` / `WEB_IMAGE` | 本地 tag | GHCR 部署时必须是 `ghcr.io/<owner>/movie-rec-{app,web}:<tag>` |
| `TZ` | Asia/Shanghai | |
| `NN_MEM` `DN_MEM` `HS2_MEM` `MS_MEM` `PG_MEM` `MYSQL_MEM` `REDIS_MEM` `API_MEM` `JOB_MEM` | 1.5g / 2g / 2.5g / 768m / 512m / 1g / 512m / 768m / 1g | 8 GB 机器整体按 0.6 比例下调，`HS2_MEM` 不低于 1.5g |
| `CRAWL_QPS` / `CRAWL_MAX_PAGES` | 0.33 / 1200 | 仅 `DATA_SOURCE=crawler`（HTML 爬虫）生效 |

### A.3 配置文件

| 文件 | 作用 |
|---|---|
| `conf/app/config.yaml` | 唯一参数源：采集限速、数据源、Hive 连接、推荐权重、API 缓存 TTL 与限流 |
| `conf/hadoop.env` | HDFS 配置：`fs.defaultFS`、`dfs.replication=1`、关闭权限检查、开启 WebHDFS |
| `web/default.conf` | 前端静态资源 + `/api/` 反代到 `api:8000` |
| `sql/01_schema.hql` | 建库建表（4 库 18 表） |
| `sql/02_etl.hql` | ODS → DWD/DWS 清洗建模 |
| `sql/03_ads_load.hql` | staging → ADS 装载 |
| `sql/mysql/init.sql` | 业务库建表（账号、行为、快照、任务、评估） |

---

## 附录 B 目录结构

```
movie-rec/
├── docker-compose.yml          12 个服务（10 常驻 + 2 jobs）
├── .env.example                源码部署变量模板
├── .env.ghcr.example           镜像部署变量模板（OWNER 占位）
├── Makefile                    常用命令封装
├── conf/
│   ├── app/config.yaml         唯一参数源
│   └── hadoop.env              HDFS 配置
├── sql/
│   ├── 01_schema.hql           四层建表
│   ├── 02_etl.hql              清洗建模
│   ├── 03_ads_load.hql         ADS 装载
│   └── mysql/init.sql          业务库
├── app/
│   ├── Dockerfile              构建上下文 = 仓库根
│   ├── common/                 config schema hive webhdfs mysql redis security text tasks logging
│   ├── datasource/             tmdb / movielens / sync
│   ├── crawler/                parser / run / scheduler
│   ├── etl/run.py              ETL 入口
│   ├── rec/                    features / model / train / warm_cache
│   └── api/                    main / routes / services / schemas / errors / metrics
├── web/                        Nginx + 原生单页（无构建步骤）
├── scripts/
│   ├── quickstart.sh           方式一：构建 + 初始化 + 数据 + 自检
│   ├── deploy.sh               方式二：GHCR 镜像一键部署
│   ├── bootstrap.sh            起 HDFS/Hive、建表、起业务服务
│   ├── fetch_data.sh           拉真实数据 + ETL + 训练 + 预热
│   ├── load_partitions.sh      挂 dt 分区
│   ├── rerun.sh                按阶段重跑
│   ├── pipeline_daily.sh       每日流水线（可交给外部 cron）
│   ├── healthcheck.sh          9 项自检
│   └── backup.sh               备份 Metastore / MySQL / HDFS 元数据
├── tests/                      单元测试（数据源、解析、模型、SQL、安全）
├── docs/                       需求/部署规划文档、architecture.svg
└── .github/workflows/          ci.yml + publish.yml（GHCR 自动构建）
```

---

## 需要帮助时

- 部署卡住：先 `bash scripts/healthcheck.sh`，再看 [第 13 章](#13-排错)。
- 数据查不到：先 `SHOW PARTITIONS`，九成是分区没挂。
- 接口报错：`curl /api/v1/health` 看组件，`docker compose logs -f api` 看堆栈。
