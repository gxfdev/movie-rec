# 文件清单

`movie-rec/` 的文件索引：每个路径的角色、是否需要改动、关键实现点。
**部署与运维步骤以 [README](README.md) 为准**，本文件只做索引。

- 文件总数：**81**（不含 `.venv/`、`__pycache__/`、`.pytest_cache/`）
- 代码规模：Python 34 个 / 6 117 行；HQL 3 个 / 509 行；Shell 9 个 / 410 行；Web 6 个 / 935 行；测试 7 个 / 470 行
- 标记：**`[必改]`** 不填跑不起来 · **`[按需]`** 影响功能但不阻塞启动 · **`[勿动]`** 改了会破坏约定

---

## 目录树

```
movie-rec/
├── docker-compose.yml            426 行  12 个服务（10 常驻 + 2 profiles:jobs）
├── .env.example                  70 行  [必改] 源码部署变量模板
├── .env.ghcr.example             51 行  [必改] 镜像部署变量模板（OWNER 占位）
├── .gitignore / .dockerignore / .gitattributes
├── Makefile                      55 行  常用命令封装
├── README.md                    973 行  部署 + HDFS/Hive 接入 + 运维 + 排错
│
├── conf/
│   ├── app/config.yaml           64 行  [按需] 唯一参数源（采集/数据源/推荐/缓存）
│   └── hadoop.env                14 行  HDFS 站点配置
│
├── sql/
│   ├── 01_schema.hql            295 行  4 库 18 表（ODS 外部表 + DWD/DWS/ADS）
│   ├── 02_etl.hql               188 行  清洗/去重/贝叶斯/打散/质量报告
│   ├── 03_ads_load.hql           26 行  staging → ADS
│   └── mysql/init.sql           107 行  业务库建表 + 索引
│
├── app/                         Python 3.11，34 个文件 / 6 117 行
│   ├── Dockerfile                55 行  构建上下文 = 仓库根
│   ├── requirements.txt                  运行依赖（钉版本）
│   ├── common/                  11 个 / 1 236 行
│   ├── datasource/               5 个 / 1 340 行  豆瓣 + MovieLens + TMDB（前两个零 Key）
│   ├── crawler/                  4 个 /   946 行  可选抓取源 + 调度器
│   ├── etl/run.py                          ETL 入口
│   ├── rec/                      5 个 / 1 415 行  features/model/train/warm_cache
│   └── api/                      7 个 / 1 067 行  main/routes/services/schemas/errors/metrics
│
├── web/                         6 个 / 935 行  Nginx 1.25 + 原生 SPA（无构建）
├── scripts/                     9 个 / 410 行
├── tests/                       7 个 / 364 行  16 个用例
├── docs/                        需求文档 / 部署文档 / architecture.svg
├── data/.gitkeep  logs/.gitkeep
└── .github/workflows/
    ├── ci.yml                    49 行  compileall + import + pytest + compose 校验
    └── publish.yml               88 行  matrix 构建 app/web → GHCR
```

---

## 编排与配置

| 文件 | 说明 |
|---|---|
| `docker-compose.yml` | 12 服务、`movie-net`（172.28.0.0/16）、5 个命名卷。`x-app-common` 定义 app 镜像的 build context = `.`，四个容器（api/crawler/etl/recommender）复用它。`etl` 与 `recommender` 带 `profiles: ["jobs"]`。 |
| `conf/app/config.yaml` | 唯一参数源：`crawler`（限速/重试/seeds）、`datasource`（tmdb/movielens）、`hive`（host/port/auth）、`rec`（权重/贝叶斯/topN/打散）、`api`（TTL/限流）。挂载进容器，改后重启生效。 |
| `conf/hadoop.env` | `fs.defaultFS=hdfs://namenode:9000`、`dfs.replication=1`、`dfs.permissions.enabled=false`、`dfs.webhdfs.enabled=true`。 |
| `web/default.conf` | Nginx：静态资源 + `/api/` 反代 `api:8000` + `/metrics` 仅内网。**这是运行时真正生效的那份**，已 COPY 进 web 镜像。 |
| `.gitattributes` | 强制 LF。`bootstrap.sh` / `Makefile` 曾因 CRLF 在 Linux 下直接报 `$'\r': command not found`。 |

## 代码模块

| 路径 | 职责 |
|---|---|
| `app/common/schema.py` | ODS 数据契约：字段元组 + `write_tsv()`，crawler 与 datasource 共用同一顺序 |
| `app/common/config.py` | 读 `config.yaml` + 环境变量覆盖（`env()` 优先） |
| `app/common/hive.py` | PyHive NOSASL 封装；`execute_script` 做引号/注释感知的 SQL 切分（Hive 2.3 不支持多语句） |
| `app/common/webhdfs.py` | WebHDFS 两步 PUT（先 307，再写 DataNode），不能 `allow_redirects=True` |
| `app/common/mysql.py` / `redis_client.py` | 连接池与 ping |
| `app/common/security.py` | PBKDF2 口令哈希、JWT、`hash_user_identifier()`（SHA-256 取前 24 位） |
| `app/datasource/douban.py` | **默认数据源**。豆瓣移动端 rexxar 公开接口，无需 Key/Token；自适应限速、`code 1309` 限流识别、可选 `DOUBAN_COOKIE` |
| `app/datasource/tmdb.py` | TMDB v3 客户端（可选增强），v3 Key / v4 Token 自动识别 |
| `app/datasource/movielens.py` | 下载解压 → 过滤 → `links.csv` 的 `tmdbId/imdbId` 合并 |
| `app/datasource/sync.py` | CLI：`--source douban/movielens/tmdb/both`（默认 douban）；豆瓣限流时自动降级到 MovieLens；写 TSV 并上传 HDFS |
| `app/crawler/` | 可选豆瓣抓取：parser / run / scheduler（按 `DATA_SOURCE` 分发每日任务） |
| `app/etl/run.py` | 执行 `02_etl.hql`，按 `dt` 幂等 |
| `app/rec/train.py` | ItemCF + TF-IDF + 贝叶斯热度融合，写 staging → ADS → MySQL 快照 |
| `app/rec/warm_cache.py` | 预热 Redis（`rec:user:*` / `rec:hot`） |
| `app/api/` | FastAPI：认证、推荐、影片、反馈、观测、`/metrics` |

## 脚本

| 脚本 | 用途 |
|---|---|
| `quickstart.sh` | 方式一：构建镜像 → bootstrap → fetch → healthcheck（无 `.env` 时先生成模板并退出） |
| `deploy.sh` | 方式二：生成 `.env`（随机口令）+ 换 GHCR 镜像 → pull → up → bootstrap → fetch → healthcheck。参数 `--owner/--source/--limit/--tmdb-key/--tag/--skip-data` |
| `bootstrap.sh` | 起 HDFS → 建 `/warehouse` 目录 → 起 Hive → `01_schema.hql` → 起业务服务 |
| `fetch_data.sh` | 同步真实数据 → 挂分区 → ETL → 训练 → 预热缓存 |
| `load_partitions.sh` | 为 ODS / staging 外部表挂 `dt` 分区（目录存在才挂） |
| `rerun.sh` | 按阶段重跑：`fetch/etl/rec/ads/cache` |
| `pipeline_daily.sh` | 每日流水线，可交给外部 cron；日志写 `logs/pipeline_<dt>.log` |
| `healthcheck.sh` | 9 项只读自检：HDFS/Hive UI、API、Web、beeline、MySQL、Redis、HDFS 写入 |
| `backup.sh` | 备份 Metastore / MySQL / HDFS 元数据到 `data/exports/backup/<dt>/` |

## CI / CD

| 文件 | 说明 |
|---|---|
| `ci.yml` | `compileall` → import 冒烟 → `pytest`；另一 job 校验 `docker compose config` 与所有 shell 的 `bash -n` |
| `publish.yml` | matrix 构建 `movie-rec-app`（context `.`，Dockerfile `app/Dockerfile`）与 `movie-rec-web`（context `./web`），tag：`latest` / semver / `sha-*` / `pr-*`，带 GHA 层缓存 |

> GitHub runner 在海外，`app/Dockerfile` **不要**把 apt 源换成国内镜像：`apt-get update` 会十几秒内失败导致 app 镜像必挂（web 基于 alpine 用 apk，所以表现为“只有 app 坏”）。国内构建需要加速时用 `--build-arg PIP_INDEX_URL`。

## 需要替换的配置项

| 位置 | 项 | 说明 |
|---|---|---|
| `.env` | `MYSQL_ROOT_PASSWORD` `MYSQL_PASSWORD` `REDIS_PASSWORD` `JWT_SECRET` `USER_HASH_SALT` | 必改，`openssl rand -hex 16/32` 生成；`USER_HASH_SALT` 上线后不可换 |
| `.env` | `APP_IMAGE` / `WEB_IMAGE` | 镜像部署时必须是 `ghcr.io/<owner>/movie-rec-{app,web}:<tag>` |
| `.env` | `TMDB_API_KEY` | **完全可选**。留空即跳过 TMDB，不影响豆瓣/MovieLens |
| `.env` | `DOUBAN_COOKIE` | 可选。填浏览器 Cookie 可提高豆瓣限额；不填也能用 |
| `.env` | `DATA_SOURCE` | `douban`（默认，零 Key）/ `movielens`（零 Key）/ `tmdb` / `both` / `crawler` |
| `conf/app/config.yaml` | `rec.w_*`、`bayes_m/c`、`api.cache_ttl_*` | 调推荐效果与缓存策略 |

## 本地校验

```
python -m compileall -q app tests        → OK
PYTHONPATH=app pytest -q tests           → 16 passed
for f in scripts/*.sh; do bash -n "$f"; done → 9/9 OK
docker compose config -q                 → 结构校验通过（需先有 .env）
```
