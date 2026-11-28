.PHONY: help init build up up-build down restart logs ps health backup test clean

help:
	@echo "make init       - 从 .env.example 生成 .env"
	@echo "make build      - 本地构建 app + web 镜像"
	@echo "make up         - 用本地镜像启动全栈"
	@echo "make up-build   - 构建并启动（改代码后常用）"
	@echo "make down       - 停止容器（保留数据卷）"
	@echo "make logs       - 查看所有容器日志"
	@echo "make health     - 全栈健康自检"
	@echo "make backup     - 备份元数据库与业务库"
	@echo "make data       - 拉取真实数据并跑通 采集→ETL→推荐→缓存"
	@echo "make test       - 运行单元测试"

init:
	@test -f .env || cp .env.example .env
	@chmod 600 .env
	@echo ".env 已就绪，请修改其中的口令后再启动"

build:
	docker compose build

up:
	docker compose up -d

up-build:/n/tdocker compose up -d --build

down:
	docker compose down

restart:
	docker compose restart

logs:
	docker compose logs -f --tail=200

ps:
	docker compose ps

health:
	bash scripts/healthcheck.sh

backup:
	bash scripts/backup.sh

data:
	bash scripts/fetch_data.sh

test:
	PYTHONPATH=app pytest -q tests

clean:
	docker compose down --remove-orphans
	docker image prune -f
