# 部署教程 · 从零到能访问

面向 **一台 Linux 单机**。按顺序照做即可，每步都给了「期望输出」，对不上就看第 6 节。

> 更完整的参数说明、API 列表、数据许可见 [README.md](README.md)；
> 逐文件职责见 [FILE-MANIFEST.md](FILE-MANIFEST.md)。

---

## 0. 你会得到什么

```
浏览器 :8080 ──► web(Nginx+SPA) ──► api(FastAPI) ──┬─► MySQL   推荐快照/用户/反馈
        :8000 ──► /docs 可交互                       ├─► Redis   推荐缓存
                                                     └─► Hive    兜底查询
                  crawler / etl / recommender ──► HDFS + Hive
```

- 常驻容器 **10 个**：`namenode` `datanode` `hive-metastore-postgresql` `hive-metastore` `hive-server` `mysql` `redis` `api` `crawler` `web`
- 任务容器 **2 个**（跑完即退）：`etl` `recommender`
- 只对外开 **8080**（Web）、**8000**（API），其余端口绑 `127.0.0.1`

---

## 1. 第一步：确认镜像已预热

镜像由 GitHub Actions 构建并推到 GHCR，**部署时直接拉，不用在服务器上构建**。
这是"预热"的意义：把 3~5 分钟的 `pip install` + `apt-get` 挪到 CI 里做掉。

### 1.1 触发构建

推到 `main` 或打 `v*` 标签都会自动构建：

```bash
git tag v1.0.0 && git push origin v1.0.0
```

### 1.2 看构建结果

打开 <https://github.com/gxfdev/movie-rec/actions/workflows/publish.yml>

期望看到两个 job 都是绿勾：

```
publish (app, movie-rec-app, ., app/Dockerfile)      ✅
publish (web, movie-rec-web, ./web, web/Dockerfile)  ✅
```

### 1.3 确认镜像包存在

打开 <https://github.com/gxfdev?tab=packages>，应能看到：

```
movie-rec-app    (Container)
movie-rec-web    (Container)
```

也可以在任意有 docker 的机器上直接查：

```bash
docker manifest inspect ghcr.io/gxfdev/movie-rec-app:latest > /dev/null && echo "镜像已就绪"
docker manifest inspect ghcr.io/gxfdev/movie-rec-web:latest > /dev/null && echo "镜像已就绪"
```

### 1.4 把包设为公开（强烈建议）

默认是**私有**，服务器拉取要先 `docker login`。改一次就不用再管：

`https://github.com/users/gxfdev/packages/container/movie-rec-app/settings`
→ 底部 **Danger Zone** → **Change visibility** → **Public**。
`movie-rec-web` 同样操作。

> 不想公开也行，见 3.3 的登录方式。

---

## 2. 服务器准备

### 2.1 硬性要求

| 项 | 最低 | 推荐 |
|---|---|---|
| 内存 | 8 GB | 16 GB |
| 磁盘 | 40 GB | 60 GB |
| CPU | 4 核 | 8 核 |
| 系统 | Ubuntu 22.04 / 24.04，CentOS Stream 9 | Ubuntu 22.04 |

稳态内存占用约 6~8 GB（HiveServer2 最吃，2.5 GB）。

### 2.2 装 Docker

```bash
sudo apt update
sudo apt install -y docker.io docker-compose-plugin git openssl curl
sudo systemctl enable --now docker
sudo usermod -aG docker $USER
```

**必须重新登录**（或 `newgrp docker`）让组生效，验证：

```bash
docker run --rm hello-world
```

期望：`Hello from Docker!`

### 2.3 防火墙

```bash
# Ubuntu
sudo ufw allow 8080/tcp && sudo ufw allow 8000/tcp

# CentOS
sudo firewall-cmd --permanent --add-port=8080/tcp --add-port=8000/tcp && sudo firewall-cmd --reload
```

### 2.4 云服务器额外注意

内存 4 GB 的机器必须加 swap，否则 HiveServer2 会被 OOM kill：

```bash
sudo fallocate -l 4G /swapfile && sudo chmod 600 /swapfile \
 && sudo mkswap /swapfile && sudo swapon /swapfile \
 && echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

---

## 3. 部署

### 3.1 方式 A：一条命令（推荐）

```bash
git clone https://github.com/gxfdev/movie-rec.git
cd movie-rec
bash scripts/deploy.sh --owner gxfdev --source movielens
```

`deploy.sh` 会依次做：

1. 检查 docker / compose / 磁盘 / 端口
2. 生成 `.env`，**自动用 `openssl rand` 填好 5 个口令与盐**
3. `docker compose pull` 拉 GHCR 镜像
4. `docker compose up -d` 启动
5. `bootstrap.sh` 初始化 HDFS 目录 + 建 18 张 Hive 表
6. `fetch_data.sh` 拉 MovieLens 真实数据 → ETL → 训练 → 写缓存
7. `healthcheck.sh` 全栈自检

**全程约 12~20 分钟**（大头是镜像拉取和首次 Hive 建 schema）。

常用变体：

```bash
# 用 TMDB 实时榜单 + MovieLens 评分（需要 Key，效果最好）
bash scripts/deploy.sh --owner gxfdev --source both --tmdb-key <你的TMDB_KEY>

# 指定镜像版本
bash scripts/deploy.sh --owner gxfdev --tag v1.0.0

# 只起服务，先不灌数据（想自己控制节奏时用）
bash scripts/deploy.sh --owner gxfdev --skip-data
```

### 3.2 方式 B：手动分步（想看清每一步时用）

```bash
git clone https://github.com/gxfdev/movie-rec.git
cd movie-rec

# 1) 生成 .env
cp .env.ghcr.example .env
chmod 600 .env

# 2) 必改：5 个口令/盐 + 镜像地址
sed -i "s|OWNER|gxfdev|g" .env
python3 - <<'PY'
import secrets, re, pathlib
p = pathlib.Path(".env"); t = p.read_text()
for k in ("MYSQL_ROOT_PASSWORD", "MYSQL_PASSWORD", "REDIS_PASSWORD", "USER_HASH_SALT"):
    t = re.sub(rf"^{k}=.*$", f"{k}='{secrets.token_hex(16)}'", t, flags=re.M)
t = re.sub(r"^JWT_SECRET=.*$", f"JWT_SECRET={secrets.token_hex(32)}", t, flags=re.M)
p.write_text(t); print("口令已生成")
PY

# 3) 拉镜像并启动
docker compose pull
docker compose up -d

# 4) 初始化
bash scripts/bootstrap.sh

# 5) 灌真实数据
bash scripts/fetch_data.sh "" movielens

# 6) 自检
bash scripts/healthcheck.sh
```

### 3.3 包保持私有时的登录

```bash
echo <你的PAT> | docker login ghcr.io -u gxfdev --password-stdin
```

PAT 在 <https://github.com/settings/tokens> 生成，只需勾 `read:packages`。

### 3.4 方式 C：完全离线 / 内网

在能上网的机器上：

```bash
docker pull ghcr.io/gxfdev/movie-rec-app:latest
docker pull ghcr.io/gxfdev/movie-rec-web:latest
docker save ghcr.io/gxfdev/movie-rec-app:latest ghcr.io/gxfdev/movie-rec-web:latest -o movie-rec-images.tar
```

拷到目标机：

```bash
docker load -i movie-rec-images.tar
# .env 里 APP_IMAGE / WEB_IMAGE 保持 ghcr.io/gxfdev/... 不变即可
docker compose up -d
```

### 3.5 方式 D：在服务器上自己构建（不走 GHCR）

```bash
cp .env.example .env && chmod 600 .env
vim .env                      # 改 5 个口令/盐
bash scripts/quickstart.sh
```

> 构建前请确认 `docker build` 能访问 PyPI。国内可在 `.env` 同级执行
> `docker build --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple -f app/Dockerfile -t movie-rec/app:1.0 .`

---

## 4. 验证（逐项对，别跳）

### 4.1 容器都起来了

```bash
docker compose ps
```

期望：10 个服务 `Up`，其中 `mysql` / `redis` / `api` / `web` / `namenode` / `datanode` 带 `(healthy)`。
`etl` / `recommender` **不在列表里是正常的**（`profiles: jobs`，按需运行）。

### 4.2 HDFS 活着

```bash
curl -s http://127.0.0.1:9870/ -o /dev/null -w 'NameNode UI: %{http_code}\n'
docker exec mr-namenode hdfs dfsadmin -report | grep -E "Live datanodes|Configured Capacity"
```

期望：`NameNode UI: 200`、`Live datanodes (1)`。

### 4.3 Hive 建表成功

```bash
docker exec mr-hive-server beeline \
  -u 'jdbc:hive2://localhost:10000/default;auth=noSasl' -n root \
  -e "show tables in dwd; show tables in ads;"
```

期望：`dwd` 下有 `dim_movie` `dim_credit` `fact_user_rating` `dq_report`；`ads` 下有 `rec_result` `rec_similar` `movie_hot` `movie_search` `eval_report`。

### 4.4 数据是真的（关键一步）

```bash
docker exec mr-hive-server beeline \
  -u 'jdbc:hive2://localhost:10000/default;auth=noSasl' -n root -e "
  select subject_id, title, release_year, douban_score, score_count
  from dwd.dim_movie order by score_count desc limit 10;"
```

期望：能看到 **Toy Story / Forrest Gump / Pulp Fiction** 这类真实片名和真实年份、真实评分人数。
如果看到的全是 `test movie 1` 之类，说明数据链路有问题，回到 4.6 查。

评分矩阵规模：

```bash
docker exec mr-hive-server beeline \
  -u 'jdbc:hive2://localhost:10000/default;auth=noSasl' -n root -e "
  select count(*) ratings, count(distinct user_hash) users from dwd.fact_user_rating;"
```

期望：`ml-latest-small` 下约 **10 万条评分 / 600 左右用户**。

### 4.5 数据质量报告

```bash
docker exec mr-hive-server beeline \
  -u 'jdbc:hive2://localhost:10000/default;auth=noSasl' -n root -e "
  select rule_name, bad_rate, status from dwd.dq_report;"
```

期望：全部 `PASS` 或 `WARN`，**没有 `FAIL`**。

### 4.6 API 与 Web

```bash
curl -s http://127.0.0.1:8000/api/v1/health | python3 -m json.tool
curl -s 'http://127.0.0.1:8000/api/v1/hot?size=5' | python3 -c "import sys,json;[print(x['title'],x['score']) for x in json.load(sys.stdin)['data']['items']]"
```

期望：health 里 `hive` / `mysql` / `redis` 都 `true`；hot 返回 5 条带真实片名和分数的结果。

浏览器打开 `http://<服务器IP>:8080/`，应看到热门榜卡片墙，点卡片能进详情页看相似推荐。

### 4.7 个性化推荐走的是协同过滤，不是冷启动

```bash
# 取评分记录最多的真实用户
docker exec mr-hive-server beeline \
  -u 'jdbc:hive2://localhost:10000/default;auth=noSasl' -n root -e "
  select user_hash, count(*) c from dwd.fact_user_rating
  group by user_hash order by c desc limit 5;"

# 拿上面任意一个 user_hash 请求推荐
curl -s 'http://127.0.0.1:8000/api/v1/recommend?user_id=<粘贴user_hash>&size=10' \
  | python3 -c "import sys,json;[print(x['title'],round(x['score'],3),x['reason']) for x in json.load(sys.stdin)['data']['items']]"
```

期望：`reason` 是 `cf` 或 `content` 或 `hot`。如果**全是 `cold`**，说明该用户评分不足 5 条，换一个 user_hash 再试。

---

## 5. 打开页面

| 入口 | 地址 |
|---|---|
| Web | `http://<服务器IP>:8080/` |
| API 文档（可交互） | `http://<服务器IP>:8000/docs` |
| 热门榜 | `http://<服务器IP>:8000/api/v1/hot?size=20` |
| Prometheus 指标 | `http://<服务器IP>:8000/metrics` |

---

## 6. 卡住了看这里

| 现象 | 原因 | 处理 |
|---|---|---|
| `services[x].mem_limit invalid size: ''`，前面几十行 `variable is not set` | 没有 `.env` 就 `up` 了。compose 不会 fail fast，而是把变量当空串再报错 | `cp .env.example .env` 后重试 |
| `permission denied ... /var/run/docker.sock` | 当前用户不在 `docker` 组 | `sudo usermod -aG docker $USER`，**重新登录** |
| `hive-server` 一直 `unhealthy` | 首次要 2~3 分钟建 Metastore schema；或有旧 volume | 等到 5 分钟。仍不行：`docker compose logs hive-metastore hive-server`，必要时 `docker compose down -v` 重来（**会删数据**） |
| `datanode` 反复重启 | 项目放在 9p/NTFS 挂载点（WSL 的 `/mnt/c`） | 搬到 ext4：`cp -a /mnt/c/... ~/movie-rec` |
| `hive-server` 被 OOM kill | 内存不足 | 加 swap，或下调 `.env` 的 `HS2_MEM=2g` |
| 拉镜像 `401 Unauthorized` | GHCR 包是私有的 | 见 3.3；或把包设为 Public |
| `fetch_data.sh` 报 `未配置 TMDB_API_KEY` | 用了 `DATA_SOURCE=tmdb/both` 但没填 Key | 改回 `DATA_SOURCE=movielens`，或填 Key 后 `docker compose up -d crawler` |
| MovieLens 下载失败 | 服务器访问 files.grouplens.org 受限 | 本地下载 `ml-latest-small.zip` 放到 `data/movielens/`，脚本会自动解压 |
| 推荐全是 `cold` | 该用户评分 <5 条 | 按 4.7 换一个活跃 `user_hash` |
| 海报全是占位图 | 纯 MovieLens 数据没有海报字段 | 用 `--source both` + TMDB Key |
| 页面打开是空白 | 用了旧 API 容器或 nginx 配置未生效 | `docker compose up -d --force-recreate web api` |
| 改了 `.env` 不生效 | `restart` 不重读 `.env` | `docker compose up -d --force-recreate` |

---

## 7. 日常运维

```bash
docker compose ps                              # 状态
docker compose logs -f api hive-server         # 日志
bash scripts/healthcheck.sh                    # 全栈自检
bash scripts/pipeline_daily.sh                 # 手动跑一次日流水线
bash scripts/rerun.sh etl 2026-11-27           # 按天重跑某一阶段
bash scripts/backup.sh                         # 备份 PostgreSQL + MySQL
docker stats --no-stream                       # 资源占用
```

每日自动更新（推荐）：

```bash
crontab -e
# 每天 03:30 同步数据 → ETL → 训练 → 刷缓存
30 3 * * * cd /opt/movie-rec && bash scripts/pipeline_daily.sh >> logs/pipeline.log 2>&1
```

停止与清理：

```bash
docker compose down          # 停止，保留数据
docker compose down -v       # 停止并删除所有数据卷（HDFS/MySQL/PG 全清，慎用）
```

---

## 8. 拿到新版本怎么更新

```bash
cd movie-rec
git pull
docker compose pull
docker compose up -d
```

数据卷不受影响，无需重新灌数据。若本次更新改了 Hive 表结构，再跑一次：

```bash
bash scripts/bootstrap.sh
```
