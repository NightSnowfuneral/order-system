"""tests/security 测试配置。

复用 tests/acceptance/conftest.py 的真实环境 fixture（7 服务子进程 +
真实 MySQL/Redis/RabbitMQ，与 F01-F10 同一套设施），保证手机号脱敏
的 API 级验证与生产环境一致。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/ 目录 → import acceptance

from acceptance.conftest import *  # noqa: F401,F403,E402  (services/client/buyer_a/merchant_a/...)
