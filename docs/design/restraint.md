# restraint：对话内克制与承诺账本

依据 `内部规格/specs/personal-ai-muse/companion/design.md` §5、§5.1、§6 #11，提示词照 `prompts.md` P9、P15。

## 它干什么
- 克制块 `blocks/shared/restraint.md`（P15）拼在主聊天、旁聊的「追问」之后、「格式」之前。P15 里和现有块重复的条目没有再写，以现有块为准：不客套收尾、最多一个顺手的下一步（reply.brevity / follow_ups）；跟着他的语气和长短、难过时先说一句人话（reply.style）；回了表情不再用文字重复（reactions.guide）。
- 答应的事（F-01，「写死的规则」清理）：回复里的承诺不再由程序认。以前是按 `promise.patterns` 的词表找承诺句、本轮没建任务就补一步隐藏指令（`blocks/turn_directives/promise_check.md`），已有任务和句子字面重合三成（`covered_overlap`）算兑现；词表没认出的说法落空，认错的多跑一步、多出一个气泡。现在这件事只写在系统提示里，由模型自己把握：`blocks/user_chat/who_you_are.md`「答应的事要有工具兜底，没有就别答应」、`recurring_work.md`「不要只是答应记着」和「回答的同一轮里建一个跟进任务，再告诉他一句」。回合结束不再补步，也不再记 `<data_dir>/promises.jsonl`。
- 带时间的承诺另有一道模型判断的兜底：回合后的承诺扫描（`steps/commitment_scan`，见 proactive.md）会把「明早提醒你」这类记下来并建成看得见的提醒任务。没说时间的「我会跟着」不在它的范围里。

## 以前的日志
`<data_dir>/promises.jsonl` 是旧版本每次检测到承诺写的一行（时间、原句、是否兑现、处理方式），现在不再有新行；文件留着，遗忘、重置、导出照旧管它。

## 组成单元
| id | kind | 文件 |
|---|---|---|
| restraint.main_chat | prompt_block | prompts/blocks/shared/restraint.md |
| restraint.policy | policy | prompts/policies/restraint.toml |

## 夜间复盘（design §5.1）
- promises.jsonl 不再有新行之后，下面几条读到的都是空，不产生信号；读取留着是因为旧文件里最近 24 小时内的行还要照常算完。
- alignment 的 observe 读过去 `promise.review.lookback_h`（24）小时的 promises.jsonl：按处理方式计数，没兑现的（`kept=false`）带原句（最多 `max_quotes` 条）写进给 reflect 的信号。reflect 自己判断要不要开修复线索（提示里本来就有"答应的没做到"）。
- 处理方式在 `rupture_handlings`（默认只有 `none`）里的，在相处总结里写一句事实（原来还给关系阶段算一次裂痕并降级，11-12 起不再算阶段）。`corrected` 当面改口过，不写。
- 相处总结（ALIGNMENT_SYNTHESIS.md）末尾由代码写一节「答应的事 / Promises」，只一句事实：过去 24 小时有 N 次说了会提醒或跟进但没设上，附原句。不评价、不罚自己；没有就不写这节。只在复盘落盘（persisted）那晚重写，no_change 的晚上总结文件不动。
- 遗忘（forget.py）删掉的 promises.jsonl 行，下一晚就不再统计。

## 参数（`policies/restraint.toml [promise.review]`）
| 键 | 默认 | 含义 |
|---|---|---|
| lookback_h | 24 | observe 回看多少小时 |
| max_quotes | 3 | 给 reflect、写进总结的原句最多几条 |
| quote_chars | 120 | 每条原句最多几个字 |
| rupture_handlings | ["none"] | 哪些处理方式算裂痕信号并写进总结那句事实 |
