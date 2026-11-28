"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import handover, resource

# 替班视图含 /api/crew_handover/view 这类固定路径，必须排在通用资源路由之前，
# 否则会被 /api/{module}/{entry_id} 抢先匹配。
ROUTERS = [handover, resource]
