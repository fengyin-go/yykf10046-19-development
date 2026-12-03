# 案例归因台

本地文本分类模型根据标注案例判断问题归属类别，展示判断依据，并将低置信度预测交给人工复核。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 案例登记 | `case` | 案例 | 案例描述、收集渠道、收件日期 |
| 分类树 | `category` | 类别 | 类别名称、父级类别、判定说明 |
| 标注样本 | `annotation` | 标注样本 | 案例编号、标注类别、标注人员 |
| 模型版本 | `model` | 模型版本 | 版本号、训练日期、训练样本数 |
| 预测结果 | `prediction` | 预测结果 | 案例编号、预测类别、置信度 |
| 置信度规则 | `confidence` | 置信度规则 | 规则名称、最低阈值、适用类别 |
| 人工复核 | `review` | 人工复核 | 预测编号、复核人员、复核意见 |
| 纠错反馈 | `feedback` | 纠错反馈 | 预测编号、错误说明、正确类别 |
| 性能指标 | `metric` | 性能指标 | 指标名称、当前值、基线值 |
| 实体提取 | `entity` | 实体提取 | 案例编号、实体名称、实体类型 |
| 关键词映射 | `keyword` | 关键词映射 | 关键词、映射类别、权重系数 |
| 批量处理 | `batch` | 批量处理 | 任务名称、案例数量、开始时间 |
| 数据来源 | `source` | 数据来源 | 来源名称、来源类型、接入方式 |
| 导出报告 | `export` | 导出报告 | 报告名称、时间范围、包含类别 |
| 审计追踪 | `audit` | 审计追踪 | 操作时间、操作类型、操作人员 |
| 阈值配置 | `threshold` | 阈值配置 | 配置名称、阈值参数、生效范围 |
| 重训触发 | `retrain` | 重训触发 | 触发原因、触发时间、新增样本数 |
| 对比视图 | `comparison` | 对比视图 | 对比名称、版本A、版本B |
| 标签建议 | `tag` | 标签建议 | 案例编号、建议标签、关联案例 |
| 超时提醒 | `overdue` | 超时提醒 | 案例编号、超时时长、提醒次数 |

## 复核领取队列与复核领取联

人工复核不再只靠通用记录表：`review` 模块页顶部内嵌「复核领取队列」，
左侧导航另有独立页面 `/review-queue`（组件 `frontend/src/components/ReviewClaimPanel.vue`）。

- **按模型 + 低置信区间找可办件**：选择模型版本（如 `v4`/`v5`，选项来自预测结果的
  `模型版本` 字段）并填写置信度上下限（百分数口径，默认 `0–50`，同时兼容 `0–1` 小数区间）。
  队列只列仍为 `草稿/待确认` 的实际预测结果；`v4` 筛选绝不会出现 `v5`。
  列表按预测 ID 倒序，新一轮结果 ID 更大，会自然插在第一页最前方。
- **领取联（claim ticket）**：点击行内「领取」（或 `POST /api/review-queue/claims`
  指定 `prediction_id`，不传则领取当前筛选队首）在一个 SQLite `BEGIN IMMEDIATE`
  事务内原子裁决：签发 `LJ-YYYYMMDD-序号` 领取联编号与 `ct_…` 一次性凭据，
  绑定唯一预测身份、模型、分数与经办人。两人并发领取同一案时只有一人成功，
  失败者得到 `ALREADY_CLAIMED` 与赢家信息；同一预测同时只有一张「有效」领取联。
- **办结时消费领取联**：在办结弹窗填写人工最终类别与复核意见，提交
  `POST /api/review-claims/complete`（或按预测路径
  `POST /api/review-queue/predictions/{prediction_id}/complete`）。服务端依次校验
  ① 本次预测身份与联单绑定的预测一致（用原凭据办另次预测返回
  `PREDICTION_IDENTITY_MISMATCH`）；② 联单有效、未消费、未释放（重复办结返回
  `TICKET_CONSUMED`）；③ 人工最终类别齐备（`DECISION_REQUIRED`）。成功后联单置为
  `已办结`、预测回写 `已确认` 与最终类别、新增一条引用联号的人工复核记录和审计记录。
- **翻页/刷新后找回原件**：队列支持 `locate=<预测ID或预测编号>`（前端「定位原案」框、
  行内「定位此原案」按钮、URL `?focus=` 与本地缓存）。命中时接口直接把分页跳到原件
  所在页并返回 `locate.page/position_in_page`，前端高亮并滚动到该行；若原件不在当前
  模型/区间内会返回 `outside_filter` 并给出它的模型与分数，便于放宽条件重新定位。

主要接口（均兼容 snake_case / camelCase / 中文字段别名，业务失败仍返回 HTTP 200
与 `{ ok:false, code, message }`）：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/review-queue?model=v4&conf_min=0&conf_max=50&page=1&size=10&locate=` | 模型+区间队列、分页与定位 |
| GET | `/api/review-queue/models` | 模型选项与低分计数 |
| POST | `/api/review-queue/claims` | 领取（`prediction_id`/`prediction_ref` 或领队首，`claimant` 为经办人） |
| POST | `/api/review-claims/complete` | 凭 `token`/`ticket_no` + `prediction_id` + `final_category` 办结 |
| GET | `/api/review-claims?claimant=` | 我的领取联台账 |
| POST | `/api/review-claims/{ticket_ref}/release` | 释放领取，预测重回队列 |

验收辅助脚本（仅用 Python 标准库）：

```bash
make seed-review-demo    # 灌入 PRED-V4-001..012、v4 高分对照案与 PRED-V5-001..006
make verify-review       # 36 项断言：模型隔离、双人并发领取、插入翻页定位、凭据身份校验
```

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
