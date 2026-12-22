# 失败怎么处理：哪些必须报出来，哪些可以降级

起因：STR-01（回复没存进库，上层却当成存好了，接着执行工具）和同一轮复核查出的几处，都是同一个写法——`try` 里写库或写文件，`except` 接住异常后返回 `None` / `0` / 空，调用方把「函数返回了」当成「写成功了」。这份文档定规则，`ops/ci/ratchet_write_swallow.py` 守住新代码不再这么写。

## 三档

每个写操作先判断它属于哪一档，再决定失败时怎么办。

| 档 | 判断标准 | 例子 | 失败时 |
|---|---|---|---|
| 必须成功 | 后面的动作依赖它已经落盘；或者用户以为它做了 | 保存助手回复、作废排队消息、遗忘 / 按设备删除后的清理、计数清零 | 往上抛，中止当前动作，在边界处告诉用户 |
| 尽量成功 | 没写上功能照常，但会少一份记录或少一层保护 | 手机任务记账、冻结期队列写文件、主动推送回写 | 可以继续，但要留痕：日志 + 计数，必要时提醒一次 |
| 可以丢 | 只是辅助信息，读的时候会自己补 | 审计流水、调试日志、读取时会再规范化的数据 | 打日志即可 |

拿不准就按「必须成功」处理。

## 唯一可以当成「没事可做」的失败

模块没装、只用部分模块的测试里，表可能还没建。这种情况用 `pam.store.db.missing_table(e)` 判断，只接 `sqlite3.OperationalError`，返回空结果：

```python
try:
    with app.db.write() as c:
        ...
except sqlite3.OperationalError as e:
    if not missing_table(e):
        raise
    return 0
```

不要用 `except Exception` 加注释「表还没建」：它会把磁盘满、只读、锁超时一起吞掉。

## 在哪里接住

底层不吞存储错误，只在下面这些出口接住并转换。它们都已经存在：

| 出口 | 转成什么 | 位置 |
|---|---|---|
| RPC 处理函数 | `RpcError(code, message)`，HTTP 是 `{"error":{"code","message"}}` | `pam.base.rpc_base`、`proto/CONTRACT.md` |
| 回合收尾 | `status=error`、`error_kind="storage"`、`turn.storage_*` 文案 | `turn_stream.wait_inner`、`base/locale.py` |
| 后台任务 | `failed` + `reason_code` | `jobs/registry.py`、`jobs/vocab.py` |
| 调度拍 | `restarts` 计数和最近一次 `error`，`/v1/health` 可见 | 调度器 |

在这些出口之外接住异常，只允许两种情况：上面说的「表还没建」，或者这一处明确属于尽量成功 / 可以丢档。

## 豁免写法

属于尽量成功 / 可以丢档、确实要吞的，在 `except` 那一行或上一行写：

```python
except OSError:  # best-effort: 审计流水写不进去不影响功能
```

`best-effort:` 后面必须写原因。棘轮只认这个标记，评审时看原因是否成立。

## 棘轮

`ops/ci/ratchet_write_swallow.py` 按语法树数「try 里有写、except 接宽类型、except 里没有 raise、没有 best-effort 标记」的地方，按文件和 `ops/ci/swallow_baseline.json` 比：

- 某个文件变多就失败，并列出这个文件的每一处。
- 修掉以后跑 `--update` 收紧基线；变多时 `--update` 拒绝。
- `--list` 看全部现存的地方。

它只看语法，所以抓不到两类：调用方不检查返回值（STR-01 的第三层），以及写操作藏在被调函数里的。这两类靠评审和针对性测试。

## 已修

| 位置 | 原来 | 现在 |
|---|---|---|
| `store/events.py` `_insert` | 带消息一起提交的终态遇到存储错误返回 `None`，流被静默关掉，上层继续执行工具（STR-01） | 带 `save_message` 时一律往上抛，走回合的存储错误收尾 |
| `turn/turn_queue.py` `drop_pending` | 任何异常都返回 0，删会话时排队消息可能没作废 | 只有表不存在返回 0，其余往上抛 |
| `mem/work_graph.py` `sweep` | 任何异常都返回 0，遗忘后的清理失败看起来像「删了 0 件」 | 同上 |
| `mem/people_graph.py` `recount` | 任何异常都直接返回，删数据后计数仍按旧数据显示 | 同上 |

测试在 `core/tests/test_error_discipline.py`。

## 已知缺口

- `turn_queue.unclaim_steers`：插入消息并入失败后要退回排队，退回也失败时只打日志。这里不能抛，因为调用方正在把原来的错往上抛，再抛会盖掉原因。连续两次写失败才会出现，已标 `best-effort`。要彻底解决需要在回合收尾时重试退回，留到下一批。
- `runtime/freeze.py` `queue_chat`：冻结期消息没写进文件时回执仍是 `queued: True`，Core 被杀会丢。应改成回执说明会丢或直接拒收，见 BAK-03。
- `phone/phone_tasks.py` 的 `record` / `update`：记账失败时凭证可能留在库里。
- `store/db.py` 清盘失败返回 `False`，调用方有没有告诉用户还没查。
- 删会话的 `cascade.halt` / `sessions.delete` 现在会因为 `drop_pending` 抛错而中止。RPC 层会把它转成错误返回，但用户看到的文案还是通用错误，没有专门的「数据写不进去」提示。
