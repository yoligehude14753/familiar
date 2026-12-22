# Core 已知既有问题

## 1. `test_phone_pay.py` 61 条「红灯」——已查明 59 条是测试污染，不是产品缺陷
- 现象（12-12 之前）：`pytest core/tests/test_phone_pay.py -q -n 0` → 61 failed / 94 passed
- 真因：`query_cache` 的会话级去重把**上一例的派单摘要**当成这一例的派单结果返回
  （同一进程里多个用例复用 `session_id="ses_b"` 与同一句 goal），于是 `run_id` 是旧的、
  `RUNS` 里查不到 → `StopIteration` / `'NoneType' has no attribute 'phase'`。
- 修法：`core/tests/conftest.py` 加 autouse 隔离夹具（`843f96aa`），前后各复位
  `query_cache / budget / session_state / phone_use.RUNS,CENTERS,CONSENTS / phone_card /
  phone_pay / llm_proxy / vision_route / venue`，并把 `phone_use._APP` 置空。
- 结果：`-k "phone or nav or budget or cron or goal"` **218 failed → 12 failed**，且这 12 条
  在单文件串行 / 单条单跑下同样失败（真红灯，见下）。

## 2. 真红灯（12 条，与批量混跑无关）
| 文件 | 条数 | 线索 |
| --- | --- | --- |
| `test_phone_knowledge.py` | 5 | 单文件即失败 |
| `test_phone_pay.py` | 2 | ①同一动作出两张卡且请求身份未变（`apr_… != apr_…`）；②`run_token` 换键后判失效 |
| `test_phone_center.py` | 2 | 单文件即失败 |
| `test_phone_routing.py` / `test_phone_vision.py` / `test_phone_consent_loop.py` | 各 1 | 单文件即失败 |

## 3. 产品侧已知缺口（未修）
1. `proactivity.card_accept` 允许模型自我确认（`consent.py` 的「不能自我确认」在这条路漏）
2. `attempt_runner`（评测侧）只点 `approvals` 与 `proactive_exits`，产品的
   `presentations.kind=option` 没有点击通道
3. 第三模型判官缺失（生图 API 无 chat 模型）
