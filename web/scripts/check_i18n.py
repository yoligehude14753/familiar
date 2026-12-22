#!/usr/bin/env python3
# ruff: noqa: E702 —— 扫描器的状态机一行一步（`depth += 1; i += 1; continue`），拆成三行反而更难和上面的分支对照；仓库 CI 的 ruff 只跑 core/src/pam，这里留着是为了手动跑时干净。
"""i18n 构建期门禁（UI 根治 spec §5.1 / F-11）：缺译、占位符错配、@@ 语境键、孤儿 key。

做什么
  1. 剔除注释后扫描 web/src/**/*.{ts,tsx} 里的 t('…') / tr('…') 字面量（tr 是 import { t as tr } 的别名）；
  2. 与 web/src/i18n/en.ts 的 key 集合比对：代码用了但字典没有 = 缺译（error，退出码非零）；
  3. 每条 key 的 {0}{1}… 占位符集合必须与英文值一致（error，防止运行期替换错位）；
  4. 代码里的 'xx@@ctx' 必须在 en.ts 里精确存在（error，防止拼错语境后缀静默回退）；
  5. 孤儿 key（字典里有、字面量里没用的）与 web/src/i18n/dynamicKeys.allowlist.json 比对：
     登记在 allowlist 里的（动态拼接 / 单位词 / 非 t() 字面量复用）不再提示，其余输出 warning 待人工确认。
     孤儿默认只 warning（不阻断），--strict-orphans 时算 error。

怎么跑
  python3 web/scripts/check_i18n.py                 # 门禁：缺译/占位符/@@ 有错即非零退出
  python3 web/scripts/check_i18n.py --strict-orphans # 孤儿 key 也算错（CI 收紧后用）
  python3 web/scripts/check_i18n.py --verbose        # 把 allowlist 命中的孤儿也打出来
  python3 web/scripts/check_i18n.py --json           # 机器可读，给别的脚本/测试用

选项
  --root DIR   仓库根（默认从脚本位置推：<root>/web/scripts/check_i18n.py）
  --limit N    每类最多打 N 条（默认 40；0 = 不限）
退出码：0 通过（可能有 warning）；1 有 error；2 脚本自身出错（找不到字典、字典解析失败等）
需要：python3.9+，无第三方依赖。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

SCAN_SUFFIXES = (".ts", ".tsx")
CALL_RE = re.compile(r"(?<![\w$.])(t|tr)\(\s*(['\"])((?:\\.|(?!\2)[^\\\n])*)\2")
PLACEHOLDER_RE = re.compile(r"\{(\d+)\}")
SKIP_FILES = {"i18n/en.ts"}  # 字典自己不算调用点


# ---------- 源码遮罩 ----------

REGEX_PREV = set("(,=:[!&|?{};+-*%~^<>")
REGEX_KEYWORDS = ("return", "typeof", "case", "in", "of", "new", "delete", "void", "instanceof", "yield", "await")


def _regex_allowed(text: str, i: int) -> bool:
    """i 指着 '/'：靠前一个非空白 token 猜它是不是正则字面量的开头（而不是除号）。"""
    j = i - 1
    while j >= 0 and text[j] in " \t\r\n":
        j -= 1
    if j < 0:
        return True
    if text[j] in REGEX_PREV:
        return True
    k = j
    while k >= 0 and (text[k].isalnum() or text[k] in "_$"):
        k -= 1
    return text[k + 1:j + 1] in REGEX_KEYWORDS


def mask_source(text: str, blank_strings: bool = False) -> str:
    """把注释 / 模板串 / 正则字面量的内容替换成空格，保留长度与换行（字符偏移不变）。

    blank_strings=False 时保留 '…' / "…" 的内容（check_i18n 要读 key 原文，check_ui_invariants 要认 'Escape'）；
    模板串与正则字面量一律抹掉（ArtifactView 往 iframe 注入的 <script> 就在模板串里，不能当成宿主代码）。
    模板串里的 ${…} 插值当代码继续扫，所以 t(`…${x}`) 里的调用不会漏。
    """
    out = list(text)
    i, n = 0, len(text)
    mode = "code"
    quote = ""
    frames: list[int] = []  # 每层 ${…} 的花括号深度；非空说明当前 code 其实在模板串插值里

    def blank(pos: int) -> None:
        if pos < n and text[pos] != "\n":
            out[pos] = " "

    while i < n:
        c = text[i]
        if mode == "code":
            if frames:
                if c == "}":
                    if frames[-1] == 0:
                        frames.pop(); mode = "tpl"; blank(i); i += 1; continue
                    frames[-1] -= 1
                    i += 1; continue
                if c == "{":
                    frames[-1] += 1
                    i += 1; continue
            if c in "\"'":
                quote, mode = c, "str"; i += 1; continue
            if c == "`":
                mode = "tpl"; blank(i); i += 1; continue
            if c == "/" and i + 1 < n and text[i + 1] == "/":
                mode = "line"; blank(i); blank(i + 1); i += 2; continue
            if c == "/" and i + 1 < n and text[i + 1] == "*":
                mode = "block"; blank(i); blank(i + 1); i += 2; continue
            if c == "/" and _regex_allowed(text, i):
                # JSX 的 `</div>` 与自闭合 `/>`（`<Icon … />{t()}`）：都不是正则字面量
                j = i - 1
                while j >= 0 and text[j] in " \t\r\n":
                    j -= 1
                nxt = text[i + 1] if i + 1 < n else ""
                jsx_edge = nxt == ">" or (j >= 0 and text[j] == "<" and (nxt.isalpha() or nxt == ">"))
                if not jsx_edge:
                    mode = "regex"; blank(i); i += 1; continue
                i += 1; continue
            i += 1; continue
        if mode == "str":
            if c == "\\":
                if blank_strings:
                    blank(i); blank(i + 1)
                i += 2; continue
            if c == quote:
                mode = "code"
                i += 1; continue
            if blank_strings:
                blank(i)
            i += 1; continue
        if mode == "tpl":
            if c == "\\":
                blank(i); blank(i + 1); i += 2; continue
            if c == "`":
                mode = "code"; blank(i); i += 1; continue
            if c == "$" and i + 1 < n and text[i + 1] == "{":
                blank(i); blank(i + 1); frames.append(0); mode = "code"; i += 2; continue
            blank(i); i += 1; continue
        if mode == "regex":
            if c == "\\":
                blank(i); blank(i + 1); i += 2; continue
            if c == "\n":  # 正则不跨行：这是个除号，退回代码态
                mode = "code"; i += 1; continue
            if c == "[":
                blank(i); i += 1
                while i < n and text[i] != "]" and text[i] != "\n":
                    if text[i] == "\\":
                        blank(i); blank(i + 1); i += 2; continue
                    blank(i); i += 1
                if i < n and text[i] == "]":
                    blank(i); i += 1
                continue
            if c == "/":
                mode = "code"; blank(i); i += 1; continue
            blank(i); i += 1; continue
        if mode == "line":
            if c == "\n":
                mode = "code"
            else:
                blank(i)
            i += 1; continue
        if mode == "block":
            if c == "*" and i + 1 < n and text[i + 1] == "/":
                mode = "code"; blank(i); blank(i + 1); i += 2; continue
            blank(i); i += 1; continue
    return "".join(out)


def mask_comments(text: str) -> str:
    """i18n 扫描用：注释 / 模板串 / 正则的内容抹掉，'…' 原文保留（要读 key）；模板串 ${…} 里的调用照样扫。"""
    return mask_source(text)


def tokenize(masked: str):
    """极简分词：产出 (kind, value, offset)，kind ∈ str / tpl / ident / punct。"""
    toks = []
    i, n = 0, len(masked)
    while i < n:
        c = masked[i]
        if c.isspace():  # 空白不进 token 流，str ':' str 才相邻
            i += 1; continue
        if c in "\"'":
            q, j, buf = c, i + 1, []
            while j < n:
                if masked[j] == "\\":
                    buf.append(masked[j:j + 2]); j += 2; continue
                if masked[j] == q:
                    break
                buf.append(masked[j]); j += 1
            toks.append(("str", "".join(buf), i)); i = j + 1; continue
        if c == "`":
            j = i + 1
            while j < n:
                if masked[j] == "\\":
                    j += 2; continue
                if masked[j] == "`":
                    break
                j += 1
            toks.append(("tpl", masked[i + 1:j], i)); i = j + 1; continue
        if c.isalnum() or c in "_$":
            j = i
            while j < n and (masked[j].isalnum() or masked[j] in "_$"):
                j += 1
            toks.append(("ident", masked[i:j], i)); i = j; continue
        toks.append(("punct", c, i)); i += 1
    return toks


@dataclass(frozen=True)
class Entry:
    """en.ts 的一条：key、英文值、在字典里的行号。"""
    key: str
    value: str
    line: int


@dataclass(frozen=True)
class Usage:
    """一个调用点：key、相对仓库根的路径、行号、调用的函数名（t / tr）、额外实参个数。"""
    key: str
    path: str
    line: int
    callee: str
    argc: int | None  # t('k', a, b) → 2；用到展开或没法静态数清时为 None


def count_args(masked: str, start: int) -> int | None:
    """从 key 字面量之后的下标起，数 key 之后还有几个顶层实参（遇到 t( 的 ) 结束）。

    跳过字符串/模板/嵌套括号；`...` 展开返回 None（静态数不清，交给人工判断）。
    """
    i, n = start, len(masked)
    depth = 0
    commas = 0
    seen_value = False
    while i < n:
        c = masked[i]
        if c in "\"'":
            q, j = c, i + 1
            while j < n:
                if masked[j] == "\\":
                    j += 2; continue
                if masked[j] == q:
                    break
                j += 1
            if depth == 0:
                seen_value = True
            i = j + 1; continue
        if c == "`":
            j = i + 1
            while j < n:
                if masked[j] == "\\":
                    j += 2; continue
                if masked[j] == "`":
                    break
                j += 1
            if depth == 0:
                seen_value = True
            i = j + 1; continue
        if c in "([{":
            depth += 1; seen_value = True; i += 1; continue
        if c in ")]}":
            if depth == 0:  # 收口到 t( 的 )
                return commas - (0 if (seen_value or commas == 0) else 1)
            depth -= 1; i += 1; continue
        if c == "," and depth == 0:
            commas += 1; seen_value = False; i += 1; continue
        if masked[i:i + 3] == "...":
            return None
        if not c.isspace():
            seen_value = True
        i += 1
    return None


# ---------- 读取 en.ts ----------

def parse_en_dict(path: Path, root: Path) -> dict[str, Entry]:
    text = path.read_text(encoding="utf-8")
    masked = mask_comments(text)
    toks = tokenize(masked)
    entries: dict[str, Entry] = {}
    dups: list[tuple[str, int]] = []
    for a, b, c in zip(toks, toks[1:], toks[2:]):
        if a[0] == "str" and b == ("punct", ":", b[2]) and c[0] in ("str", "tpl"):
            key, value = a[1], c[1]
            line = text.count("\n", 0, a[2]) + 1
            if key in entries:
                dups.append((key, line))
                continue
            entries[key] = Entry(key, value, line)
    if dups:
        rel = path.relative_to(root)
        for key, line in dups:
            print(f"{rel}:{line}: [ERROR] 字典里 key 重复定义：{key!r}", file=sys.stderr)
        raise SystemExit(1)
    if not entries:
        print(f"{path}: [ERROR] 没解析出任何 key，字典格式变了？", file=sys.stderr)
        raise SystemExit(2)
    return entries


# ---------- 扫描调用点 ----------

def scan_usage(root: Path, web: Path) -> list[Usage]:
    src = web / "src"
    usages: list[Usage] = []
    for path in sorted(src.rglob("*")):
        if not path.is_file() or path.suffix not in SCAN_SUFFIXES:
            continue
        rel = path.relative_to(src).as_posix()
        if rel in SKIP_FILES:
            continue
        text = path.read_text(encoding="utf-8")
        masked = mask_comments(text)
        for m in CALL_RE.finditer(masked):
            usages.append(Usage(
                key=m.group(3),
                path=(path.relative_to(root)).as_posix(),
                line=text.count("\n", 0, m.start()) + 1,
                callee=m.group(1),
                argc=count_args(masked, m.end()),
            ))
    return usages


# ---------- 检查 ----------

def placeholders(s: str) -> list[int]:
    """{0}{1}… 的位置下标集合，按数值排序（同一个下标写两次只算一次）。"""
    return sorted({int(x) for x in PLACEHOLDER_RE.findall(s)})


def load_allowlist(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        print(f"[ERROR] {path}: JSON 解析失败（{e}）", file=sys.stderr)
        raise SystemExit(2) from e
    items = data.get("entries", data if isinstance(data, list) else [])
    out: dict[str, dict] = {}
    for it in items:
        key = it["key"] if isinstance(it, dict) else str(it)
        out[key] = it if isinstance(it, dict) else {"key": key}
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(add_help=True, description="i18n 构建期门禁")
    ap.add_argument("--root", default=None, help="仓库根目录")
    ap.add_argument("--limit", type=int, default=40, help="每类最多输出多少条（0 = 不限）")
    ap.add_argument("--strict-orphans", action="store_true", help="孤儿 key 也算 error")
    ap.add_argument("--verbose", action="store_true", help="allowlist 命中的孤儿也打出来")
    ap.add_argument("--json", action="store_true", help="输出 JSON 报告")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve() if args.root else Path(__file__).resolve().parents[2]
    web = root / "web"
    en_path = web / "src" / "i18n" / "en.ts"
    allow_path = web / "src" / "i18n" / "dynamicKeys.allowlist.json"
    if not en_path.exists():
        print(f"[ERROR] 找不到字典：{en_path}", file=sys.stderr)
        return 2
    if not (web / "src").is_dir():
        print(f"[ERROR] 找不到源码目录：{web / 'src'}", file=sys.stderr)
        return 2

    en = parse_en_dict(en_path, root)
    usages = scan_usage(root, web)
    allow = load_allowlist(allow_path)

    used: dict[str, list[Usage]] = {}
    for u in usages:
        used.setdefault(u.key, []).append(u)

    errors: list[str] = []
    warnings: list[str] = []

    # 1) 缺译：用到了但字典没有（@@ 语境键单独报，说法更具体，不重复报两遍）
    missing = sorted(k for k in used if k not in en)
    at_missing = [k for k in missing if "@@" in k]
    for key in missing:
        if key in at_missing:
            continue
        for u in used[key][:3]:
            errors.append(f"{u.path}:{u.line}: 缺译 key {key!r}（{u.callee} 调用；en.ts 里没有这条，运行时会静默回退中文）")

    # 2) 占位符一致性
    #    key 声明的是中文原文里的位序；英文值允许重排、也允许用调用点多传的位（如 {0}月{1}日 → '{2} {1}'，第 3 个参数是月份名）。
    #    真正会出事的是「英文值用到的位 >= 调用点实际传的参数量」→ 运行期替换成空串，这类算 error；
    #    位集合不一致但调用点都传得到 → 只记为提示（--verbose 才打）。
    rel_en = en_path.relative_to(root).as_posix()
    arg_counts: dict[str, set[int]] = {}
    for key, items in used.items():
        arg_counts[key] = {u.argc for u in items if u.argc is not None}
    bad_ph: list[str] = []
    reorder: list[str] = []
    for key, entry in en.items():
        kp, vp = placeholders(key.split("@@")[0]), placeholders(entry.value)
        if kp == vp:
            continue
        if not vp:
            bad_ph.append(f"{rel_en}:{entry.line}: 占位符丢失 key {key!r}：key 里有 {kp}，英文值 {entry.value!r} 一个都没用（这些内容会被静默丢掉）")
            continue
        counts = arg_counts.get(key, set())
        if not counts:  # 没有字面量调用点：孤儿，交给第 4 项单独报
            reorder.append(f"{rel_en}:{entry.line}: 占位符与 key 不一致（无字面量调用点，无法核对实参）key {key!r}：key {kp} / 值 {vp}")
            continue
        if any(c <= max(vp) for c in counts):
            short = sorted(c for c in counts if c <= max(vp))
            bad_ph.append(
                f"{rel_en}:{entry.line}: 占位符越界 key {key!r}：英文值 {entry.value!r} 用到 {{{max(vp)}}}，"
                f"但调用点只传 {short} 个参数（运行期会替换成空串）"
            )
            continue
        reorder.append(f"{rel_en}:{entry.line}: 占位符重排 key {key!r}：key {kp} / 值 {vp}（调用点补了多出来的参数，运行期没问题）")
    errors.extend(bad_ph)

    # 3) @@ 语境键：代码里写的必须精确存在
    at_keys = sorted({k for k in used if "@@" in k})
    for key in at_missing:
        base = key.split("@@")[0]
        hint = "（裸 key 在字典里存在，缺的是语境后缀）" if base in en else "（裸 key 也没有）"
        for u in used[key][:3]:
            errors.append(f"{u.path}:{u.line}: 缺译 + @@ 语境键 {key!r} 在 en.ts 里不存在{hint}")
    for key, entry in en.items():
        if "@@" in key and not key.split("@@")[0].strip():
            errors.append(f"{rel_en}:{entry.line}: @@ 语境键 {key!r} 的语境前部分是空的")

    # 4) 孤儿 key 治理
    orphans = sorted(k for k in en if k not in used)
    allow_hit = [k for k in orphans if k in allow]
    unconfirmed = [k for k in orphans if k not in allow]
    stale = sorted(k for k in allow if k not in orphans)
    for key in unconfirmed:
        e = en[key]
        warnings.append(f"{rel_en}:{e.line}: 孤儿 key {key!r} 没有任何 t()/tr() 字面量引用（待人工确认：动态引用 → 加进 allowlist；确认废弃 → 删掉这条）")
    for key in stale:
        errors.append(
            f"{allow_path.relative_to(root).as_posix()}: allowlist 里的 {key!r} 已经不是孤儿（要么已经被 t() 引用，要么字典里已删），请从 allowlist 删掉"
        )
    if args.strict_orphans:
        errors.extend(w for w in warnings if "孤儿 key" in w)
        warnings = [w for w in warnings if "孤儿 key" not in w]

    # ---------- 输出 ----------
    def dump(items: list[str]) -> list[str]:
        if args.limit and len(items) > args.limit:
            return items[:args.limit] + [f"… 还有 {len(items) - args.limit} 条（--limit 0 看全部）"]
        return items

    ok = not errors
    if args.json:
        print(json.dumps({
            "ok": ok,
            "dictKeys": len(en),
            "usedKeys": len(used),
            "callSites": len(usages),
            "missing": missing,
            "placeholderErrors": bad_ph,
            "placeholderReorders": reorder,
            "contextKeys": at_keys,
            "orphans": {"total": len(orphans), "allowlisted": allow_hit, "unconfirmed": unconfirmed, "staleAllowlist": stale},
            "errors": errors,
            "warnings": warnings,
        }, ensure_ascii=False, indent=1))
        return 0 if ok else 1

    print(f"i18n 门禁：字典 {len(en)} 条 / 调用点 {len(usages)} 处（{len(used)} 个 key）/ 缺译 {len(missing)} / 占位符错配 {len(bad_ph)} / @@ 键 {len(at_keys)}")
    if args.verbose and reorder:
        print(f"占位符重排（合法，英文值重排了位序或用到多传的参数）：{len(reorder)} 条")
        for line in reorder:
            print(f"  [INFO] {line}")
    print(f"孤儿 key：{len(orphans)}（allowlist 命中 {len(allow_hit)}，待人工确认 {len(unconfirmed)}）")
    if args.verbose:
        by_reason: dict[str, list[str]] = {}
        for key in allow_hit:
            reason = str(allow[key].get("reason", "?"))
            by_reason.setdefault(reason, []).append(key)
        for reason, keys in sorted(by_reason.items()):
            print(f"  [allowlist:{reason}] {len(keys)} 条：" + "、".join(keys[:12]) + ("…" if len(keys) > 12 else ""))
    for line in dump(errors):
        print(f"[ERROR] {line}")
    for line in dump(warnings):
        print(f"[WARN]  {line}")
    if ok:
        print("通过：0 缺译、0 占位符错配、0 @@ 键错误" + (f"；孤儿 key {len(unconfirmed)} 条只 warning" if warnings else ""))
    else:
        print(f"失败：{len(errors)} 个 error")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
