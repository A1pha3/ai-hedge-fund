# app/backend/

FastAPI 分层：Routes → Services → Repositories → SQLAlchemy。路由注册在 `app/backend/routes/__init__.py`；未显式加入公开 allowlist 的新路由必须挂 JWT 依赖（由 `tests/agent_contracts/test_repo_invariants.py` 守卫）。CORS 走 `get_cors_origins()`，禁止 `allow_origins=["*"]`；`AUTH_DISABLED` 在生产环境被硬拒绝。
