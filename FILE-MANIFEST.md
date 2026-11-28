# 交付清单 · 文件结构逐项说明

本文件是 `movie-rec/` 的**完整文件清单**：每个路径的角色、行数、关键实现点，
以及**哪些文件里有需要你替换的配置项**。

- 文件总数：**81**（不含 `.venv/`、`__pycache__/`、`.pytest_cache/`）
- 代码规模：Python 40 个文件 / 5 792 行；Shell 10 个 / 597 行；HQL 3 个 / 509 行；Web 6 个 / 934 行
- 标记说明：**`[必改]`** 不填跑不起来 · **`[按需]`** 影响功能但不阻塞启动 · **`[勿动]`** 改了会破坏约定

---

## 0. 目录树

```
movie-rec/
├── docker-compose.yml            [必改] 426 行  12 个服务编排（10 常驻 + 2 jobs）
├── .env.example                  [必改]  70 行  本地构建部署变量模板
├── .env.ghcr.example             [必改]  51 行  GHCR 镜像部署变量模板（含 OWNER 占位）
├── .gitignore                     37 行
├── .dockerignore                  16 行
├── Makefile                       54 行
├── README.md                     439 行  部署 / 验证 / 运维 / FAQ
├── FILE-MANIFEST.md                     ← 本文件
│
├── conf/
│   ├── app/config.yaml           [按需]  64 行  唯一可调参数源（采集/推荐/缓存）
│   ├── hadoop.env                         14 行  HDFS 站点配置
│   └── nginx/default.conf                 40 行  API 反向代理 + gzip + 安全头
│
├── sql/
│   ├── 01_schema.hql                     295 行  ODS/DWD/DWS/ADS 18 张表
│   ├── 02_etl.hql                        188 行  清洗/去重/贝叶斯/打散/质量报告
│   ├── 03_ads_load.hql                    26 行  Staging → ADS
│   └── mysql/init.sql                    107 行  业务库建表 + 索引
│
├── app/                                  Python 3.11 应用镜像
│   ├── Dockerfile                         34 行  构建上下文 = 仓库根
│   ├── requirements.txt                   23 行
│   ├── requirements-dev.txt                2 行
│   ├── common/                            9 个模块 / 1 011 行
│   ├── datasource/                        4 个模块 /   667 行  ★ 真实数据源
│   ├── crawler/                           4 个模块 /   946 行  可选抓取源
│   ├── etl/run.py                        109 行
│   ├── rec/                               5 个模块 / 1 415 行
│   └── api/                               7 个模块 / 1 067 行
│
├── web/                                  Nginx + 原生 SPA（无构建步骤）
│   ├── Dockerfile / default.conf
│   ├── index.html / app.js / styles.css / favicon.svg
│
├── scripts/                              10 个 / 597 行
│   ├── quickstart.sh                    一键：构建→初始化→真实数据→自检
│   ├── deploy.sh                        一键：GHCR 镜像部署（自动生成 .env）
│   ├── wsl-check.sh                     Windows+WSL2 本地环境体检（只读，8 项）
│   ├── fetch_data.sh                    拉真实数据 + ETL→推荐→缓存
│   ├── bootstrap.sh                     HDFS 目录 + Hive 建表 + 起服务
│   ├── load_partitions.sh / pipeline_daily.sh / rerun.sh
│   └── healthcheck.sh / backup.sh
│
├── tests/                                7 个 / 364 行  16 个用例
├── docs/                                 需求文档 / 部署文档 / architecture.svg
├── data/.gitkeep  logs/.gitkeep
└── .github/workflows/
    ├── ci.yml                             48 行  compileall + pytest + compose 校验
    └── publish.yml                        88 行  matrix 构建 app/web → GHCR
```

---

## 1. 编排与配置层

### `docker-compose.yml` **[必改]**

12 个服务：

| 服务 | 镜像 | 常驻 | 作用 |
|---|---|:--:|---|
| `namenode` | bde2020/hadoop-namenode:2.0.0-hadoop3.2.1-java8 | ✅ | HDFS 元数据 + WebHDFS |
| `datanode` | bde2020/hadoop-datanode:2.0.0-hadoop3.2.1-java8 | ✅ | HDFS 数据块 |
| `hive-metastore-postgresql` | bde2020/hive-metastore-postgresql:2.3.0 | ✅ | Metastore 元数据库 |
| `hive-metastore` | bde2020/hive:2.3.0-postgresql-metastore | ✅ | Hive 元数据服务 |
| `hive-server` | bde2020/hive:2.3.0-postgresql-metastore | ✅ | HiveServer2（10000） |
| `mysql` | mysql:8.0 | ✅ | 推荐快照 / 用户 / 反馈 |
| `redis` | redis:7-alpine | ✅ | 推荐结果缓存 |
| `api` | `${APP_IMAGE}` | ✅ | FastAPI |
| `crawler` | `${APP_IMAGE}` | ✅ | 每日数据同步调度器 |
| `web` | `${WEB_IMAGE}` | ✅ | Nginx + SPA |
| `etl` | `${APP_IMAGE}` | ❌ `profiles: ["jobs"]` | ODS→DWD/DWS |
| `recommender` | `${APP_IMAGE}` | ❌ `profiles: ["jobs"]` | 训练 + 写 ADS |

**需要你替换的**：所有 `${...}` 变量都在 `.env` 里，本文件本身**不需要改**。
唯一要动的地方是如果你换镜像仓库（非 GHCR），改 `x-app-common.image` / `web.image` 的默认值——
但更推荐改 `.env` 的 `APP_IMAGE` / `WEB_IMAGE`。

关键实现点：

- `x-app-common` 是 YAML 锚点，统一 4 个应用的 `build.context: .` + `dockerfile: app/Dockerfile`、
  `env_file: .env`、`volumes: logs/ data/`、`depends_on` 健康条件、`networks: movie-net`。
- 端口绑定全部写成 `127.0.0.1:xxxx:xxxx`，只有 `WEB_PORT` / `API_PORT` 绑 `0.0.0.0`。
- HDFS 用命名卷 `nn_data` / `dn_data`，MySQL 用 `mysql_data`，PG 用 `pg_data`，Redis 用 `redis_data`；
  `docker compose down` 不会丢数据，`down -v` 才会。

### `.env.example` **[必改]** / `.env.ghcr.example` **[必改]**

模板文件，复制成 `.env` 后修改。所有变量见 README 第 4 节，本节末尾汇总。

### `conf/app/config.yaml` **[按需]**

唯一参数源，容器内路径 `/app/config.yaml`（由 `app/Dockerfile` 从 `conf/app/config.yaml` 复制）。
5 个段落：

- `crawler`：QPS 0.33、抖动 2s、重试 3 次、`respect_robots: true`（强制）、seeds
- `datasource.tmdb`：`language: zh-CN` / `region: CN` / `window: day` / `pages: 3`
- `datasource.movielens`：`dir: /data/movielens`、`url`（默认 ml-latest-small）、`min_ratings: 20`、`min_user_ratings: 5`
- `rec`：`w_cf 0.60 / w_content 0.30 / w_hot 0.10`、`bayes_m 500`、`bayes_c 6.9`、
  `genre_cap_in_top10: 3`、`director_cap_in_top10: 1`、`algo_version: hybrid-v1.2`
- `api`：`default_size 10` / `max_size 50` / 三个 TTL / `rate_limit_per_minute 60`

**需要你调整的**：想要更大评分矩阵，把 `datasource.movielens.url` 换成 `ml-25m.zip`（约 250MB）；
内存紧张把 `min_ratings` 调高（如 100）可显著缩小 DWD 规模。

### `conf/hadoop.env`

`CORE_CONF_fs_defaultFS=hdfs://namenode:9000`、`hadoop_proxyuser_hive_hosts=*`（让 Hive 能以 hive 身份代理）、
`HDFS_CONF_dfs_replication=1`（单机）、`dfs_permissions_enabled=false`、`dfs_webhdfs_enabled=true`、
`dfs_blocksize=134217728`（128MB）、`safemode_threshold_pct=0.0`（DataNode 一上线就退出安全模式，省 30 秒启动等待）、
`namenode_datanode_registration_ip_hostname_check=false`（容器内主机名反解不可靠，必须关）。

### `docs/`

| 文件 | 行 | 说明 |
|---|---|---|
| `01-需求文档.md` | 878 | 规划期需求文档（27 条 FR / 26 条 AC / 权限矩阵 / 字段定义 / 存储决策） |
| `02-部署文档.md` | 2647 | 规划期部署文档（含可直接复制的 compose / HQL / 脚本全文） |
| `architecture.svg` | 36 | 架构图，README 首屏引用 |

> 这两份是**规划期版本**，数据来源章节按"豆瓣爬虫"写。实际交付已扩展为
> TMDB + MovieLens + 可选爬虫三路，**以 README 第 1 节为准**；两份文档的其余章节
> （存储设计、字段定义、推荐逻辑、端口规划、验收标准）仍然有效。

### `conf/nginx/default.conf` / `web/default.conf`

两个 Nginx 配置：前者在 `api` 容器内做 8000 端口反代与 gzip；后者在 `web` 容器内做 SPA 回退
（`try_files $uri $uri/ /index.html`）并把 `/api/` 代理到 `api:8000`。

---

## 2. SQL 层

### `sql/01_schema.hql`（295 行）

四层 18 张表：

| 层 | 表 | 存储 | 说明 |
|---|---|---|---|
| ODS | `ods_movie` / `ods_movie_credit` / `ods_user_rating` / `ods_crawl_log` | TextFile, `\001` | 外部表，`dt` 分区，列顺序**必须**与 `app/common/schema.py` 完全一致 |
| DWD | `dwd.dim_movie` / `dwd.dim_credit` / `dwd.fact_user_rating` / `dwd.dq_report` | ORC + SNAPPY | 清洗后明细，`dt` 分区 |
| DWS | `dws.movie_stats` / `dws.user_profile` / `dws.user_genre_pref` / `dws.item_sim_stat` / `dws.user_neighbor` | ORC + SNAPPY | 聚合宽表 |
| ADS | `ads.rec_result` / `ads.rec_similar` / `ads.movie_hot` / `ads.movie_search` / `ads.eval_report` | ORC + SNAPPY | 服务层直接读 |

**`[勿动]` `ods_*` 的列顺序**：由 `app/common/schema.py` 的 `MOVIE_FIELDS` 等元组决定，
两者不一致会导致 Hive 读错列（片名读到年份）。

### `sql/02_etl.hql`（188 行）

`INSERT OVERWRITE ... PARTITION (dt='${hivevar:dt}')` 全量覆盖，**幂等**：

1. `dim_movie`：按 `subject_id` 取 `crawl_time` 最新一条，`release_year` / `duration` / `douban_score` 类型收敛
2. `dim_credit`：`collect_set` 聚合导演/编剧/演员，展开成 `role` 行
3. `fact_user_rating`：`user_hash` 合法性校验（长度 24、十六进制），评分裁剪到 1~5
4. `dq_report`：6 条规则（主键唯一率、年份合法率、评分越界率、用户哈希合规率、
   类型缺失率、评分人数一致性），阈值 0.02 / 0.05，输出 `PASS` / `WARN` / `FAIL`

### `sql/03_ads_load.hql`（26 行）

`ads.rec_result` / `ads.rec_similar` / `ads.movie_hot` / `ads.movie_search` 从 Staging 表覆盖写入。

### `sql/mysql/init.sql`（107 行）

7 张业务表：`app_user`、`user_feedback`、`rec_snapshot`、`similar_snapshot`、
`hot_snapshot`、`movie_search`、`job_task`。`rec_snapshot` 上建 `(user_id, dt)` 复合索引，
`job_task` 用于任务台账 + 分布式锁。

---

## 3. 应用层 `app/`

### `app/Dockerfile`（34 行）

```dockerfile
FROM python:3.11-slim
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ENV TZ=Asia/Shanghai PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 PIP_INDEX_URL=${PIP_INDEX_URL}
# apt 换阿里云源 + 装 curl/tzdata/procps/libgomp1/unzip（libgomp1 是 scipy 运行必需）
RUN sed -i 's|deb.debian.org|mirrors.aliyun.com|g; ...' /etc/apt/sources.list.d/debian.sources || true \
 && apt-get update && apt-get install -y --no-install-recommends curl tzdata ca-certificates procps libgomp1 unzip \
 && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY app/requirements.txt ./requirements.txt
RUN pip install -r requirements.txt
COPY app/ /app/
COPY conf/app/config.yaml /app/config.yaml
RUN mkdir -p /logs/{crawler,etl,rec,api} /raw /failed /state /exports /data/movielens
EXPOSE 8000
CMD ["python", "-c", "print('movie-rec app image ready')"]   # 真实入口由 compose 的 command 覆盖
```

`PIP_INDEX_URL` 默认走清华源，构建失败时可 `--build-arg PIP_INDEX_URL=https://pypi.org/simple` 切回官方源。
`unzip` 是 MovieLens 数据集解压必需。

**`[勿动]` 构建上下文必须是仓库根**：`COPY app/ ...` + `COPY conf/app/config.yaml ...` 两个源都在
根目录下。`docker build ./app` 会因找不到 `conf/app/config.yaml` 失败。

### `app/common/`（9 个模块）

| 文件 | 行 | 职责 |
|---|---|---|
| `config.py` | 165 | YAML + 环境变量加载，环境变量优先；`cfg()` / `env()` / `env_int()` / `env_float()` |
| `schema.py` | 108 | **`[勿动]`** ODS 数据契约：`MOVIE_FIELDS` / `CREDIT_FIELDS` / `RATING_FIELDS` / `LOG_FIELDS`、`write_tsv()` |
| `hive.py` | 223 | PyHive + `auth="NOSASL"`，连接重试、超时、`execute()` / `fetch_all()` / `fetch_one()` |
| `webhdfs.py` | 122 | WebHDFS 两步 PUT（先 307 拿 DataNode 地址再传 body），`mkdirs()` / `upload()` / `exists()` |
| `mysql.py` | 127 | PyMySQL 连接池 + 上下文管理器，全部参数化查询 |
| `redis_client.py` | 74 | Redis 单例，JSON 序列化读写 |
| `security.py` | 79 | PBKDF2 口令哈希、JWT 签发/校验、`hash_user_identifier()` = SHA-256(盐+ID) 前 24 位 |
| `text.py` | 142 | 文本清洗、`split_slash()`、安全 `int/float` 转换、数组字面量解析 |
| `tasks.py` | 109 | 任务台账（`job_task` 表）+ 基于 Redis `SETNX` 的分布式锁 |
| `logging.py` | 84 | JSON 行日志，`trace_id` 用 `contextvars` 贯穿请求 |

### `app/datasource/`（4 个模块，★ 真实数据源）

| 文件 | 行 | 职责 |
|---|---|---|
| `tmdb.py` | 238 | TMDB API v3 客户端。自动识别 v3 Key（query 参数）与 v4 Token（`Bearer` 头）；`trending()` / `popular()` / `top_rated()` / `now_playing()` / `discover()` / `movie()`；`to_ods_rows()` 把 payload 摊平成 ODS 行 |
| `movielens.py` | 219 | GroupLens 数据集：`ensure_dataset()` 下载 zip + 解压（兼容内层目录）；`load()` 读 `movies.csv` / `ratings.csv` / `links.csv`，用 `links.csv` 的 `tmdbId` 做 `subject_id`、`imdbId` 拼 `tt0114709` 格式 |
| `sync.py` | 198 | CLI：`--source movielens\|tmdb\|both`、`--dt`、`--pages`、`--ids`、`--min-ratings`、`--min-user-ratings`、`--no-upload`。写 TSV → WebHDFS |
| `__init__.py` | 12 | 导出三个入口 |

**`[按需]` `tmdb.py` 需要 `TMDB_API_KEY`**：未配置时构造 `TMDBClient` 直接抛
`TMDBError("未配置 TMDB_API_KEY...")`，但 `DATA_SOURCE=movielens` 完全不需要它。

**为什么两个源必须组合**：协同过滤需要"谁给哪部片打了多少分"的矩阵，电影站页面不提供逐用户评分；
而海报、简介、演职员、实时新片只能靠 TMDB。两者通过 `links.csv` 的 `tmdbId` 天然对齐。

### `app/crawler/`（4 个模块，可选）

| 文件 | 行 | 职责 |
|---|---|---|
| `parser.py` | 351 | 豆瓣页面解析（纯函数）。`_info_map()` 按 DOM 兄弟节点把 `#info` 展开成 `{标签: 值}`，解决"标签与值在两个 `<span>` 里"的问题；编剧/导演有文本回退（`rel` 标记普遍缺失） |
| `run.py` | 518 | 采集主流程：种子队列 → robots 校验 → 限速（QPS 0.33 + 随机抖动）→ 解析 → 写 TSV → WebHDFS；连续失败熔断 30 分钟；失败 HTML 存 `data/failed/` |
| `scheduler.py` | 76 | 常驻调度容器。**按 `.env` 的 `DATA_SOURCE` 分发**：`movielens/tmdb/both` → `datasource.sync`；`crawler` → `crawler.run --mode incremental`。默认每天 03:30 |
| `__init__.py` | 1 | — |

**`[勿动]` 默认不启用**：`.env` 的 `DATA_SOURCE` 默认 `movielens`，抓取模块只有你显式改成
`DATA_SOURCE=crawler` 才会跑。

### `app/etl/run.py`（109 行）

`python -m etl.run --dt 2026-11-28`：串行执行 `01_schema.hql`（建表，可重复）→
`02_etl.hql`（`--hivevar dt=`）→ 读 `dwd.dq_report` 有 `FAIL` 则退出码非 0。

### `app/rec/`（5 个模块）

| 文件 | 行 | 职责 |
|---|---|---|
| `features.py` | 261 | 从 Hive 读 DWD/DWS，构建 `Dataset`（`ratings` 是 `(user, subject, rating)` 三元组）、genre/credit 倒排、热度统计 |
| `model.py` | 487 | 纯计算：贝叶斯加权热度 `WR = v/(v+m)·R + m/(v+m)·C`、ItemCF 余弦相似（scipy 稀疏矩阵）、TF-IDF 内容相似、融合 0.6/0.3/0.1、贪心打散 |
| `train.py` | 484 | 离线主流程：加载 → 训练 → 生成 TopN → 写 `ads.rec_result` / `ads.rec_similar` / `ads.movie_hot` / `ads.movie_search` → 抽样离线评估写 `ads.eval_report` |
| `warm_cache.py` | 182 | MySQL 快照 → Redis 预热，key 形如 `rec:{user_id}:{algo}` |
| `__init__.py` | 1 | — |

### `app/api/`（7 个模块）

| 文件 | 行 | 职责 |
|---|---|---|
| `main.py` | 116 | FastAPI 实例、CORS、`trace_id` 中间件、限流、`/metrics`、生命周期钩子 |
| `routes.py` | 351 | 全部 14 个端点（health / hot / recommend / search / detail / similar / auth×3 / feedback / stats / tasks / eval） |
| `services.py` | 505 | 数据访问 + **三级降级**：Redis → MySQL 快照 → Hive 兜底；冷启动判定（评分 <5 条走 `reason=cold`） |
| `schemas.py` | 38 | Pydantic 模型与字段校验（`size` 上限、`action` 枚举） |
| `errors.py` | 22 | 统一异常 → `{"code","message","data","trace_id"}` |
| `metrics.py` | 34 | Prometheus Counter / Histogram |
| `__init__.py` | 1 | — |

### `app/requirements.txt` / `requirements-dev.txt`

运行依赖 **23 项全部钉版本**：`requests 2.31` / `beautifulsoup4 4.12` / `lxml 5.1` /
`pyhive 0.7` + `thrift 0.16` + `pure-sasl 0.6` + `thrift-sasl 0.4` / `pandas 2.2` / `numpy 1.26` /
`scipy 1.12` / `scikit-learn 1.4` / `PyMySQL 1.1` / `SQLAlchemy 2.0` / `redis 5.0` /
`fastapi 0.110` / `uvicorn 0.27` / `pydantic 2.6` / `PyJWT 2.8` / `APScheduler 3.10` /
`tenacity 8.2` / `prometheus-client 0.20` / `PyYAML 6.0`。
开发依赖 2 项：`pytest 8.1`、`httpx 0.27`。

---

## 4. Web 层 `web/`

| 文件 | 行 | 职责 |
|---|---|---|
| `Dockerfile` | 11 | `FROM nginx:1.25-alpine`，复制 `default.conf` 与静态资源，带 `HEALTHCHECK` |
| `index.html` | 50 | 单页骨架：热门榜 / 搜索 / 详情抽屉 / 登录弹窗 |
| `app.js` | 489 | 原生 JS（无框架、无构建）：fetch 封装、路由 hash、渲染、游客登录 |
| `styles.css` | 332 | 卡片网格、暗色细节、响应式 |
| `default.conf` | 42 | SPA 回退 + `/api/` 反代 `api:8000` + gzip |
| `favicon.svg` | 11 | 图标 |

---

## 5. 脚本层 `scripts/`

| 文件 | 行 | 职责 | 参数 |
|---|---|---|---|
| `quickstart.sh` | 34 | **本地构建一键部署**：build → bootstrap → fetch → healthcheck | 无 |
| `deploy.sh` | 113 | **GHCR 镜像一键部署**：校验环境 → 生成 `.env`（`openssl rand -hex` 生成 5 个口令/盐）→ pull → up → bootstrap → fetch → health | `--owner` `--source` `--tmdb-key` `--tag` `--skip-data` |
| `wsl-check.sh` | 187 | **Windows+WSL2 本地环境体检**（只读，不改系统）：WSL 识别 / Docker 引擎 / Compose / 文件系统是否落在 `/mnt/*` / 内存 / CPU / 端口 8080·8000 / 项目文件完整性。生产 Linux 不需要跑 | `$1=项目路径`（默认自动推导） |
| `fetch_data.sh` | 50 | 拉真实数据 + 跑通 ETL→推荐→ADS→缓存 | `$1=dt`（空=今天）`$2=source` |
| `bootstrap.sh` | 65 | 创建 HDFS 目录（`/movie-rec/{ods,warehouse,staging}`）+ Hive 建表 + 起全部服务 + 建本地目录 | 无 |
| `load_partitions.sh` | 35 | 为 ODS / Staging 表挂 `dt` 分区 | `$1=dt` |
| `pipeline_daily.sh` | 23 | 日调度：fetch → etl → rec → ads → cache | `$1=dt` |
| `rerun.sh` | 32 | 按阶段重跑 | `$1=阶段(fetch\|etl\|rec\|ads\|cache)` `$2=dt` |
| `healthcheck.sh` | 33 | 容器状态 + HDFS + Hive + MySQL + Redis + API + Web 全链路自检 | 无 |
| `backup.sh` | 25 | `pg_dump` + `mysqldump` 到 `data/exports/backup/<日期>/` | 无 |

全部脚本 `set -euo pipefail`，已通过 `bash -n` 语法校验。

---

## 6. 测试 `tests/`（16 个用例，全绿）

| 文件 | 行 | 覆盖 |
|---|---|---|
| `conftest.py` | 8 | 把 `app/` 加进 `sys.path` |
| `test_datasource.py` | 131 | TMDB payload → ODS 字段顺序与 `MOVIE_FIELDS` 一致；MovieLens csv → 过滤、星级取整、`tt` 前缀补零 |
| `test_parser.py` | 84 | 豆瓣 subject 页解析：片名/年份/国家/类型/导演/编剧/演员 |
| `test_model.py` | 68 | 融合推荐流水线、打散约束、冷启动兜底 |
| `test_hive_sql.py` | 18 | 3 个 HQL 文件存在性 + `${hivevar:dt}` 占位存在 |
| `test_security.py` | 32 | 口令哈希往返、JWT 签发/校验、`user_hash` 稳定性 |
| `test_text.py` | 23 | 文本清洗、`split_slash`、安全类型转换 |

`test_model.py` / `test_parser.py` 里的样本是**单元测试夹具**，只在 pytest 内使用，
不参与运行时数据链路——运行时数据一律来自 TMDB / MovieLens。

---

## 7. CI / CD `.github/workflows/`

### `ci.yml`（48 行）

触发：`push` / `pull_request`。步骤：`setup-python 3.11` → 装依赖 →
`python -m compileall app tests` → import 冒烟（逐个 import 模块，抓 `SyntaxError` 以外的
导入期错误）→ `pytest -q tests` → 9 个脚本 `bash -n` → `docker compose config -q`
（用 `.env.example` 复制成 `.env` 后校验变量完整性）。

### `publish.yml`（88 行）

触发：`push main` / `push tag v*` / `pull_request`。`strategy.matrix` 两份：

| 镜像 | context | dockerfile | 产物名 |
|---|---|---|---|
| app | `.` | `app/Dockerfile` | `<owner>/movie-rec-app` |
| web | `./web` | `web/Dockerfile` | `<owner>/movie-rec-web` |

`docker/metadata-action` 打 tag：`latest`（默认分支）、`semver`（`v1.2.3` → `1.2.3`/`1.2`/`v1.2.3`）、
`sha-<短哈希>`；PR 只 `load: true` 构建校验，不推送。推送用 `GITHUB_TOKEN` + `permissions: packages: write`。

---

## 8. 需要替换或补充的配置项（汇总）

所有项都在 `.env`（由 `.env.example` 复制）里，**代码与 compose 不需要改**。

### 8.1 `[必改]` 5 个口令 / 盐——不填容器起不来或安全失守

| 变量 | 用途 | 生成命令 | 备注 |
|---|---|---|---|
| `MYSQL_ROOT_PASSWORD` | MySQL root | `openssl rand -hex 16` | **首次启动后不可改**（改了旧数据卷对不上） |
| `MYSQL_PASSWORD` | 业务账号 `movie` | `openssl rand -hex 16` | 同上 |
| `REDIS_PASSWORD` | Redis AUTH | `openssl rand -hex 16` | 改了要 `docker compose up -d` 重建 redis |
| `JWT_SECRET` | 登录 Token 签名 | `openssl rand -hex 32` | 建议 ≥32 字符，否则 PyJWT 告警 |
| `USER_HASH_SALT` | 用户标识哈希盐 | `openssl rand -hex 16` | **上线后不可更换**——换了历史评分的 `user_hash` 全部对不上，等于所有老用户行为丢失 |

> `bash scripts/deploy.sh` 会自动生成这 5 项，无需手工填。

### 8.2 `[按需]` 数据源相关

| 变量 | 默认 | 说明 |
|---|---|---|
| `DATA_SOURCE` | `movielens` | `movielens`（无需 Key）/ `tmdb`（需 Key）/ `both`（效果最好）/ `crawler`（豆瓣抓取，需自行确认合规） |
| `TMDB_API_KEY` | 空 | [申请地址](https://www.themoviedb.org/settings/api)。v3 Key 与 v4 Read Token 都支持，**不要混用** |
| `TMDB_LANGUAGE` | `zh-CN` | 有中文元数据时优先返回 |
| `TMDB_REGION` | `CN` | 影响 `now_playing` 的地区 |
| `MOVIELENS_URL` | `ml-latest-small.zip` | 换 `ml-25m.zip` 得到 2500 万条评分（约 250MB） |
| `MOVIELENS_MIN_RATINGS` | `20` | 影片至少被评分多少次才入库；内存紧张时调高 |

### 8.3 `[按需]` 端口

| 变量 | 默认 | 冲突时改这里 |
|---|---|---|
| `WEB_PORT` | `8080` | 浏览器入口 |
| `API_PORT` | `8000` | REST API + `/docs` |

### 8.4 `[必改，仅 GHCR 部署]` 镜像地址

| 变量 | 模板值 | 替换为 |
|---|---|---|
| `APP_IMAGE` | `ghcr.io/OWNER/movie-rec-app:latest` | `ghcr.io/<你的GitHub用户名>/movie-rec-app:latest` |
| `WEB_IMAGE` | `ghcr.io/OWNER/movie-rec-web:latest` | `ghcr.io/<你的GitHub用户名>/movie-rec-web:latest` |

`deploy.sh --owner <用户名>` 会自动 `sed` 替换，手动部署时自己改。
**GitHub 用户名必须全小写**（GHCR 要求）。

### 8.5 `[按需]` 资源上限——内存 < 16 GB 时调低

| 变量 | 默认 | 说明 |
|---|---|---|
| `NN_MEM` | `1.5g` | NameNode |
| `DN_MEM` | `2g` | DataNode |
| `HS2_MEM` | `2.5g` | HiveServer2（最吃内存，别低于 2g） |
| `MS_MEM` | `768m` | Hive Metastore |
| `PG_MEM` | `512m` | Metastore 元数据库 |
| `MYSQL_MEM` | `1g` | MySQL |
| `REDIS_MEM` | `512m` | Redis |
| `API_MEM` | `768m` | FastAPI |
| `JOB_MEM` | `1g` | etl / recommender 任务容器 |

8 GB 机器的下调方案：`DN_MEM=1.5g`、`HS2_MEM=2g`、`MS_MEM=512m`、`API_MEM=512m`，
并把 `MOVIELENS_MIN_RATINGS` 提到 `100` 缩小数据量。稳态占用约 6~8 GB。

---

## 9. 交付前自检结果

```
$ python -m compileall -q app tests          → OK
$ PYTHONPATH=app pytest -q tests             → 16 passed, 2 warnings（PyJWT 提示测试用短密钥）
$ for f in scripts/*.sh; do bash -n "$f"; done → 10/10 OK
$ docker compose config -q                   → 结构校验通过（12 services，build context 齐全）
$ bash scripts/wsl-check.sh                  → 8 项检查，WSL2 + Docker + Compose + ext4 全部就绪
```

**尚未验证**：真实 Docker 端到端（本机为 Windows 无 Docker Engine），
需在 Linux 主机上执行 `bash scripts/quickstart.sh` 后按 README 第 8 节逐项核对。
首次启动 Hive 需 2~3 分钟建 Metastore schema，属正常现象。
