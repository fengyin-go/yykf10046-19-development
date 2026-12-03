"""复核领取队列接口：队列查询、原子领取、凭据办结、领取联查询与释放。

路径以 ``/api/review-queue`` 与 ``/api/review-claims`` 为规范契约，
同时登记了 ``/api/review/...``、``/api/prediction/{id}/claim`` 等别名，
查询参数与请求体兼容 snake_case / camelCase / 中文字段名，方便验收脚本
与工作台页面按同一套领域语言调用。

业务失败（已被领取、凭据不匹配、身份不一致、缺少人工决定等）沿用平台
约定返回 HTTP 200 + ``{ok: false, code, message}``，并发裁决在服务层
的 SQLite 立即写锁内完成。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query, Request

from app.services.review_claim import (
    review_claim_service,
    as_float,
    as_int,
    pick,
)
from app.store import store

router = APIRouter(prefix="/api", tags=["复核领取联"])


def _query_pick(request: Request, *names: str) -> str | None:
    query = request.query_params
    for name in names:
        value = query.get(name)
        if value is not None and str(value).strip():
            return str(value).strip()
    normalized = {
        "".join(ch for ch in k if ch not in " _-\t").casefold(): v
        for k, v in query.items()
    }
    for name in names:
        key = "".join(ch for ch in name if ch not in " _-\t").casefold()
        value = normalized.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


def _float_query(request: Request, *names: str) -> float | None:
    raw = _query_pick(request, *names)
    if raw is None:
        return None
    value = as_float(raw)
    if value is None:
        raise HTTPException(status_code=422, detail=f"参数 {names[0]} 必须是数字，收到：{raw}")
    return value


def _operator(request: Request, data: dict[str, Any]) -> str | None:
    value = pick(
        data,
        "claimant", "claimant_name", "claimantName", "operator", "operator_name",
        "reviewer", "reviewer_name", "assignee", "specialist", "user", "name",
        "复核人员", "经办人", "专员", "领取人", "操作人员",
    )
    if value is not None:
        return str(value)
    for header in ("x-operator", "x-claimant", "x-reviewer", "x-reviewer-name", "x-assignee"):
        value = request.headers.get(header)
        if value and value.strip():
            return value.strip()
    return None


def _merged_data(request: Request, payload: dict[str, Any]) -> dict[str, Any]:
    """请求体优先，查询参数兜底，便于脚本用任意一种方式传参。"""
    merged: dict[str, Any] = {}
    for key, value in request.query_params.items():
        merged[key] = value
    merged.update(payload or {})
    return merged


# ---------------------------------------------------------------------------
# 队列
# ---------------------------------------------------------------------------

@router.get("/review-queue", summary="复核领取队列：按模型与低置信区间列出待办预测")
@router.get("/review/queue", summary="复核领取队列（/review 别名）")
@router.get("/review/claim-queue", summary="复核领取队列（claim-queue 别名）")
def get_queue(
    request: Request,
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> dict[str, Any]:
    model = _query_pick(request, "model", "model_version", "modelVersion", "version", "模型版本", "模型")
    conf_min = _float_query(
        request, "conf_min", "min_confidence", "confidence_min", "score_min",
        "low_confidence", "confidence_low", "min", "置信度下限", "最低置信度", "分数下限",
    )
    conf_max = _float_query(
        request, "conf_max", "max_confidence", "confidence_max", "score_max",
        "high_confidence", "confidence_high", "max", "置信度上限", "最高置信度", "分数上限",
    )
    locate = _query_pick(
        request, "locate", "focus", "anchor", "prediction_id", "predictionId",
        "prediction_ref", "predictionRef", "prediction_no", "case_no", "定位",
        "预测id", "预测编号",
    )
    available_only = _query_pick(request, "available_only", "availableOnly", "only_available") in (
        "1", "true", "yes", "是",
    )
    page_alias = _query_pick(request, "page_no", "pageNo", "pageNum")
    if page_alias is not None:
        parsed = as_int(page_alias)
        if parsed is not None and parsed >= 1:
            page = parsed
    return review_claim_service.list_queue(
        model=model,
        conf_min=conf_min,
        conf_max=conf_max,
        page=page,
        size=size,
        locate=locate,
        available_only=available_only,
    )


@router.get("/review-queue/models", summary="队列筛选项：可用模型版本及低分计数")
@router.get("/review-queue/meta", summary="队列元信息（模型选项与默认区间）")
def queue_meta() -> dict[str, Any]:
    preds = store.rows("prediction")
    return {
        "models": review_claim_service.model_options(preds),
        "default_confidence_range": [0.0, 50.0],
        "todo_statuses": ["草稿", "待确认"],
        "ticket_statuses": ["有效", "已办结", "已释放"],
        "flow": [
            "GET /api/review-queue 按 model + conf_min/conf_max 筛选待办预测",
            "POST /api/review-queue/claims 领取首案或指定 prediction_id，获得领取联 token",
            "POST /api/review-claims/complete 携 token + 预测身份 + 最终类别办结",
        ],
    }


# ---------------------------------------------------------------------------
# 领取
# ---------------------------------------------------------------------------

@router.post("/review-queue/claims", summary="领取队列中的预测，原子签发复核领取联")
@router.post("/review-queue/claim", summary="领取队列中的预测（单数别名）")
@router.post("/review/claims", summary="领取复核预测（/review 别名）")
@router.post("/review/claim", summary="领取复核预测（单数别名）")
def create_claim(
    request: Request,
    payload: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    data = _merged_data(request, payload)
    prediction_id = pick(
        data, "prediction_id", "predictionId", "pred_id", "prediction_pk",
        "预测记录id", "预测id",
    )
    prediction_ref = pick(
        data, "prediction_ref", "predictionRef", "prediction_no", "prediction_code",
        "case_no", "案例编号", "预测编号",
    )
    model = pick(data, "model", "model_version", "modelVersion", "version", "模型版本", "模型")
    conf_min = as_float(pick(
        data, "conf_min", "min_confidence", "confidence_min", "score_min",
        "low_confidence", "min", "置信度下限", "最低置信度", "分数下限",
    ))
    conf_max = as_float(pick(
        data, "conf_max", "max_confidence", "confidence_max", "score_max",
        "high_confidence", "max", "置信度上限", "最高置信度", "分数上限",
    ))
    claimant = _operator(request, data)
    claimant_id = pick(data, "claimant_id", "claimantId", "operator_id", "operatorId", "user_id")
    return review_claim_service.claim(
        prediction_id=prediction_id,
        prediction_ref=str(prediction_ref) if prediction_ref is not None else None,
        model=str(model) if model is not None else None,
        conf_min=conf_min,
        conf_max=conf_max,
        claimant=claimant,
        claimant_id=str(claimant_id) if claimant_id is not None else None,
    )


@router.post("/prediction/{prediction_id}/claim", summary="按预测记录 ID 直接领取（REST 别名）")
def claim_prediction_by_path(
    prediction_id: int,
    request: Request,
    payload: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    data = _merged_data(request, payload)
    data["prediction_id"] = prediction_id
    claimant = _operator(request, data)
    return review_claim_service.claim(
        prediction_id=prediction_id,
        model=pick(data, "model", "model_version", "模型版本"),
        conf_min=as_float(pick(data, "conf_min", "min_confidence", "置信度下限")),
        conf_max=as_float(pick(data, "conf_max", "max_confidence", "置信度上限")),
        claimant=claimant,
        claimant_id=pick(data, "claimant_id", "operator_id", "user_id"),
    )


# ---------------------------------------------------------------------------
# 领取联台账
# ---------------------------------------------------------------------------

@router.get("/review-claims", summary="查询复核领取联（可按经办人/状态/预测过滤）")
@router.get("/review/claims", summary="查询复核领取联（/review 别名）")
def list_claims(request: Request) -> dict[str, Any]:
    claimant = _query_pick(
        request, "claimant", "claimant_name", "operator", "reviewer", "assignee",
        "specialist", "user", "name", "复核人员", "经办人", "专员",
    )
    status = _query_pick(request, "status", "ticket_status", "状态")
    prediction_id = as_int(_query_pick(request, "prediction_id", "predictionId", "预测id"))
    return review_claim_service.list_claims(
        claimant=claimant, status=status, prediction_id=prediction_id,
    )


@router.post("/review-claims/{ticket_ref}/release", summary="释放一张有效领取联，预测重回队列")
@router.post("/review/claims/{ticket_ref}/release", summary="释放领取联（别名）")
def release_claim(
    ticket_ref: str,
    request: Request,
    payload: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    data = _merged_data(request, payload)
    claimant = _operator(request, data)
    reason = pick(data, "reason", "release_reason", "remark", "note", "原因", "备注")
    return review_claim_service.release(
        ticket_ref=ticket_ref, claimant=claimant,
        reason=str(reason) if reason is not None else None,
    )


# ---------------------------------------------------------------------------
# 办结：消费领取联
# ---------------------------------------------------------------------------

def _complete_from_data(request: Request, payload: dict[str, Any], *, path_prediction_id: int | None = None) -> dict[str, Any]:
    data = _merged_data(request, payload)
    credential = pick(
        data, "token", "claim_token", "claimToken", "ticket_token", "ticketToken",
        "credential", "claim_credential", "receipt_token", "凭据", "领取凭据",
        "领取联凭据", "令牌",
    )
    ticket_no = pick(
        data, "ticket_no", "ticketNo", "ticket_number", "claim_no", "claimNo",
        "receipt_no", "领取联编号", "联号",
    )
    # 有的调用方把整张领取联对象或单个 ticket 字段塞进来。
    if credential is None and isinstance(data.get("ticket"), dict):
        ticket_obj = data["ticket"]
        credential = ticket_obj.get("token") or ticket_obj.get("credential")
        ticket_no = ticket_no or ticket_obj.get("ticket_no")
    if credential is None and ticket_no is None and isinstance(data.get("ticket"), str):
        credential = data["ticket"]

    expected_id = path_prediction_id
    if expected_id is None:
        expected_id = pick(
            data, "prediction_id", "predictionId", "pred_id", "prediction_pk",
            "expected_prediction_id", "预测记录id", "预测id",
        )
    expected_ref = pick(
        data, "prediction_ref", "predictionRef", "prediction_no", "case_no",
        "案例编号", "预测编号",
    )
    category = pick(
        data, "final_category", "finalCategory", "confirmed_category", "category",
        "decision", "human_decision", "最终类别", "确认类别", "人工类别", "类别",
    )
    opinion = pick(
        data, "opinion", "comment", "remark", "decision_note", "review_opinion",
        "复核意见", "意见", "说明",
    )
    claimant = _operator(request, data)
    return review_claim_service.complete(
        credential=str(credential) if credential is not None else None,
        ticket_no=str(ticket_no) if ticket_no is not None else None,
        expected_prediction_id=expected_id,
        expected_prediction_ref=str(expected_ref) if expected_ref is not None else None,
        final_category=str(category) if category is not None else None,
        opinion=str(opinion) if opinion is not None else None,
        claimant=claimant,
    )


@router.post("/review-claims/complete", summary="确认类别并消费复核领取联（主办结接口）")
@router.post("/review-queue/complete", summary="办结（队列路径别名）")
@router.post("/review/claims/complete", summary="办结（/review 别名）")
@router.post("/review/complete", summary="办结（短别名）")
def complete_claim(
    request: Request,
    payload: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    return _complete_from_data(request, payload)


@router.post(
    "/review-queue/predictions/{prediction_id}/complete",
    summary="按预测路径办结：路径预测身份与领取联绑定身份必须一致",
)
def complete_by_prediction(
    prediction_id: int,
    request: Request,
    payload: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    return _complete_from_data(request, payload, path_prediction_id=prediction_id)
