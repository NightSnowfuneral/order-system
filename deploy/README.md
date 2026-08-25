# deploy/ - 部署辅助

> 阶段3 骨架占位；部署相关内容（docker-compose 生产变体、启动脚本、检查脚本）在此组织。

- 本地一键启动入口：项目根 `docker-compose.yml` + `Makefile`（`make docker-up`）。
- 服务 Dockerfile 位于各服务目录 `services/<name>/Dockerfile`（构建 context = 项目根，便于安装 shared 公共包）。

规划内容：

```
deploy/
├── check_health.sh      # 批量健康检查脚本（curl 各服务 /health）
├── check_logs.sh        # 批量查看服务日志
└── compose.prod.yml     # 生产化变体（资源限制/挂载卷/日志轮转，可选）
```
