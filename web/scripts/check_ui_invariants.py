#!/usr/bin/env python3
# ruff: noqa: E702 —— 扫描器的状态机一行一步（`depth += 1; i += 1; continue`），拆成三行反而更难和上面的分支对照；仓库 CI 的 ruff 只跑 core/src/pam，这里留着是为了手动跑时干净。
"""UI 架构反模式静态门禁（UI 根治 spec §5.2）：散落 Esc 监听 / 直写 hash / 业务页 history.back / Core↔Registry 行契约。

三条规则（白名单见 WHITELIST）
  R1 esc-listener        禁止在 window / document 上注册 keydown / keyup / keypress 里处理 Escape（唯一监听器只能长在
                         lib/layerManager.ts）；元素级 addEventListener('keydown', …) 处理 Escape 一样算违规。
  R2 esc-element-handler 禁止在 JSX 上写 onKeyDown / onKeyUp / onKeyPress 处理 Escape 来关浮层（应改 useLayer / useEscapeConsumer）。
  R3 hash-write          禁止业务代码直接写 location.hash = …（统一走 lib/router.ts 的 push/replace）。
  R4 history-back        禁止业务页直接调 history.back()（统一走 router.back(fallback)，否则会跳出应用 / 历史反向）。
  R5 settings-contract   core/src/pam/modules/settings_rows.toml 里 platforms 含 all / web（缺省视为 all）的 row key
                         必须在 web/src/lib/settingsRegistry.ts 的 SETTINGS_ROW_SPECS 里出现；subpage 必须有 component。
                         （settingsRegistry.ts 由并行任务产出，文件不存在时这条跳过并注明。）

怎么跑
  python3 web/scripts/check_ui_invariants.py                 # 全量：列出当前所有违规（迁移期的预期失败清单）
  python3 web/scripts/check_ui_invariants.py --baseline      # 只报 baseline 里没有的新增违规（迁移期给 CI 用）
  python3 web/scripts/check_ui_invariants.py --write-baseline # 把当前违规写进 scripts/ui_invariants_baseline.txt
  python3 web/scripts/check_ui_invariants.py --rule esc-listener,hash-write --limit 0

选项
  --root DIR        仓库根（默认从脚本位置推：<root>/web/scripts/check_ui_invariants.py）
  --baseline        读 baseline，只报新增（baseline 不存在时先写一份再放行，输出会说明）
  --write-baseline  用当前违规重写 baseline
  --rule LIST       只跑指定规则（逗号分隔）
  --limit N         每类最多打 N 条（默认 0 = 全打；迁移期先看全量）
  --json            机器可读
退出码：0 通过（无违规 / 无新增违规）；1 有违规；2 脚本自身出错
需要：python3.9+，无第三方依赖（toml 用手写的最小解析，只为读 settings_rows.toml 的 key/kind/platforms）。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

# ---------- 白名单：这些文件是三个原语本身 + 迁移期还没搬完的地方 ----------
WHITELIST: dict[str, str] = {
    # 唯一键盘分发器：整个应用只允许有这一个 window keydown 捕获监听（spec §2.1 不变量 2）
    "web/src/lib/layerManager.ts": "唯一 Esc 分发器",
    # useLayer / useEscapeConsumer 是给业务用的原语，内部会碰 layerManager，不注册自己的监听
    "web/src/lib/useLayer.ts": "浮层注册原语",
    # 统一路由原语：hash 写入与 history.back() 只允许出现在这里（spec §3.2）
    "web/src/lib/router.ts": "统一路由原语",
    # 迁移期：抽屉 / 快捷键帮助的 Esc 与 go() 还在 App.tsx、core.tsx 里，第二批任务搬走后要从这里删掉
    "web/src/App.tsx": "迁移期（抽屉 Esc / pageBack 待搬）",
    "web/src/lib/core.tsx": "迁移期（go() / replaceRoute 待由 router.push 取代）",
}

RULES = {
    "esc-listener": "window/document 上的 keydown 监听里处理 Escape（应改用 useLayer）",
    "esc-element-handler": "JSX onKeyDown 里处理 Escape 关层（应改用 useLayer / useEscapeConsumer）",
    "hash-write": "直接写 location.hash（应改用 router.push / router.replace）",
    "history-back": "业务代码直接调 history.back()（应改用 router.back(fallback)）",
    "settings-contract": "Core 设置行与 Web 注册表不一致",
}

# Escape 的几种写法（不含 IME 的 keyCode 229，那是输入法保护，不是关层）
ESC_RE = re.compile(r"""['"]Escape['"]|['"]Esc['"]|keyCode\s*===?\s*27|which\s*===?\s*27|===?\s*['"]Escape['"]""")

LISTEN_RE = re.compile(r"""addEventListener\s*(?P<paren>\()\s*(?P<ev>['"])(?P<kind>keydown|keyup|keypress)(?P=ev)""")
# 注册点前面这几个字说明是全局（window/document/模块顶层）；否则是元素/其它对象上的监听
GLOBAL_RECV_RE = re.compile(r"(?:window|document|globalThis|self)\s*\.\s*$")
JSX_HANDLER_RE = re.compile(r"""\bon(KeyDown|KeyUp|KeyPress)\s*=\s*\{""")
HASH_WRITE_RE = re.compile(r"""(?<![\w$])location\.hash\s*=(?![=>])""")
HISTORY_BACK_RE = re.compile(r"""(?<![\w$])history\.back\s*\(""")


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


def mask(text: str) -> str:
    """check_ui_invariants 用的遮罩：注释 / 模板串 / 正则抹掉，字符串内容保留（要认 'Escape'）。"""
    return mask_source(text)


def balanced(text: str, start: int) -> int:
    """从 start（指向开括号）起找到配对的闭括号下标；找不到返回 -1。跳过字符串与模板串。"""
    pairs = {"(": ")", "{": "}", "[": "]"}
    if start >= len(text) or text[start] not in pairs:
        return -1
    stack = [pairs[text[start]]]
    i = start + 1
    n = len(text)
    while i < n:
        c = text[i]
        if c in "\"'`":
            q, j = c, i + 1
            while j < n:
                if text[j] == "\\":
                    j += 2; continue
                if text[j] == q:
                    break
                j += 1
            i = j + 1; continue
        if c in pairs:
            stack.append(pairs[c]); i += 1; continue
        if c in ")}]":
            if not stack or c != stack[-1]:
                return -1
            stack.pop()
            if not stack:
                return i
            i += 1; continue
        i += 1
    return -1


def split_args(masked: str, open_paren: int, close_paren: int) -> list[tuple[int, int]]:
    """把 f(...) 的实参切成 [(start, end)]，跳过嵌套括号与字符串。"""
    args: list[tuple[int, int]] = []
    start = open_paren + 1
    i = open_paren + 1
    depth = 0
    while i < close_paren:
        c = masked[i]
        if c in "\"'`":
            q, j = c, i + 1
            while j < close_paren:
                if masked[j] == "\\":
                    j += 2; continue
                if masked[j] == q:
                    break
                j += 1
            i = j + 1; continue
        if c in "([{":
            depth += 1; i += 1; continue
        if c in ")]}":
            depth -= 1; i += 1; continue
        if c == "," and depth == 0:
            args.append((start, i)); start = i + 1; i += 1; continue
        i += 1
    args.append((start, close_paren))
    return [(a, b) for a, b in args if masked[a:b].strip()]


IDENT_RE = re.compile(r"[A-Za-z_$][\w$]*")
NAME_DEF_RE = re.compile(r"(?:\b(?:const|let|var)\s+(?P<var>[A-Za-z_$][\w$]*)|\bfunction\s+(?P<fn>[A-Za-z_$][\w$]*))")


def _skip_ws(text: str, i: int) -> int:
    while i < len(text) and text[i].isspace():
        i += 1
    return i


def _assign_value_start(masked: str, pos: int) -> int:
    """NAME 之后找赋值号（跳过类型标注里的 `=>`、`===`），返回值起点；找不到返回 -1。"""
    i, depth = pos, 0
    while i < len(masked):
        c = masked[i]
        if c in "'\"`":
            q, j = c, i + 1
            while j < len(masked):
                if masked[j] == "\\":
                    j += 2; continue
                if masked[j] == q:
                    break
                j += 1
            i = j + 1; continue
        if c in "([{":
            depth += 1; i += 1; continue
        if c in ")]}":
            if depth == 0:
                return -1
            depth -= 1; i += 1; continue
        if c == "=" and depth == 0 and masked[i + 1:i + 2] not in ("=", ">") and masked[i - 1] not in "=!<>":
            return _skip_ws(masked, i + 1)
        if c == ";" and depth == 0:
            return -1
        i += 1
    return -1


def _fn_body(masked: str, value_start: int) -> tuple[int, int] | None:
    """从值起点认出 function / 箭头函数（含类型标注、async、泛型），返回函数体区间。"""
    i = _skip_ws(masked, value_start)
    if masked.startswith("async", i):
        i = _skip_ws(masked, i + 5)
    if masked.startswith("function", i):
        p = masked.find("(", i)
        p_end = balanced(masked, p) if p >= 0 else -1
        if p_end < 0:
            return None
        b = masked.find("{", p_end)
        if b < 0:
            return None
        b_end = balanced(masked, b)
        return (b, b_end) if b_end > 0 else None
    if i < len(masked) and masked[i] == "<":  # 泛型箭头 <T>(…) => …
        g_end = masked.find(">", i)
        if g_end < 0:
            return None
        i = _skip_ws(masked, g_end + 1)
    if i < len(masked) and masked[i] == "(":  # (a, b) => …
        p_end = balanced(masked, i)
        if p_end < 0:
            return None
        arrow = masked.find("=>", p_end)
        if arrow < 0 or "\n" in masked[p_end:arrow]:
            return None
        body = _skip_ws(masked, arrow + 2)
    else:  # 单参数箭头 e => …
        arrow = masked.find("=>", i)
        if arrow < 0:
            return None
        body = _skip_ws(masked, arrow + 2)
    if body < len(masked) and masked[body] == "{":
        b_end = balanced(masked, body)
        return (body, b_end) if b_end > 0 else None
    stop = len(masked)
    for ch in ("\n", ";"):
        k = masked.find(ch, body)
        if 0 <= k < stop:
            stop = k
    return body, stop


def resolve_handler(masked: str, expr_start: int, expr_end: int) -> tuple[int, int] | None:
    """handler 若只是个标识符，就在同文件里找它的 const/let/var/function 定义的函数体。

    内联函数返回自身区间；找不到定义返回 None。
    """
    expr = masked[expr_start:expr_end].strip()
    if not expr:
        return None
    if not IDENT_RE.fullmatch(expr):
        return expr_start, expr_end
    name = expr
    # 同名 handler 可能有多份（App.tsx 里两个 const k）：取注册点前面最近的那份，没有就取后面第一份
    defs = [m for m in NAME_DEF_RE.finditer(masked) if (m.group("var") or m.group("fn")) == name]
    before = [m for m in defs if m.start() < expr_start]
    defs = before[-1:] or defs[:1]
    for m in defs:
        if m.group("fn"):
            return _fn_body(masked, m.end() - len("function " + name) + masked[m.start():m.end()].index("function"))
        v = _assign_value_start(masked, m.end())
        if v < 0:
            continue
        body = _fn_body(masked, v)
        if body:
            return body
    return None


@dataclass
class Violation:
    rule: str
    path: str
    line: int
    code: str
    detail: str = ""

    @property
    def fp(self) -> str:
        """baseline 指纹：规则 + 文件 + 归一化代码（跟着行号漂，不跟着内容变）。"""
        code = re.sub(r"\s+", " ", self.code).strip()
        return f"{self.rule}\t{self.path}\t{code}"


@dataclass
class Report:
    violations: list[Violation] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    checked: dict[str, int] = field(default_factory=dict)


def line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def line_at(text: str, line: int) -> str:
    lines = text.splitlines()
    return lines[line - 1].strip() if 0 < line <= len(lines) else ""


def iter_sources(root: Path):
    src = root / "web" / "src"
    for path in sorted(src.rglob("*")):
        if path.is_file() and path.suffix in (".ts", ".tsx"):
            yield path, path.relative_to(root).as_posix()


def check_esc_listener(rel: str, text: str, masked: str, out: list[Violation]) -> int:
    """R1：keydown 监听（window / document 或元素级）里处理 Escape。返回命中数（含合规的，用于统计）。"""
    hits = 0
    for m in LISTEN_RE.finditer(masked):
        paren = m.start("paren")
        end_paren = balanced(masked, paren)
        if end_paren < 0:
            continue
        hits += 1
        # 注册点前面 60 个字符里有没有 window. / document.：决定报错说法
        head = masked[max(0, m.start() - 60):m.start()]
        scope = "window/document" if GLOBAL_RECV_RE.search(head) else "元素/其它对象"
        args = split_args(masked, paren, end_paren)
        if len(args) < 2:
            continue
        h_start, h_end = args[1]
        if ESC_RE.search(masked[h_start:h_end]):
            ln = line_of(text, m.start())
            out.append(Violation("esc-listener", rel, ln, line_at(text, ln),
                                 f"{scope} 上的 keydown 监听里内联处理 Escape"))
            continue
        # addEventListener('keydown', onKey)：跟到命名 handler 的定义
        body = resolve_handler(masked, h_start, h_end)
        if body and ESC_RE.search(masked[body[0]:body[1]]):
            ln = line_of(text, body[0])
            out.append(Violation("esc-listener", rel, ln, line_at(text, ln),
                                 f"{scope} 上的 keydown 监听是命名函数 {masked[h_start:h_end].strip()!r}，函数体里处理 Escape（注册点 {rel}:{line_of(text, m.start())}）"))
    return hits


def check_esc_element(rel: str, text: str, masked: str, out: list[Violation]) -> int:
    """R2：JSX onKeyDown / onKeyUp / onKeyPress 里处理 Escape。"""
    hits = 0
    for m in JSX_HANDLER_RE.finditer(masked):
        brace = m.end() - 1
        end = balanced(masked, brace)
        if end < 0:
            continue
        hits += 1
        body = masked[brace + 1:end]
        if ESC_RE.search(body):
            ln = line_of(text, m.start())
            out.append(Violation("esc-element-handler", rel, ln, line_at(text, ln),
                                 f"on{m.group(1)} 里处理 Escape"))
            continue
        resolved = resolve_handler(masked, brace + 1, end)
        if resolved and ESC_RE.search(masked[resolved[0]:resolved[1]]):
            ln = line_of(text, resolved[0])
            out.append(Violation("esc-element-handler", rel, ln, line_at(text, ln),
                                 f"on{m.group(1)} 绑的命名 handler 里处理 Escape"))
    return hits


def check_hash_write(rel: str, text: str, masked: str, out: list[Violation]) -> int:
    hits = 0
    for m in HASH_WRITE_RE.finditer(masked):
        hits += 1
        ln = line_of(text, m.start())
        out.append(Violation("hash-write", rel, ln, line_at(text, ln), "直接赋值 location.hash"))
    return hits


def check_history_back(rel: str, text: str, masked: str, out: list[Violation]) -> int:
    hits = 0
    for m in HISTORY_BACK_RE.finditer(masked):
        hits += 1
        ln = line_of(text, m.start())
        out.append(Violation("history-back", rel, ln, line_at(text, ln), "直接调 history.back()"))
    return hits


# ---------- R5：Core 设置行 ↔ Web 注册表 ----------

INLINE_ROW_RE = re.compile(r"\{([^{}\n]*)\}")


def parse_core_rows(path: Path) -> list[dict]:
    """读 settings_rows.toml：inline table 的 rows 项 + [[subpage]] 段，只取 key / kind / platforms。"""
    text = path.read_text(encoding="utf-8")
    rows: list[dict] = []
    for m in INLINE_ROW_RE.finditer(text):
        body = m.group(1)
        key = re.search(r"""\bkey\s*=\s*["']([^"']+)["']""", body)
        if not key:
            continue
        kind = re.search(r"""\bkind\s*=\s*["']([^"']+)["']""", body)
        plats = re.search(r"\bplatforms\s*=\s*\[([^\]]*)\]", body)
        rows.append({
            "key": key.group(1),
            "kind": kind.group(1) if kind else None,
            "platforms": [x.strip().strip("\"'") for x in plats.group(1).split(",") if x.strip()] if plats else None,
            "line": text.count("\n", 0, m.start()) + 1,
        })
    # [[subpage]] 段（多行键值）
    for m in re.finditer(r"^\[\[subpage\]\]\s*$", text, re.M):
        block = text[m.end():]
        stop = re.search(r"^\[", block, re.M)
        if stop:
            block = block[:stop.start()]
        key = re.search(r"""^key\s*=\s*["']([^"']+)["']""", block, re.M)
        if not key:
            continue
        kind = re.search(r"""^kind\s*=\s*["']([^"']+)["']""", block, re.M)
        plats = re.search(r"^platforms\s*=\s*\[([^\]]*)\]", block, re.M)
        rows.append({
            "key": key.group(1),
            "kind": kind.group(1) if kind else "subpage",
            "platforms": [x.strip().strip("\"'") for x in plats.group(1).split(",") if x.strip()] if plats else None,
            "line": text.count("\n", 0, m.end()) + 1,
        })
    return rows


def parse_registry(path: Path) -> dict[str, str]:
    """读 settingsRegistry.ts 里 SETTINGS_ROW_SPECS 的 { key: {…}, … }：key → 该项的源码文本。"""
    text = path.read_text(encoding="utf-8")
    masked = mask(text)
    m = re.search(r"SETTINGS_ROW_SPECS\b[^=]*=\s*\{", masked)
    if not m:
        return {}
    open_brace = m.end() - 1
    end = balanced(masked, open_brace)
    if end < 0:
        return {}
    body = masked[open_brace + 1:end]
    out: dict[str, str] = {}
    i, n = 0, len(body)
    depth = 0
    while i < n:
        c = body[i]
        if c in "{[(":
            depth += 1; i += 1; continue
        if c in "}])":
            depth -= 1; i += 1; continue
        if depth == 0:
            km = re.match(r"""\s*(?:['"]([^'"]+)['"]|([A-Za-z_$][\w$]*))\s*:""", body[i:])
            if km:
                key = km.group(1) or km.group(2)
                start = i + km.end()
                j = start
                while j < n and body[j].isspace():
                    j += 1
                if j < n and body[j] == "{":
                    v_end = balanced(body, j)
                    out[key] = body[j:v_end + 1] if v_end > 0 else ""
                    i = (v_end + 1) if v_end > 0 else n
                else:
                    stop = body.find("\n", j)
                    out[key] = body[j:stop if stop > 0 else n]
                    i = (stop + 1) if stop > 0 else n
                continue
        i += 1
    return out


def check_settings_contract(root: Path, report: Report) -> int:
    toml = root / "core" / "src" / "pam" / "modules" / "settings_rows.toml"
    registry = root / "web" / "src" / "lib" / "settingsRegistry.ts"
    rel_toml = "core/src/pam/modules/settings_rows.toml"
    rel_reg = "web/src/lib/settingsRegistry.ts"
    if not toml.exists():
        report.skipped.append(f"settings-contract：找不到 {rel_toml}")
        return 0
    if not registry.exists():
        report.skipped.append(
            f"settings-contract：{rel_reg} 还不存在（并行任务产出中），Core 行契约这条已跳过；"
            "该文件落地后重新跑本脚本即生效"
        )
        return 0
    rows = parse_core_rows(toml)
    specs = parse_registry(registry)
    if not specs:
        report.skipped.append(f"settings-contract：{rel_reg} 里没解析出 SETTINGS_ROW_SPECS")
        return 0
    web_rows = [r for r in rows if not r["platforms"] or {"all", "web"} & set(r["platforms"])]
    for r in web_rows:
        if r["key"] not in specs:
            report.violations.append(Violation(
                "settings-contract", rel_toml, r["line"],
                f'key = "{r["key"]}" platforms = [{", ".join(r["platforms"] or ["all"])}]',
                f"{rel_reg} 的 SETTINGS_ROW_SPECS 里没有这个行 key（Web 端会静默丢行，F-01）",
            ))
            continue
        body = specs[r["key"]]
        kind = re.search(r"""kind\s*:\s*['"]([^'"]+)['"]""", body)
        entry_kind = kind.group(1) if kind else ("own_page" if "target" in body else "subpage")
        if entry_kind == "subpage" and not re.search(r"\bcomponent\s*:", body):
            report.violations.append(Violation(
                "settings-contract", rel_reg, 0, f"{r['key']}: {{ kind: 'subpage', … }}",
                f"subpage 项 {r['key']!r} 没有 component（spec §5.2 要求 subpage 必须有非空 component）",
            ))
    report.checked["settings-contract"] = len(web_rows)
    return len(web_rows)


# ---------- baseline ----------

BASELINE_HEADER = """# ui_invariants baseline：迁移期还没搬完的已知违规（check_ui_invariants.py --baseline 只报这里没有的新增）。
# 格式：rule <TAB> 文件 <TAB> 归一化后的那一行源码；行号会漂，所以不记行号，按内容比对。
# 迁移完一批就重跑 --write-baseline 让这份文件变短；全部搬完（Phase 1/2 收尾）后它应当只剩表头。
"""


def read_baseline(path: Path) -> set[str]:
    if not path.exists():
        return set()
    out = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        out.add(line.rstrip("\n"))
    return out


def write_baseline(path: Path, violations: list[Violation]) -> None:
    rows = sorted(v.fp for v in violations)
    path.write_text(BASELINE_HEADER + "\n".join(rows) + ("\n" if rows else ""), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="UI 架构反模式静态门禁")
    ap.add_argument("--root", default=None)
    ap.add_argument("--baseline", action="store_true", help="读 baseline，只报新增违规")
    ap.add_argument("--write-baseline", action="store_true", help="用当前违规重写 baseline")
    ap.add_argument("--rule", default=None, help="只跑指定规则（逗号分隔）")
    ap.add_argument("--limit", type=int, default=0, help="每类最多输出多少条（0 = 不限）")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve() if args.root else Path(__file__).resolve().parents[2]
    src = root / "web" / "src"
    if not src.is_dir():
        print(f"[ERROR] 找不到源码目录：{src}", file=sys.stderr)
        return 2
    baseline_path = root / "web" / "scripts" / "ui_invariants_baseline.txt"
    wanted = [r.strip() for r in args.rule.split(",")] if args.rule else list(RULES)
    unknown = [r for r in wanted if r not in RULES]
    if unknown:
        print(f"[ERROR] 未知规则：{', '.join(unknown)}（可选：{', '.join(RULES)}）", file=sys.stderr)
        return 2

    report = Report()
    scanned = 0
    for path, rel in iter_sources(root):
        if rel in WHITELIST:
            continue
        text = path.read_text(encoding="utf-8")
        masked = mask(text)
        scanned += 1
        if "esc-listener" in wanted:
            check_esc_listener(rel, text, masked, report.violations)
        if "esc-element-handler" in wanted:
            check_esc_element(rel, text, masked, report.violations)
        if "hash-write" in wanted:
            check_hash_write(rel, text, masked, report.violations)
        if "history-back" in wanted:
            check_history_back(rel, text, masked, report.violations)
    if "settings-contract" in wanted:
        check_settings_contract(root, report)

    # baseline 归并
    baseline: set[str] = set()
    bootstrapped = False
    if args.write_baseline:
        write_baseline(baseline_path, report.violations)
        print(f"已写入 {baseline_path.relative_to(root)}：{len(report.violations)} 条已知违规（迁移完一批就重跑一次）")
        return 0
    if args.baseline:
        if not baseline_path.exists():
            write_baseline(baseline_path, report.violations)
            bootstrapped = True
            baseline = {v.fp for v in report.violations}
        else:
            baseline = read_baseline(baseline_path)

    fresh = [v for v in report.violations if v.fp not in baseline]
    known = [v for v in report.violations if v.fp in baseline]
    stale_baseline = sorted(baseline - {v.fp for v in report.violations})
    by_rule: dict[str, list[Violation]] = {}
    for v in fresh:
        by_rule.setdefault(v.rule, []).append(v)

    ok = not fresh
    if args.json:
        print(json.dumps({
            "ok": ok,
            "scannedFiles": scanned,
            "whitelisted": WHITELIST,
            "counts": {r: len(vs) for r, vs in sorted(by_rule.items())},
            "total": len(report.violations),
            "new": len(fresh),
            "known": len(known),
            "baselineStale": stale_baseline,
            "skipped": report.skipped,
            "violations": [
                {"rule": v.rule, "path": v.path, "line": v.line, "code": v.code, "detail": v.detail, "isNew": v.fp not in baseline}
                for v in report.violations
            ],
        }, ensure_ascii=False, indent=1))
        return 0 if ok else 1

    print(f"UI 不变量门禁：扫了 {scanned} 个文件（白名单跳过 {len(WHITELIST)} 个），命中 {len(report.violations)} 条违规"
          + (f"，其中新增 {len(fresh)} 条 / baseline 已知 {len(known)} 条" if args.baseline else ""))
    for rule, vs in sorted(by_rule.items()):
        print(f"\n[{rule}] {len(vs)} 条 — {RULES[rule]}")
        shown = vs if not args.limit else vs[:args.limit]
        for v in shown:
            print(f"  {v.path}:{v.line}: {v.code[:160]}" + (f"  ← {v.detail}" if v.detail else ""))
        if args.limit and len(vs) > args.limit:
            print(f"  … 还有 {len(vs) - args.limit} 条（--limit 0 看全部）")
    if args.baseline:
        if report.checked:
            print("\n规则覆盖：" + "、".join(f"{r}(核了 {n} 行)" for r, n in sorted(report.checked.items())))
        print(f"\nbaseline：{baseline_path.relative_to(root)}（{len(baseline)} 条已知）"
              + ("；本次是首次运行，已按当前状态生成" if bootstrapped else ""))
        if stale_baseline:
            print(f"baseline 里已修好的 {len(stale_baseline)} 条（可以重跑 --write-baseline 清掉）：")
            for row in stale_baseline[:10]:
                print(f"  [已修] {row}")
            if len(stale_baseline) > 10:
                print(f"  … 还有 {len(stale_baseline) - 10} 条")
    for note in report.skipped:
        print(f"[跳过] {note}")
    if ok:
        print("\n通过：没有新增违规" + ("（已知违规都在 baseline 里）" if args.baseline else ""))
    else:
        print(f"\n失败：{len(fresh)} 条新增违规")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
