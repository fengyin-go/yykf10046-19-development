#!/usr/bin/env python3
"""复核领取联验收场景脚本（Python 标准库，无需 pytest/httpx）。

对应验收剧本：
  1. 给 v4 / v5 各建低分案，v4 筛选不得出现 v5（含分数区间与高分区对照）；
  2. 两人同时领取同一首案，只有一份领取成功，且只有赢家属凭据能办结；
  3. 第一页浏览途中插入新一轮结果、他人领走当前首案后，刷新/翻页仍能
     凭定位找回筛选下仍未办理的原案；
  4. 用原凭据办理另一次预测被拒（PREDICTION_IDENTITY_MISMATCH），
     并能从列表重新定位可领项并办结。

用法：
    python3 backend/scripts/verify_review_claim.py [--base-url http://127.0.0.1:8000]
脚本使用带时间戳的独立案件编号，可重复运行；退出码 0 表示全部断言通过。
"""
from __future__ import annotations

import argparse
import json
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any

PASS = 0
FAIL = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name} {('— ' + detail) if detail else ''}")


class Client:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def call(self, method: str, path: str, body: dict[str, Any] | None = None,
            headers: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        req_headers = {"Content-Type": "application/json"}
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=req_headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                return exc.code, json.loads(raw)
            except json.JSONDecodeError:
                return exc.code, {"ok": False, "message": raw}

    def create_prediction(self, code: str, model: str, category: str, conf: float) -> dict[str, Any]:
        status, body = self.call("POST", "/api/prediction", {"values": {
            "案例编号": code, "预测类别": category, "置信度": conf,
            "模型版本": model, "登记编号": code, "负责人": "验收脚本",
            "附注": f"verify {code}",
        }})
        assert status == 200 and body.get("ok"), f"创建预测失败 {code}: {status} {body}"
        return body["entry"]

    def queue(self, **params: Any) -> dict[str, Any]:
        from urllib.parse import urlencode
        query = urlencode({k: v for k, v in params.items() if v is not None})
        status, body = self.call("GET", f"/api/review-queue?{query}")
        assert status == 200, f"队列查询失败: {status} {body}"
        return body

    def claim(self, *, prediction_id: int | None = None, code: str | None = None,
              operator: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"claimant": operator}
        if prediction_id is not None:
            payload["prediction_id"] = prediction_id
        if code is not None:
            payload["prediction_ref"] = code
        if extra:
            payload.update(extra)
        _status, body = self.call("POST", "/api/review-queue/claims", payload)
        return body

    def complete(self, **payload: Any) -> dict[str, Any]:
        _status, body = self.call("POST", "/api/review-claims/complete", payload)
        return body

    def claims(self, operator: str | None = None, prediction_id: int | None = None) -> dict[str, Any]:
        from urllib.parse import urlencode
        params = {k: v for k, v in {"claimant": operator, "prediction_id": prediction_id}.items() if v is not None}
        qs = urlencode(params)
        _status, body = self.call("GET", f"/api/review-claims?{qs}")
        return body


def scenario_filter_isolation(c: Client, run: str) -> tuple[int, int]:
    print("\n== 场景 1：v4 / v5 低分案与模型、区间隔离 ==")
    v4_low = c.create_prediction(f"V4-ISO-{run}", "v4", "账单咨询", 20.5)
    v5_low = c.create_prediction(f"V5-ISO-{run}", "v5", "物流查询", 22.5)
    v4_hi = c.create_prediction(f"V4-HI-{run}", "v4", "发票申请", 91.0)

    q4 = c.queue(model="v4", conf_min=0, conf_max=50, size=200)
    codes4 = {str(i.get("案例编号")) for i in q4["items"]}
    models4 = {str(i.get("模型版本")).strip().casefold() for i in q4["items"]}
    check("v4 队列包含本次 v4 低分案", f"V4-ISO-{run}" in codes4, str(sorted(codes4))[:300])
    check("v4 队列不出现 v5 案件", f"V5-ISO-{run}" not in codes4 and not any(m == "v5" for m in models4),
          f"models={models4}")
    check("v4 队列所有行模型均为 v4 口径", all(m == "v4" or m.startswith("v4") for m in models4), str(models4))
    check("v4 低分区不含 91 分高分区对照案", v4_hi["id"] not in {i["id"] for i in q4["items"]})
    check("v4 队列每行置信度都在区间内",
          all(i["confidence_value"] is not None and 0 <= i["confidence_value"] <= 50 for i in q4["items"]))

    q5 = c.queue(model="v5", conf_min=0, conf_max=50, size=200)
    codes5 = {str(i.get("案例编号")) for i in q5["items"]}
    check("v5 队列包含本次 v5 低分案", f"V5-ISO-{run}" in codes5)
    check("v5 队列不出现 v4 案件", f"V4-ISO-{run}" not in codes5 and f"V4-HI-{run}" not in codes5,
          str(sorted(codes5))[:300])

    q4_all = c.queue(model="v4", conf_min=0, conf_max=100, size=200)
    ids4_all = {i["id"] for i in q4_all["items"]}
    check("放宽到 0-100 后高分区 v4 案出现", v4_hi["id"] in ids4_all)

    # 别名路径与中文参数也应可用。
    status, alias = c.call("GET", "/api/review/queue?model=%76%34&conf_min=0&conf_max=50&size=200")
    check("/api/review/queue 别名可用且仍隔离 v5",
          status == 200 and all(str(i.get("模型版本")).casefold().startswith("v4") for i in alias["items"]))
    return int(v4_low["id"]), int(v5_low["id"])


def scenario_race_and_complete(c: Client, run: str, other_v5_id: int) -> None:
    print("\n== 场景 2：两人同按首案领取按钮，仅一份领取用于办结 ==")
    race = c.create_prediction(f"V4-RACE-{run}", "v4", "售后退换", 18.8)
    race_id = int(race["id"])

    results: list[dict[str, Any]] = []
    barrier = threading.Barrier(2)

    def worker(operator: str) -> None:
        barrier.wait()
        results.append(c.claim(prediction_id=race_id, operator=operator))

    t1 = threading.Thread(target=worker, args=("专员甲",))
    t2 = threading.Thread(target=worker, args=("专员乙",))
    t1.start(); t2.start(); t1.join(); t2.join()

    wins = [r for r in results if r.get("ok")]
    loses = [r for r in results if not r.get("ok")]
    check("两次并发领取恰好一次成功", len(wins) == 1 and len(loses) == 1,
          f"results={[(r.get('ok'), r.get('code')) for r in results]}")
    check("失败方返回 ALREADY_CLAIMED 并指明领取人",
          bool(loses) and loses[0].get("code") == "ALREADY_CLAIMED" and "专员" in loses[0].get("message", ""),
          str(loses)[:300])

    tickets = c.claims(prediction_id=race_id)["items"]
    active = [t for t in tickets if t.get("status") == "有效"]
    done = [t for t in tickets if t.get("status") == "已办结"]
    check("台账中该预测只有一张有效领取联", len(active) == 1 and len(done) == 0,
          f"tickets={[(t.get('ticket_no'), t.get('status'), t.get('claimant')) for t in tickets]}")
    winner = wins[0]["ticket"]
    check("赢家拿到绑定本预测的凭据",
          winner["prediction_id"] == race_id and str(winner.get("token", "")).startswith("ct_")
          and winner.get("ticket_no", "").startswith("LJ-"),
          str({k: winner.get(k) for k in ('ticket_no', 'prediction_id', 'token')}))

    print("\n== 场景 4a：原凭据办理另次预测必须被拒 ==")
    mismatch = c.complete(
        token=winner["token"], prediction_id=other_v5_id,
        final_category="错误借用类别", opinion="尝试用甲的领取联办 v5 案", claimant="专员甲",
    )
    check("用原凭据 + 另一次预测身份办结被拒",
          mismatch.get("ok") is False and mismatch.get("code") == "PREDICTION_IDENTITY_MISMATCH",
          str(mismatch)[:300])
    after = c.claims(prediction_id=race_id)["items"]
    check("身份不一致被拒后领取联仍为有效、未被消费",
          any(t.get("token") == winner["token"] and t.get("status") == "有效" for t in after))

    print("\n== 场景 2b：赢家属凭据完成本人首案办结 ==")
    done_res = c.complete(
        token=winner["token"], prediction_id=race_id,
        final_category="售后退换（人工确认）", opinion="核对案例描述与模型依据，确认为售后退换类。",
        claimant="专员甲",
    )
    check("正确凭据 + 正确身份 + 人工决定办结成功",
          done_res.get("ok") is True and done_res.get("code") == "COMPLETED", str(done_res)[:400])
    check("办结回执引用领取联编号",
          done_res.get("ticket", {}).get("ticket_no") == winner["ticket_no"])
    status, pred = c.call("GET", f"/api/prediction/{race_id}")
    check("预测原件回写为已确认且带最终类别",
          status == 200 and pred.get("status") == "已确认"
          and pred.get("最终类别") == "售后退换（人工确认）"
          and pred.get("复核领取联编号") == winner["ticket_no"],
          str({k: pred.get(k) for k in ('status', '最终类别', '复核领取联编号')}))
    reviews = c.call("GET", "/api/review?size=200")[1].get("items", [])
    linked = [r for r in reviews if r.get("领取联编号") == winner["ticket_no"]]
    check("人工复核记录已落库并引用领取联", len(linked) == 1
          and linked[0].get("最终类别") == "售后退换（人工确认）"
          and linked[0].get("预测编号") == f"V4-RACE-{run}", str(len(linked)))

    reuse = c.complete(token=winner["token"], prediction_id=race_id,
                       final_category="再次提交", opinion="重复消费", claimant="专员甲")
    check("同一凭据重复办结被拒（TICKET_CONSUMED）",
          reuse.get("ok") is False and reuse.get("code") == "TICKET_CONSUMED", str(reuse)[:200])

    # 无凭据办结被拒。
    no_token = c.complete(prediction_id=race_id, final_category="无凭据", opinion="x")
    check("缺少领取凭据被拒（TICKET_REQUIRED）",
          no_token.get("ok") is False and no_token.get("code") == "TICKET_REQUIRED")
    no_decision = c.complete(token=winner["token"])  # 已消费；先命中消费也可以，这里只验证类别缺失优先级
    check("缺少人工最终类别被拒（DECISION_REQUIRED，优先于凭据状态）",
          no_decision.get("ok") is False and no_decision.get("code") == "DECISION_REQUIRED",
          str(no_decision)[:200])


def scenario_insertion_relocation(c: Client, run: str) -> None:
    print("\n== 场景 3：插入新一轮 + 他人领走首案后，重新定位原未领案 ==")
    # 原始一批 5 件 v4 低分案，size=5 时正好都在第一页（id 倒序展示）。
    originals = []
    for i in range(1, 6):
        conf = 10.0 + i * 5.0  # 15,20,25,30,35
        row = c.create_prediction(f"V4-MOVE-A{i}-{run}", "v4", f"类别A{i}", conf)
        originals.append(int(row["id"]))
    anchor_id = originals[1]  # A2：创建顺序第二早，展示位置靠后但仍属第一页
    anchor_code = f"V4-MOVE-A2-{run}"

    q1 = c.queue(model="v4", conf_min=0, conf_max=50, page=1, size=5)
    page1_ids = [i["id"] for i in q1["items"]]
    check("初始第一页包含全部 5 件原始案（倒序）",
          q1["total"] >= 5 and anchor_id in page1_ids and page1_ids[0] == originals[-1],
          f"page1={page1_ids}")
    first_before = page1_ids[0]

    # 第一页打开途中，新一轮 3 件结果插在前方（id 更大 → 倒序排在最前）。
    new_ids = []
    for i in range(1, 4):
        row = c.create_prediction(f"V4-MOVE-N{i}-{run}", "v4", f"新轮类别{i}", 8.0 + i)
        new_ids.append(int(row["id"]))

    q_shift = c.queue(model="v4", conf_min=0, conf_max=50, page=1, size=5)
    shifted_ids = [i["id"] for i in q_shift["items"]]
    check("新插入结果出现在第一页最前方", shifted_ids[:3] == list(reversed(new_ids)),
          f"shifted={shifted_ids[:5]} new={new_ids}")
    check("插入后原锚点已被挤出第一页（分页漂移）", anchor_id not in shifted_ids, str(shifted_ids))

    # 他人先领走当前首案（插入后的第一件 = 最新 N3）。
    current_first = shifted_ids[0]
    taken = c.claim(prediction_id=current_first, operator="他人乙")
    check("他人领取当前首案成功", taken.get("ok") is True, str(taken)[:200])

    # 刷新：带定位参数请求同一筛选，后端把页跳到锚点所在页并返回原件。
    located = c.queue(model="v4", conf_min=0, conf_max=50, size=5, locate=str(anchor_id))
    loc = located.get("locate") or {}
    check("locate 命中原案并返回其所在页",
          loc.get("found") is True and loc.get("prediction_id") == anchor_id
          and loc.get("page") == 2 and located["page"] == 2,
          str(loc))
    check("定位返回页中包含原未领案且仍可领取",
          any(i["id"] == anchor_id and i["claimable"] is True for i in located["items"]),
          str([(i["id"], i["claimable"]) for i in located["items"]]))

    # 继续浏览：直接翻到第 2 页（不带 locate）也能找到原案。
    page2 = c.queue(model="v4", conf_min=0, conf_max=50, page=2, size=5)
    check("继续浏览第 2 页可找到原案",
          any(i["id"] == anchor_id for i in page2["items"]),
          f"page2={[i['id'] for i in page2['items']]}")

    # 用预测编号（而非数字 id）定位同样有效。
    located_code = c.queue(model="v4", conf_min=0, conf_max=50, size=10, locate=anchor_code)
    check("按预测编号定位原案成功",
          (located_code.get("locate") or {}).get("found") is True
          and any(i["id"] == anchor_id for i in located_code["items"]))

    # 定位一个不属于当前筛选的 v5 案，应给出 outside_filter 而不是丢失。
    v5_id = c.create_prediction(f"V4-MOVE-V5-{run}", "v5", "跨模型", 12.0)["id"]
    outside = c.queue(model="v4", conf_min=0, conf_max=50, locate=str(v5_id))
    check("定位到筛选外案件时明确返回 outside_filter",
          (outside.get("locate") or {}).get("found") is False
          and (outside.get("locate") or {}).get("reason") == "outside_filter",
          str(outside.get("locate")))

    print("\n== 场景 4b：从列表重新定位可领项并办结 ==")
    claim_anchor = c.claim(prediction_id=anchor_id, operator="专员甲")
    check("专员重新领取原未领案成功", claim_anchor.get("ok") is True, str(claim_anchor)[:200])
    ticket = claim_anchor["ticket"]
    done = c.complete(
        token=ticket["token"], prediction_id=anchor_id,
        final_category="类别A2（人工复核）", opinion="重新定位后核对办结。", claimant="专员甲",
    )
    check("重新定位的可领项办结成功", done.get("ok") is True, str(done)[:300])

    # 已被他人领走的首案对第二个人不可再领。
    re_claim = c.claim(prediction_id=current_first, operator="专员甲")
    check("已被他人领取的首案再次领取被拒",
          re_claim.get("ok") is False and re_claim.get("code") == "ALREADY_CLAIMED")


def scenario_multi_winner_hammer(c: Client, run: str) -> None:
    print("\n== 附加：4 并发领取同一案，仍只有一人成功 ==")
    row = c.create_prediction(f"V4-HAMMER-{run}", "v4", "并发压测", 13.3)
    pid = int(row["id"])
    results: list[dict[str, Any]] = []
    barrier = threading.Barrier(4)

    def worker(idx: int) -> None:
        barrier.wait()
        results.append(c.claim(prediction_id=pid, operator=f"压测员{idx}"))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wins = [r for r in results if r.get("ok")]
    check("4 并发恰好 1 人领取成功", len(wins) == 1,
          str([(r.get("ok"), r.get("code")) for r in results]))
    tickets = c.claims(prediction_id=pid)["items"]
    check("台账仅一张有效联", len([t for t in tickets if t.get("status") == "有效"]) == 1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    c = Client(args.base_url)
    try:
        status, health = c.call("GET", "/api/health")
        assert status == 200 and health.get("ok"), f"后端不可用: {status} {health}"
    except Exception as exc:  # noqa: BLE001
        print(f"无法连接 {args.base_url}：{exc}")
        return 2
    run = datetime.now().strftime("%m%d%H%M%S")
    print(f"后端健康：{health}；本次验收标记 RUN={run}；BASE={args.base_url}")

    v4_iso_id, v5_iso_id = scenario_filter_isolation(c, run)
    scenario_race_and_complete(c, run, other_v5_id=v5_iso_id)
    scenario_insertion_relocation(c, run)
    scenario_multi_winner_hammer(c, run)

    print(f"\n==== 验收结果：PASS={PASS} FAIL={FAIL} ====")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
