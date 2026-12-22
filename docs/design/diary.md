# 日记（diary）

## 它干什么
Familiar 每天写一篇第一人称的短日记，记今天和用户一起做了什么。标题和正文都是给用户直接读的；它不进 Familiar 的上下文，后面要用的材料本来就在聊天记录和记忆里，所以不另存「后台那层」，也不加字段。

## 组成单元
- 提示词：`prompts/steps/diary_write.md`、`diary_write_en.md`（登记 `diary.write` / `diary.write_en`，可在 `<data_dir>/design/` 覆盖）。原来写死在 `agent_diary` 包的 `SYSTEM_PROMPT` 里，独立运行的包仍用那份，Core 用登记的这份。
- 参数：`policies/diary.toml`。`[text]` 标题上限、正文范围和句数（渲染进提示词，不写死在文字里），以及程序兜底收短的上限 `*_cut_chars`；`[text.en]` 是英文实例的一套；`[input] session_kinds` 日记读哪几类会话。
- 代码：`core/src/pam/mem/diary.py`（`PamDiaryGenerator` 换掉包里的三处：`system_prompt`、`user_prompt`、`settle`），`diary/src/agent_diary/`（存储、取消息、遮密钥、解析输出）。

## 规则
- 输入只取他本人说话的会话（默认主聊天和旁聊）里没有标 `hidden` 的 user / assistant 消息。定时任务、目标推进、子 agent、工作流的会话里 role=user 的是程序给的任务说明，主聊天里也有程序插的隐藏消息（后台结果交回、压缩摘要），都不算他说的话。改前这些全进了材料：线上某一天定时任务会话里的任务说明约 10 万字，他本人在主聊天和旁聊里说的合起来不到 8 千字，而材料只留最后 2.4 万字。
- 语言跟实例（`locale.effective`），不跟「对话的主要语言」；中英两版提示词意思一致，变量相同（`tests/test_user_layers.py` 锁住）。
- 长度：提示词告诉模型范围；写库前标题去内部记号，标题和正文超过 `*_cut_chars` 的在句子、分句、词的边界收短（`user_text.fit`），不截成半个词。兜底上限比告诉模型的宽一些，因为模型数不准字数。
- 列表卡片上的一句：`diaries.list` / `diaries.get` / `diaries.generate` 每篇带 `summary`，取正文开头放得下的整句（`summary_chars`，默认 40 字，英文 120 字符；0 = 不给）。出口现算、不入库，旧日记也有；没有这个字段时（旧 Core）由界面自己取开头一句。`/v1/diaries` 照 Today 的形状，不带。

## 怎么改
改 `policies/diary.toml` 的覆盖文件或提示词覆盖，下一篇就生效；已经写好的日记不重写。
