# 一个数据目录一个 Core

决定：一个数据目录只允许一个 Core 进程（第二轮定稿 R6；决定表 D33/C7「一个数据目录几个 Core：只允许一个」）。

## 为什么

Core 启动时要收拾上次进程留下的半截事：正在回的回合补「已取消」、点子和主动产出记失败、工作流记停止、待批卡记过期、在途子任务续跑、定时运行记中断。
以前任何 `pam` 子命令（`pam pair`、`pam owner`、`pam doctor`、`pam chat` …）都会自己开一份 App 并跑这一套；再起一个 `pam serve` / `pam daemon` 也是先跑完恢复、绑端口失败才退。
结果是在运行中的 Core 旁边敲一条命令，就把它正在回的那一轮判成取消、在聊天里插一条「刚才被打断了」。

## 规则

1. **数据目录锁**：`<data_dir>/core.lock` 上的排他文件锁（Linux / macOS `flock`，Windows `msvcrt.locking`），进程退出由系统释放，被强杀也不会留死锁。
   持有者写在 `<data_dir>/core.json`（0600）：`pid`、`role`（`serve` / `daemon` / `cli`）、`cmd`、`port`、`token`、`stopping`。实现 `core/src/pam/runtime/core_lock.py`。
2. **起服务的先拿锁**：`pam serve`、`pam daemon` 拿到锁才打开 App、才跑启动恢复。拿不到就在 stderr 说「已经有一个 Core 在跑（pid …）」、退出码 3，不打开数据库、不写配置。
   两者因此互斥。持有者标了 `stopping`（正在关停）或是一条命令行时，起服务的最多等 20 秒再判。
3. **Core 在跑时，命令行交给它做**：其余子命令发现锁被 `serve` 持有，就把命令行原样经本机回环交给它（`POST /v1/local/cli`），在 Core 进程里用同一份命令实现执行，输出逐行流回终端，退出码照传。
   命令行自己不开 App、不跑恢复；命令发的事件落在 Core 的事件总线上，Core 里的观察者（状态、钩子、主动、提议识别）都收得到。
   要口令的（`owner set-passphrase` / `set-claim`）在终端这一侧读好再带过去。Core 正在启动、端口还没开时最多等 30 秒。
4. **持有者是 `pam daemon`**：它没有回环入口，命令行说清楚后退出（退出码 3）。
5. **Core 没在跑**：命令行自己拿锁、开 App，但不跑启动恢复（`App.open(recover=False)`），留给 Core 下次启动时做。只读的 `pam events` 打开后马上放锁，不挡 Core 起来。
6. 命令在 Core 里执行时：`pam chat` 遇到这个会话正在回复就说「正在回复，等它回完再发」；`pam tasks run` 遇到已经在跑就不再起一份；`pam tasks delete` 先停稳正在跑的运行再删（同 `tasks.run` / `tasks.delete` RPC）。

`pam host-id`、`pam setup` 不开 App，不受影响（`pam setup` 仍走登录 + WebSocket）。

## 本机回环通道

`POST /v1/local/cli`，body `{argv: [..], secret?: str}`，头 `X-Pam-Local: <core.json 里的 token>`。
只收回环直连：带 `Origin`、`Forwarded`、`X-Forwarded-For`、`X-Pam-Via`、`CF-Connecting-IP` 的，或落在公网入口端口上的，一律 403。token 每次 `pam serve` 起来时新生成，只有同一系统用户读得到 `core.json`。
回 NDJSON：若干 `{"out": "<stdout 片段>"}`，最后 `{"exit": <码>, "error"?: "<给 stderr 的话>"}`。终端断开时取消这条命令；它已经起的回合照常跑完。

## 三类用户

只有云端 key、用朋友算力、自己有服务器的用户都一样：锁和回环只看本机数据目录，与模型来源无关。
服务器上用 `pam pair` 加设备、用 `pam owner` 改口令时不再打断正在进行的对话；Mac / Windows 本机核由 App 起 `pam serve`，重启时旧进程标了 `stopping`，新进程等它退完再接手。
