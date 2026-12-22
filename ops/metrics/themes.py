#!/usr/bin/env python3
"""被反复改的主题：按关键词把提交归到主题，列出每个主题触及的发版版本、每次的提交主题。

干什么：给「返工复盘」找 Top 主题；复用 release_metrics 的解析，只读 git 与 release.log。
怎么跑：python3 ops/metrics/themes.py [--repo .] [--release-log ~/.pam/logs/release.log] [--top 10] [--out f.md] [--detail]
主题定义在下面 THEMES（名称 → 正则，匹配提交 subject，不分大小写）；加主题只改这里。
排序：触及的发版次数（同一主题在越多个不同版本里被改，越「反复」）。
"""
import argparse
import re
from collections import defaultdict
from pathlib import Path

import release_metrics as rm

THEMES = {
    "付款确认/支付审批": r"付款|支付|pay(?!load)|payment|订单|下单|扣款|12306|携程|美团",
    "主动提醒/主动卡": r"主动|proactive|提醒|remind|推送卡|主动卡",
    "共享额度/算力兑换": r"共享算力|算力|额度|兑换|redeem|compute.?share|口令",
    "手机授权/权限": r"授权|权限|无障碍|通知使用权|悬浮窗|白名单|permission|accessibility|notification.?listener|无线调试",
    "配对/登录确认": r"配对|pair|join|登录申请|确认码|claim|接入码|login",
    "审批卡/审批流": r"审批|approval|approve|批准|拒绝",
    "版本号/升级/OTA": r"版本号|OTA|升级|selfupdate|自更新|update.?check|display.?version|versionName|versionCode",
    "连接/中继/重连": r"中继|relay|重连|reconnect|隧道|tunnel|断线|心跳|heartbeat|health",
    "输入法/输入框": r"输入法|IME|键盘|输入框|输入卡顿|composition",
    "聊天流式/停止/截断": r"流式|stream|停止|cancel|截断|steer|打断|插话|\[\[",
    "记忆/整理": r"记忆|memory|consolidate|整理",
    "灵感库": r"灵感|inspiration",
    "卡片按钮文案": r"卡片|按钮|选项卡|card|options",
    "返回手势/导航": r"返回手势|返回键|back.?gesture|BackHandler|侧滑",
    "发版/构建/闸门": r"发版|release|构建|gate|闸门|build|ratchet",
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=".")
    ap.add_argument("--release-log", default=str(Path.home() / ".pam/logs/release.log"))
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--detail", action="store_true", help="每个主题列出每次发版里的提交主题（最多 6 条/版）")
    ap.add_argument("--out")
    a = ap.parse_args()
    rm.REPO = a.repo
    rels, _ = rm.parse_log(Path(a.release_log))
    rm.commits_in_releases(a.repo, rels)
    res = {}
    for name, rx in THEMES.items():
        pat = re.compile(rx, re.I)
        per = defaultdict(list)
        for i, r in enumerate(rels):
            if i == 0:
                continue  # 基线版本含此前全部历史
            for c in r["commits"]:
                if len(c["parents"]) < 2 and not c["dup"] and not rm.NOISE_RE.search(c["subj"]) and pat.search(c["subj"]):
                    per[i].append(c)
        if per:
            res[name] = per
    order = sorted(res, key=lambda n: -len(res[n]))[: a.top]
    out = ["# 反复被改的主题（themes.py 生成）\n",
           "| # | 主题 | 触及版本数 | 修类提交/总 | 首个版本 | 最后版本 | 首尾间隔(天) |", "|---|---|---|---|---|---|---|"]
    for k, n in enumerate(order, 1):
        per = res[n]
        idx = sorted(per)
        allc = [c for v in per.values() for c in v]
        fx = sum(rm.is_fix(c["subj"]) for c in allc)
        span = (rels[idx[-1]]["t"] - rels[idx[0]]["t"]).total_seconds() / 86400
        out.append(f"| {k} | {n} | {len(idx)} | {fx}/{len(allc)} | {rels[idx[0]]['ver']} | {rels[idx[-1]]['ver']} | {span:.1f} |")
    if a.detail:
        for n in order:
            out.append(f"\n## {n}\n")
            for i in sorted(res[n]):
                r = rels[i]
                out.append(f"- **{r['ver']}**（{r['t']:%m-%d %H:%M}）共 {len(res[n][i])} 条：")
                for c in res[n][i][:6]:
                    out.append(f"  - {c['h'][:8]} {c['subj'][:110]}")
    text = "\n".join(out) + "\n"
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
