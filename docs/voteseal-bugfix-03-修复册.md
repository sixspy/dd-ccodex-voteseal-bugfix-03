# 修复册 · voteseal-bugfix-03

- 标签：入队漏改提案埋雷案
- 领域：其它垂类行业 · web3 区块链 链上治理
- 范围：仅消「入队漏改提案」。不计票、不涉执行漏改时锁、不动登录口。
- 状态：三红齐套 → 分服务救绿 → 全量 16 测通过

## 一、埋雷复现（入队消缺复现夹具起笔）

复现起笔现象：**有时锁行但提案仍 passed**。

`backend/timelock_svc.py` 的 `enqueue` 在插入 `timelock_queue`（status=queued）后，
跳过了 `UPDATE proposals SET status='queued'`（原代码该处被注释埋雷）。
后果链：

1. 时锁队列多一行 queued，提案停留 passed，队列成孤行；
2. 执行入口 `execute_svc` 按提案态闸 `assert_proposal_status(prop, "queued")` 拒绝，孤行不可执行；
3. 总览 `dashboard_svc.timelock_queued` 把孤行计入排队，前端假绿。

同案假绿点：`backend/dashboard_svc.py` 原计数不联提案表，孤行照样算已排队。

## 二、正确性口径（本修独用，偏航拒写）

本修采用 **甲路径**，乙路径不采用，两边不混用：

- **甲路径（本修）**：提案未改排队则整笔回滚队列行，正式时锁零增。
  队列插入与提案改态在同一事务双写联查，回写未命中或账实不符即 `rollback`，不留孤行。
- **乙路径（不采用）**：队列先进影子区、正式提案态零改待原子回写。本修不引入任何影子区/影子态。

拒收折中残片：不允许「队列已正式、提案稍后补写」这类半笔；动画/前端闪点不算交付，
回写必须落库（跨表账实拒写正式零增）。

## 三、队列与提案态对照表（交班主据）

| 队列行 status | 提案 status | aligned | 含义 |
| --- | --- | --- | --- |
| queued / ready | queued | true | 账实相符 |
| queued / ready | 非 queued（如 passed/draft） | false | 孤行，红色揭示 |
| executed | executed | true | 终态对齐 |
| vetoed | vetoed | true | 终态对齐 |
| cancelled | cancelled / queued | true | 取消对齐 |

后端在时锁列表/详情（`timelock_svc._with_alignment`）与提案列表/详情
（`proposals_svc`）均回带 `proposal_status` 与 `aligned`；总览新增 `timelock_orphan`，
`timelock_queued` 只数账实相符行。验收只看漏改提案证据，不看闪点。

## 四、入队回写互斥（争用说明，独立成段，不并入甲乙取舍）

并发位定为「入队回写互斥」，锁键 `timelock-enqueue:{proposal_id}`。

- `locks.try_acquire` 改 `INSERT OR IGNORE` 后回读裁决，杜绝两路并发 INSERT 同键时
  后者撞 UNIQUE 抛 500 造成的无锁双成窗口。
- 抢锁失败者：返回 409，**只记一道争用痕** `audit action=timelock.enqueue.contention`，
  不插队列行、不改提案态、不留孤行。
- 赢家在 finally 释放锁；异常回滚后锁同样释放。

争用痕与甲/乙路径取舍无关，故单列，禁止并入第三节口径段。

## 五、三红分轨与分服务救绿

三份红测分轨落盘，禁止并成单文件，测试器〈入队修锚〉先见红：

| 红测文件 | 失败断言（红） | 救绿服务 |
| --- | --- | --- |
| `tests/bug_enq_prop_red.py` | 正式时锁行在而提案正式未 queued；回写失败须整笔回滚、正式零增 | timelock_svc（同事务双写联查+回滚） |
| `tests/bug_enq_prop_fake.py` | 提案页/时锁页/总览把孤行当已排队假绿 | proposals_svc、timelock_svc、dashboard_svc + 前端两页一总览 |
| `tests/bug_enq_prop_race.py` | 两路「入队回写互斥」无锁双成；败者须只留争用痕 | locks_svc（locks.py）、audit 留痕 |

假灯跨服务安置，三红分服务救绿，禁止无测直线改。

## 六、改动清单

后端：

- `backend/timelock_svc.py`：enqueue 同事务双写联查，缺回写/账实不符即回滚；
  列表详情附 `proposal_status`/`aligned`；争用 409 留痕。
- `backend/locks.py`：`try_acquire` 抗并发 INSERT 竞态（INSERT OR IGNORE + 回读）。
- `backend/proposals_svc.py`：列表/详情附时锁对照 `timelock.aligned`，孤行不假绿。
- `backend/dashboard_svc.py`：排队计数联提案表只数账实相符行，新增 `timelock_orphan`。

前端：

- `frontend/js/views/timelock_view.js`：增提案态列与账实列，孤行红标。
- `frontend/js/views/proposals_view.js`：列表状态列与详情面板揭示孤行。
- `frontend/js/views/dashboard_view.js`：增「时锁孤行」卡。

测试与脚本：

- `tests/conftest.py`：入队消缺复现夹具（独立临时库，不碰正式 app.db）。
- `tests/bug_enq_prop_red.py`、`tests/bug_enq_prop_fake.py`、`tests/bug_enq_prop_race.py`。
- `scripts/duel_enq_skip_prop.py`：双会话对打，点名脚本，断言一成一败、队列一颗、账实相符。
- `pytest.ini`：`python_files` 纳入 `bug_*.py`。

## 七、交班对照（队列号 × 提案态）

- 正常入队：队列行 status=queued 且提案 status=queued，aligned=true，同刻落库。
- 回写失败：接口 500，队列行零增，提案仍 passed原态（passed），锁释放，同编号可重入。
- 抢锁失败：接口 409，队列零增，提案不动，仅一道 `timelock.enqueue.contention` 痕。
- 孤行（历史脏数据/人工造数）：aligned=false，总览计入 `timelock_orphan` 而非 `timelock_queued`。

## 八、边界（禁止越界）

- 本修只谈入队漏改提案；交班不得出现计票跳法定、执行漏改时锁字样。
- 不粘「就绪跳到期修」句，不混双官方/双影/降旧话术。
- 登录口冻结，本修未改 `auth.py`。
