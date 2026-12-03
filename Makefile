.PHONY: install backend frontend seed-review-demo verify-review

install:
	cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
	cd frontend && npm ci

backend:
	cd backend && ./run.sh

frontend:
	cd frontend && npm run dev

# 灌入 v4/v5 低分演示案（幂等，需后端已在 8000 运行）
seed-review-demo:
	python3 backend/scripts/seed_review_demo.py --base-url http://127.0.0.1:8000

# 复核领取联四组验收场景（模型隔离 / 并发领取 / 插入翻页定位 / 凭据身份校验）
verify-review:
	python3 backend/scripts/verify_review_claim.py --base-url http://127.0.0.1:8000
