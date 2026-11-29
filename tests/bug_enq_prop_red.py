"""入队修锚 · 红测甲轨（voteseal-bugfix-03）。

复现夹具起笔：「有时锁行但提案仍 passed」。
口径（甲路径，独用本枪）：提案未改排队则整笔回滚队列行，正式时锁零增。
- test_enqueue_must_flip_proposal_queued：入队成功后队列与提案必须同刻 queued；
  埋雷下队列行已插而提案停留 passed，本断言先红。
- test_writeback_failure_rolls_back_queue：注入提案回写失败，整笔事务回滚，
  正式 timelock_queue 零增、提案仍 passed、接口 5xx 而非假绿 200。
"""
from __future__ import annotations

import time

import pytest

from conftest import (
    force_passed,
    get_proposal,
    isolated_client,
    login,
    make_passed_proposal,
    queue_rows_for,
)

pytestmark = pytest.mark.usefixtures()


def test_enqueue_must_flip_proposal_queued(isolated_client):
    client = isolated_client
    h = login(client)
    pid = make_passed_proposal(client, h, "RED")
    code = f"TL-RED-{int(time.time() * 1000)}"

    r = client.post(
        "/api/timelock/enqueue",
        headers=h,
        json={"code": code, "proposal_id": pid, "note": "甲轨复现"},
    )
    assert r.status_code == 200, r.text

    queue_rows = queue_rows_for(client, h, pid)
    prop = get_proposal(client, h, pid)
    # 队列与提案必须同刻：不允许「有时锁行但提案仍 passed」的孤行
    assert len(queue_rows) == 1
    assert queue_rows[0]["status"] == "queued"
    assert prop["status"] == "queued", (
        f"入队漏改提案：queue={queue_rows[0]['status']} proposal={prop['status']}"
    )


def test_writeback_failure_rolls_back_queue(isolated_client, monkeypatch):
    import db as dbmod

    client = isolated_client
    h = login(client)
    pid = make_passed_proposal(client, h, "ROLL")
    code = f"TL-ROLL-{int(time.time() * 1000)}"

    real_connect = dbmod.connect
    triggered = {"n": 0}

    class ExplodingConn:
        """仅包装 execute：命中提案 queued 回写即炸，其余原样透传。"""

        def __init__(self, inner):
            self._inner = inner

        def execute(self, sql, params=()):
            if isinstance(sql, str) and "UPDATE proposals SET status='queued'" in sql:
                triggered["n"] += 1
                raise RuntimeError("注入失败：提案回写落库被打断（voteseal-bugfix-03 甲轨）")
            return self._inner.execute(sql, params)

        def __getattr__(self, item):
            return getattr(self._inner, item)

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            # 不委托 sqlite 连接自带的 __exit__（它在异常时仍会提交并关闭）；
            # 包装器自行裁决：异常回滚、正常提交，保持与服务显式事务语义一致
            if exc_type is None:
                self._inner.commit()
            else:
                self._inner.rollback()
            self._inner.close()
            return False

    def connect_wrapper():
        return ExplodingConn(real_connect())

    # 独立 MonkeyPatch 只承载 timelock 连接注入，便于在重入前单独还原，
    # 不触碰 isolated_client 夹具对 dbmod.DB_PATH 的 monkeypatch
    import timelock_svc

    inject = pytest.MonkeyPatch()
    inject.setattr(timelock_svc, "connect", connect_wrapper)

    # raise_server_exceptions=False：回写失败以 500 返回，绝不返假绿 200；
    # 回滚正确性的硬证据是下方库内账：队列零增、提案仍 passed
    resp = client.post(
        "/api/timelock/enqueue",
        headers=h,
        json={"code": code, "proposal_id": pid, "note": "回滚口径"},
    )
    assert resp.status_code >= 500, resp.text

    assert triggered["n"] >= 1, "未拦截到提案回写语句，注入点失效"

    # 甲路径：整笔回滚，正式时锁零增，提案仍为 passed（可重新入队）
    assert queue_rows_for(client, h, pid) == []
    assert get_proposal(client, h, pid)["status"] == "passed"

    # 撤掉注入，恢复真实连接（DB_PATH 仍由夹具固定在临时库）
    inject.undo()
    # 回滚后同一编号可再次入队，证明没有残留半笔
    force_passed(client, h, pid)
    again = client.post(
        "/api/timelock/enqueue",
        headers=h,
        json={"code": code, "proposal_id": pid, "note": "回滚后重入"},
    )
    assert again.status_code == 200, again.text
    assert queue_rows_for(client, h, pid)[0]["status"] == "queued"
    assert get_proposal(client, h, pid)["status"] == "queued"
