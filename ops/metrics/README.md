# ops/metrics

只读 git 历史与 `~/.pam/logs/release.log`，输出 markdown 表格；缺的数据标「缺」，不估算。判定规则写在各脚本开头注释里，改规则只改脚本。

- `release_metrics.py`：返工比例（版本级 + 提交级，列出被判返工的版本及「返工自」）、功能从开始到上线天数（按分支合并）、发版耗时与每天发版次数（含最慢几次、失败重试）。
- `themes.py`：按关键词归主题，列出每个主题触及的发版版本与提交主题（`--detail`），用于「返工复盘」。
- `out/`：2026-11-19 在 `gitee/…` 历史（RELEASED 64 次，11-09～11-17）上跑出的结果快照。

```
python3 ops/metrics/release_metrics.py --out ops/metrics/out/release_metrics.md
python3 ops/metrics/themes.py --top 15 --detail --out ops/metrics/out/themes.md
```
注意：主题与功能周期的「作者时间」会被 rebase/cherry-pick 改写；跨发布分支 cherry-pick 的重复提交按 subject 去重。
