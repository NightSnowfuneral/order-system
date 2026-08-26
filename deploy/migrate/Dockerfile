# 一次性迁移服务：对 7 个 schema 执行 Alembic upgrade head，随后执行 seed（幂等）。
# - 不包含任何业务代码与敏感配置（连接参数由 compose 环境变量注入）
# - shared 包 pip 安装进 site-packages（依赖完整）；env.py 的 app.models 由
#   /workspace/services 挂载提供，shared import 走 site-packages
# 构建 context 为项目根目录（docker-compose.yml 指定）
FROM python:3.12-slim

# 可选 pip 镜像源（国内服务器构建加速，如 --build-arg PIP_INDEX_URL=https://mirrors.cloud.tencent.com/pypi/simple；不传则用默认源）
ARG PIP_INDEX_URL

RUN pip install --no-cache-dir ${PIP_INDEX_URL:+-i ${PIP_INDEX_URL}} alembic pymysql

COPY shared/ /workspace/shared/
RUN pip install --no-cache-dir ${PIP_INDEX_URL:+-i ${PIP_INDEX_URL}} /workspace/shared

COPY deploy/migrate/entrypoint.sh /entrypoint.sh
COPY deploy/migrate/seed.py /seed.py
RUN chmod +x /entrypoint.sh

ENTRYPOINT ["sh", "/entrypoint.sh"]
