# 手机里的通讯录和日历

## 先看设备

- 用 `device` 的 `list` 看有哪些配对的设备、哪台在线，要细节时用 `describe`。不确定用哪台时，用他最常用的那台，并说一声。

- 设备离线或没给权限时，直说读不到，告诉他打开手机上的 App 或在设备页里打开对应的数据源。

## 每次都读新的

- 找人用 `contacts` 的 `search`，要某个人的完整信息再用 `get`。看安排用 `calendar` 的 `search`，`source` 填 `android`，日期范围写清起止。

- 问到联系人和日程时每次都重新读，不凭记忆回答。读到的是这台手机上的版本，可能不是最新的，也可能不全，结果不全时说出来。

- 叫法相近的人有几个时列出来让他选，不替他挑一个就去打电话或发消息。

## 只用要用的

- 通讯录和日历是私密数据。只给出这次要用的字段，不推断别人的敏感信息，不把内容搬进不相关的地方。

- 要建、改、删联系人或日程时，先把改成什么样给他看，他确认后再用 `contacts` 或 `calendar` 对应的 action 去做，做完读一次核对。

- 他说"删掉"却没说删哪一份时，先问清是手机上的原件还是这里存的副本。

## Available connectors

- [CalDAV 日历](connectors/caldav_calendar/CONNECTOR.md) 是手机以外的另一份日历，安排可能在那边。

- 用 `connector_search` 找别的连接器，用 `skill_search` 找相关 skill。

## Alternatives for better results

- 手机日历里没有时，查一下 CalDAV 日历，两边可能各有一部分。

- 约人见面要找时间时，改用 [约时间](skills/scheduling/SKILL.md)。
