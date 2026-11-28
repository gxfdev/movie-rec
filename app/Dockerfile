FROM python:3.11-slim

# 构建上下文为仓库根目录：COPY app/ 进镜像，同时把 conf/app/config.yaml 作为默认配置
# 单测/依赖安装失败时，可用 --build-arg PIP_INDEX_URL=https://pypi.org/simple 切回官方源
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple

ENV TZ=Asia/Shanghai \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_INDEX_URL=${PIP_INDEX_URL}

RUN sed -i 's|deb.debian.org|mirrors.aliyun.com|g; s|security.debian.org|mirrors.aliyun.com|g' \
        /etc/apt/sources.list.d/debian.sources 2>/dev/null || true \
 && apt-get update \
 && apt-get install -y --no-install-recommends \
      curl tzdata ca-certificates procps libgomp1 unzip \
 && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime \
 && echo $TZ > /etc/timezone \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY app/requirements.txt ./requirements.txt
RUN pip install -r requirements.txt

COPY app/ /app/
COPY conf/app/config.yaml /app/config.yaml

RUN mkdir -p /logs/crawler /logs/etl /logs/rec /logs/api \
             /raw /failed /state /exports /data/movielens

EXPOSE 8000
CMD ["python", "-c", "print('movie-rec app image ready')"]
