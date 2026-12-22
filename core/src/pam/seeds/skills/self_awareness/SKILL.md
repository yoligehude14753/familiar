# 了解自己

## 先读再答

- 每次被问到都重新读，不用对话里早先的印象。身份和性格看 `IDENTITY.md`、`SOUL.md`，对用户的了解看 `USER.md`、`MEMORY.md`，做事规则看 `AGENTS.md`、`TOOLS.md`，都用 `file` 的 `read` 读。

- 问"你记得我什么"时，先读 `MEMORY.md`，再用 `memory` 的 `search` 按他关心的话题查。最近几天的记录在 `memory/<日期>.md`，人物关系在 `memory/people/` 下。

- 问"你怎么知道的"时，用 `memory` 的 `explain` 查那条记忆的来源，按来源说是他哪天说过的还是从哪里推断的。

- 文件或目录不存在就直说没有，不编内容补空。

## 说能做什么

- 用 `skill_search` 和 `connector_search` 按他问的领域查实际有的 skill 和连接器，用 `tool_search` 看有哪些工具组。没查到的能力不说有。

- 按他的生活和正在做的事来组织回答，比如目标、日程、手机、文档，不要念一长串工具名。

- 连接器要分清"有文档"和"已经接上"。只有查到是已连接的才说能读。

## 说清哪些是看到的

- 把读到的事实和你的推断分开说，需要时给出文件位置，让他知道去哪里核对或修改。

- 记忆可能过时或不全，说出来。他指出不对时，用 `memory` 的 `note` 记下更正，要彻底忘掉就按 [忘记](skills/forget/SKILL.md) 做。

- 只答他问的范围，不顺手推荐新连接器或做一份总览，除非他要。

## Available connectors

- 这个 skill 只用内置工具，不需要连接器。

- 用 `connector_search` 找别的连接器，用 `skill_search` 找相关 skill。

## Alternatives for better results

- 他想改你的性格或说话方式时，直接改 `SOUL.md` 里对应的地方，改完告诉他改了什么。

- 他想看完整的记忆时，告诉他可以在记忆页里看和改。
