FROM python:3.12-slim

# 可选 pip 镜像源（国内服务器构建加速，如 --build-arg PIP_INDEX_URL=https://mirrors.cloud.tencent.com/pypi/simple；不传则用默认源）
ARG PIP_INDEX_URL

WORKDIR /app

# 先安装 shared 公共包（构建 context 为项目根目录，见 docker-compose.yml）
COPY shared/ /shared/
RUN pip install --no-cache-dir ${PIP_INDEX_URL:+-i ${PIP_INDEX_URL}} /shared

# 安装本服务
COPY services/after-sale-service/ /app/services/after-sale-service/
RUN pip install --no-cache-dir ${PIP_INDEX_URL:+-i ${PIP_INDEX_URL}} "/app/services/after-sale-service"

WORKDIR /app/services/after-sale-service
EXPOSE 8006

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8006"]
