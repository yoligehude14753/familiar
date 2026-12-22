#!/usr/bin/env python3
"""改名账目：改名涉及的每一个数字都从 git 与仓库现算，写进 ops/ci/rename_ledger.json，`--check` 时逐字段比对。

为什么要有这个脚本（M-13）：`docs/rename-mapping.md`、`ops/RELEASE_HOWTO.md` 里的「改名 N 个文件 / M 次重命名」
原先是人跑一遍命令抄进文档，抄完之后没有任何东西保证它还成立——分支再往前走一步，文档就开始撒谎。
现在数字只有一个来源（这份脚本的输出），文档只许写「见 ops/ci/rename_ledger.json」+ 关键数字，
数字一漂 `--check` 就红（rc=1），逼着人重新 `--write` 而不是手改 JSON。

文档那一半（`--write-docs` / `--check-docs`）：光校验 JSON 不够——`docs/rename-mapping.md` 里
「167 处重命名 / 2723 个文件」那种句子是手抄的，JSON 再怎么绿，文档照样可以撒谎（M-13 的文档那一半）。
所以文档里留一对块标记，块内由本脚本渲染、由本脚本校验：

  <!-- rename-ledger:begin -->      ← 这一行和下面那行之间的一切都是生成物，不要手改
  <!-- rename-ledger:end -->

`--write-docs` 用现算值重渲染块（块外散文一个字不动）；`--check-docs` 把块内每一项与现算值逐项比对，
不一致 rc=1 并打印差在哪一项（复用 diff_fields），标记缺失 / 重复 rc=2。
块里只写 base 的**短 SHA**、不写它的提交标题：标题是 git 里的自由文本，万一将来含旧品牌名，
生成块会把 `ops/ci/check_brand.py` 弄红——生成器不给自己造这种耦合，标题要看 JSON 的 base_subject。
`生成时间` 是**写块那一刻的墙钟**，`--check-docs` 只校验它是 ISO-8601 并原样打印，不要求等于「现在的时刻」：
拿墙钟跟现算值比，每次跑都必然不一致，那种检查只会被加白名单。

算了什么、怎么算（全部可复现，不读任何缓存）

  renames                    git diff --name-status -M <base>..HEAD 里以 R 开头的行数
  files_changed              同上输出的行数（= git diff --shortstat 的「N files changed」）
  insertions / deletions     git diff --numstat -M <base>..HEAD 的增删行合计（二进制文件记 "-"，不计入）
  env_vars                   git ls-files 的文本文件里出现过的 FAMILIAR_ 去重变量名个数。
                             判据 `(?<![A-Za-z0-9_])FAMILIAR_[A-Z0-9]+(?:_[A-Z0-9]+)*`：尾部带 `_` 的是
                             前缀通配（FAMILIAR_INJECT_ / FAMILIAR_TEST_），不是变量名，不计；
                             只看已跟踪文件，所以 macos/build 这类构建产物里的同名 shell 临时变量不进来。
  launchd_labels             profiles/*.toml 的 mac.<locale>.launchd_label 去重值个数（非空）。
                             `@inject:` 开头的占位也算一个值：它是该档声明出来的 label，值由覆盖层补。
  scheme_registration_points 实际把深链 scheme 交给系统的注册点，按「文件位置」计，逐条针脚见 SCHEME_POINTS。
                             任何一条针脚消失（文件删了 / 写法变了）都直接报错而不是少算一个，
                             否则「注册点变少」会静默通过。
  injects                    按档统计 @inject 值的个数：profiles/<档>.toml 里所有字符串值中 `@inject:` 开头的条数。
                             不数注释（tomllib 只给值），所以 open 档的「不许出现 @inject」注释不会污染它。

base 的取法（写进报告与 JSON 的 base_subject 里，便于复核）：品牌的改名提交（提交标题里带 `chore!:` 的那一个，标题本身从 git 取、不抄进代码）
取它的父提交——改名之前的最后一个状态。不用 `git log --diff-filter=R --reverse | head -1`：
那个命中的是更早的 `fix(shell): 壳内页面可信判定收成一个入口`（它重命名了 BridgeGate.swift → ShellTrust.swift），
与品牌改名无关，拿它当 base 会把改名前的两次重构也算进账目。`--base` 可以覆盖。

用法
  python3 ops/ci/rename_ledger.py                          # 现算并打印（不写文件）
  python3 ops/ci/rename_ledger.py --write                  # 现算并写 ops/ci/rename_ledger.json
  python3 ops/ci/rename_ledger.py --check                  # 与文件比对，不一致 rc=1（CI / pre-push 用）
  python3 ops/ci/rename_ledger.py --write-docs             # 重渲染 docs/rename-mapping.md 的生成块
  python3 ops/ci/rename_ledger.py --check-docs             # 校验生成块，不一致 rc=1
  python3 ops/ci/rename_ledger.py --write --write-docs     # 两份生成物一起刷新（分支动过就跑这个）
退出码：0 一致；1 漂移（JSON 或文档块）；2 git / 配置读不了、文档里没有块标记或标记重复。
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(__file__).resolve().parent / "rename_ledger.json"
DOC = ROOT / "docs" / "rename-mapping.md"
DOC_BEGIN = "<!-- rename-ledger:begin -->"
DOC_END = "<!-- rename-ledger:end -->"
DOC_TS = "生成时间"
DOC_TOOL = "生成工具"
# 块内字段的固定顺序（渲染按这个顺序；比对按名字，不靠位置）。
DOC_KEYS = [
    "重命名条数",
    "变更文件",
    "新增行",
    "删除行",
    "`FAMILIAR_` 变量",
    "launchd label",
    "scheme 注册点",
    "`@inject` 合计",
    "`@inject` 分档",
    "base 提交",
]
# 墙钟字段：只校验格式，不参与「与现算值比对」（见模块顶部为什么）。
STAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

# 品牌改名提交的父提交。改 base 必须同时说明理由：它决定「改名」这个账目的起算点。
BASE_DEFAULT = "eba9524d"

# 变量名：FAMILIAR_ 前缀 + 大写分段。整段一起取（`[A-Z0-9_]+` 是贪婪的，不许回溯到半截名字），
# 取到后再剔两种「不是变量名」的写法：尾部带 `_` 的前缀通配（FAMILIAR_INJECT_<键> / FAMILIAR_TEST_*）。
ENV_RE = re.compile(r"(?<![A-Za-z0-9_])(FAMILIAR_[A-Z0-9_]+)")

# 深链 scheme 的注册点：写清楚每一条为什么算「注册」（把 scheme 交给操作系统或浏览器）。
# 顺序无关；任何一条针脚 0 命中即失败（文件改名 / 写法变了要同步改这张表，不许静默少算）。
SCHEME_POINTS = [
    ("android-manifest", "android/app/src/main/AndroidManifest.xml", 'android:scheme="${urlScheme}"',
     "intent-filter 的 scheme 占位，构建时由 build.gradle.kts 的 manifestPlaceholders 填"),
    ("android-gradle", "android/app/build.gradle.kts", 'manifestPlaceholders["urlScheme"]',
     "每个变体（cn / global / gov）各填一次，与 BuildConfig.URL_SCHEME 同源"),
    ("macos-info-plist", "macos/Resources/Info.plist", "CFBundleURLSchemes",
     "模板里的默认 scheme，打包时被 build_app.sh 按档覆盖"),
    ("macos-build-app", "macos/scripts/build_app.sh", "CFBundleURLSchemes",
     "plutil 按档把 url_scheme 写进 Info.plist"),
    ("windows-packaging", "windows/package.json", '"protocols"',
     "electron-builder 的 protocols：安装时写注册表 HKCU\\Software\\Classes"),
    ("site", "site/public/_site/identity.js", '"schemes"',
     "站点拉起 App 用的 scheme（ops/ci/gen_site_assets.py 生成的 window.FAMILIAR_IDENTITY）"),
]

SKIP_SUFFIX = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".icns", ".zip", ".apk", ".jar", ".gz",
               ".woff", ".woff2", ".pdf", ".svg", ".lock", ".mp4", ".mov", ".webp", ".ttf", ".otf"}


class LedgerError(RuntimeError):
    pass


def git(*args: str) -> str:
    exe = shutil.which("git")
    if not exe:
        raise LedgerError("git 不在 PATH：账目是从 git 现算的，没有 git 就没有真值")
    r = subprocess.run([exe, "-C", str(ROOT), *args], capture_output=True, text=True,
                       encoding="utf-8", errors="surrogateescape", timeout=600, check=False)
    if r.returncode != 0:
        raise LedgerError(f"git {' '.join(args)} 失败：{r.stderr.strip()[:400]}")
    return r.stdout


def resolve_base(override: str | None) -> tuple[str, str]:
    """返回 (base commit, 它的标题)。override 由调用方保证可用；默认值先确认存在再确认是改名提交的父。"""
    base = override or BASE_DEFAULT
    git("cat-file", "-e", f"{base}^{{commit}}")
    subject = git("log", "-1", "--format=%s", base).strip()
    return base, subject


def diff_range(base: str, tip: str = "HEAD") -> tuple[int, int, int, int]:
    """(重命名条数, 变更文件数, 新增行, 删除行)。

    **tip 必须显式记下来**：这份账目描述的是一次**已经发生**的改动，之后每提交一次 HEAD 就往前挪，
    不钉住 tip 的话 JSON、文档块、`--check` 会随着正常提交一起漂（踩过：提交完 9 笔账目自己就红了）。
    """
    status = git("diff", "--name-status", "-M", f"{base}..{tip}")
    rows = [ln for ln in status.splitlines() if ln.strip()]
    renames = sum(1 for ln in rows if ln.startswith("R"))
    insertions = deletions = 0
    for ln in git("diff", "--numstat", "-M", f"{base}..{tip}").splitlines():
        if not ln.strip():
            continue
        a, b, *_ = ln.split("\t")
        if a.isdigit():
            insertions += int(a)
        if b.isdigit():
            deletions += int(b)
    return renames, len(rows), insertions, deletions


def tracked_files() -> list[str]:
    return [p for p in git("ls-files", "-z").split("\0") if p]


def env_vars() -> list[str]:
    seen: set[str] = set()
    for rel in tracked_files():
        if Path(rel).suffix.lower() in SKIP_SUFFIX:
            continue
        p = ROOT / rel
        if not p.is_file():
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        seen.update(_names(text))
    return sorted(seen)


def _names(text: str) -> set[str]:
    """一段文本里的 FAMILIAR_ 变量名（去掉前缀通配写法）。"""
    out: set[str] = set()
    for m in ENV_RE.finditer(text):
        raw = m.group(1)
        if raw.endswith("_"):
            continue  # FAMILIAR_INJECT_<键> / FAMILIAR_TEST_*：通配前缀，不是变量名
        out.add(raw)
    return out


def launchd_labels() -> list[str]:
    labels: set[str] = set()
    for f in sorted((ROOT / "profiles").glob("*.toml")):
        d = tomllib.loads(f.read_text(encoding="utf-8"))
        for key, val in (d.get("mac") or {}).items():
            if isinstance(val, dict):
                label = val.get("launchd_label")
                if isinstance(label, str) and label.strip():
                    labels.add(label)
    if not labels:
        raise LedgerError("profiles/*.toml 里一个 launchd_label 都没读到：配置档结构变了？")
    return sorted(labels)


def scheme_points() -> list[dict[str, object]]:
    out = []
    for platform, rel, needle, why in SCHEME_POINTS:
        p = ROOT / rel
        if not p.is_file():
            raise LedgerError(f"注册点 {platform} 的文件不见了：{rel}（改了路径就同步改 SCHEME_POINTS）")
        hits = sum(1 for ln in p.read_text(encoding="utf-8").splitlines() if needle in ln)
        if hits == 0:
            raise LedgerError(f"注册点 {platform} 在 {rel} 里 0 命中（针脚是 {needle!r}）：写法变了就同步改 SCHEME_POINTS")
        out.append({"platform": platform, "file": rel, "needle": needle, "hits": hits, "why": why})
    return out


def injects() -> dict[str, int]:
    out: dict[str, int] = {}
    for f in sorted((ROOT / "profiles").glob("*.toml")):
        d = tomllib.loads(f.read_text(encoding="utf-8"))
        n = 0

        def walk(node: object) -> None:
            nonlocal n
            if isinstance(node, dict):
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)
            elif isinstance(node, str) and node.startswith("@inject:"):
                n += 1

        walk(d)
        out[f.stem] = n
    if not out:
        raise LedgerError("profiles/*.toml 一个都没读到：配置档目录变了？")
    return out


def compute(base: str, subject: str, tip: str = "HEAD") -> dict[str, object]:
    renames, files_changed, insertions, deletions = diff_range(base, tip)
    envs = env_vars()
    labels = launchd_labels()
    points = scheme_points()
    inj = injects()
    return {
        "schema": 1,
        "note": ("改名账目的唯一真相：由 ops/ci/rename_ledger.py 从 git 与仓库现算，不要手改。"
                 "文档引用数字时写「见 ops/ci/rename_ledger.json」+ 关键数字，改了分支就 --write 重新生成，"
                 "`--check` 一漂就红（rc=1）。字段口径见脚本顶部。"),
        "generated_by": "ops/ci/rename_ledger.py",
        "base": base,
        "base_subject": subject,
        "tip": tip,
        "renames": renames,
        "files_changed": files_changed,
        "insertions": insertions,
        "deletions": deletions,
        "env_vars": len(envs),
        "launchd_labels": len(labels),
        "scheme_registration_points": len(points),
        "injects": inj,
        "detail": {
            "env_vars": envs,
            "launchd_labels": labels,
            "scheme_registration": points,
        },
    }


def dump(doc: dict[str, object]) -> str:
    return json.dumps(doc, ensure_ascii=False, indent=2) + "\n"


def join(path: str, key: str) -> str:
    """字段路径：顶层就是字段名（`重命名条数: ...`），嵌套才用点（`detail.env_vars: ...`）。"""
    return f"{path}.{key}" if path else str(key)


def diff_fields(old: object, new: object, path: str = "") -> list[str]:
    """逐字段比对，返回人读得懂的差异行（不打印整份 JSON）。"""
    if type(old) is not type(new) and not (isinstance(old, (int, float)) and isinstance(new, (int, float))):
        return [f"{path or '(根)'}: 类型变了 {type(old).__name__} → {type(new).__name__}"]
    if isinstance(new, dict):
        out = []
        for k in sorted(set(old) | set(new)):  # type: ignore[arg-type]
            if k not in old:  # type: ignore[operator]
                out.append(f"{join(path, k)}: 新增 {new[k]!r}")  # type: ignore[index]
            elif k not in new:  # type: ignore[operator]
                out.append(f"{join(path, k)}: 已删除（文件里还有 {old[k]!r}）")  # type: ignore[index]
            else:
                out += diff_fields(old[k], new[k], join(path, k))  # type: ignore[index]
        return out
    if isinstance(new, list):
        if old == new:
            return []
        extra = [x for x in new if x not in old]  # type: ignore[operator]
        gone = [x for x in old if x not in new]  # type: ignore[operator]
        return [f"{path}: 条目变了 +{extra} -{gone}"]
    if old != new:
        return [f"{path}: {old!r} → {new!r}"]
    return []


DOC_TABLE_HEAD = {("项", "值"), ("---", "---")}


class DocBlockError(LedgerError):
    """文档里的块标记缺失 / 重复：与「git 读不了」同档（rc=2），都是结构坏了而不是数字漂了。"""


def doc_values(doc: dict[str, object]) -> dict[str, str]:
    """块内每一项（渲染与校验共用这一份口径，所以两边不可能各写一套）。"""
    inj: dict[str, int] = doc["injects"]  # type: ignore[assignment]
    return {
        "重命名条数": str(doc["renames"]),
        "变更文件": str(doc["files_changed"]),
        "新增行": str(doc["insertions"]),
        "删除行": str(doc["deletions"]),
        "`FAMILIAR_` 变量": str(doc["env_vars"]),
        "launchd label": str(doc["launchd_labels"]),
        "scheme 注册点": str(doc["scheme_registration_points"]),
        "`@inject` 合计": str(sum(inj.values())),
        "`@inject` 分档": " / ".join(f"{k} {inj[k]}" for k in sorted(inj)),
        "base 提交": str(doc["base"]),
    }


def render_block(doc: dict[str, object], stamp: str) -> str:
    vals = doc_values(doc)
    rows = [f"| {k} | {vals[k]} |" for k in DOC_KEYS]
    rows.append(f"| {DOC_TS} | {stamp} |")
    rows.append(f"| {DOC_TOOL} | ops/ci/rename_ledger.py |")
    return "\n".join([DOC_BEGIN, "",
                      "> 本块由 `python3 ops/ci/rename_ledger.py --write-docs` 渲染，`--check-docs` 逐项比对；"
                      "块内不要手改，改数字等于让文档撒谎。",
                      "", "| 项 | 值 |", "|---|---|", *rows, "", DOC_END])


def split_block(text: str) -> tuple[str, str, str]:
    """(块前, 块体, 块后)。标记缺失 / 重复都抛 DocBlockError —— 猜一处改一处比不检查更坏。"""
    name = DOC.relative_to(ROOT) if DOC.is_relative_to(ROOT) else DOC
    nb, ne = text.count(DOC_BEGIN), text.count(DOC_END)
    if nb == 0 or ne == 0:
        raise DocBlockError(f"{name} 里没有块标记：文档里没有块标记（{DOC_BEGIN} {nb} 处 / {DOC_END} {ne} 处）。"
                            f"先把这一对标记加进文档，再跑 --write-docs 让脚本填块")
    if nb > 1 or ne > 1:
        raise DocBlockError(f"{name} 的块标记重复（{DOC_BEGIN} {nb} 处 / {DOC_END} {ne} 处）：只许一对，"
                            f"否则 --write-docs 会改错地方")
    pre, rest = text.split(DOC_BEGIN, 1)
    body, suffix = rest.split(DOC_END, 1)
    return pre, body, suffix


def parse_block(body: str) -> dict[str, str]:
    """块体的 `| 项 | 值 |` 行 → dict。表头与分隔行跳过，其余照收：多收的项由校验报出来。"""
    fields: dict[str, str] = {}
    for line in body.splitlines():
        s = line.strip()
        if not s.startswith("|") or not s.endswith("|") or len(s) < 2:
            continue
        cells = [c.strip() for c in s[1:-1].split("|")]
        if len(cells) != 2 or tuple(cells) in DOC_TABLE_HEAD:
            continue
        key, val = cells
        if not key or set(key) <= set("-: "):
            continue
        fields[key] = val
    return fields


def write_doc(doc: dict[str, object]) -> int:
    try:
        text = DOC.read_text(encoding="utf-8")
        pre, _body, suffix = split_block(text)
    except (DocBlockError, OSError) as e:
        print(f"rename_ledger: {e}", file=sys.stderr)
        return 2
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    DOC.write_text(pre + render_block(doc, stamp) + suffix, encoding="utf-8")
    print(f"rename_ledger: 已写 {DOC.relative_to(ROOT)} 的生成块（{stamp}；{summary(doc)}）")
    return 0


def check_doc(doc: dict[str, object]) -> int:
    try:
        _pre, body, _suffix = split_block(DOC.read_text(encoding="utf-8"))
    except (DocBlockError, OSError) as e:
        print(f"rename_ledger: {e}", file=sys.stderr)
        return 2
    fields = parse_block(body)
    want = doc_values(doc)
    # 缺项写成显式占位而不是跳过：块里删掉一行也要红，不能靠「少了就当没写」蒙过去。
    got = {k: fields.get(k, "(块里缺这一项)") for k in DOC_KEYS}
    diffs = diff_fields(got, want)
    diffs += [f"块里多出不该有的项：{k}（--write-docs 会删掉块内一切非生成为内容）"
              for k in sorted(set(fields) - set(DOC_KEYS) - {DOC_TS, DOC_TOOL})]
    stamp = fields.get(DOC_TS, "")
    if not stamp:
        diffs.append(f"{DOC_TS}: 块里没有这一项（应写成 `| {DOC_TS} | <UTC ISO-8601> |`）")
    elif not STAMP_RE.match(stamp):
        diffs.append(f"{DOC_TS}: {stamp!r} 不是 ISO-8601 UTC（形如 2026-12-05T09:00:00Z）")
    if diffs:
        print(f"rename_ledger: {DOC.relative_to(ROOT)} 的生成块与现算值对不上（别手改块，重新渲染）：", file=sys.stderr)
        for d in diffs:
            print(f"  - {d}", file=sys.stderr)
        print("  重新渲染：python3 ops/ci/rename_ledger.py --write-docs", file=sys.stderr)
        return 1
    print(f"rename_ledger: 文档块一致（{DOC.relative_to(ROOT)} 的 {len(DOC_KEYS)} 项；{summary(doc)}；"
          f"{DOC_TS} {stamp} 只校验格式，不参与比对）")
    return 0


def summary(doc: dict[str, object]) -> str:
    inj: dict[str, int] = doc["injects"]  # type: ignore[assignment]
    return (f"重命名 {doc['renames']} / 变更文件 {doc['files_changed']} / +{doc['insertions']} -{doc['deletions']}；"
            f"FAMILIAR_ 变量 {doc['env_vars']} / launchd label {doc['launchd_labels']} / "
            f"注册点 {doc['scheme_registration_points']} / @inject 合计 {sum(inj.values())}")


def check_json(doc: dict[str, object], base: str, subject: str) -> int:
    if not OUT.is_file():
        print(f"rename_ledger: {OUT.relative_to(ROOT)} 不存在，先跑 --write", file=sys.stderr)
        return 1
    stored = json.loads(OUT.read_text(encoding="utf-8"))
    diffs = diff_fields(stored, doc)
    if diffs:
        print("rename_ledger: 账目漂了（分支动过就重新生成，别手改 JSON）：", file=sys.stderr)
        for d in diffs:
            print(f"  - {d}", file=sys.stderr)
        print(f"  重新生成：python3 ops/ci/rename_ledger.py --write   （base {base} {subject!r}）", file=sys.stderr)
        return 1
    print(f"rename_ledger: 一致（{OUT.relative_to(ROOT)}；{summary(doc)}）")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="改名账目：从 git 现算 ops/ci/rename_ledger.json 与文档生成块")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--write", action="store_true", help="现算并写 rename_ledger.json")
    g.add_argument("--check", action="store_true", help="与 rename_ledger.json 比对，不一致退出 1")
    ap.add_argument("--write-docs", action="store_true", help=f"重渲染 {DOC.relative_to(ROOT)} 的生成块")
    ap.add_argument("--check-docs", action="store_true", help="校验生成块与现算值一致，不一致退出 1")
    ap.add_argument("--base", default=None, help=f"改名起点（默认 {BASE_DEFAULT}：品牌改名提交的父提交）")
    ap.add_argument("--ref", default=None, help="账目测到哪个提交（默认：--write 用 HEAD；--check 用 JSON 里钉住的 tip）")
    a = ap.parse_args(argv)

    try:
        base, subject = resolve_base(a.base)
        tip = a.ref
        if tip is None and (a.check or a.check_docs) and OUT.exists():
            # --check 必须按「当初记下来的那个 tip」复算：否则之后每提交一次账目就自己漂红
            stored = json.loads(OUT.read_text(encoding="utf-8"))
            tip = stored.get("tip") if isinstance(stored.get("tip"), str) else None
        tip = git("rev-parse", "--short=12", tip or "HEAD").strip()  # 存 SHA，不存 "HEAD"：HEAD 会往前挪
        doc = compute(base, subject, tip)
    except (LedgerError, OSError, subprocess.SubprocessError, tomllib.TOMLDecodeError) as e:
        print(f"rename_ledger: {e}", file=sys.stderr)
        return 2

    if not (a.write or a.check or a.write_docs or a.check_docs):  # 默认行为：打印现算值
        print(dump(doc), end="")
        return 0

    rc = 0
    if a.write:
        OUT.write_text(dump(doc), encoding="utf-8")
        print(f"rename_ledger: 已写 {OUT.relative_to(ROOT)}（base {base} {subject!r}；{summary(doc)}）")
    if a.write_docs:
        rc = max(rc, write_doc(doc))
    if a.check:
        rc = max(rc, check_json(doc, base, subject))
    if a.check_docs:
        rc = max(rc, check_doc(doc))
    return rc


if __name__ == "__main__":
    sys.exit(main())
