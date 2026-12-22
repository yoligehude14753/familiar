#!/usr/bin/env python3
"""干什么：三份「包 / App 的版本号」必须跟根目录 VERSION 一致，别再出现「产品 0.6.1、npm 包和 App 还写着 0.1.0」。

为什么需要这道闸：这三处都是手抄的常量，没有任何生成物、也没有一行代码读它们，于是从改名那轮起一直停在 0.1.0。
口径只有一条——它们宣称的就是这一版产品，所以跟着 VERSION 走：

  cli/package.json                 npm 包 @yoliyoli/familiar 的 version：`npx @yoliyoli/familiar` 拿到的是 latest 那一版，
                                   发版时 npm 拒绝重号（同一个号发第二次直接失败）、`npm pack` 的产物名也用它。
                                   格式限制：npm / semver 只吃三段，VERSION 是四段（x.y.z.n）时这里取前三段。
  web/package.json                 web 包的 version（private，不进产物）：产物里的 version.json 由 vite.config.ts 按
                                   PAM_DISPLAY_VERSION / variant_version 现算，跟这个号无关；它只在 npm 生态里被人看到，
                                   所以同样跟 VERSION 走，避免仓库里躺着第二个「产品版本号」。
  macos/Resources/Info.plist       CFBundleShortVersionString：发布包由 macos/scripts/build_app.sh 用 plutil 覆盖成
                                   PAM_DISPLAY_VERSION（显示版本，含四段 / -gov.N 后缀），这份模板值是没走构建脚本
                                   （Xcode 直接跑、本机开发）时 App「关于」读到的号。用 VERSION 原文（允许四段）。

不在这道闸里：windows/package.json 的 version（build_win.mjs 用 variant_version 的 semver3 现写）、
Android versionCode / macOS CFBundleVersion（都是 PAM_BUILD 整数，跟版本串无关）。

怎么跑：python3 ops/ci/check_manifest_version.py            不一致退出码 1（打印每一处实际值与期望值）
        python3 ops/ci/check_manifest_version.py --write    按 VERSION 改这三处（只改版本号那一个字段，不动排版）
        python3 ops/ci/check_manifest_version.py --check-unique [--build N]
                                                            验「VERSION + build」有没有撞过已发布记录（BUG-04）
                                                            build 来源：--build > PAM_BUILD > 记录里的最大号
                                                            撞号退出码 3，打印冲突来源 + 下一个可用 build
                                                            其它错误退出码 1：VERSION 段数不对 / 记录 JSON 坏 /
                                                            没给 build 号也没记录可用（用法错误）
                                                            （argparse 自己的参数错仍是 2，本脚本不返回 2）
放在哪：ops/beta_build.sh 的门禁段、ops/verify_build.sh 的 core 步骤、daheng 全量 pytest
        （core/tests/test_manifest_version.py 调它）都会跑。

--check-unique 为什么需要：build 号（PAM_BUILD = Android versionCode = macOS CFBundleVersion = OTA 清单的 build）
是客户端判断「这份包比装的新」的唯一依据，只有整数、没有别的身份。同一个号发第二次，客户端认为已是最新、
站点上的同名产物还会被覆盖，验机时也分不清手上两份包谁新。

--check-unique 查哪几处（存在才查，路径一律相对仓库根 = 本脚本的 parents[2]，与 cwd 无关）：
  site/public/_site/dl.json                     已部署下载页数据（ops/publish_public.sh --site-only 写的 version+build），
                                                目前是仓库里唯一带真实 build 号、且随版本库走的已发布记录
  build/ota/ota-manifest.json                   本轮日常线 OTA 清单（ops/release_ota.sh 产物）
  build/ota/ota-manifest.prev.json              上一版清单（switch 时留档，回滚要它，也算已发布）
  build/ota-send/ota-manifest.json              release_now.sh 的发送清单
  build/ota-official/ota-manifest-official.json 正式版清单（scripts/release_official.py）
  dist/ota-manifest.json                        部署源目录里直接摊着的清单
  git tag --list                                只读本地 tag，不 fetch、不联网；tag 名里的 `+N` / `-bN` 段算 build 记录，
                                                只有版本段的 tag（v0.6.1-beta.3）不参与 build 判定，只进摘要计数
  CHANGELOG.md                                  只有 `## [x.y.z+N]` / `## [x.y.z-bN]` 这种题头带 build 段的小节参与；
                                                现在的小节只写版本，所以这条只是给以后的格式留口
  dist/beta-*/BETA_MANIFEST.json                不查：本地 beta 产物按 ops/beta_build.sh 的约定「只落 dist/、不部署、不打 tag」，
                                                算进判定会让同一个 SHA 每次重跑都撞自己上一轮的号，build 号在重跑之间漂移
                                                （gradle 缓存失效、验机分不清新旧）。要显式验旧产物就传 --build <旧号>。

测试怎么隔离：PAM_MANIFEST_RECORDS 覆盖记录文件清单（os.pathsep 分隔，相对路径按仓库根解析，空串 = 不查文件记录），
PAM_MANIFEST_GIT=0 关掉 git tag 来源。两个都只影响 --check-unique，默认校验与 --write 不读它们。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from typing import Iterator, NamedTuple
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VERSION = ROOT / "VERSION"


def _variant_version():
    """版本号格式的唯一权威（ops/lib/variant_version.py）；这里只借它的 semver3。"""
    spec = importlib.util.spec_from_file_location("variant_version", ROOT / "ops" / "lib" / "variant_version.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def version() -> str:
    """VERSION 全文（显示版本的 base，可能四段）。

    段数口径跟 ops/lib/variant_version.py 的「版本号格式（唯一权威）」一致：x.y.z[.n]，只有三段或四段。
    五段（1.2.3.4.5）不是这份代码认的版本号，早退比让三处比对各自算错更有用——semver 取前三段、Info.plist 用原文，
    两边都会把五段悄悄吃成别的号。
    """
    v = VERSION.read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"\d+(\.\d+){2,3}", v):
        raise SystemExit(f"VERSION 必须是三段或四段纯数字点分（x.y.z 或 x.y.z.n，当前：{v}）")
    return v


def semver(v: str) -> str:
    """三段 semver（npm 只吃三段）：四段的 VERSION 取前三段。"""
    return ".".join(v.split(".")[:3])


def targets() -> list[tuple[str, str, re.Pattern, str]]:
    """(相对路径, 说明, 匹配到版本号那一格的正则, 期望格式 semver|display)。"""
    return [
        ("cli/package.json", "npm 包的 version", re.compile(r'"version"\s*:\s*"([^"]*)"'), "semver"),
        ("web/package.json", "web 包的 version", re.compile(r'"version"\s*:\s*"([^"]*)"'), "semver"),
        ("macos/Resources/Info.plist", "CFBundleShortVersionString",
         re.compile(r"<key>CFBundleShortVersionString</key>\s*<string>([^<]*)</string>"), "display"),
    ]


def expected(kind: str, v: str) -> str:
    return semver(v) if kind == "semver" else v


def check(text: str, pattern: re.Pattern, want: str, where: str, what: str) -> list[str]:
    m = pattern.search(text)
    if not m:
        return [f"{where}：找不到 {what}（应写成 {want}）"]
    if m.group(1) != want:
        return [f"{where}：{what} 写的是 {m.group(1)}，VERSION 是 {want}"]
    return []


def check_all(v: str | None = None) -> list[str]:
    v = v or version()
    bad: list[str] = []
    for rel, what, pattern, kind in targets():
        path = ROOT / rel
        if not path.is_file():
            bad.append(f"{rel}：文件不在了（这道闸盯的三处之一被删了？改 ops/ci/check_manifest_version.py）")
            continue
        bad += check(path.read_text(encoding="utf-8"), pattern, expected(kind, v), rel, what)
    return bad


def write(v: str | None = None) -> list[str]:
    """按 VERSION 改这三处，返回改过的文件（只替换版本号那一格）。"""
    v = v or version()
    changed: list[str] = []
    for rel, what, pattern, kind in targets():
        path = ROOT / rel
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        want = expected(kind, v)
        m = pattern.search(text)
        if not m or m.group(1) == want:
            continue
        new = text[:m.start(1)] + want + text[m.end(1):]
        path.write_text(new, encoding="utf-8")
        changed.append(f"{rel}：{m.group(1)} → {want}（{what}）")
    return changed


# ─────────────────────────── BUG-04：VERSION + build 防撞号 ───────────────────────────
# 已发布记录（存在才查）。顺序即摘要里的打印顺序；PAM_MANIFEST_RECORDS 会整份替换这张表（测试隔离用）。
RECORD_FILES: list[tuple[str, str]] = [
    ("site/public/_site/dl.json", "已部署下载页"),
    ("build/ota/ota-manifest.json", "日常线 OTA 清单"),
    ("build/ota/ota-manifest.prev.json", "上一版 OTA 清单"),
    ("build/ota-send/ota-manifest.json", "发送清单"),
    ("build/ota-official/ota-manifest-official.json", "正式版清单"),
    ("dist/ota-manifest.json", "部署源清单"),
]
# tag 名 / CHANGELOG 题头里的 build 段：`+502332` 或 `-b502332`（三位以上，避开 v0.6.1-beta.5 这种 beta 序号）
BUILD_SUFFIX = re.compile(r"(?:[+]|-b)(\d{3,})$")
CHANGELOG_HEAD = re.compile(r"^##\s+\[([^\]]+)\]")

# --check-unique 的退出码：分开是给它自己的调用方看的，不靠中文文案猜。
#   0 = 未撞号，可以发
#   3 = 撞号（build 号已被占，或同版本号倒退）：调用方可以递增重试（ops/beta_build.sh 就按 3 递增）
#   1 = 硬错误：VERSION 段数不对 / 记录文件 JSON 坏 / 记录里 build 不是整数 / 没给号也没有记录（用法错误）——递增解决不了
#   2 = 保留给 argparse 的参数错（本脚本自己不返回 2）
# 曾经撞号也返回 1，于是 beta_build.sh 只能反查 stderr 里那句「建议下一个可用 build」来分流出「可递增」，
# 文案一改「自动递增」就退化成硬停；这里用专属码把语义钉在契约上，文案只用于日志。
EXIT_COLLISION = 3
EXIT_HARD_ERROR = 1


class Record(NamedTuple):
    """一条已发布记录：哪个文件 / 哪一格，写着哪个版本、哪个 build 号。"""

    source: str
    where: str
    version: str | None
    build: int


def _as_build(raw: object) -> int | None:
    """清单里的 build 可能是 int 也可能是数字字符串；别的形状一律返回 None（由调用处决定是报错还是跳过）。"""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and re.fullmatch(r"\d+", raw.strip()):
        return int(raw.strip())
    return None


def _norm_version(raw: object) -> str | None:
    """记录里的版本串去掉 `v` 前缀、`+build` 尾巴和首尾空白；`-beta.N` 这类预发布后缀保留。

    清单 / dl.json 的 version 常写成 `0.6.1+486228`（显示版本把 build 挂在 `+` 后面，见 ops/lib/variant_version.py），
    不剥掉这个尾巴的话，同一个版本会被判成「另一版」，撞号文案就会把 0.6.1 说成 0.6.1+486228。
    """
    if not isinstance(raw, str) or not raw.strip():
        return None
    return re.sub(r"\+\d+$", "", raw.strip().lstrip("vV")) or None


def _walk_pairs(obj: object, where: str = "") -> Iterator[tuple[str, object, object]]:
    """在清单 / dl.json 里找所有同时带 version 和 build 的格子。

    两种文件的结构不一样（dl.json 是 mac.zh / android.cn 这种多层嵌套，ota-manifest 是 <key> → 包条目），
    但「一个包条目 = version + build」这一对是共同的，所以按格子找，不按固定键路径找。
    """
    if isinstance(obj, dict):
        if "build" in obj and ("version" in obj or "ver" in obj):
            yield where, obj.get("version", obj.get("ver")), obj["build"]
            return  # 条目里再往下的 file / sha256 / size 不是新记录
        for k, val in obj.items():
            yield from _walk_pairs(val, f"{where}.{k}" if where else str(k))
        return
    if isinstance(obj, list):
        for i, val in enumerate(obj):
            yield from _walk_pairs(val, f"{where}[{i}]")


def _record_files() -> list[str]:
    """要查的记录文件清单：PAM_MANIFEST_RECORDS 给了就整份替换（空串 = 一条文件记录都不查）。"""
    raw = os.environ.get("PAM_MANIFEST_RECORDS")
    if raw is not None:
        return [x for x in (p.strip() for p in raw.split(os.pathsep)) if x]
    return [rel for rel, _ in RECORD_FILES]


def _file_records() -> list[Record]:
    """本地记录文件里的 (版本, build)。文件坏了直接报错——撞号判定的输入不能是一份看不懂的清单。"""
    out: list[Record] = []
    for rel in _record_files():
        path = Path(rel)
        path = path if path.is_absolute() else ROOT / rel
        if not path.is_file():
            continue
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise SystemExit(f"{rel} 不是合法 JSON（第 {e.lineno} 行 {e.msg}）：撞号判定要读它，先修好这份清单再发版")
        for where, ver, build in _walk_pairs(obj):
            b = _as_build(build)
            if b is None:
                raise SystemExit(f"{rel} 的 {where or '<根>'}：build 不是整数（{build!r}），清单写坏了，先修它")
            out.append(Record(rel, where or "<根>", _norm_version(ver), b))
    return out


def _changelog_records() -> tuple[list[Record], int]:
    """CHANGELOG 题头里的 `## [x.y.z+N]`。返回 (带 build 段的记录, 版本小节总数)。

    现在的小节只写版本（`## [0.6.1-beta.2] - 2026-12-05 …`），没有 build 段 —— 所以这里通常产出 0 条记录，
    只用来在摘要里报「看了几节」。同一版本号写进日志不等于发出去过，不能当撞号依据。
    """
    path = ROOT / "CHANGELOG.md"
    if not path.is_file():
        return [], 0
    out: list[Record] = []
    heads = 0
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        m = CHANGELOG_HEAD.match(line)
        if not m:
            continue
        heads += 1
        ver = m.group(1).strip()
        bm = BUILD_SUFFIX.search(ver)
        if bm:
            out.append(Record("CHANGELOG.md", f"第 {lineno} 行 [{ver}]", _norm_version(ver[: bm.start()]), int(bm.group(1))))
    return out, heads


def _tag_records() -> tuple[list[Record], int, str]:
    """只读本地 tag（`git tag --list`，不 fetch、不联网）。返回 (带 build 段的记录, tag 总数, 参与说明)。

    git 不可用 / 不是 git 仓库时明确降级：返回 0 条记录 + 一句原因，摘要里照原样打出来，
    这样「只查了本地文件」这件事在输出里看得见，不会让人以为 tag 也验过了。
    """
    if os.environ.get("PAM_MANIFEST_GIT", "").strip().lower() in {"0", "false", "no", "off"}:
        return [], 0, "git tag 未参与（PAM_MANIFEST_GIT=0）"
    git = shutil.which("git")
    if not git:
        return [], 0, "git tag 未参与（PATH 里没有 git）"
    try:
        # encoding 显式给 utf-8：text=True 走的是 locale 默认编码，Windows 上是 GBK，中文 tag / 报错会炸或被吃掉
        # （ops/ci/check_ratchets.sh 的 unspecified_encoding_calls 基线 0 就盯这一条）
        p = subprocess.run([git, "-C", str(ROOT), "tag", "--list"],
                           capture_output=True, text=True, encoding="utf-8", timeout=15)
    except (OSError, subprocess.SubprocessError) as e:
        return [], 0, f"git tag 未参与（调用 git 失败：{e.__class__.__name__}: {e}）"
    if p.returncode != 0:
        detail = (p.stderr or p.stdout).strip().splitlines()
        return [], 0, f"git tag 未参与（{detail[0] if detail else 'git tag --list 失败'}；不是 git 仓库？）"
    names = [ln.strip() for ln in p.stdout.splitlines() if ln.strip()]
    out: list[Record] = []
    for name in names:
        bm = BUILD_SUFFIX.search(name)
        if bm:
            out.append(Record(f"git tag {name}", "tag 名里的 build 段", _norm_version(name[: bm.start()]), int(bm.group(1))))
    return out, len(names), f"git tag {len(names)} 个"


def _records() -> tuple[list[Record], str]:
    """全部已发布记录 + 摘要里那句「已查：…」。"""
    files = _record_files()
    recs = _file_records()
    tags, tag_count, tag_note = _tag_records()
    recs += tags
    cl_recs, cl_heads = _changelog_records()
    recs += cl_recs
    seen = [rel for rel in files if (Path(rel) if Path(rel).is_absolute() else ROOT / rel).is_file()]
    parts = [*seen, tag_note]
    if cl_heads:
        parts.append(f"CHANGELOG {cl_heads} 节（带 build 段 {len(cl_recs)} 条）")
    return recs, "、".join(parts) if parts else "无"


def _conflicts(v: str, build: int, records: list[Record]) -> list[str]:
    """撞号判定。两条口径，任一条成立就是撞：

    ① build 号别处用过——客户端只比 build 的整数大小、不比版本串，同一个号对应两份不同产物时，
       装过旧包的人永远升不上来；站点上同号产物也会被覆盖。
    ② 同版本号发过更大的号——号倒退，线上不会升级（release_daheng_build.sh 的「推导值 ≤ 线上就取线上+1」
       就是同一件事的构建侧防线）。

    同一次发布会在清单里留好几格（dl.json 一个号写 10 个包：mac/windows/linux/android），
    所以按「文件 + 版本 + 号 + 原因」合并成一行，免得撞一次号刷十遍屏。
    """
    groups: dict[tuple[str, str | None, int, str], list[str]] = {}
    for r in records:
        same = r.version is not None and r.version == v
        if r.build == build:
            why = "同版本同号重发" if same else f"这个 build 号已经发给另一版 {r.version or '(记录里没写版本)'}"
            groups.setdefault((r.source, r.version, r.build, why), []).append(r.where)
        elif same and r.build > build:
            why = f"号倒退，线上不会升级（该版本已发过 build={r.build} > {build}）"
            groups.setdefault((r.source, r.version, r.build, why), []).append(r.where)
    bad: list[str] = []
    for (source, ver, b, why), wheres in groups.items():
        if len(wheres) == 1:
            where = f"（{wheres[0]}）"
        else:
            head = "、".join(wheres[:4]) + (f" 等 {len(wheres)} 处" if len(wheres) > 4 else "")
            where = f"（{head}）"
        bad.append(f"{source}{where}：version={ver or '未写'} build={b} — {why}")
    return bad


def _next_free(v: str, build: int, records: list[Record]) -> int:
    """从 build+1 起往上找第一个不撞号的空位（记录有限，撞号只可能落在记录里的具体值上，所以必然收敛）。"""
    cand = build + 1
    for _ in range(1_000_000):
        if not _conflicts(v, cand, records):
            return cand
        cand += 1
    raise SystemExit(f"build {build} 往上找了一百万个号全都撞号：记录里是不是有脏数据？先看上面的冲突来源")


def _resolve_build(given: str | None, records: list[Record]) -> tuple[int, str]:
    """build 号来源：--build > PAM_BUILD > 已发布记录里的最大号。都没有就用不了（用法错误，退出码 1）。

    没指定号时为什么不自己算一个新的：--check-unique 的活是「验一个号撞不撞」，不是发号。仓库里拿得到的号
    只有已发布记录里的那些，其中最大的那个正是最容易被误用的号（沿用上一轮的号重发一轮是最常见的事故），
    所以用它当候选：撞了会给建议号，正好把「这次该用哪个号」答出来。门禁里请显式传 --build/PAM_BUILD。
    """
    for raw, src in ((given, "--build"), (os.environ.get("PAM_BUILD"), "环境变量 PAM_BUILD")):
        if raw is None or not str(raw).strip():
            continue
        text = str(raw).strip()
        if not re.fullmatch(r"\d+", text) or int(text) < 1:
            raise SystemExit(f"{src}={text!r} 不是正整数 build 号：build 是 Android versionCode / macOS CFBundleVersion / OTA 比较用的整数，要 ≥ 1")
        return int(text), src
    if records:
        top = max(records, key=lambda r: r.build)
        return top.build, f"已发布记录里的最大号（{top.source}）"
    raise SystemExit(
        "需要 --build 或 PAM_BUILD：没给 build 号，仓库里也没有可用的已发布记录（dl.json / build/ota/*.json / git tag 都没有 build 段）\n"
        "改：python3 ops/ci/check_manifest_version.py --check-unique --build <N>（N 取这次真正要发的号）"
    )


def check_unique(given: str | None) -> int:
    """`--check-unique`：验 VERSION + build 撞不撞已发布记录。撞了打来源 + 建议号，退出码 3（EXIT_COLLISION）。

    VERSION 段数不对 / 记录坏 / 没号可用这三种由 version() / _records() / _resolve_build() 里的 SystemExit
    直接退出，退出码 1 —— 它们递增重试也解决不了，必须和撞号分开。
    """
    v = version()  # 段数口径（三段 / 四段）在 version() 里统一判，build 号得配一个能发出去的版本号
    records, checked = _records()
    build, src = _resolve_build(given, records)
    bad = _conflicts(v, build, records)
    if bad:
        print(f"撞号：VERSION {v} + build {build} 与已发布记录冲突（build 来源：{src}）", file=sys.stderr)
        for line in bad:
            print(f"  {line}", file=sys.stderr)
        nxt = _next_free(v, build, records)
        print(f"建议下一个可用 build：{nxt}", file=sys.stderr)
        print(f"（改：python3 ops/ci/check_manifest_version.py --check-unique --build {nxt}）", file=sys.stderr)
        return EXIT_COLLISION
    top = max((r.build for r in records), default=None)
    tail = f"；已发布最大 build {top}" if top is not None else "；记录里没有别的 build 号"
    print(f"VERSION {v} + build {build} 未撞号（build 来源：{src}）；已查：{checked}{tail}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="三份包 / App 版本号 == VERSION；--check-unique 另验 VERSION + build 撞不撞已发布记录",
        epilog=(
            "--check-unique 的已发布记录来源（存在才查，路径相对仓库根，与 cwd 无关）：\n"
            "  site/public/_site/dl.json（已部署下载页，version+build）\n"
            "  build/ota/ota-manifest.json、build/ota/ota-manifest.prev.json\n"
            "  build/ota-send/ota-manifest.json、build/ota-official/ota-manifest-official.json\n"
            "  dist/ota-manifest.json\n"
            "  git tag --list（只读本地，不 fetch；tag 名里的 +N / -bN 段才算 build 记录）\n"
            "  CHANGELOG.md（只有 `## [x.y.z+N]` 这种题头带 build 段的小节参与）\n"
            "不查 dist/beta-*/BETA_MANIFEST.json：本地 beta 产物不算已发布，算进去会让同一次重跑撞自己上一轮。\n"
            "build 号来源优先级：--build N > 环境变量 PAM_BUILD > 已发布记录里的最大号；都没有 = 用法错误，退出码 1。\n"
            "退出码：0 = 未撞号（stdout 一行摘要）；\n"
            "        3 = 撞号（stderr 打冲突来源 + 建议的下一个可用 build；调用方可以递增重试，ops/beta_build.sh 就按 3 递增）；\n"
            "        1 = 硬错误（VERSION 段数不对 / 记录 JSON 坏 / 记录里 build 不是整数 / 没给号也没有记录：递增解决不了）；\n"
            "        2 = argparse 的参数错（本脚本自己不返回 2）。\n"
            "测试隔离：PAM_MANIFEST_RECORDS=<路径列表>（整份替换记录文件清单，空串 = 不查文件记录）、PAM_MANIFEST_GIT=0（不查 tag）。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--write", action="store_true", help="按 VERSION 改这三处")
    ap.add_argument("--check-unique", action="store_true",
                    help="验 VERSION + build 有没有撞过已发布记录（撞号退出码 3，打冲突来源 + 建议的下一个可用号；"
                         "VERSION / 记录 / 用法错误退出码 1）")
    ap.add_argument("--build", metavar="N", help="配合 --check-unique：指定要验的 build 号（等价于环境变量 PAM_BUILD）")
    a = ap.parse_args(argv)
    if a.build is not None and not a.check_unique:
        print("--build 只跟 --check-unique 一起用：python3 ops/ci/check_manifest_version.py --check-unique --build N",
              file=sys.stderr)
        return EXIT_HARD_ERROR
    if a.check_unique and a.write:
        print("--check-unique 和 --write 别一起用：一个只读验号、一个改写版本号，分开跑", file=sys.stderr)
        return EXIT_HARD_ERROR
    if a.check_unique:
        return check_unique(a.build)
    v = version()
    if a.write:
        for line in write(v):
            print(line)
        return 0
    bad = check_all(v)
    for line in bad:
        print(line, file=sys.stderr)
    if bad:
        print(f"\n共 {len(bad)} 处不一致（改：python3 ops/ci/check_manifest_version.py --write）", file=sys.stderr)
        return EXIT_HARD_ERROR
    print(f"三份包 / App 版本号 == VERSION {v}（cli、web 用三段 {semver(v)}，Info.plist 用原文）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
