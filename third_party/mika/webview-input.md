# Mika → PUSE：副屏上的点按通道与看不到的输入框（0.3.9.3，12306 车站选择页）

来源：https://github.com/wangzan101/mika ，`main@c8178d21`，Apache-2.0（Copyright 2026 wangzan101；本目录 `LICENSE`、`NOTICE` 原样保留）。

## 为什么搬

12306 的车站选择页是 App 里的内嵌网页（支付宝 mPaaS 容器 + UC 内核），节点树只有一个网页容器。Puse 截图模式坐标点得对、系统也记下了注入，页面却不动；搜索框没拿到焦点，`ACTION_SET_TEXT` 也够不着节点树里没有的框。
Puse 在副屏上只用一对注入（按下、抬起同一毫秒，指针类型未知）点按；Mika 先用无障碍手势指定副屏、按住真实时长，注入是兜底，网页框经剪贴板粘贴或逐键输入。

## 当前实现与撤下的能力

副屏点按仍沿用 Mika 的通道顺序：无障碍手势指定屏 → 真实时长注入 → 一对注入。

本轮撤下无节点文本输入：删除 `ShellClip` / `ShellClipboard`、`AgentScreen.typeText` 及 ShellService 的逐键和剪贴板实现。上述来源保留作归属记录，不再是当前能力。
AIDL 事务号 39 保留为空实现，返回 0（未发送），不得复用编号。

`MikaScreen` 的 Type/Clear 直接向可编辑节点写入文字，需要时再发 Enter，不读回比对。
