# 常驻连接与保活：参照 Mika、nanoMuse（0.3.9.x，claude/fix-0398-conn-stable）

只参照做法，没有搬代码。

来源：
- Mika https://github.com/wangzan101/mika ，commit `7172c91311b2b9142bc395b0f2af4571f4c39c51`，Apache-2.0。看的是 `core/src/main/kotlin/com/wangzan101/mika/core/remote/RelayClient.kt`。
- nanoMuse（本机 `~/Documents/nanoMuse-src`，没有 git 记录）。看的是 `cloud/nanomuse_cloud/__main__.py`、`config/config.example.toml`、`tests/test_phone.py`。

## 两边怎么做

| 事情 | Mika | nanoMuse | PUSE 原来 |
|---|---|---|---|
| 心跳间隔 | OkHttp `pingInterval(25 s)` | 服务端 ping 25 s | 端 25 s、Core 20 s |
| 等回音多久 | 一个间隔（25 s） | 60 s | 端 3 s、Core 10 s |
| 断线退避 | 1 s × 2ⁿ，封顶 60 s，加抖动 | — | 先立即，再 0.5 → 15 s |
| 切网 | 立即重连、打断退避 | — | 同 |
| 先试哪条 | 上次成功的地址 | — | 每次先把名册探一遍 |
| 手机断线时服务端 | — | 任务等 `reconnect_grace_s = 30` 秒让它连回来 | 节点命令立即失败（phone.task 例外） |
| 进程被冻结 / 时间跳变 | 没处理 | 没处理 | 没处理 |

## 取了什么

- 等回音放宽：端上空闲 10 s、急探 5 s、慢链路到 15 s；Core 等一个间隔（20 s）。没有放到 Mika / nanoMuse 的 25–60 s：PUSE 有「回复卡住 2 s 就探」的要求，切网后几秒内要能发现。
- 断线后先连回刚才那条线路（Mika 的「先试上次成功的地址」），不成再照常选路。
- 手机没回音时服务端不马上放弃（nanoMuse 的宽限思路）：Core 把连接记成睡眠、留着，醒了接着用。

## 没取 / 删了什么

- Mika 的 60 s 退避封顶和抖动：PUSE 的 0.5 → 15 s 更快，单用户不需要抖动。
- nanoMuse 的 60 s 等回音：太久，半开连接占着节点通道。
- 两边都没有的三样是 PUSE 自己加的：端上识别「刚被系统挂起过」（计时的一拍晚到）、Core 的睡眠连接、界面「等了多久」在回前台时重新起算。
- 删掉：Core 用 aiohttp 自带 `heartbeat` 的做法（等回音固定是间隔的一半，只会关连接）；三端各自维护的「断开了多久」计时（Android 的横幅 / 形象 / 常驻通知、web 的连接条 / 形象各一份），改成客户端一份 `downSince`。
