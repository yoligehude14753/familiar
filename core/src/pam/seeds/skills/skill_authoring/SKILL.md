# 写 skill 和连接器

## 先找现成的

- 先用 `skill_search` 和 `connector_search` 找最接近的，用 `file` 的 `read` 读它的全文。能改进现有的就改进，不要再加一个差不多的。

- 一条命令就能讲清的东西写进连接器文档，不单独做 skill。

- 记的是做法，不是这次的流水账，也不是用户的个人信息。个人信息写进记忆。

## 写一个 skill

- 在 `skills/<name>/` 下放两个文件。`name` 用小写字母、数字和下划线，和目录名一致。

- `skill.yaml` 写 `name`、`title`、`description`（一句话，说清结果和什么时候用）、`category`、`include_in_prompt`。想让它每次对话都出现在列表里就设 true。

- `skill.yaml` 还要写给用户看的 `ui_title_zh`、`ui_title_en`（几个字的名字）和 `ui_summary_zh`、`ui_summary_en`（第一人称一句话，说我会怎么帮）。技能页只显示这四项，中英两份都写，不用内部名、工具名和路径。

- `SKILL.md` 不要 frontmatter。一个 `#` 标题，然后按做法分成几个小节、各起一个说清做法的名字，必须有 `## Available connectors`，最后一节是 `## Alternatives for better results`。

- 每条写成一个短横线开头的条目，用第二人称，以动作开头，一到三句。条目之间空一行。不用分号、破折号、弯引号、表格，也不写"标签加冒号再接内容"式的条目。命令放进反引号或代码块，里面的符号照原样写。

- `description` 不超过 160 字，`SKILL.md` 不超过 40000 字节。不写密钥、口令和用户的个人信息。

## 改一个现有的 skill

- 列表和搜索结果里标"自带"的是系统带的，只读，升级时整份替换。要改它的做法，新建 `skills/<新名字>/`，`skill.yaml` 加 `amends: {skill: <原名>, reviewed_revision: <原 SKILL.md 的 sha256>}`，`SKILL.md` 只写要改的部分。

- 标"学到的"是后台审计写的。用户让你改，就直接改，改过以后它归用户，审计不再覆盖。

- 工具名照调用时的写法放在反引号里，带 action 的写成 `goal` 的 `create` 这样。脚本写全路径。没验证过的命令不要写，或者标明没测过。

## 写一个连接器

- 在 `connectors/<id>/` 下放 `connector.yaml`、`CONNECTOR.md` 和 `bin/` 里的命令行脚本。脚本输出 JSON，第一个命令是不读内容的 `status`。

- `connector.yaml` 写 `id`、`title`、`description`、`aliases`、`include_in_prompt`、`require_auth`，再用 `read_commands` 列出只读的子命令。没列的子命令每次都要用户在审批卡上确认。

- exec 里读不到凭据，自己写的连接器用 `pam-connector <id> <子命令>` 调，由 Core 代为运行。Core 只跑用户在设置里检查过的那份程序，改了脚本要请用户到设置里再检查一次。

- `CONNECTOR.md` 依次写：能连到什么和命令在哪，`## Connect`（状态检查），`## Credentials`，每个验证过的操作一节，`## Recover from errors`，`## Limits`，最后 `## Related skills`。

- 脚本读配置前先看环境变量 `PAM_CONNECTORS_DISCONNECTED`（逗号分隔的连接器 id），含自己的 id 就输出 `{"status": "disconnected"}` 并退出：那是用户在设置里断开了它。

- 凭据只放数据目录的 `connectors.toml`，脚本从环境变量 `PAM_CONNECTORS_CONFIG` 找到它。不要把密钥、密码、令牌写进文档、脚本、命令参数或日志，也不要让用户把密码贴进聊天。

- 先做只读的操作。会对外产生影响的操作（发信、下单、改别人的数据）不为测试去跑。

## 验证

- 用 `exec` 的 `run` 跑一个无害的读操作或本地文件试一遍，再说它能用。Python 脚本先跑 `python3 -m py_compile`。

- 在 skill 的 `## Available connectors` 和连接器的 `## Related skills` 里互相链接。

## Available connectors

- 用 `connector_search` 找别的连接器，用 `skill_search` 找相关 skill。

- 如果这里没有合适的，先找有没有维护中的 API，再照上面的步骤自己做一个连接器。

## Alternatives for better results

- 一次性的事直接做完，用户说会反复做时再存成 skill。

- 后台每天的 skill 审计会根据运行记录修订或退役它学到的 skill，用户自己写的不会被改。
