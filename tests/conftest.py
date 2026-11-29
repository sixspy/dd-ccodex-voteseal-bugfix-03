"""入队消缺复现夹具（voteseal-bugfix-03 公共）。

三份红测分轨落盘，各自独立测试库，互不串数据：
- tests/bug_enq_prop_red.py   正式时锁在而提案未 queued（回滚口径）
- tests/bug_enq_prop_fake.py  孤行队列被当成已排队的假绿
- tests/bug_enq_prop_race.py  入队回写互斥双会话对打
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]

import db as dbmod  # noqa: E402
from app import app  # noqa: E402


@pytest.fixture()
def isolated_client(tmp_path, monkeypatch):
    """每文件/每用例独立库：冷启动建表种子，不碰正式 app.db。

    raise_server_exceptions=False：服务端异常以 500 响应返回，
    供回滚用例断言「不返假绿 200」并查验库内账。
    """
    db_file = tmp_path / "bugfix03.db"
    monkeypatch.setattr(dbmod, "DB_PATH", db_file)
    dbmod.init_db()
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def login(client, username="admin", password="admin123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def make_passed_proposal(client, h, tag: str) -> int:
    """造一条 passed 提案：走公开链路起草/公示，再以夹具旁路置 passed。

    新建快照 total_power=0 且无票，无法经 tally 自然达法定人数；
    置 passed 仅为构造入队前置态，属测试夹具落库，不改任何服务闸。
    """
    stamp = int(time.time() * 1000)
    snap = client.post(
        "/api/snapshots",
        headers=h,
        json={"code": f"SNAP-{tag}-{stamp}", "council_id": 1, "block_label": "b"},
    )
    assert snap.status_code == 200, snap.text
    sid = snap.json()["id"]
    fr = client.post(f"/api/snapshots/{sid}/freeze", headers=h)
    assert fr.status_code == 200, fr.text
    prop = client.post(
        "/api/proposals",
        headers=h,
        json={
            "code": f"PROP-{tag}-{stamp}",
            "council_id": 1,
            "title": f"入队消缺 {tag}",
            "body": "复现：有时锁行但提案仍 passed",
            "calldata_digest": f"cd-{tag}-{stamp}",
        },
    )
    assert prop.status_code == 200, prop.text
    pid = prop.json()["id"]
    pr = client.post(
        f"/api/proposals/{pid}/publish",
        headers=h,
        json={"snapshot_id": sid, "voting_secs": 60},
    )
    assert pr.status_code == 200, pr.text
    force_passed(client, h, pid)
    return pid


def get_proposal(client, h, pid: int) -> dict:
    r = client.get(f"/api/proposals/{pid}", headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def queue_rows_for(client, h, pid: int) -> list[dict]:
    r = client.get("/api/timelock", headers=h)
    assert r.status_code == 200, r.text
    return [row for row in r.json() if row["proposal_id"] == pid]


def force_passed(client, h, pid: int) -> None:
    """直接落库把提案拨回 passed，用于人工造孤行（绕过服务闸）。"""
    with dbmod.connect() as conn:
        conn.execute("UPDATE proposals SET status='passed' WHERE id=?", (pid,))
        conn.commit()
    assert get_proposal(client, h, pid)["status"] == "passed"


def seed_orphan_queue(client, h, pid: int, code: str) -> int:
    """造一颗孤行：时锁队列为 queued，提案仍停留 passed。"""
    prop = get_proposal(client, h, pid)
    with dbmod.connect() as conn:
        now = time.time()
        council = conn.execute("SELECT * FROM councils WHERE id=?", (prop["council_id"],)).fetchone()
        cur = conn.execute(
            "INSERT INTO timelock_queue(code,proposal_id,council_id,status,eta_at,queued_at,note) "
            "VALUES(?,?,?,?,?,?,?)",
            (code, pid, prop["council_id"], "queued", now + council["timelock_secs"], now, "孤行夹具"),
        )
        conn.commit()
        return cur.lastrowid
