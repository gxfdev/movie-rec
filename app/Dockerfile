FROM python:3.11-slim

# 构建上下文 = 仓库根目录（compose 与 CI 均如此配置）：
#   docker build -f app/Dockerfile -t movie-rec/app:1.0 .
# 直接 `docker build ./app` 会因找不到 conf/app/config.yaml 而失败。
#
# pip 源：国内构建默认清华源；GitHub Actions 用 --build-arg 覆盖成官方源
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple

# 时区与 Python 运行时行为。分开写，避免多行 ENV 续行在部分 buildx 版本下的解析歧义
ENV TZ=Asia/Shanghai
ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1
ENV PIP_NO_CACHE_DIR=1

WORKDIR /app

# 系统依赖：
#   libgomp1 —— scipy / scikit-learn 运行时必需，缺失报 libgomp.so.1 not found
#   unzip    —— MovieLens 数据集解压
#   curl     —— compose healthcheck
#
# 这里刻意不替换 apt 源。曾尝试换成 mirrors.aliyun.com，但在 GitHub Actions
# 的海外 runner 上该源访问极慢/被限，apt-get update 十几秒即失败，导致 app
# 镜像构建必挂（web 镜像基于 alpine 用 apk，不受影响，所以看起来像"只有 app 坏"）。
# 国内构建如确实需要加速，请用 --build-arg 或 Docker daemon 的 registry mirror，
# 不要写死在镜像里。
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      curl \
      tzdata \
      ca-certificates \
      procps \
      libgomp1 \
      unzip \
 && ln -snf /usr/share/zoneinfo/Asia/Shanghai /etc/localtime \
 && echo "Asia/Shanghai" > /etc/timezone \
 && rm -rf /var/lib/apt/lists/*

# 先只拷依赖清单，让 pip 层可被 Docker 缓存复用
COPY app/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --index-url "${PIP_INDEX_URL}" -r requirements.txt

# 再拷业务代码与默认配置
COPY app/ /app/
COPY conf/app/config.yaml /app/config.yaml

# 运行期目录（compose 会把 logs/ data/ 挂载覆盖，此处保证目录存在）
RUN mkdir -p /logs/crawler /logs/etl /logs/rec /logs/api \
             /raw /failed /state /exports /data/movielens

EXPOSE 8000

# 真实入口由 compose 的 command 覆盖（api / crawler / etl / recommender 各不同）
CMD ["python", "-c", "print('movie-rec app image ready')"]
