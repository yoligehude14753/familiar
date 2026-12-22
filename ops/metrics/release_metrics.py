#!/usr/bin/env python3
"""发版纪律三个数：返工比例、功能从开始到上线天数、发版耗时与频率。

干什么：只读 git 历史和 release.log，输出 markdown 表格；数据缺失处标「缺」，不估算、不编造。
怎么跑：
  python3 ops/metrics/release_metrics.py \
      [--repo .] [--release-log ~/.pam/logs/release.log] [--out out.md]
需要：python3.9+、git；release.log 里要有 `RELEASED <build> <sha> <时间> [总耗时 Ns]`、
`RELEASE_FAILED <时间> …`、`# 发版 <版本>+<build>` 三类行（release_now.sh 写的格式）。

判定规则（与 docs/design 无关，改规则只改这里的常量）：
1. 提交范围：第 i 次发版 = `sha_i` 可达、前面所有发版 sha 都不可达的非合并提交。
2. 修类提交：subject 以 fix/revert 开头，或含 修复/修正/回退/撤销/重做/重写/返工/补漏/回归/漏了/没生效。
   docs/test/chore/ci/merge 提交不进分母（它们不改用户可见行为）。
   同 subject 在更早发版里已出现的提交视为 cherry-pick 重复（dup），不计数。
3. 返工版本：修类提交占分母 >= FIX_RATIO(0.5)，且这些修类提交改的文件（剔除热点文件）与「更早某次发版的
   非修类提交」改的文件重叠 >= MIN_OVERLAP_FILES(2) 个且占修类文件 >= MIN_OVERLAP_SHARE(0.3)；
   返工自 = 重叠文件最多的更早版本（并列取最近）。
   另：提交 subject 明确写了「0.3.9.NN」且该版本更早 → 直接记为返工自（标 explicit）；
   `Revert "…"` 提交 → 按被撤提交落在哪次发版记返工自（标 revert）。
   这些显式证据即使修类占比不足 50% 也判返工。
4. 功能周期：以「分支合并」为单位（Merge … 'gitee/claude/<分支>' 的第二父链），含 >=1 个 feat 提交的才算功能；
   开始 = 该链上最早提交作者时间，上线 = 合并提交所在的首次发版时间；天数 = 差，按 24h 计小数。
   作者时间可能被 rebase 改写，所以只作下界参考（报告里会写）。直接提交到主线、没有分支的功能不在此列（缺）。
5. 发版耗时：RELEASED 行的「总耗时 Ns」（脚本开始到 RELEASED，含测试/构建/部署）；没有该字段的标缺。
   每天发几次 = 当天 RELEASED 行数；另列同日 RELEASE_FAILED 数（失败重试也占时间）。
"""
from __future__ import annotations

import argparse
import re
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

FIX_RATIO = 0.5
MIN_OVERLAP_FILES = 2
MIN_OVERLAP_SHARE = 0.3
HOT_FILE_RELEASE_SHARE = 0.25  # 在超过 25% 的发版里都被改的文件视为热点，不作重叠证据
FIX_RE = re.compile(r"^(fix|revert)|修复|修正|回退|撤销|重做|重写|返工|补漏|回归|漏了|没生效", re.I)
NOISE_RE = re.compile(r"^(docs?|test|tests|chore|ci|style)(\(|:|!)", re.I)
VER_RE = re.compile(r"0\.3\.9\.(\d+)")
REVERT_RE = re.compile(r"This reverts commit ([0-9a-f]{7,40})")
SKIP_FILE_RE = re.compile(r"(^|/)(CHANGELOG\.md|ARCHITECTURE_FEATURE_LEDGER\.md|VERSION)$|^docs/|^tmp/|\.lock$|package-lock\.json$")


def sh(repo: str, *args: str) -> str:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False).stdout


def ts(s: str) -> datetime:
    return datetime.strptime(s[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S")


def parse_log(path: Path):
    rel, failed, vmap = [], [], {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = re.match(r"RELEASED (\d+) ([0-9a-f]{8,40}) (\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d)(.*)", line)
        if m:
            d = re.search(r"总耗时 (\d+)s", m.group(4))
            rel.append(dict(build=m.group(1), sha=m.group(2), t=ts(m.group(3)),
                            dur=int(d.group(1)) if d else None, note=m.group(4).strip()))
            continue
        m = re.match(r"RELEASE_FAILED (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (.*)", line)
        if m:
            failed.append((ts(m.group(1)), m.group(2)[:80]))
            continue
        m = re.match(r"# 发版 (\d+(?:\.\d+)+)\+(\d+)", line)
        if m:
            vmap.setdefault(m.group(2), m.group(1))
    seen, uniq = set(), []
    for r in sorted(rel, key=lambda r: r["t"]):
        if (r["build"], r["sha"]) in seen:
            continue
        seen.add((r["build"], r["sha"]))
        r["ver"] = vmap.get(r["build"], "缺")
        uniq.append(r)
    return uniq, failed


def commits_in_releases(repo: str, rels):
    """每次发版的提交（含合并），返回 [{h,subj,date,files,merge}]。"""
    prev: list[str] = []
    for r in rels:
        negs = [f"^{p}" for p in prev]
        out = sh(repo, "rev-list", "--format=%H|%P|%aI|%s", "--no-commit-header", r["sha"], *negs)
        cs = []
        for ln in out.splitlines():
            h, parents, d, subj = (ln.split("|", 3) + ["", "", "", ""])[:4]
            cs.append(dict(h=h, parents=parents.split(), date=datetime.fromisoformat(d), subj=subj, files=set()))
        r["commits"] = cs
        prev.append(r["sha"])
    # 同 subject 在更早发版里已出现＝跨发布分支 cherry-pick 的重复提交（hash 不同、内容同），标 dup，不重复计数
    seen = set()
    for r in rels:
        for c in r["commits"]:
            c["dup"] = c["subj"] in seen
        seen |= {c["subj"] for c in r["commits"]}
    # 文件清单一次取，避免逐提交调用
    allc = {c["h"]: c for r in rels for c in r["commits"]}
    cur = None
    out = sh(repo, "log", "--no-walk=unsorted", "--name-only", "--format=@@%H", "--no-renames",
             *list(allc)) if allc else ""
    for ln in out.splitlines():
        if ln.startswith("@@"):
            cur = allc.get(ln[2:])
        elif ln and cur is not None:
            cur["files"].add(ln)


def is_fix(s: str) -> bool:
    return bool(FIX_RE.search(s))


def rework(rels):
    n = len(rels)
    hot = Counter()
    for r in rels:
        fs = set()
        for c in r["commits"]:
            fs |= c["files"]
        for f in fs:
            hot[f] += 1
    hotset = {f for f, k in hot.items() if k > HOT_FILE_RELEASE_SHARE * n} | {f for f in hot if SKIP_FILE_RE.search(f)}
    sha2idx = {}
    for i, r in enumerate(rels):
        for c in r["commits"]:
            sha2idx[c["h"]] = i
    feat_files = []
    for r in rels:
        fs = set()
        for c in r["commits"]:
            if len(c["parents"]) < 2 and not c["dup"] and not is_fix(c["subj"]) and not NOISE_RE.search(c["subj"]):
                fs |= c["files"]
        feat_files.append(fs - hotset)
    res = []
    for i, r in enumerate(rels):
        real = [c for c in r["commits"] if len(c["parents"]) < 2 and not c["dup"] and not NOISE_RE.search(c["subj"])]
        fixes = [c for c in real if is_fix(c["subj"])]
        ratio = len(fixes) / len(real) if real else None
        origin, why, ov = None, "", 0
        # 显式证据
        for c in r["commits"]:
            for m in VER_RE.finditer(c["subj"]):
                v = f"0.3.9.{m.group(1)}"
                j = next((k for k, x in enumerate(rels[:i]) if x["ver"] == v and k > 0), None)
                if j is not None and is_fix(c["subj"]):
                    origin, why = j, f"explicit:{c['h'][:8]}"
            body = sh_body = None
        if origin is None:
            for c in r["commits"]:
                if c["subj"].startswith("Revert"):
                    out = subprocess.run(["git", "-C", REPO, "show", "-s", "--format=%B", c["h"]],
                                         capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
                    m = REVERT_RE.search(out)
                    if m:
                        full = subprocess.run(["git", "-C", REPO, "rev-parse", m.group(1)],
                                              capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.strip()
                        j = sha2idx.get(full)
                        if j is not None and 0 < j < i:
                            origin, why = j, f"revert:{c['h'][:8]}"
        if origin is None and ratio is not None and ratio >= FIX_RATIO and fixes:
            ff = set()
            for c in fixes:
                ff |= c["files"]
            ff -= hotset
            best = (0, -1)
            for j in range(1, i):  # 第 0 次是基线（含此前全部历史），不作返工来源
                k = len(ff & feat_files[j])
                if k >= best[0] and k:
                    best = (k, j)
            if best[1] >= 0 and best[0] >= MIN_OVERLAP_FILES and best[0] / max(len(ff), 1) >= MIN_OVERLAP_SHARE:
                origin, why, ov = best[1], f"overlap:{best[0]}/{len(ff)}文件", best[0]
        res.append(dict(i=i, n=len(real), fix=len(fixes), ratio=ratio, origin=origin, why=why))
    return res


def feature_cycles(repo: str, rels):
    """分支合并 → (分支, 开始, 上线, 天数)。"""
    sha2rel = {}
    for r in rels:
        for c in r["commits"]:
            sha2rel[c["h"]] = r
    rows = []
    for r in rels:
        for c in r["commits"]:
            if len(c["parents"]) < 2:
                continue
            m = re.search(r"'(?:(?:origin|gitee)/)?((?:claude|codex|cursor|fix|feat)/[^']+)'", c["subj"])
            br = m.group(1) if m else None
            if not br or r is rels[0]:  # 基线版本含此前全部历史，上线时间不可比
                continue
            out = sh(repo, "log", "--format=%aI|%s", f"{c['parents'][0]}..{c['parents'][1]}")
            lines = [x for x in out.splitlines() if x]
            if not lines or not any(x.split("|", 1)[1].startswith("feat") for x in lines):
                continue
            start = min(datetime.fromisoformat(x.split("|", 1)[0]) for x in lines)
            days = (r["t"].replace(tzinfo=start.tzinfo) - start).total_seconds() / 86400
            rows.append(dict(branch=br, start=start, online=r["t"], ver=r["ver"], days=days, n=len(lines)))
    # 同一分支多次合并取最早上线
    best = {}
    for x in rows:
        if x["branch"] not in best or x["online"] < best[x["branch"]]["online"]:
            best[x["branch"]] = x
    return sorted(best.values(), key=lambda x: x["online"])


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p * (len(xs) - 1))))]


def main():
    global REPO
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=".")
    ap.add_argument("--release-log", default=str(Path.home() / ".pam/logs/release.log"))
    ap.add_argument("--out")
    a = ap.parse_args()
    REPO = a.repo
    rels, failed = parse_log(Path(a.release_log))
    if not rels:
        sys.exit("release.log 里没有 RELEASED 行")
    commits_in_releases(a.repo, rels)
    out = []
    P = out.append
    P(f"# 发版纪律三个数（release_metrics.py 生成，{datetime.now():%Y-%m-%d %H:%M}）\n")
    P(f"数据：RELEASED {len(rels)} 次（{rels[0]['t']:%m-%d %H:%M} → {rels[-1]['t']:%m-%d %H:%M}），RELEASE_FAILED {len(failed)} 次。"
      f"版本号缺失 {sum(r['ver']=='缺' for r in rels)} 次。\n")

    # ① 返工
    rw = rework(rels)
    judged = [x for x in rw if x["n"] > 0 and x["i"] > 0]
    hits = [x for x in judged if x["origin"] is not None]
    P("## 1 返工比例\n")
    P(f"- **版本级：{len(hits)}/{len(judged)} = {len(hits)/max(len(judged),1):.0%}**（首次发版无前序、不计；规则见脚本头）")
    tf = sum(x["fix"] for x in judged); tn = sum(x["n"] for x in judged)
    strong = [x for x in hits if x["why"].startswith(("explicit", "revert"))]
    P(f"- 其中强证据（提交信息点名早先版本，或 Revert 了早先版本的提交）{len(strong)}/{len(judged)} = {len(strong)/max(len(judged),1):.0%}；其余是「修类占比≥50% 且与更早版本改同一批文件」的弱证据（文件级重叠偏宽松，会高估）")
    P(f"- 提交级：修类提交 {tf}/{tn} = {tf/max(tn,1):.0%}（不含 docs/test/chore/merge）\n")
    P("| 版本 | build | 时间 | 提交(修/总) | 返工自 | 依据 |\n|---|---|---|---|---|---|")
    for x in hits:
        r, o = rels[x["i"]], rels[x["origin"]]
        P(f"| {r['ver']} | {r['build']} | {r['t']:%m-%d %H:%M} | {x['fix']}/{x['n']} | {o['ver']}（{o['build']}） | {x['why']} |")
    P("\n全部版本：\n\n| 版本 | build | 时间 | 修/总 | 判定 |\n|---|---|---|---|---|")
    for x in judged:
        r = rels[x["i"]]
        P(f"| {r['ver']} | {r['build']} | {r['t']:%m-%d %H:%M} | {x['fix']}/{x['n']} | {'返工' if x['origin'] is not None else ''} |")

    # ② 功能周期
    fc = feature_cycles(a.repo, rels)
    P("\n## 2 功能从开始到上线（天）\n")
    if fc:
        d = [x["days"] for x in fc]
        P(f"- 样本 {len(fc)} 个功能分支（含 feat 提交且合并后进过发版）；**中位 {statistics.median(d):.1f} 天，均值 {statistics.mean(d):.1f} 天，P90 {pct(d,0.9):.1f} 天，最长 {max(d):.1f} 天**")
        P("- 定义见脚本头；开始=分支上最早提交作者时间（rebase 会改写，视为下界）；直接提交到主线的功能与无分支名的合并不在样本里（缺）。\n")
        P("| 分支 | 提交数 | 开始 | 上线版本 | 上线 | 天数 |\n|---|---|---|---|---|---|")
        for x in sorted(fc, key=lambda x: -x["days"])[:25]:
            P(f"| {x['branch']} | {x['n']} | {x['start']:%m-%d %H:%M} | {x['ver']} | {x['online']:%m-%d %H:%M} | {x['days']:.1f} |")
    else:
        P("样本为空（缺）：历史里没找到带分支名的合并。")

    # ③ 发版耗时与频率
    P("\n## 3 发版耗时与频率\n")
    ds = [r["dur"] for r in rels if r["dur"] is not None]
    miss = len(rels) - len(ds)
    if ds:
        P(f"- 总耗时（脚本开始→RELEASED）：样本 {len(ds)} 次（{miss} 次缺该字段，不估算）；**平均 {statistics.mean(ds)/60:.1f} 分，中位 {statistics.median(ds)/60:.1f} 分，P90 {pct(ds,0.9)/60:.1f} 分**；>30 分钟 {sum(x>1800 for x in ds)} 次，>1 小时 {sum(x>3600 for x in ds)} 次")
    perday = Counter(r["t"].date() for r in rels)
    fday = Counter(t.date() for t, _ in failed)
    P(f"- 每天发版次数：平均 {statistics.mean(perday.values()):.1f}（有发版的 {len(perday)} 天），最多 {max(perday.values())}；失败重试合计 {len(failed)} 次\n")
    P("| 日期 | 成功发版 | 失败 | 当日总耗时(分) |\n|---|---|---|---|")
    bydur = defaultdict(int)
    for r in rels:
        bydur[r["t"].date()] += r["dur"] or 0
    for dte in sorted(set(perday) | set(fday)):
        P(f"| {dte} | {perday.get(dte,0)} | {fday.get(dte,0)} | {bydur.get(dte,0)/60:.0f} |")
    P("\n最慢 5 次：\n\n| 版本 | build | 时间 | 耗时(分) |\n|---|---|---|---|")
    for r in sorted([r for r in rels if r["dur"]], key=lambda r: -r["dur"])[:5]:
        P(f"| {r['ver']} | {r['build']} | {r['t']:%m-%d %H:%M} | {r['dur']/60:.0f} |")
    P("\n失败原因分布（RELEASE_FAILED 行前 80 字归类）：\n")
    for k, v in Counter(re.sub(r"[（(].*", "", m)[:30] for _, m in failed).most_common(8):
        P(f"- {v} × {k}")
    text = "\n".join(out) + "\n"
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
    print(text)


REPO = "."
if __name__ == "__main__":
    main()
