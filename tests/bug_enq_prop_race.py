"""入队修锚 · 红测争用轨（voteseal-bugfix-03）。

并发位：「入队回写互斥」。两路对打同一条 passed 提案，断言无锁双成不发生：
- 恰一成一败，败者 409；
- 败者只留争用痕（audit action=timelock.enqueue.contention），不留队列行、不改提案态；
- 正式队列行只增一颗且与提案同刻 queued。
争用说明独立成轨，不并入甲乙取舍段。

说明：fastapi TestClient 的 anyio portal 串行化请求，进程内难造真同刻；
确定性用例以预置锁占复现败者路径，真实双进程对打见 scripts/duel_enq_skip_prop.py。
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import db as dbmod

from conftest import (
    get_proposal,
    isolated_client,
    login,
    make_passed_proposal,
    queue_rows_for,
)


def _contention_traces(client, h, pid: int) -> list[dict]:
    rows = client.get("/api/audit?limit=500", headers=h).json()
    return [
        r
        for r in rows
        if r.get("action") == "timelock.enqueue.contention"
        and r.get("target") == f"proposal:{pid}"
    ]


def _hold_lock(pid: int, holder: str = "rival-session") -> None:
    with dbmod.connect() as conn:
        conn.execute(
            "INSERT INTO resource_locks(resource_key,holder,reason,created_at) VALUES(?,?,?,?)",
            (f"timelock-enqueue:{pid}", holder, "对手会话持锁", time.time()),
        )
        conn.commit()


def test_loser_gets_409_and_only_contention_trace(isolated_client):
    """预置对手持锁：本路入队必败，409 且只留一道争用痕，库内零队列、提案不动。"""
    client = isolated_client
    h = login(client)
    pid = make_passed_proposal(client, h, "RACE")
    _hold_lock(pid)

    r = client.post(
        "/api/timelock/enqueue",
        headers=h,
        json={"code": f"TL-RACE-{int(time.time()*1000)}", "proposal_id": pid},
    )
    assert r.status_code == 409, r.text

    # 失败者只记争用痕：无队列行、提案仍 passed
    assert queue_rows_for(client, h, pid) == []
    assert get_proposal(client, h, pid)["status"] == "passed"
    traces = _contention_traces(client, h, pid)
    assert len(traces) == 1, f"败者须只留一道争用痕，实测 {len(traces)}"
    assert traces[0]["actor"] == "admin"

    # 对手释放后，本路可正常入队，且队列与提案同刻 queued
    with dbmod.connect() as conn:
        conn.execute(
            "DELETE FROM resource_locks WHERE resource_key=?",
            (f"timelock-enqueue:{pid}",),
        )
        conn.commit()
    ok = client.post(
        "/api/timelock/enqueue",
        headers=h,
        json={"code": f"TL-RACE-OK-{int(time.time()*1000)}", "proposal_id": pid},
    )
    assert ok.status_code == 200, ok.text
    rows = queue_rows_for(client, h, pid)
    assert len(rows) == 1 and rows[0]["status"] == "queued"
    assert get_proposal(client, h, pid)["status"] == "queued"


def test_concurrent_enqueue_never_double_wins(isolated_client):
    """双线程对打：无论序列化顺序如何，绝不允许两路同成、双队列行。"""
    client = isolated_client
    h_admin = login(client, "admin", "admin123")
    h_delegate = login(client, "delegate", "delegate123")
    pid = make_passed_proposal(client, h_admin, "RACET")

    barrier = threading.Barrier(2)
    base = f"TL-RACET-{int(time.time() * 1000)}"
    outcomes: list[dict] = []

    def fire(headers: dict, suffix: str) -> None:
        barrier.wait()
        r = client.post(
            "/api/timelock/enqueue",
            headers=headers,
            json={"code": f"{base}-{suffix}", "proposal_id": pid, "note": "双会话对打"},
        )
        outcomes.append({"code": r.status_code})

    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(fire, h_admin, "A"), pool.submit(fire, h_delegate, "B")]
        for f in futs:
            f.result(timeout=15)

    codes = sorted(o["code"] for o in outcomes)
    assert codes == [200, 409], f"入队回写互斥：期望一成一败，实测 {outcomes}"
    rows = queue_rows_for(client, h_admin, pid)
    assert len(rows) == 1, f"互斥失效致队列双写：{rows}"
    assert get_proposal(client, h_admin, pid)["status"] == "queued"


def test_loser_leaves_no_orphan_and_repeat_rejected(isolated_client):
    """赢家落账后重复入队被状态闸/重复闸拒绝，不产生第二颗队列行。"""
    client = isolated_client
    h = login(client)
    pid = make_passed_proposal(client, h, "RACE2")

    first = client.post(
        "/api/timelock/enqueue",
        headers=h,
        json={"code": f"TL-R2-{int(time.time()*1000)}-1", "proposal_id": pid},
    )
    assert first.status_code == 200, first.text

    second = client.post(
        "/api/timelock/enqueue",
        headers=h,
        json={"code": f"TL-R2-{int(time.time()*1000)}-2", "proposal_id": pid},
    )
    assert second.status_code == 409, second.text

    assert len(queue_rows_for(client, h, pid)) == 1
    assert get_proposal(client, h, pid)["status"] == "queued"
