"""入队修锚 · 红测乙轨（voteseal-bugfix-03）。

失败断言：提案页/时锁页/总览把孤行队列（有队列行、提案仍 passed）当成已排队假绿。
三红分服务救绿，本文件只认「漏改提案证据」，不计票、不涉执行漏改时锁。
"""
from __future__ import annotations

import time

from conftest import (
    get_proposal,
    isolated_client,
    login,
    make_passed_proposal,
    seed_orphan_queue,
)


def test_timelock_list_flags_orphan_not_green(isolated_client):
    """时锁队列页：孤行必须显式标出账实不符，不能只亮 queued 绿/黄标签。"""
    client = isolated_client
    h = login(client)
    pid = make_passed_proposal(client, h, "FAKEQ")
    qid = seed_orphan_queue(client, h, pid, f"TL-ORPH-Q-{int(time.time() * 1000)}")

    rows = client.get("/api/timelock", headers=h).json()
    target = next(r for r in rows if r["id"] == qid)
    assert target["status"] == "queued"
    # 后端必须给出队列↔提案对账字段；缺字段即假绿
    assert "proposal_status" in target, "时锁行未回带提案态，前端无法识别孤行"
    assert "aligned" in target, "时锁行缺账实对照标记 aligned"
    assert target["proposal_status"] == "passed"
    assert target["aligned"] is False, "孤行被标记为账实相符（假绿）"


def test_proposal_payload_does_not_fake_queued(isolated_client):
    """提案页：提案仍 passed 时不得因存在队列行而显示已排队齐套。"""
    client = isolated_client
    h = login(client)
    pid = make_passed_proposal(client, h, "FAKEP")
    seed_orphan_queue(client, h, pid, f"TL-ORPH-P-{int(time.time() * 1000)}")

    detail = get_proposal(client, h, pid)
    assert detail["status"] == "passed", "提案真实态被悄悄改成 queued"
    # 提案载荷需带时锁对照，供页面揭示孤行而非假绿
    assert "timelock" in detail, "提案详情缺时锁对照字段"
    assert detail["timelock"] is not None
    assert detail["timelock"]["queue_status"] == "queued"
    assert detail["timelock"]["aligned"] is False, "提案页把孤行当成已排队齐套"


def test_dashboard_excludes_orphan_from_queued_count(isolated_client):
    """总览页：时锁排队计数只数账实相符行，孤行单列，不得并入假绿计数。"""
    client = isolated_client
    h = login(client)
    pid = make_passed_proposal(client, h, "FAKED")
    seed_orphan_queue(client, h, pid, f"TL-ORPH-D-{int(time.time() * 1000)}")

    d = client.get("/api/dashboard", headers=h).json()
    # 孤行一颗：排队计数不得计入，另以 orphan 计数揭示
    assert "timelock_orphan" in d, "总览缺孤行计数字段"
    assert d["timelock_orphan"] >= 1
    aligned_queued = client.get(
        "/api/timelock", headers=h
    ).json()
    green = [r for r in aligned_queued if r.get("aligned")]
    assert d["timelock_queued"] == len([r for r in green if r["status"] == "queued"]), (
        "总览把孤行并入时锁排队假绿计数"
    )
