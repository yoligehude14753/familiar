#!/usr/bin/env python3
"""Android 资源引用完整性检查（纯静态，不跑 gradle）。

1) 扫 Kotlin 里所有 `R.<type>.<name>` 引用；
2) 按类型去 values(main/res/values) 与 values(global/res/values)（以及 res/<type>/ 目录）里查；
3) 报「引用了但资源里没有」（编译期会直接红）与「cn/global 文案键不一致」（英文版回退中文）。

用法：
  python3 scripts/check_android_res.py                      # 全仓
  python3 scripts/check_android_res.py --only-file ui/ChatScreen.kt --only-file ui/JoinScan.kt
"""
import glob
import os
import re
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
SRC = os.path.join(ROOT, "android", "app", "src")
VAL_CN = os.path.join(SRC, "main", "res", "values")
VAL_GLOBAL = os.path.join(SRC, "global", "res", "values")
GRADLE = os.path.join(ROOT, "android", "app", "build.gradle.kts")

TAG_RE = re.compile(r'<([A-Za-z][\w-]*)\s+[^>]*name="([^"]+)"')
REF_RE = re.compile(r'\bR\.(string|array|plurals|drawable|mipmap|xml|color|dimen|integer|bool|style|font|raw)\.([A-Za-z0-9_]+)')
RESVAL_RE = re.compile(r'resValue\(\s*"(\w+)"\s*,\s*"([\w.]+)"')

# 反射 / 动态拼名字的地方（L.kt 按字符串取资源 id），静态查不到，跳过
DYNAMIC_FILES = {"main/java/dev/yoli/pam/L.kt"}


def load_values(d):
    tables = {}
    for f in sorted(glob.glob(os.path.join(d, "*.xml"))):
        for kind, name in TAG_RE.findall(open(f, encoding="utf-8").read()):
            k = {"string-array": "array"}.get(kind, kind)
            tables.setdefault(k, set()).add(name)
            if kind == "style":                       # <style name="Theme.Pam.Dark"> → R.style.Theme_Pam_Dark
                tables[k].add(name.replace(".", "_"))
    return tables


def file_pool(kind):
    """res/<kind>/ 与 res/<kind>-<qualifier>/ 里的文件名（drawable / xml / font / raw / mipmap）"""
    out = set()
    for d in ("main/res", "global/res"):
        for p in glob.glob(os.path.join(SRC, d, kind, "*")) + glob.glob(os.path.join(SRC, d, kind + "-*", "*")):
            base = os.path.basename(p)
            out.add(base.split(".")[0])
    return out


def kotlin_files(only):
    if only:
        return [os.path.join(SRC, "main/java/dev/yoli/pam", f) for f in only]
    files = []
    for root in ("main/java", "global/java", "test"):
        files += glob.glob(os.path.join(SRC, root, "**", "*.kt"), recursive=True)
    return files


def main():
    only = [sys.argv[i + 1] for i, a in enumerate(sys.argv) if a == "--only-file"]
    cn = load_values(VAL_CN)
    gb = load_values(VAL_GLOBAL)
    resval = set()
    if os.path.exists(GRADLE):
        for _, name in RESVAL_RE.findall(open(GRADLE, encoding="utf-8").read()):
            resval.add(name)

    refs, dynamic = {}, []
    for f in kotlin_files(only):
        rel = os.path.relpath(f, SRC)
        if rel.replace(os.sep, "/") in DYNAMIC_FILES:
            dynamic.append(rel)
            continue
        for m in REF_RE.finditer(open(f, encoding="utf-8").read()):
            refs.setdefault((m.group(1), m.group(2)), set()).add("ui/" + os.path.basename(f) if only else rel)

    missing = []
    for (kind, name), files in sorted(refs.items()):
        pool = set(cn.get(kind, set())) | set(gb.get(kind, set()))
        pool |= file_pool(kind)
        if kind == "string":
            pool |= resval
        if len(name) <= 2 and name not in pool:   # L.kt 那类按一位字母动态取
            continue
        if name not in pool:
            missing.append((kind, name, sorted(files)))

    cn_s, gb_s = cn.get("string", set()), gb.get("string", set())
    print("扫描文件        :", len(kotlin_files(only)), "（跳过动态:", len(dynamic), "）")
    print("R.* 引用条目    :", len(refs))
    print("资源缺失        :", len(missing), "（0 = 全部能编过）")
    for kind, name, files in missing:
        print(f"  - R.{kind}.{name}  <- {', '.join(files[:3])}")
    print("cn 有 / global 缺:", len(cn_s - gb_s), sorted(cn_s - gb_s)[:8])
    print("global 有 / cn 缺:", len(gb_s - cn_s), sorted(gb_s - cn_s)[:8])
    return 0 if not missing and not (cn_s - gb_s) and not (gb_s - cn_s) else 1


if __name__ == "__main__":
    sys.exit(main())
