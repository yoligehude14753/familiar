# 磁盘快满

依据：D35 §2.4（三条线、文案）、D30 G-D30-13（备份写一半留下的 `.part`）、决定-第三轮第 400 行（先停后台的大写入，聊天照常；设置里显示占用；当成卡在用户身上的事推一次）。代码：`core/src/pam/base/disk.py`，数值在 `policies/storage.toml`。

## 量哪块盘

量的是 Familiar 数据目录（`~/.pam`，或 `--data-dir`）所在的盘。以前只看根分区：数据目录挂在单独的盘上时，盘满了也看不出来。浏览器窗口、exec 的护栏（`procs.disk_low`）现在两块都看，哪块低于偏紧线都拦。

## 线

各档的线一律用 `diskspace` 的三档（`policies/diskspace.toml`，docs/design/storage.md），`disk.py` 不另设阈值。D35 的快满线 5 GB、保底线 2 GB 就是服务器那套的 critical / readonly；用户电脑那套是 10 / 3 / 1 GB。

| 档 | 服务器 / 用户电脑 | 这里做的 |
|---|---|---|
| 偏紧线 | `[system] min_disk_gb`，20 GB | 不开新浏览器窗口、不起新 exec（`procs.disk_low`，原有） |
| low | 20 / 10 GB | 停后台的大批写入：收图回 507 `disk_full`，历史回读和 AI 工具会话的节奏回 `yield`（等 `yield_s` 再来）。聊天、记忆照常写 |
| critical | 5 / 3 GB | 在主对话里说一句并按「卡在你身上」推一次；设置页「存储」标红 |
| readonly | 2 / 1 GB | 上传写之前要「大小 + 这条线 ≤ 剩余」（`diskspace.ensure`），不够就不写，说清缺多少 |

导出、自动备份、恢复写之前按 `data_controls.ensure_space` 估算峰值占用再加余量判断，不够回 `disk_full`。

推送只推一次：记在 kv `disk.full_notified`，剩余回到 critical 线以上 `rearm_gb`（1 GB，`policies/storage.toml`）才解除，之后再低才再推。文案照 D35：标题「Familiar 那台机器空间快满了」，正文「只剩 {Y}。满了以后消息和记忆会存不下，点开看看哪些占地方。」

测试机器默认 `PAM_MIN_DISK_GB=0`、`PAM_DISK_TIERS=0`：各档都是 0，护栏全关。

## 自动备份

导入、重置前要先自动备份。空间不够备份就不导入、不重置（`disk_full`），导入包留在原处，用户删掉不要的备份或文件再试。不自动删旧备份：D35 说先删最旧的自动备份，D30 说要问用户，两边冲突，这里按「不删、问用户」做，见下面「没定的」。

写到一半出错（含盘满）不留 `.part`；以前断掉留下的 `bak_*.part` 在下一次备份时清掉。

## 收进来的图

`data_dir/raw/<图片源>/` 合计超过 `raw_images.cap_gb`（2 GB）时，从最旧的、已经读过的图删起（观察的 entities 里有 `image_type` 或 `image_skip`）；没读的不删。最多每 5 分钟在收图时查一次。删了以后记忆页「看原图」回 404「原图不在了」。

## 设置页

设置 › 数据最上面一行「存储」：「Familiar 占用 {X}，这台机器还剩 {Y}」，下面一行分项（聊天和记忆、文件和附件、收进来的图片和原始数据、自动备份、导出）。到了 critical 或 readonly 一档时标红。数据来自 `data.storage`（`{used, free, level, parts[{key, bytes}]}`）。

## 三类用户

- 只有云端 key：Core 跑在自己电脑或服务器上，量的就是那台。
- 用朋友的算力：只影响模型调用，Core 和数据仍在自己这边，规则一样。
- 自己的服务器：同上；数据目录挂在单独的盘上时量的是那块。

## 没定的

- 原图上限 2 GB、解除余量 1 GB 是自定的，没有依据。
- 备份不够时先删最旧的自动备份（D35）还是问用户（D30）：现在按问用户。
