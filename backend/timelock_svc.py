"""时锁队列。"""
from __future__ import annotations

import sqlite3
import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import current_user, require_roles
from db import audit, connect, row_to_dict, rows_to_list
from locks import release, try_acquire
from policies import assert_proposal_status, assert_queue_status

router = APIRouter(prefix="/api/timelock", tags=["timelock"])


class QueueIn(BaseModel):
    code: str
    proposal_id: int
    note: str = ""


def _with_alignment(conn, row: sqlite3.Row) -> dict:
    """队列行附提案态与账实对照：aligned=False 即孤行（有队列、提案未排队）。"""
    data = row_to_dict(row)
    prop = conn.execute(
        "SELECT status FROM proposals WHERE id=?", (row["proposal_id"],)
    ).fetchone()
    prop_status = prop["status"] if prop else None
    data["proposal_status"] = prop_status
    # 对照表：队列在 queued/ready 时提案必须已 queued；终态三者各自对齐
    if row["status"] in ("queued", "ready"):
        aligned = prop_status == "queued"
    elif row["status"] == "executed":
        aligned = prop_status == "executed"
    elif row["status"] == "vetoed":
        aligned = prop_status == "vetoed"
    else:  # cancelled
        aligned = prop_status in ("cancelled", "queued")
    data["aligned"] = aligned
    return data


@router.get("")
def list_queue(user=Depends(current_user)):
    with connect() as conn:
        rows = conn.execute("SELECT * FROM timelock_queue ORDER BY id DESC").fetchall()
        return [_with_alignment(conn, r) for r in rows]


@router.get("/{queue_id}")
def get_queue(queue_id: int, user=Depends(current_user)):
    with connect() as conn:
        row = conn.execute("SELECT * FROM timelock_queue WHERE id=?", (queue_id,)).fetchone()
        if not row:
            raise HTTPException(404, "时锁条目不存在")
        return _with_alignment(conn, row)


@router.post("/enqueue")
def enqueue(body: QueueIn, user=Depends(require_roles("admin", "delegate"))):
    key = f"timelock-enqueue:{body.proposal_id}"
    with connect() as conn:
        if not try_acquire(conn, key, user["username"], "enqueue"):
            # 入队回写互斥：败者只记一道争用痕，不写队列、不改提案
            audit(
                conn,
                user["username"],
                "timelock.enqueue.contention",
                f"proposal:{body.proposal_id}",
                f"code={body.code}",
            )
            conn.commit()
            raise HTTPException(409, "入队争用中")
        try:
            prop = conn.execute("SELECT * FROM proposals WHERE id=?", (body.proposal_id,)).fetchone()
            assert_proposal_status(prop, "passed")
            if conn.execute(
                "SELECT 1 FROM timelock_queue WHERE proposal_id=? AND status IN ('queued','ready')",
                (body.proposal_id,),
            ).fetchone():
                raise HTTPException(409, "提案已在时锁队列")
            if conn.execute("SELECT 1 FROM timelock_queue WHERE code=?", (body.code,)).fetchone():
                raise HTTPException(409, "时锁编号已存在")
            council = conn.execute(
                "SELECT * FROM councils WHERE id=?", (prop["council_id"],)
            ).fetchone()
            now = time.time()
            eta = now + council["timelock_secs"]
            cur = conn.execute(
                "INSERT INTO timelock_queue(code,proposal_id,council_id,status,eta_at,queued_at,note) "
                "VALUES(?,?,?,?,?,?,?)",
                (body.code, body.proposal_id, prop["council_id"], "queued", eta, now, body.note),
            )
            qid = cur.lastrowid
            # voteseal-bugfix-03 甲路径：队列插入与提案改态同事务双写联查。
            # 回写缺失或未命中即抛错，由 except 整笔回滚，正式时锁零增。
            upd = conn.execute(
                "UPDATE proposals SET status='queued' WHERE id=? AND status='passed'",
                (body.proposal_id,),
            )
            if upd.rowcount != 1:
                raise RuntimeError("提案排队回写未命中，整笔回滚")
            check = conn.execute(
                "SELECT status FROM proposals WHERE id=?", (body.proposal_id,)
            ).fetchone()
            if check is None or check["status"] != "queued":
                raise RuntimeError("提案排队回写账实不符，整笔回滚")
            audit(conn, user["username"], "timelock.enqueue", body.code, f"eta={eta}")
            conn.commit()
        except Exception:
            # 甲路径：提案未改排队则整笔回滚队列行，不留孤行
            conn.rollback()
            raise
        finally:
            release(conn, key, user["username"])
            conn.commit()
        return get_queue(qid, user)


@router.post("/{queue_id}/mark-ready")
def mark_ready(queue_id: int, user=Depends(require_roles("admin", "delegate"))):
    with connect() as conn:
        row = conn.execute("SELECT * FROM timelock_queue WHERE id=?", (queue_id,)).fetchone()
        assert_queue_status(row, "queued")
        if time.time() < row["eta_at"]:
            raise HTTPException(409, "时锁未到期")
        conn.execute("UPDATE timelock_queue SET status='ready' WHERE id=?", (queue_id,))
        audit(conn, user["username"], "timelock.ready", row["code"], "到期可执行")
        conn.commit()
        return get_queue(queue_id, user)


@router.post("/{queue_id}/cancel")
def cancel_queue(queue_id: int, user=Depends(require_roles("admin", "guardian"))):
    with connect() as conn:
        row = conn.execute("SELECT * FROM timelock_queue WHERE id=?", (queue_id,)).fetchone()
        assert_queue_status(row, "queued", "ready")
        conn.execute("UPDATE timelock_queue SET status='cancelled' WHERE id=?", (queue_id,))
        conn.execute(
            "UPDATE proposals SET status='cancelled' WHERE id=? AND status='queued'",
            (row["proposal_id"],),
        )
        audit(conn, user["username"], "timelock.cancel", row["code"], "取消时锁")
        conn.commit()
        return get_queue(queue_id, user)
