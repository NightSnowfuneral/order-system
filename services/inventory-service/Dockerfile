FROM python:3.12-slim

WORKDIR /app

# 先安装 shared 公共包（构建 context 为项目根目录，见 docker-compose.yml）
COPY shared/ /shared/
RUN pip install --no-cache-dir /shared

# 安装本服务
COPY services/inventory-service/ /app/services/inventory-service/
RUN pip install --no-cache-dir "/app/services/inventory-service"

WORKDIR /app/services/inventory-service
EXPOSE 8002

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8002"]
