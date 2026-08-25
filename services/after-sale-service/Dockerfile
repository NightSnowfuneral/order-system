FROM python:3.12-slim

WORKDIR /app

# 先安装 shared 公共包（构建 context 为项目根目录，见 docker-compose.yml）
COPY shared/ /shared/
RUN pip install --no-cache-dir /shared

# 安装本服务
COPY services/after-sale-service/ /app/services/after-sale-service/
RUN pip install --no-cache-dir "/app/services/after-sale-service"

WORKDIR /app/services/after-sale-service
EXPOSE 8006

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8006"]
