# ops/monitor：daheng 上的健康检查与告警汇总

线上装在 daheng 的 `~/.pam/monitor/scripts/`，由 systemd --user 的 `familiar-health-check.timer`（5 分钟）、`familiar-alert-notify.timer`（1 小时）驱动。11-15 之前这两份脚本只存在于 daheng 上，这里是进仓库的正本。

| 文件 | 作用 |
|---|---|
| `health-check.sh` | 服务单元 / Core 本地健康 / 公网入口 / Tailscale / 磁盘 / TTS；磁盘告警与入口/服务告警拆开、磁盘降频（同级别 6 小时一条）；可选接 `ops/cn_path_check.sh` |
| `alert-notify.sh` | 汇总上次以来的新告警：入口/服务完整列出（可选 `ALERT_PUSH_CMD` 推送），磁盘只一行摘要 |
| `test_monitor_scripts.sh` | 自测（临时目录，不碰线上） |

日志：`alerts.log`（入口/服务）、`alerts-disk.log`（磁盘，新增）、`health-YYYYMMDD.log`（每轮明细，磁盘使用率仍每轮一行）。降频状态在 `~/.pam/monitor/state/`。

## 部署到 daheng（需要有人执行；本仓库的提交不会自己部署）

```bash
H=ai@192.168.199.118
# 1. 先备份线上现有两份
ssh $H 'cd ~/.pam/monitor/scripts && cp -p health-check.sh health-check.sh.bak-$(date +%Y%m%d) && cp -p alert-notify.sh alert-notify.sh.bak-$(date +%Y%m%d)'
# 2. 原子替换（先传临时名再 mv，timer 正好触发时不会读到半个文件）
scp ops/monitor/health-check.sh $H:.pam/monitor/scripts/health-check.sh.new
scp ops/monitor/alert-notify.sh $H:.pam/monitor/scripts/alert-notify.sh.new
ssh $H 'cd ~/.pam/monitor/scripts && chmod +x *.new && mv health-check.sh.new health-check.sh && mv alert-notify.sh.new alert-notify.sh'
# 3. 验证：手动跑一次，看退出码与新日志
ssh $H 'systemctl --user start familiar-health-check.service; systemctl --user show familiar-health-check.service -p Result -p ExecMainStatus; tail -5 ~/.pam/monitor/logs/health-$(date +%Y%m%d).log'
```

不需要改 unit 文件、不需要重启任何服务。要接 `cn_path_check.sh`（familiar-cn1 重启次数阈值）见 `health-check.sh` 头部「如何接」。
