"""Durable module records; a write transaction holds its snapshot through validation."""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_ROWS

# 内部领取联台账模块：不属于 README 中的 18 个业务模块，概览看板不展示。
INTERNAL_MODULES = {"review_claim"}
# 跨模块事务在 ContextVar 中使用的伪模块名。
MULTI_TX = "__multi_module_tx__"
UPSERT_SQL = (
    "INSERT INTO modules (name, records) VALUES (?, ?) "
    "ON CONFLICT(name) DO UPDATE SET records = excluded.records"
)


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def edit(self, module):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            records = self.read(db, module)
            token = self.active.set((db, module, records))
            try:
                yield
                db.execute(
                    UPSERT_SQL,
                    (module, json.dumps(records, ensure_ascii=False)),
                )
            finally:
                self.active.reset(token)

    @contextmanager
    def write_transaction(self, modules: list[str]):
        """一个 BEGIN IMMEDIATE 事务同时读写多个 JSON 模块。

        用于领取联这类必须跨模块保持一致的流程（领取联台账 + 预测结果 +
        复核记录 + 审计）。产出 ``(db, snapshots)``，``snapshots[name]``
        是该模块记录的可变列表；块正常退出时统一 upsert，异常时回滚。
        SQLite 的立即写锁让两个并发领取请求串行化，后到者能看到先到者
        已提交的领取联，从而保证同一预测只有一张有效领取联。
        """
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            snapshots = {name: self.read(db, name) for name in modules}
            token = self.active.set((db, MULTI_TX, snapshots))
            try:
                yield db, snapshots
                for name, records in snapshots.items():
                    db.execute(
                        UPSERT_SQL,
                        (name, json.dumps(records, ensure_ascii=False)),
                    )
            except BaseException:
                db.rollback()
                raise
            else:
                db.commit()
            finally:
                self.active.reset(token)

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active:
            db, current, payload = active
            if current == MULTI_TX:
                return payload[module]
            return payload if module == current else self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                if key in INTERNAL_MODULES:
                    continue
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
