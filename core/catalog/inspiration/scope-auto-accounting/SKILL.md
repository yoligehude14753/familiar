# 手机自动记账助手

从用户授权的 Android 手机或模拟器上读取当前通知，只把允许来源的付款通知解析成账目，去重后写进一个隔离的测试账本，并读回逐项核对。只读通知，不点开、不清除、不付款，也不写用户真实的记账 App。用户只给一句话时，先问清是哪台设备、哪些 App 的通知算账单、账本放在哪里、分类口径和币种。

## 确认设备和来源

技能装在工作区 `skills/phone_auto_accounting/`。先用 pam.exec 运行 `adb devices`，只有一台在线设备时才继续，多台时问用户用哪台，没有设备时停止并说明要用户连接手机或启动模拟器并开启 USB 调试。来源和分类规则写在规则文件里，每个来源列出允许的包名、可选的通知 tag 前缀、金额和商户的正则以及收支方向。规则以外的通知一律忽略，不猜。

## 读取通知并写入测试账本

建工作目录 `acct-run`，运行 `python3 -I skills/phone_auto_accounting/scripts/capture_notifications.py --out acct-run/capture.json`，它用 `adb shell dumpsys notification --noredact` 只读抓取当前通知。再运行 `python3 -I skills/phone_auto_accounting/scripts/record_ledger.py --capture acct-run/capture.json --rules <规则文件> --ledger acct-run/test-ledger.sqlite --readback acct-run/readback.json`。脚本按来源过滤，解析金额、商户和通知时间，按通知 key、时间、金额和商户算去重键，写入 SQLite 测试账本后按去重键读回并逐字段比对。金额或商户解析不出时放进 `needs_review`，不写账。

## 复核去重并交付

用同样参数再运行一次 record_ledger.py，把 `--readback` 换成 `acct-run/rerun-check.json`，确认第二次 `inserted` 为空、原账目都在 `duplicates_skipped` 里。用 pam.artifact_publish 登记 `acct-run/readback.json`（标题「测试账本读回」）和 `acct-run/rerun-check.json`（标题「重复写入检查」）。回复里逐条列出读回的时间、渠道、商户、金额、分类和来源通知 key，说明被忽略的通知和原因。只有 `status` 为 `verified` 且读回无差异时才说记账成功。

## Available connectors

只用 pam.exec 调本机 `adb` 和 Python 脚本，pam.artifact_publish 登记结果。不需要账号或令牌。测试账本是工作区里的独立 SQLite 文件。写入钱迹等真实记账 App 需要另做经过验证的适配器，本包不包含。上游 AutoAccounting（GPL-3.0）只作方法参考，本包没有复制其源码。

## Alternatives for better results

在真机上使用时，把规则里的测试包名 `com.android.shell` 去掉，只留微信、支付宝等真实 App 的包名，并先在手机上确认通知内容不被隐藏。MIUI 会把 `com.android.shell` 推的测试通知判为不重要并立刻移走，所以 `post_test_notifications.py` 的测试数据只适合模拟器，真机上只抓真实 App 的通知。通知会被系统合并或清除，长期记账需要常驻的通知监听服务，单次抓取只记录抓取时还在通知栏里的账单。
