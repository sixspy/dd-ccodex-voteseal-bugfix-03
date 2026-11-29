"""双会话对打：duel_enq_skip_prop（voteseal-bugfix-03）。

点名脚本，独立临时库，不碰正式 app.db。两个登录会话（admin / delegate）
对同一条 passed 提案同时发起 /api/timelock/enqueue，验证「入队回写互斥」：
- 恰一成一败（200 / 409），绝不无锁双成；
- 败者只留一道 timelock.enqueue.contention 争用痕；
- 正式 timelock_queue 只增一颗，且与提案同刻 queued，无孤行。

用法：python scripts/duel_enq_skip_prop.py
"""
from __future__ import annotations

import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "tests"))

import db as dbmod  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402
from conftest import get_proposal, login, make_passed_proposal, queue_rows_for  # noqa: E402


def main() -> int:
    tmp_db = Path(tempfile.mkdtemp(prefix="duel_enq_") ) / "duel.db"
    dbmod.DB_PATH = tmp_db
    dbmod.init_db()

    with TestClient(app, raise_server_exceptions=False) as client:
        h_admin = login(client, "admin", "admin123")
        h_delegate = login(client, "delegate", "delegate123")
        pid = make_passed_proposal(client, h_admin, "DUEL")

        barrier = threading.Barrier(2)
        base = f"TL-DUEL-{int(time.time() * 1000)}"
        outcomes: list[dict] = []

        def fire(headers: dict, suffix: str) -> None:
            # 两阶段对齐：先共同到达屏障，再各自发请求。
            # TestClient 的 anyio portal 会串行化实际请求，因此本脚本验证的是
            # 「无论裁决先后，绝不两路同成」的互斥不变量；真同刻锁裁决由
            # tests/bug_enq_prop_race.py 的预置锁占用例确定性覆盖。
            barrier.wait(timeout=15)
            r = client.post(
                "/api/timelock/enqueue",
                headers=headers,
                json={"code": f"{base}-{suffix}", "proposal_id": pid, "note": "duel"},
            )
            outcomes.append({"suffix": suffix, "status": r.status_code, "body": r.text})

        t1 = threading.Thread(target=fire, args=(h_admin, "A"))
        t2 = threading.Thread(target=fire, args=(h_delegate, "B"))
        t1.start()
        t2.start()
        t1.join(timeout=20)
        t2.join(timeout=20)
        assert not t1.is_alive() and not t2.is_alive(), "对打线程超时，疑似死锁"
        assert len(outcomes) == 2, f"应到两路结果，实到 {len(outcomes)}"

        codes = sorted(o["status"] for o in outcomes)
        rows = queue_rows_for(client, h_admin, pid)
        prop = get_proposal(client, h_admin, pid)
        traces = [
            a
            for a in client.get("/api/audit?limit=500", headers=h_admin).json()
            if a.get("action") == "timelock.enqueue.contention"
            and a.get("target") == f"proposal:{pid}"
        ]

        print("== duel_enq_skip_prop ==")
        for o in outcomes:
            print(f"  路 {o['suffix']}: HTTP {o['status']}")
        print(f"  队列行: {len(rows)}（期望 1）")
        print(f"  提案态: {prop['status']}（期望 queued）")
        print(f"  锁争用痕: {len(traces)}（真同刻抢锁时为 1；串行裁决下败者走状态闸，可为 0）")

        # TestClient 单 portal 串行化请求，败者 409 有两种合法来源：
        # 1) 锁争用（带 timelock.enqueue.contention 痕）；
        # 2) 赢家已把提案改 queued，败者被提案状态闸/重复队列闸拒绝。
        # 两种都满足互斥不变量：恰一成一败、队列一颗、账实相符、无孤行。
        mutex_ok = codes == [200, 409]
        ledger_ok = (
            len(rows) == 1
            and rows[0]["status"] == "queued"
            and prop["status"] == "queued"
        )
        ok = mutex_ok and ledger_ok and len(traces) <= 1
        print("结果:", "PASS — 双会话互斥成立，无孤行" if ok else "FAIL — 互斥/账实不符")
        return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
