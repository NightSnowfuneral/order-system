"""统一错误码（Error Codes）。

约定：
- 5 位错误码；前 3 位 = HTTP 状态码大类，后 2 位 = 细分。
- 响应体 code=0 成功；失败时 code=错误码，同时 HTTP 状态码取 http_status。
- 各服务业务阶段可继续细分（新增子类时复用本模块常量）。

错误码分段：
- 400xx 请求错误
- 401xx 认证
- 403xx 授权
- 404xx 资源
- 409xx 冲突
- 429xx 限流
- 500xx 服务内部
- 503xx 依赖不可用
"""

# 成功
SUCCESS = 0

# ---- 400xx 请求错误 ----
BAD_REQUEST = 40000          # 通用请求错误
VALIDATION_ERROR = 40001     # 参数校验失败（FastAPI RequestValidationError）
METHOD_NOT_ALLOWED = 40002   # 方法不允许
IDEMPOTENCY_CONFLICT = 40010 # 幂等键冲突：同一 Idempotency-Key 正在执行不同的请求
IDEMPOTENCY_REPLAY = 40011   # 幂等键冲突：同一 Idempotency-Key 已提交过且返回缓存响应

# ---- 401xx 认证 ----
UNAUTHORIZED = 40100         # 未认证（无 token 或无效）
TOKEN_INVALID = 40101        # token 无效（签名/结构错误）
TOKEN_EXPIRED = 40102        # token 过期
TOKEN_TYPE_MISMATCH = 40103  # token 类型与端点不匹配（user/service 混用）

# ---- 403xx 授权 ----
FORBIDDEN = 40300            # 无权限执行该操作
SERVICE_TOKEN_INVALID = 40301  # service_token 无效

# ---- 404xx 资源 ----
NOT_FOUND = 40400            # 资源不存在

# ---- 409xx 冲突 ----
CONFLICT = 40900             # 状态冲突（状态机非法流转等）
INSUFFICIENT_STOCK = 40910   # 库存不足
DUPLICATE_OPERATION = 40920  # 重复操作（数据库唯一约束兜底拦截）

# ---- 429xx 限流 ----
RATE_LIMITED = 42900

# ---- 500xx 服务内部 ----
INTERNAL_ERROR = 50000       # 服务内部错误
# ---- 503xx 依赖不可用 ----
DEPENDENCY_UNAVAILABLE = 50300  # MySQL/Redis/RabbitMQ 等依赖不可用
DOWNSTREAM_ERROR = 50301        # 下游服务调用失败
