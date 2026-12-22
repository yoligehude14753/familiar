#!/usr/bin/env python3
# 治理版迭代版本规则：ops/variants.json 的 version_suffix.gov = "-gov.N"，N = 当前冻结线要打的 rcN-gov 标签号（rc1→gov.1、rc2→gov.2…）；version_base 是治理版显示版本的基础号。
# 用法：
#   variant_version.py <变体> [基础版本]   打印显示版本（基础版本默认 version_base[变体]，没有再用仓库 VERSION；加 version_suffix[变体]）
#   variant_version.py --suffix <变体>      只打印后缀
#   variant_version.py --base <变体>        只打印基础版本
#   variant_version.py --rc                 打印当前冻结线对应的标签名（rc3-gov）
#   variant_version.py --set-rc N           把后缀改成 -gov.N（N 必须大于当前值；打 rcN-gov 标签前的冻结提交里做）
#   variant_version.py --check-rc [ref]     ref（默认 HEAD）上若已有 rcN-gov 标签，N 必须等于表里的后缀号，否则退出 1
#
# 【版本号格式的唯一权威定义在本文件的「版本号格式」一节】x.y.z[.n]：x.y.z 是发版线，n 是这条线上的修复版序号（可缺省，≥1）。
# 所有要判断「是不是合法版本号 / 谁大 / 下一个是谁 / 映射成三段」的地方（release_seq.sh、release_now.sh、release_daheng_build.sh、scripts/release.sh、
# build_win.mjs、测试）都从这里取或用同一份用例 ops/lib/version_cases.json 对表，不再各写一个正则：
#   variant_version.py --check <版本>        核心格式 x.y.z[.n] 合法退出 0，否则退出 2（打印原因）
#   variant_version.py --check-tag <版本>    同上，另允许 -预发布后缀（scripts/release.sh 的 tag 用）
#   variant_version.py --key <版本>          打印比较键 x.y.z.n（缺省 n 记 0）
#   variant_version.py --semver3 <显示版本>  显示版本（可带 -gov.N 后缀、+build）映射成 NSIS / electron-builder 要的 x.y.z
#   variant_version.py --next <VERSION文件> [计数器文件]   发版显示版本号（release_seq.sh next 调它）
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TABLE = ROOT / "ops" / "variants.json"


# ───────── 版本号格式（唯一权威）─────────
# 核心格式 x.y.z[.n]：每段无前导零的非负整数；n 是修复版序号，可缺省，出现时 ≥1（x.y.z.0 与 x.y.z 同义，不允许两种写法）。
# 大小：按 (x, y, z, n) 逐段数值比较，缺省 n 记 0，所以 0.4.0 < 0.4.0.1 < 0.4.0.2 < 0.4.1；字符串比较不可靠（0.4.0.10 < 0.4.0.9）。
# 发版线：x.y.z。三段 VERSION 表示该线已发出，next 给 x.y.(z+1)；四段 VERSION 表示「本线要发的修复版就是它」，next 给 VERSION 自己（计数器已发到它或更高则 +1）。
# 平台映射（只有版本号显示串可以带四段，凡是要求整数 / 三段的字段都不吃它）：
#   显示串 versionName / CFBundleShortVersionString / web 关于页 / manifest.version / core BUILD_INFO：原样 x.y.z[.n][-gov.N]+build
#   Android versionCode、macOS CFBundleVersion、OTA 比较：只用整数 PAM_BUILD（与版本串无关，新旧永远比 build）
#   Windows package.json / electron-builder / NSIS 的 semver：semver3() = 前三段 x.y.z（semver 工具拒绝四段）；完整显示串进 build-info.json 与 display-version.nsh
_SEG = r"(?:0|[1-9]\d*)"
CORE_RE = re.compile(rf"({_SEG})\.({_SEG})\.({_SEG})(?:\.([1-9]\d*))?")
_PRE = r"(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)"
DISPLAY_RE = re.compile(rf"({_SEG})\.({_SEG})\.({_SEG})(?:\.([1-9]\d*))?{_PRE}?(?:\+\d+)?")
TAG_RE = re.compile(rf"{CORE_RE.pattern}{_PRE}?")


def parse(version: str) -> tuple[int, int, int, int]:
    """核心格式 → (x, y, z, n)，缺省 n 为 0；不合法抛 ValueError。"""
    m = CORE_RE.fullmatch(version or "")
    if not m:
        raise ValueError(f"版本号 {version!r} 不是 x.y.z 或 x.y.z.n（每段无前导零的整数，n≥1，不带 v 前缀 / 后缀）")
    return tuple(int(g or 0) for g in m.groups())  # type: ignore[return-value]


def semver3(display: str) -> str:
    """显示版本（x.y.z[.n][-后缀][+build]）→ x.y.z，给 NSIS / electron-builder 的 semver 用。"""
    m = DISPLAY_RE.fullmatch(display or "")
    if not m:
        raise ValueError(f"版本号 {display!r} 不是 x.y.z[.n][-后缀][+build]")
    return ".".join(m.groups()[:3])


def next_display(version: str, last: str = "") -> str:
    """发版显示版本号。version = VERSION 文件内容，last = 发版计数器上一个发出去的号（可空）。规则见上面「发版线」。"""
    x, y, z, n = parse(version)
    try:
        lx, ly, lz, ln = parse(last) if last else (-1, 0, 0, 0)
    except ValueError:
        lx, ly, lz, ln = (-1, 0, 0, 0)  # 计数器内容坏了按没有处理（同旧行为：不匹配任何分支）
    if n:  # 四段：VERSION 就是本线要发的修复版
        if (lx, ly, lz) == (x, y, z) and ln >= n:
            return f"{x}.{y}.{z}.{ln + 1}"
        return f"{x}.{y}.{z}.{n}"
    # 三段：计数器是四段且在同一 x.y、补丁不低于 VERSION → 末位 +1；计数器是三段同样接着加；否则从 VERSION 补丁 +1
    if ln and (lx, ly) == (x, y) and lz >= z:
        return f"{x}.{y}.{lz}.{ln + 1}"
    if lx >= 0 and not ln and (lx, ly) == (x, y) and lz >= z:
        z = lz
    return f"{x}.{y}.{z + 1}"


def _table() -> dict:
    return json.loads(TABLE.read_text(encoding="utf-8"))


def suffix(variant: str) -> str:
    return _table().get("version_suffix", {}).get(variant, "")


def base(variant: str) -> str:
    return _table().get("version_base", {}).get(variant) or (ROOT / "VERSION").read_text(encoding="utf-8").strip()


def display_version(variant: str, base_version: str = "") -> str:
    return (base_version or base(variant)) + suffix(variant)


def rc_number() -> int:
    m = re.fullmatch(r"-gov\.(\d+)", suffix("gov"))
    if not m:
        raise SystemExit(f"version_suffix.gov 不是 -gov.N：{suffix('gov')!r}")
    return int(m.group(1))


def set_rc(n: int) -> None:
    if n <= rc_number():
        raise SystemExit(f"rc 号只增不减：当前 {rc_number()}，要设 {n}")
    text = TABLE.read_text(encoding="utf-8")
    new = re.sub(r'("gov":\s*")-gov\.\d+(")', rf"\g<1>-gov.{n}\2", text, count=1)
    if new == text:
        raise SystemExit("variants.json 里没找到 version_suffix.gov")
    TABLE.write_text(new, encoding="utf-8")


def check_rc(ref: str) -> int:
    tags = subprocess.run(["git", "-C", str(ROOT), "tag", "--points-at", ref], capture_output=True, text=True, encoding="utf-8").stdout.split()
    bad = [t for t in tags if (m := re.fullmatch(r"rc(\d+)-gov", t)) and int(m.group(1)) != rc_number()]
    for t in bad:
        print(f"标签 {t} 与 version_suffix.gov={suffix('gov')} 不一致", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["--suffix"]:
        print(suffix(a[1]))
    elif a[:1] == ["--base"]:
        print(base(a[1]))
    elif a[:1] == ["--rc"]:
        print(f"rc{rc_number()}-gov")
    elif a[:1] == ["--set-rc"]:
        set_rc(int(a[1]))
    elif a[:1] in (["--check"], ["--check-tag"]):
        v = a[1] if len(a) > 1 else ""
        if not (TAG_RE if a[0] == "--check-tag" else CORE_RE).fullmatch(v):
            print(f"版本号 {v!r} 不是 x.y.z[.n]{'[-预发布]' if a[0] == '--check-tag' else ''}（每段无前导零的整数，n≥1，不带 v 前缀）", file=sys.stderr)
            sys.exit(2)
    elif a[:1] == ["--key"]:
        print(".".join(map(str, parse(a[1]))))
    elif a[:1] == ["--semver3"]:
        print(semver3(a[1]))
    elif a[:1] == ["--next"]:
        vf = Path(a[1])
        sf = Path(a[2]) if len(a) > 2 else None
        try:
            print(next_display(vf.read_text(encoding="utf-8").strip(), sf.read_text(encoding="utf-8").strip() if sf and sf.is_file() else ""))
        except ValueError as e:
            print(f"VERSION 不合法：{e}", file=sys.stderr)
            sys.exit(2)
    elif a[:1] == ["--check-rc"]:
        sys.exit(check_rc(a[1] if len(a) > 1 else "HEAD"))
    else:
        print(display_version(a[0] if a else "", a[1] if len(a) > 1 else ""))
