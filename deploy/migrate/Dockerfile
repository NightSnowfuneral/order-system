# 一次性迁移服务：对 7 个 schema 执行 Alembic upgrade head，随后执行 seed（幂等）。
# - 不包含任何业务代码与敏感配置（连接参数由 compose 环境变量注入）
# - shared 包 pip 安装进 site-packages（依赖完整）；env.py 的 app.models 由
#   /workspace/services 挂载提供，shared import 走 site-packages
# 构建 context 为项目根目录（docker-compose.yml 指定）
FROM python:3.12-slim

RUN pip install --no-cache-dir alembic pymysql

COPY shared/ /workspace/shared/
RUN pip install --no-cache-dir /workspace/shared

COPY deploy/migrate/entrypoint.sh /entrypoint.sh
COPY deploy/migrate/seed.py /seed.py
RUN chmod +x /entrypoint.sh

ENTRYPOINT ["sh", "/entrypoint.sh"]
