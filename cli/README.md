# familiar

一句话装上、一句话删掉 Familiar。需要 Node 18 或更新，不装任何依赖。

```
npx @yoliyoli/familiar install              # 装上（服务器、Mac、Windows 一样）
npx @yoliyoli/familiar uninstall            # 删干净，只问一次（输入 yes）
npx @yoliyoli/familiar owner set-passphrase     # 设置或更换登录口令：在 Familiar 所在的电脑上运行（Familiar 要开着）
npx @yoliyoli/familiar owner reset-passphrase   # 忘了登录口令：在 Familiar 所在的电脑上设新口令（Familiar 要开着）
```

## 装上

| 选项 | 作用 |
|---|---|
| `--fresh` | 清场重装：程序和后台服务重来，数据和登录信息保留 |
| `--no-qr` | 不打印二维码，只打印加入链接 |
| `--relay-url <地址>` | 换一个远程连接服务（也可用环境变量 `PAM_RELAY_URL`） |

Linux 服务器：下载站点上的安装脚本，用随包带的 sha256 校验，对不上就不运行；连不上站点就用随包带的同一份。
Mac / Windows：取站点的安装包清单，校验 sha256 后安装。Windows 装好后在 Familiar 里选「在这台电脑上运行」。

## 删掉

默认全部删除，每一步幂等（再运行一次全是「没找到」），一步失败继续往下，最后给三栏汇总（已删除 / 没找到 / 无法删除需手动）和「怎么确认已清理干净」的命令；有无法删除的项时退出码非零。

| 选项 | 作用 |
|---|---|
| `--yes` | 不再问，直接删（没有终端时必须带） |
| `--keep-data` | 保留数据、冷备、登录信息和远程连接登记，其余照删 |
| `--dry-run` | 只列出会做什么，什么都不动 |
| `--json` | 机器可读的结果 |

清理内容由一份清单决定（`data/uninstall-manifest.json`，源头是 `core/src/pam/data/uninstall_manifest.json`），App 里的「卸载」和这里共用同一份。完整列表见 `docs/cli-install-uninstall.md`。

## 找回登录口令

```
npx @yoliyoli/familiar owner set-passphrase     # 设置或更换口令，所有设备退出（不问旧口令，不换发恢复码）
npx @yoliyoli/familiar owner reset-passphrase   # 设新口令，所有设备退出，打印新恢复码
npx @yoliyoli/familiar owner recovery-code      # 只换发恢复码
```

在运行 Familiar 的那台电脑上用（Mac、Windows 桌面版没有 `pam` 命令，也没有装进 PATH 的 `familiar`，所以一律写 `npx @yoliyoli/familiar …`）。它读正在运行的 Familiar 在数据目录里写的 `core.json`，把命令交给它执行，所以 Familiar 要开着，没开会提示先打开。数据目录按 `~/.pam`、`~/.pam-solo`、`~/.pam-own` 顺序找第一个有库的，也可以 `--data-dir <目录>` 指定；找不到就报错，不会新建空库。`--stdin` 从标准输入读新口令（至少 8 个字符），不带就在终端里隐藏输入、输两遍。

## 开发

```
node --test test/*.test.mjs          # 全部用临时目录、假 HOME、假命令和假服务，不碰真实系统
node scripts/sync-data.mjs           # 改了清单或 core/scripts/install_core.sh 之后同步随包数据
node scripts/sync-data.mjs --check   # 只检查是否一致
```

`install_core.sh` 的 sha256 写在 `data/install_core.sh.sha256`：站点上的安装脚本改了，这个包要重新同步并发布，旧版本会拒绝运行新脚本。
