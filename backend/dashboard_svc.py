"""总览。"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from auth import current_user
from db import PRODUCT_META, connect

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


@router.get("")
def dashboard(user=Depends(current_user)):
    with connect() as conn:
        def c(sql: str) -> int:
            return conn.execute(sql).fetchone()[0]

        by_status = {
            r["status"]: r["c"]
            for r in conn.execute(
                "SELECT status, COUNT(*) c FROM proposals GROUP BY status"
            ).fetchall()
        }
        queue_ready = c("SELECT COUNT(*) FROM timelock_queue WHERE status='ready'")
        # voteseal-bugfix-03：孤行队列（提案未排队）不得计入已排队假绿，单列孤行
        queue_queued = c(
            "SELECT COUNT(*) FROM timelock_queue q "
            "JOIN proposals p ON p.id=q.proposal_id "
            "WHERE q.status='queued' AND p.status='queued'"
        )
        queue_orphan = c(
            "SELECT COUNT(*) FROM timelock_queue q "
            "JOIN proposals p ON p.id=q.proposal_id "
            "WHERE q.status IN ('queued','ready') AND p.status!='queued'"
        )
        frozen_snaps = c("SELECT COUNT(*) FROM power_snapshots WHERE status='frozen'")
        active_delegates = c("SELECT COUNT(*) FROM delegates WHERE status='active'")
        return {
            "product": PRODUCT_META["name"],
            "domain": PRODUCT_META["domain"],
            "sub": PRODUCT_META["sub"],
            "skeleton": PRODUCT_META["skeleton"],
            "councils": c("SELECT COUNT(*) FROM councils"),
            "active_delegates": active_delegates,
            "frozen_snapshots": frozen_snaps,
            "proposals_by_status": by_status,
            "timelock_queued": queue_queued,
            "timelock_orphan": queue_orphan,
            "timelock_ready": queue_ready,
            "receipts": c("SELECT COUNT(*) FROM execution_receipts"),
            "vetoes": c("SELECT COUNT(*) FROM veto_records"),
            "open_locks": c("SELECT COUNT(*) FROM resource_locks"),
        }
