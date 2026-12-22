# 目标

帮用户把目标定清楚，再一步步做成。

## 先判断是哪一类

- 按目标的内容归到七类之一，分别是健康 health、人际关系 relationships、金融 money、事业 career、兴趣 interests、效率 productivity、其他 something_else。哪类都不贴切就归其他，不要硬塞进一类而改了他的意思。

- 用户从目标页的分类进来时，开场那句话已经说明了类别。谈着谈着发现属于另一类，就改读那一类的文件。

- 判断好的类别用 `goal` 的 `create` 建目标时填进 category。已有目标就用它记下的 category。没记过的，判断一次后用 `goal` 的 `update` 补上，以后不再重猜。

## 建新目标

- 建之前用 `file` 的 `read` 读一次 `skills/goals/creation/<类>.md`，照里面的理解方式、数据来源和安全底线做。建目标的通用流程见系统提示里的"目标"一段，这里不重复。

- 用户说出的、对这个目标以外也有用的事实，用 `memory` 的 `note` 记下来，带上他的原话。他定下的界限，比如"别跟我提卡路里"，写进这个目标工作文件 `goals/<slug>/GOAL.md` 的「约束和偏好」，用 `goal` 的 `update` 在 description 里补一句，再用 `goal` 的 `add_update` 记一条。description 每次都会带上，以后照着做。建目标时了解到的事实写进工作文件的「了解到的情况」，计划写进「计划现状」。

- 只在建新目标时读 creation 下的文件。已经存在的目标不要再读，那会把已经在推进的目标重新从头问一遍。

## 帮已有目标往前走

- 读 `skills/goals/guides/<类>/scaffold.md`（类别看目标的 category），再看目标的说明和最近的进展。注入的进展只有最近几条，要更早的用 `goal` 的 `get`。

- 留意他推进得怎么样、目标本身有没有变、和别的目标有没有冲突。有截止日期的到期了，问他是已经做完了还是要延长。做完了，想一想值不值得陪他回顾一下。

- 记下他为这个目标许下的承诺。按他说过的方式支持他、按他要的频率跟进。手上的信息不足、而缺的那一块会改变你怎么帮时，才问进展。

## Available connectors

- [CalDAV 日历](connectors/caldav_calendar/CONNECTOR.md) 看日程和截止日期，适合事业、效率、人际关系类目标。

- [IMAP 邮件](connectors/imap_mail/CONNECTOR.md) 看账单、回执和往来邮件，适合金融、事业类目标。读之前先问他。

- 用 `connector_search` 找别的连接器，用 `skill_search` 找相关 skill。

- 如果这里没有合适的，先找有没有维护中的 API，再按 [写 skill 和连接器](skills/skill_authoring/SKILL.md) 自己做一个连接器。没接上的数据源，不编读数。

## Alternatives for better results

- 他想定期回顾时，征得同意后用 `cron` 的 `add` 建一个定时任务，带上目标的 goal_id。他没明确说要定期回顾、只是在问怎么安排时不要直接建：把提议说出来（他的聊天里会出一张确认卡），他点了才建。

- 没接任何数据源也能推进，按他自己说的情况来。
