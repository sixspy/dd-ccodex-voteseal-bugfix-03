"""资源争用锁。"""
from __future__ import annotations

import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import current_user
from db import audit, connect, row_to_dict, rows_to_list

router = APIRouter(prefix="/api/locks", tags=["locks"])


class LockBody(BaseModel):
    resource_key: str
    reason: str = ""


def try_acquire(conn, resource_key: str, holder: str, reason: str = "") -> bool:
    """入队回写互斥锁（voteseal-bugfix-03）。

    并发两路同时 INSERT 同一 resource_key 时，UNIQUE 约束会让后到者抛
    IntegrityError；此处 INSERT OR IGNORE 后回读裁决，保证无锁双成不发生。
    败者不在此函数留痕，由调用方只记一道争用痕（失败者只记争用痕）。
    """
    existing = conn.execute(
        "SELECT * FROM resource_locks WHERE resource_key=?", (resource_key,)
    ).fetchone()
    if existing and existing["holder"] != holder:
        return False
    if existing:
        return True
    cur = conn.execute(
        "INSERT OR IGNORE INTO resource_locks(resource_key,holder,reason,created_at) "
        "VALUES(?,?,?,?)",
        (resource_key, holder, reason, time.time()),
    )
    if cur.rowcount == 0:
        # 并发对撞：另一路已抢先插入，本路判负
        return False
    return True


def release(conn, resource_key: str, holder: str | None = None) -> None:
    if holder:
        conn.execute(
            "DELETE FROM resource_locks WHERE resource_key=? AND holder=?",
            (resource_key, holder),
        )
    else:
        conn.execute("DELETE FROM resource_locks WHERE resource_key=?", (resource_key,))


@router.get("")
def list_locks(user=Depends(current_user)):
    with connect() as conn:
        return rows_to_list(conn.execute("SELECT * FROM resource_locks ORDER BY id DESC").fetchall())


@router.post("/acquire")
def acquire_lock(body: LockBody, user=Depends(current_user)):
    with connect() as conn:
        ok = try_acquire(conn, body.resource_key, user["username"], body.reason)
        if not ok:
            row = conn.execute(
                "SELECT * FROM resource_locks WHERE resource_key=?", (body.resource_key,)
            ).fetchone()
            raise HTTPException(409, f"资源已被占用：{row['holder']}")
        audit(conn, user["username"], "lock.acquire", body.resource_key, body.reason)
        conn.commit()
        return {"ok": True, "resource_key": body.resource_key}


@router.post("/release")
def release_lock(body: LockBody, user=Depends(current_user)):
    with connect() as conn:
        release(conn, body.resource_key, user["username"])
        audit(conn, user["username"], "lock.release", body.resource_key, body.reason)
        conn.commit()
        return {"ok": True}
