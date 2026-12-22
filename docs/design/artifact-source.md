# 产物出处（T-146）

用户打开一个文件，要知道它是哪段对话或哪个目标做出来的，并能点回去。目标这边，要看得到它做出过哪些文件。

## 记在哪

- 登记产物（`artifacts.create` / `artifacts.register`）时顺着会话往上找出处，写进 `artifacts.meta`：
  - 会话 `context.goal_id`（目标每一圈的内部会话、点子执行）或 `kind=task` 且 parent 是目标 → `meta.goal_id`。
  - 用户看得到的对话（main / side / feed / idea / goal 线程）→ `meta.source_session_id`。
  - 子 agent、内部会话往 parent 找，最多 6 层。
- 必须登记时记：目标每一圈的内部会话只留最近 20 个（`_prune`），到时再找就找不到了。
- 主动产出（`proactive_work`）自己写的 meta 本来就带 `goal_id`，照用。
- 旧数据没有 meta 的，读的时候现找一次（会话还在才找得到）。

## 端上

- `artifacts.list` / `artifacts.get` 带 `session_id` 和 `source`（见 `proto/CONTRACT.md`）。
- 预览页标题下一行：「来自目标「X」」「来自主聊天」「来自对话「X」」，点了进目标详情或那段对话。来源删了写「来源目标已删除」/「来源对话已删除」，不能点。
- 目标页「做出的文件」：`goals.get` 的 `artifacts`，新的在前，最多 30 个，没有就不显示。
- 目标进展消息：发出时把上一句进展之后这个目标新做出或改过的文件挂成文件卡（改过看 meta.edited_at，一圈圈推进同一份文件时用户能看到新的那版）（每个目标最多 3 张），由代码挂，不靠模型抄 token。

## 不做

- 已经被清掉的旧内部会话里做的文件找不回是哪个目标，显示「来源对话已删除」。
