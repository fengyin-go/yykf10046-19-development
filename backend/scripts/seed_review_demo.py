#!/usr/bin/env python3
"""给本地案例归因台灌入 v4 / v5 低分演示案（幂等，仅用标准库）。

用法：
    python3 backend/scripts/seed_review_demo.py [--base-url http://127.0.0.1:8000]

数据通过通用登记接口 POST /api/prediction 写入，因此与验收脚本、页面操作
走的是同一条路径；已存在相同「案例编号」的记录不会重复创建。
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request

# (案例编号, 模型版本, 预测类别, 置信度)
DEMO_CASES: list[tuple[str, str, str, float]] = [
    # ---- v4 低分案（区间 0-50 内）----
    ("PRED-V4-001", "v4", "账单咨询", 12.4),
    ("PRED-V4-002", "v4", "物流查询", 23.7),
    ("PRED-V4-003", "v4", "售后退换", 31.2),
    ("PRED-V4-004", "v4", "发票申请", 44.8),
    ("PRED-V4-005", "v4", "账户安全", 49.9),
    ("PRED-V4-006", "v4", "功能建议", 8.6),
    ("PRED-V4-007", "v4", "物流查询", 27.5),
    ("PRED-V4-008", "v4", "账单咨询", 36.0),
    ("PRED-V4-009", "v4", "投诉建议", 41.3),
    ("PRED-V4-010", "v4", "售后退换", 15.9),
    ("PRED-V4-011", "v4", "发票申请", 33.1),
    ("PRED-V4-012", "v4", "账户安全", 47.2),
    # v4 高分对照案：低分区筛选不应出现
    ("PRED-V4-HI-01", "v4", "账单咨询", 92.5),
    ("PRED-V4-HI-02", "v4", "物流查询", 88.0),
    # ---- v5 低分案 ----
    ("PRED-V5-001", "v5", "账单咨询", 18.2),
    ("PRED-V5-002", "v5", "物流查询", 26.4),
    ("PRED-V5-003", "v5", "售后退换", 38.9),
    ("PRED-V5-004", "v5", "发票申请", 45.1),
    ("PRED-V5-005", "v5", "账户安全", 11.7),
    ("PRED-V5-006", "v5", "投诉建议", 49.0),
]


def call(base: str, method: str, path: str, body: dict | None = None) -> dict:
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        base.rstrip("/") + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    base = args.base_url

    existing = call(base, "GET", "/api/prediction?page=1&size=200")
    have = {str(row.get("案例编号")) for row in existing.get("items", [])}

    created = skipped = 0
    for code, model, category, confidence in DEMO_CASES:
        if code in have:
            skipped += 1
            continue
        result = call(base, "POST", "/api/prediction", {
            "values": {
                "案例编号": code,
                "预测类别": category,
                "置信度": confidence,
                "模型版本": model,
                "登记编号": code,
                "负责人": "模型复核流水线",
                "附注": f"{model} 低置信演示案（置信度 {confidence}）",
            }
        })
        if not result.get("ok"):
            print(f"[FAIL] 创建 {code}: {result.get('message')}")
            return 1
        created += 1
        print(f"[OK] 创建 {code} model={model} conf={confidence} -> id={result['entry']['id']}")
    print(f"完成：新建 {created} 条，已存在跳过 {skipped} 条。")
    queue_v4 = call(base, "GET", "/api/review-queue?model=v4&conf_min=0&conf_max=50&size=200")
    queue_v5 = call(base, "GET", "/api/review-queue?model=v5&conf_min=0&conf_max=50&size=200")
    print(f"v4 低分区队列 {queue_v4['total']} 条："
          f"{[i['案例编号'] for i in queue_v4['items']]}")
    print(f"v5 低分区队列 {queue_v5['total']} 条："
          f"{[i['案例编号'] for i in queue_v5['items']]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
