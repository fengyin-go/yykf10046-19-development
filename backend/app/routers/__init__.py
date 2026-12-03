"""业务路由汇总：复核领取队列专用路由优先注册，通用资源路由兜底 18 个模块。"""
from __future__ import annotations

from app.routers import resource, review_queue

# 顺序即匹配顺序：/api/review-queue、/api/review/... 等专用路径必须先于
# 通用的 /api/{module}/{entry_id} 注册，否则会被动态资源路由抢先匹配。
ROUTERS = [review_queue, resource]
