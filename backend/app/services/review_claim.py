"""复核领取联领域服务。

把「预测结果」中按模型版本 + 低置信区间筛出的待办件组成可领队列，
专员领取时签发一张绑定预测身份的「复核领取联」（含一次性领取凭据）；
办结确认类别时消费领取联，依次校验：

1. 本次提交的预测身份与领取联绑定的实际模型结果一致；
2. 领取联仍有效且是该预测当前唯一的有效领取资格；
3. 人工决定（最终类别）齐备。

并发不变量由 ``Store.write_transaction`` 的 SQLite ``BEGIN IMMEDIATE``
写锁保证：两个领取请求串行进入临界区，后到者能读到先到者已提交的领取联，
因此同一预测同时只有一张「有效」领取联、只有一个成功经办人。
"""
from __future__ import annotations

import re
import secrets
from datetime import datetime
from typing import Any

from app.store import store

TICKET_MODULE = "review_claim"
PREDICTION_MODULE = "prediction"
REVIEW_MODULE = "review"
AUDIT_MODULE = "audit"

TICKET_ACTIVE = "有效"
TICKET_DONE = "已办结"
TICKET_RELEASED = "已释放"

# 队列视为「仍可办理」的预测状态；已确认 / 已撤回不再入队。
TODO_STATUSES = ("草稿", "待确认")

MODEL_FIELD = "模型版本"
CONF_FIELD = "置信度"
CASE_FIELD = "案例编号"
REG_FIELD = "登记编号"
CATEGORY_FIELD = "预测类别"

# 低置信队列的默认区间（平台置信度按 0-100 百分数口径，阈值默认 50）。
DEFAULT_CONF_MIN = 0.0
DEFAULT_CONF_MAX = 50.0


def _norm_key(name: str) -> str:
    """把字段名归一化，便于兼容 snake_case / camelCase / 中文 / 空格差异。"""
    return re.sub(r"[\s_\-（）()【】\[\]]", "", str(name).casefold())


def pick(body: Any, *names: str, default: Any = None) -> Any:
    """从请求体或查询参数字典里按一组契约别名取值。"""
    if not isinstance(body, dict):
        return default
    for name in names:
        if name in body and body[name] is not None and str(body[name]).strip() != "":
            return body[name]
    normalized = {_norm_key(key): value for key, value in body.items()}
    for name in names:
        key = _norm_key(name)
        if key in normalized and normalized[key] is not None and str(normalized[key]).strip() != "":
            return normalized[key]
    return default


def as_float(value: Any) -> float | None:
    """宽容解析置信度：数字、'12.4'、'12%' 都能识别；非数值占位文本返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if value is None:
        return None
    text = str(value).strip().replace("%", "").replace("％", "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def as_int(value: Any) -> int | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _to_percent(conf: float) -> float:
    """0-1 小数口径换算成百分数口径；已经是百分数的保持不变。"""
    return conf * 100.0 if 0.0 <= conf <= 1.0 else conf


def model_matches(field_value: Any, wanted: str | None) -> bool:
    """模型版本匹配：归一化后相等，或主版本前缀兼容（v4 匹配 v4.2，不匹配 v40）。"""
    if wanted is None or not str(wanted).strip():
        return True
    want = re.sub(r"\s+", "", str(wanted)).casefold()
    have = re.sub(r"\s+", "", str(field_value or "")).casefold()
    if not have:
        return False
    if have == want:
        return True
    if have.startswith(want) and (len(have) == len(want) or have[len(want)] in ".-_/：:"):
        return True
    if want.startswith(have) and (len(want) == len(have) or want[len(have)] in ".-_/：:"):
        return True
    return False


def confidence_in_range(conf: float | None, low: float | None, high: float | None) -> bool:
    """区间判断；先按原值同尺度比较，不命中再做 0-1 / 0-100 跨尺度兼容。"""
    if conf is None:
        return False
    raw_ok = (low is None or conf >= low) and (high is None or conf <= high)
    if raw_ok:
        return True
    conf_pct = _to_percent(conf)
    low_pct = _to_percent(low) if low is not None else None
    high_pct = _to_percent(high) if high is not None else None
    return (low_pct is None or conf_pct >= low_pct) and (high_pct is None or conf_pct <= high_pct)


class ReviewClaimService:
    """复核领取队列与领取联生命周期。"""

    # ---------- 读取与组装 ----------

    def _active_map(self, tickets: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
        """预测记录 id -> 当前有效领取联（防御性地保留最早一张）。"""
        active: dict[int, dict[str, Any]] = {}
        for ticket in sorted(tickets, key=lambda t: int(t.get("id", 0))):
            if ticket.get("status") != TICKET_ACTIVE:
                continue
            pid = as_int(ticket.get("prediction_id"))
            if pid is None:
                continue
            active.setdefault(pid, ticket)
        return active

    def _ref(self, prediction: dict[str, Any]) -> str:
        return str(prediction.get(CASE_FIELD) or prediction.get(REG_FIELD)
                   or f"PRED-{prediction.get('id')}")

    def _find_prediction(self, preds: list[dict[str, Any]], key: str) -> dict[str, Any] | None:
        """按数字 id 或预测编号（案例编号 / 登记编号）定位预测原件。"""
        key = str(key).strip()
        pid = as_int(key)
        for row in preds:
            if pid is not None and int(row.get("id", -1)) == pid:
                return row
        folded = key.casefold()
        for row in preds:
            for field in (CASE_FIELD, REG_FIELD):
                if str(row.get(field, "")).strip().casefold() == folded:
                    return row
        return None

    def _filter_predictions(
        self,
        preds: list[dict[str, Any]],
        *,
        model: str | None,
        conf_min: float | None,
        conf_max: float | None,
        only_todo: bool = True,
    ) -> list[dict[str, Any]]:
        rows = []
        for row in preds:
            if only_todo and row.get("status") not in TODO_STATUSES:
                continue
            if not model_matches(row.get(MODEL_FIELD), model):
                continue
            conf = as_float(row.get(CONF_FIELD))
            if not confidence_in_range(conf, conf_min, conf_max):
                continue
            rows.append(row)
        # 新一轮结果 id 更大，倒序后排在最前 —— 与「新结果插在第一页前方」一致。
        rows.sort(key=lambda row: int(row.get("id", 0)), reverse=True)
        return rows

    def _ticket_summary(self, ticket: dict[str, Any], *, include_token: bool = False) -> dict[str, Any]:
        summary = {
            "id": ticket.get("id"),
            "ticket_no": ticket.get("ticket_no"),
            "status": ticket.get("status"),
            "prediction_id": ticket.get("prediction_id"),
            "prediction_ref": ticket.get("prediction_ref"),
            "model_version": ticket.get("model_version"),
            "confidence": ticket.get("confidence"),
            "claimant": ticket.get("claimant"),
            "claimed_at": ticket.get("claimed_at"),
            "completed_at": ticket.get("completed_at"),
            "final_category": ticket.get("final_category"),
        }
        if include_token:
            summary["token"] = ticket.get("token")
        return summary

    def _queue_item(self, prediction: dict[str, Any], ticket: dict[str, Any] | None) -> dict[str, Any]:
        conf = as_float(prediction.get(CONF_FIELD))
        item = dict(prediction)
        item["confidence_value"] = conf
        item["confidence_percent"] = _to_percent(conf) if conf is not None else None
        if ticket is not None and ticket.get("status") == TICKET_ACTIVE:
            item["queue_state"] = TICKET_ACTIVE
            item["claimable"] = False
            item["active_ticket"] = self._ticket_summary(ticket)
        else:
            item["queue_state"] = "可领取"
            item["claimable"] = True
            item["active_ticket"] = None
        return item

    def model_options(self, preds: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        """队列筛选器可用的模型版本（按最新出现顺序，附低分件计数）。"""
        if preds is None:
            preds = store.rows(PREDICTION_MODULE)
        ordered = sorted(preds, key=lambda row: int(row.get("id", 0)), reverse=True)
        options: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in ordered:
            value = str(row.get(MODEL_FIELD, "")).strip()
            if not value or value.casefold() in seen:
                continue
            seen.add(value.casefold())
            low_count = sum(
                1
                for other in preds
                if model_matches(other.get(MODEL_FIELD), value)
                and confidence_in_range(as_float(other.get(CONF_FIELD)), DEFAULT_CONF_MIN, DEFAULT_CONF_MAX)
                and other.get("status") in TODO_STATUSES
            )
            options.append({"value": value, "count": sum(1 for o in preds if model_matches(o.get(MODEL_FIELD), value)),
                             "low_count": low_count})
        return options

    def list_queue(
        self,
        *,
        model: str | None = None,
        conf_min: float | None = None,
        conf_max: float | None = None,
        page: int = 1,
        size: int = 20,
        locate: str | None = None,
        available_only: bool = False,
    ) -> dict[str, Any]:
        """返回模型 + 分数区间下的待办队列；locate 命中时自动跳到原件所在页。"""
        if conf_min is None and conf_max is None:
            conf_min, conf_max = DEFAULT_CONF_MIN, DEFAULT_CONF_MAX
        page = max(1, int(page or 1))
        size = min(200, max(1, int(size or 20)))

        preds = store.rows(PREDICTION_MODULE)
        tickets = store.rows(TICKET_MODULE)
        active = self._active_map(tickets)
        filtered = self._filter_predictions(
            preds, model=model, conf_min=conf_min, conf_max=conf_max
        )
        if available_only:
            filtered = [row for row in filtered if int(row["id"]) not in active]

        total = len(filtered)
        locate_info: dict[str, Any] | None = None
        target_page = page
        if locate is not None and str(locate).strip():
            locate_info, target_page = self._locate_info(
                filtered, locate, page, size,
                model=model, conf_min=conf_min, conf_max=conf_max,
            )
        page = max(1, target_page)
        start = (page - 1) * size
        page_rows = filtered[start:start + size]
        items = [self._queue_item(row, active.get(int(row["id"]))) for row in page_rows]

        claimable_total = sum(1 for row in filtered if int(row["id"]) not in active)
        return {
            "items": items,
            "total": total,
            "page": page,
            "size": size,
            "filters": {"model": model or "", "conf_min": conf_min, "conf_max": conf_max},
            "locate": locate_info,
            "models": self.model_options(preds),
            "counts": {"claimable": claimable_total, "claimed": total - claimable_total},
        }

    def _locate_info(
        self,
        filtered: list[dict[str, Any]],
        locate: str,
        page: int,
        size: int,
        *,
        model: str | None,
        conf_min: float | None,
        conf_max: float | None,
    ) -> tuple[dict[str, Any], int]:
        key = str(locate).strip()
        target = self._find_prediction(filtered, key)
        if target is not None:
            index = filtered.index(target)
            target_page = index // size + 1
            return {
                "found": True,
                "locate": key,
                "reason": None,
                "prediction_id": int(target["id"]),
                "prediction_ref": self._ref(target),
                "index": index,
                "page": target_page,
                "position_in_page": index % size + 1,
                "model_version": target.get(MODEL_FIELD),
                "confidence": as_float(target.get(CONF_FIELD)),
                "claimable": int(target["id"]) not in self._active_map(store.rows(TICKET_MODULE)),
            }, target_page
        # 区分「记录不存在」与「存在但不在当前筛选下」，给专员明确的重新定位指引。
        anywhere = self._find_prediction(store.rows(PREDICTION_MODULE), key)
        if anywhere is None:
            return {"found": False, "locate": key, "reason": "prediction_not_found"}, page
        return {
            "found": False,
            "locate": key,
            "reason": "outside_filter",
            "prediction_id": int(anywhere["id"]),
            "prediction_ref": self._ref(anywhere),
            "model_version": anywhere.get(MODEL_FIELD),
            "confidence": as_float(anywhere.get(CONF_FIELD)),
            "filter": {"model": model or "", "conf_min": conf_min, "conf_max": conf_max},
        }, page

    def list_claims(
        self, *, claimant: str | None = None, status: str | None = None,
        prediction_id: int | None = None,
    ) -> dict[str, Any]:
        tickets = store.rows(TICKET_MODULE)
        rows = list(tickets)
        if claimant and str(claimant).strip():
            name = str(claimant).strip().casefold()
            rows = [t for t in rows if str(t.get("claimant", "")).strip().casefold() == name]
        if status:
            rows = [t for t in rows if t.get("status") == status]
        if prediction_id is not None:
            rows = [t for t in rows if as_int(t.get("prediction_id")) == int(prediction_id)]
        rows.sort(key=lambda t: int(t.get("id", 0)), reverse=True)
        return {"items": rows, "total": len(rows)}

    # ---------- 领取 ----------

    def claim(
        self,
        *,
        prediction_id: Any = None,
        prediction_ref: str | None = None,
        model: str | None = None,
        conf_min: float | None = None,
        conf_max: float | None = None,
        claimant: str | None = None,
        claimant_id: str | None = None,
    ) -> dict[str, Any]:
        operator = str(claimant or "").strip() or "未署名专员"
        operator_id = str(claimant_id or "").strip() or operator
        result: dict[str, Any] | None = None
        with store.write_transaction([TICKET_MODULE, PREDICTION_MODULE]) as (_db, snapshots):
            tickets = snapshots[TICKET_MODULE]
            preds = snapshots[PREDICTION_MODULE]
            active = self._active_map(tickets)

            target, error = self._resolve_target(
                preds, active,
                prediction_id=prediction_id, prediction_ref=prediction_ref,
                model=model, conf_min=conf_min, conf_max=conf_max,
            )
            if error is not None:
                result = error
            else:
                pid = int(target["id"])
                existing = active.get(pid)
                if existing is not None:
                    result = {
                        "ok": False,
                        "code": "ALREADY_CLAIMED",
                        "message": (
                            f"预测 {self._ref(target)} 已被专员「{existing.get('claimant')}」"
                            f"领取（领取联 {existing.get('ticket_no')}）；同一预测同时只能由一个"
                            "成功领取的经办人继续，请从列表改领其他可领项。"
                        ),
                        "prediction_id": pid,
                        "prediction_ref": self._ref(target),
                        "ticket": self._ticket_summary(existing),
                    }
                elif target.get("status") not in TODO_STATUSES:
                    result = {
                        "ok": False,
                        "code": "PREDICTION_NOT_REVIEWABLE",
                        "message": f"预测 {self._ref(target)} 当前状态为「{target.get('status')}」，不在待办领取范围。",
                        "prediction_id": pid,
                        "prediction_ref": self._ref(target),
                    }
                else:
                    result = self._issue_ticket(
                        tickets, target, operator=operator, operator_id=operator_id,
                    )
        return result  # type: ignore[return-value]

    def _resolve_target(
        self,
        preds: list[dict[str, Any]],
        active: dict[int, dict[str, Any]],
        *,
        prediction_id: Any,
        prediction_ref: str | None,
        model: str | None,
        conf_min: float | None,
        conf_max: float | None,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        pid = as_int(prediction_id) if prediction_id not in (None, "") else None
        if prediction_id not in (None, "") and pid is None:
            return None, {"ok": False, "code": "BAD_PREDICTION_ID",
                          "message": f"预测记录 ID 无效：{prediction_id!r}"}
        if pid is not None:
            target = next((row for row in preds if int(row.get("id", -1)) == pid), None)
            if target is None:
                return None, {"ok": False, "code": "PREDICTION_NOT_FOUND",
                              "message": f"预测记录 {pid} 不存在，可能已被归档。"}
            return target, None
        if prediction_ref and str(prediction_ref).strip():
            target = self._find_prediction(preds, str(prediction_ref))
            if target is None:
                return None, {"ok": False, "code": "PREDICTION_NOT_FOUND",
                              "message": f"未找到预测编号 {prediction_ref} 对应的实际模型结果。"}
            return target, None
        # 未指定具体件：领取当前筛选队列里的下一笔（队首，与页面排序一致）。
        filtered = self._filter_predictions(
            preds, model=model, conf_min=conf_min, conf_max=conf_max
        )
        head = next((row for row in filtered if int(row["id"]) not in active), None)
        if head is None:
            return None, {"ok": False, "code": "QUEUE_EMPTY",
                          "message": "当前模型与分数区间下没有可领取的待办预测；请调整筛选或等待新一轮结果。"}
        return head, None

    def _issue_ticket(
        self,
        tickets: list[dict[str, Any]],
        prediction: dict[str, Any],
        *,
        operator: str,
        operator_id: str,
    ) -> dict[str, Any]:
        now = now_text()
        seq = max((int(t.get("id", 0)) for t in tickets), default=0) + 1
        ticket_no = f"LJ-{datetime.now():%Y%m%d}-{seq:04d}"
        token = "ct_" + secrets.token_urlsafe(24)
        confidence = as_float(prediction.get(CONF_FIELD))
        ticket: dict[str, Any] = {
            "id": seq,
            "ticket_no": ticket_no,
            "token": token,
            "status": TICKET_ACTIVE,
            "prediction_id": int(prediction["id"]),
            "prediction_ref": self._ref(prediction),
            "prediction_reg_no": prediction.get(REG_FIELD),
            "model_version": prediction.get(MODEL_FIELD),
            "confidence": prediction.get(CONF_FIELD),
            "confidence_value": confidence,
            "claimant": operator,
            "claimant_id": operator_id,
            "claimed_at": now,
            "completed_at": None,
            "released_at": None,
            "review_id": None,
            "final_category": None,
            "opinion": None,
            "completed_by": None,
        }
        tickets.append(ticket)
        # 在预测原件上留下领取痕迹（台账才是并发裁决依据，这里仅为展示/审计）。
        prediction["领取联编号"] = ticket_no
        prediction["领取专员"] = operator
        prediction["领取状态"] = TICKET_ACTIVE
        prediction["领取时间"] = now
        return {
            "ok": True,
            "code": "CLAIMED",
            "message": (
                f"领取成功，已签发复核领取联 {ticket_no}（凭据已生成）。"
                "请核对该预测的模型与分数，填写人工最终类别后凭凭据办结；"
                "该预测已锁定给你，其他专员无法重复领取。"
            ),
            "entry": ticket,
            "ticket": ticket,
            "claim": ticket,
            "queue_item": self._queue_item(prediction, ticket),
        }

    # ---------- 办结（消费领取联） ----------

    def complete(
        self,
        *,
        credential: str | None = None,
        ticket_no: str | None = None,
        expected_prediction_id: Any = None,
        expected_prediction_ref: str | None = None,
        final_category: str | None = None,
        opinion: str | None = None,
        claimant: str | None = None,
    ) -> dict[str, Any]:
        category = str(final_category or "").strip()
        if not category:
            return {"ok": False, "code": "DECISION_REQUIRED",
                    "message": "确认类别前必须填写人工决定的最终类别。"}
        opinion_text = str(opinion or "").strip() or f"人工复核确认类别：{category}"
        operator = str(claimant or "").strip() or None

        result: dict[str, Any] | None = None
        with store.write_transaction(
            [TICKET_MODULE, PREDICTION_MODULE, REVIEW_MODULE, AUDIT_MODULE]
        ) as (_db, snapshots):
            tickets = snapshots[TICKET_MODULE]
            preds = snapshots[PREDICTION_MODULE]
            reviews = snapshots[REVIEW_MODULE]
            audits = snapshots[AUDIT_MODULE]

            ticket = self._find_ticket(tickets, credential=credential, ticket_no=ticket_no)
            if ticket is None:
                if not str(credential or "").strip() and not str(ticket_no or "").strip():
                    result = {"ok": False, "code": "TICKET_REQUIRED",
                              "message": "办结必须引用复核领取联：请先在领取队列领取预测并携带领取凭据（token 或领取联编号）。"}
                else:
                    result = {"ok": False, "code": "TICKET_INVALID",
                              "message": "复核领取联无效或不存在；凭据与领取联编号均未匹配，请从列表重新定位并领取可领项。"}
            elif ticket.get("status") == TICKET_DONE:
                result = {"ok": False, "code": "TICKET_CONSUMED",
                          "message": (
                              f"领取联 {ticket.get('ticket_no')} 已于 {ticket.get('completed_at')} "
                              f"办结（最终类别：{ticket.get('final_category')}），同一领取联只能消费一次，不能重复办结。"
                          ),
                          "ticket": self._ticket_summary(ticket)}
            elif ticket.get("status") == TICKET_RELEASED:
                result = {"ok": False, "code": "TICKET_RELEASED",
                          "message": f"领取联 {ticket.get('ticket_no')} 已释放，领取资格失效；请重新领取该预测。",
                          "ticket": self._ticket_summary(ticket)}
            elif ticket.get("status") != TICKET_ACTIVE:
                result = {"ok": False, "code": "TICKET_INVALID",
                          "message": f"领取联 {ticket.get('ticket_no')} 当前状态「{ticket.get('status')}」不可用于办结。"}
            else:
                identity_error = self._check_identity(
                    ticket, preds,
                    expected_prediction_id=expected_prediction_id,
                    expected_prediction_ref=expected_prediction_ref,
                )
                if identity_error is not None:
                    result = identity_error
                else:
                    pid = int(ticket["prediction_id"])
                    prediction = next((row for row in preds if int(row.get("id", -1)) == pid), None)
                    if prediction is None:
                        result = {"ok": False, "code": "PREDICTION_NOT_FOUND",
                                  "message": f"领取联绑定的预测记录 #{pid} 已不存在。"}
                    elif prediction.get("status") == "已确认":
                        result = {"ok": False, "code": "PREDICTION_NOT_REVIEWABLE",
                                  "message": f"预测 {self._ref(prediction)} 已确认，无需重复办结。"}
                    else:
                        active = self._active_map(tickets)
                        holder = active.get(pid)
                        if holder is not None and int(holder.get("id", -1)) != int(ticket.get("id", -1)):
                            result = {"ok": False, "code": "CLAIM_CONFLICT",
                                      "message": "该预测存在另一张有效领取联，本次领取资格异常，请联系管理员核查。"}
                        else:
                            result = self._consume_ticket(
                                ticket, prediction, reviews, audits,
                                category=category, opinion=opinion_text, operator=operator,
                            )
        return result  # type: ignore[return-value]

    def _check_identity(
        self,
        ticket: dict[str, Any],
        preds: list[dict[str, Any]],
        *,
        expected_prediction_id: Any,
        expected_prediction_ref: str | None,
    ) -> dict[str, Any] | None:
        """验证本次提交的预测身份就是领取联绑定的那一条实际模型结果。"""
        bound_id = as_int(ticket.get("prediction_id"))
        bound_ref = str(ticket.get("prediction_ref") or "")
        expected_id = as_int(expected_prediction_id) if expected_prediction_id not in (None, "") else None
        if expected_prediction_id not in (None, "") and expected_id is None:
            return {"ok": False, "code": "BAD_PREDICTION_ID",
                    "message": f"本次提交的预测记录 ID 无效：{expected_prediction_id!r}"}
        if expected_id is not None and bound_id is not None and expected_id != bound_id:
            return {
                "ok": False,
                "code": "PREDICTION_IDENTITY_MISMATCH",
                "message": (
                    f"预测身份不一致：领取联 {ticket.get('ticket_no')} 绑定的是预测 "
                    f"#{bound_id}（{bound_ref}，模型 {ticket.get('model_version')}），"
                    f"而本次办结提交的是预测 #{expected_id}。原凭据只能办理其绑定的那一次预测，"
                    "不能用于另次预测；请回到领取列表对目标预测重新领取。"
                ),
                "ticket": self._ticket_summary(ticket),
                "bound_prediction_id": bound_id,
                "submitted_prediction_id": expected_id,
            }
        expected_ref = str(expected_prediction_ref or "").strip()
        if expected_ref:
            submitted = self._find_prediction(preds, expected_ref)
            submitted_id = int(submitted["id"]) if submitted is not None else None
            if submitted_id is not None and bound_id is not None and submitted_id != bound_id:
                return {
                    "ok": False,
                    "code": "PREDICTION_IDENTITY_MISMATCH",
                    "message": (
                        f"预测身份不一致：领取联 {ticket.get('ticket_no')} 绑定 {bound_ref} "
                        f"（#{bound_id}），本次提交的预测编号为 {expected_ref}（#{submitted_id}）。"
                        "同一领取联只能办结其绑定的预测。"
                    ),
                    "ticket": self._ticket_summary(ticket),
                    "bound_prediction_id": bound_id,
                    "submitted_prediction_id": submitted_id,
                }
            if submitted is None and expected_ref.casefold() != bound_ref.casefold():
                return {
                    "ok": False,
                    "code": "PREDICTION_IDENTITY_MISMATCH",
                    "message": f"本次预测编号 {expected_ref} 与领取联绑定的 {bound_ref} 不一致。",
                    "ticket": self._ticket_summary(ticket),
                }
        return None

    def _consume_ticket(
        self,
        ticket: dict[str, Any],
        prediction: dict[str, Any],
        reviews: list[dict[str, Any]],
        audits: list[dict[str, Any]],
        *,
        category: str,
        opinion: str,
        operator: str | None,
    ) -> dict[str, Any]:
        now = now_text()
        reviewer = operator or str(ticket.get("claimant") or "未署名专员")
        review_seq = max((int(row.get("id", 0)) for row in reviews), default=0) + 1
        audit_seq = max((int(row.get("id", 0)) for row in audits), default=0) + 1

        # 1) 消费领取联。
        ticket["status"] = TICKET_DONE
        ticket["completed_at"] = now
        ticket["final_category"] = category
        ticket["opinion"] = opinion
        ticket["completed_by"] = reviewer
        ticket["review_id"] = review_seq

        # 2) 回写实际预测结果：人工类别 + 已确认，解除低置信待办。
        prediction["status"] = "已确认"
        prediction["pending"] = False
        prediction["abnormal"] = False
        prediction["最终类别"] = category
        prediction["人工复核类别"] = category
        prediction["复核意见"] = opinion
        prediction["复核领取联编号"] = ticket["ticket_no"]
        prediction["复核专员"] = reviewer
        prediction["复核办结时间"] = now
        prediction["human_reviewed"] = True
        prediction["领取状态"] = TICKET_DONE

        # 3) 落一条人工复核记录，字段沿用 review 模块契约，并引用领取联。
        review_row = {
            "id": review_seq,
            "status": "已确认",
            "pending": False,
            "abnormal": False,
            "预测编号": self._ref(prediction),
            "复核人员": reviewer,
            "复核意见": opinion,
            "最终类别": category,
            "登记编号": f"RV-{review_seq:04d}",
            "负责人": reviewer,
            "附注": (
                f"凭复核领取联 {ticket['ticket_no']} 办结；模型 {ticket.get('model_version')}；"
                f"原始置信度 {ticket.get('confidence')}。"
            ),
            "领取联编号": ticket["ticket_no"],
            "领取凭据令牌": str(ticket.get("token") or ""),
            "预测记录ID": int(prediction["id"]),
            "模型版本": prediction.get(MODEL_FIELD),
            "办结时间": now,
        }
        reviews.append(review_row)

        # 4) 审计留痕。
        audits.append({
            "id": audit_seq,
            "status": "已确认",
            "pending": False,
            "abnormal": False,
            "操作时间": now,
            "操作类型": "复核领取办结",
            "操作人员": reviewer,
            "影响范围": f"预测 #{prediction['id']}（{self._ref(prediction)}）→ 最终类别「{category}」",
            "登记编号": f"AUDIT-{audit_seq:04d}",
            "负责人": reviewer,
            "附注": f"消费领取联 {ticket['ticket_no']}，领取凭据已核销。",
        })

        return {
            "ok": True,
            "code": "COMPLETED",
            "message": (
                f"复核办结成功：已凭领取联 {ticket['ticket_no']} 确认类别「{category}」，"
                f"预测 {self._ref(prediction)} 已回写为已确认。"
            ),
            "entry": review_row,
            "ticket": self._ticket_summary(ticket, include_token=True),
            "review": review_row,
            "prediction": self._queue_item(prediction, None),
        }

    # ---------- 释放领取 ----------

    def release(self, *, ticket_ref: str, claimant: str | None = None, reason: str | None = None) -> dict[str, Any]:
        ref = str(ticket_ref or "").strip()
        if not ref:
            return {"ok": False, "code": "TICKET_REQUIRED", "message": "缺少要释放的领取联编号或凭据。"}
        result: dict[str, Any] | None = None
        with store.write_transaction([TICKET_MODULE, PREDICTION_MODULE, AUDIT_MODULE]) as (_db, snapshots):
            tickets = snapshots[TICKET_MODULE]
            preds = snapshots[PREDICTION_MODULE]
            audits = snapshots[AUDIT_MODULE]
            ticket = self._find_ticket(tickets, credential=ref, ticket_no=ref)
            if ticket is None:
                result = {"ok": False, "code": "TICKET_INVALID", "message": f"未找到领取联 {ref}。"}
            elif ticket.get("status") != TICKET_ACTIVE:
                result = {"ok": False, "code": "TICKET_NOT_ACTIVE",
                          "message": f"领取联 {ticket.get('ticket_no')} 状态为「{ticket.get('status')}」，无需释放。",
                          "ticket": self._ticket_summary(ticket)}
            else:
                now = now_text()
                ticket["status"] = TICKET_RELEASED
                ticket["released_at"] = now
                ticket["release_reason"] = str(reason or "专员主动释放").strip()
                pid = as_int(ticket.get("prediction_id"))
                prediction = next((row for row in preds if int(row.get("id", -1)) == pid), None) if pid is not None else None
                if prediction is not None:
                    prediction["领取状态"] = TICKET_RELEASED
                    prediction["领取时间"] = now
                audit_seq = max((int(row.get("id", 0)) for row in audits), default=0) + 1
                audits.append({
                    "id": audit_seq, "status": "已确认", "pending": False, "abnormal": False,
                    "操作时间": now, "操作类型": "复核领取释放",
                    "操作人员": str(claimant or ticket.get("claimant") or "未署名专员"),
                    "影响范围": f"预测 #{pid}（{ticket.get('prediction_ref')}）",
                    "登记编号": f"AUDIT-{audit_seq:04d}",
                    "负责人": str(claimant or ticket.get("claimant") or "未署名专员"),
                    "附注": f"释放领取联 {ticket['ticket_no']}；原因：{ticket['release_reason']}",
                })
                result = {"ok": True, "code": "RELEASED",
                          "message": f"领取联 {ticket['ticket_no']} 已释放，预测重新回到可领队列。",
                          "ticket": self._ticket_summary(ticket)}
        return result  # type: ignore[return-value]

    def _find_ticket(
        self,
        tickets: list[dict[str, Any]],
        *,
        credential: str | None = None,
        ticket_no: str | None = None,
    ) -> dict[str, Any] | None:
        if credential and str(credential).strip():
            token = str(credential).strip()
            by_token = next((t for t in tickets if t.get("token") == token), None)
            if by_token is not None:
                return by_token
            by_no = next((t for t in tickets if t.get("ticket_no") == token), None)
            if by_no is not None:
                return by_no
        if ticket_no and str(ticket_no).strip():
            ref = str(ticket_no).strip()
            return next((t for t in tickets if t.get("ticket_no") == ref or t.get("token") == ref), None)
        return None


review_claim_service = ReviewClaimService()
