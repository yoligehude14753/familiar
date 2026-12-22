# 约时间

## 先问清约束

- 弄清是什么事、和谁、多长、线上还是线下、在哪、有没有截止日期。他已经说过的偏好直接用，比如不约早上。

- 今天的日期、星期和时区用 `exec` 的 `run` 跑 `date` 核对，不凭印象算。和别的时区的人约时，两边的时间都写出来。

## 找空

- 用 `calendar` 的 `search` 看他那段时间的安排，CalDAV 和手机日历都看，`source` 分别填 `caldav` 和 `android`。日历没接上就请他直接说哪些时间有空。

- 给两三个候选时间，留出路上和准备的时间，避开冲突和他说过不行的时段。

- 别人的空闲你看不到时，把候选时间发给对方让对方挑，不替对方假设有空。

## 发邀请或问对方

- 要给别人发消息或邀请时，先把内容和收件人给他看，他同意后用 `message` 的 `send` 发，这一步要审批。

- 对方回了以后，按回复确定时间。对方提了新的时间，先查他有没有空，再问他定不定。

## 建或改事件

- 定好后用 `calendar` 的 `create` 建事件，写清标题、时间、时区、地点或链接、参加的人。改用 `update`，取消用 `delete`，改和删之前都先确认。

- 建好或改好后用 `calendar` 的 `search` 读一次核对。要提前提醒的，用 `calendar` 的 `reminders_set` 设。

- 要在某个时间去跟进对方有没有回，征得他同意后用 `cron` 的 `add` 建一个定时任务，告诉他几点会运行。

## Available connectors

- [CalDAV 日历](connectors/caldav_calendar/CONNECTOR.md) 读写他的日历。

- 用 `connector_search` 找别的连接器，用 `skill_search` 找相关 skill。

- 如果这里没有合适的，先找有没有维护中的 API，再按 [写 skill 和连接器](skills/skill_authoring/SKILL.md) 自己做一个连接器。

## Alternatives for better results

- 只是给自己记一件事、不涉及别人时，直接建事件或提醒，不用走候选时间。

- 约医生、餐馆这类要在对方系统里预约的，告诉他要去对方的网站或电话办，你能帮他准备要说的话。
