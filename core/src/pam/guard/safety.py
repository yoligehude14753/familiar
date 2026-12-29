# 尽职与安全的运行时部分（B:safety-diligence，规则编号见 docs/design/safety.md）：外部内容标记、用户资料标记、伪造标记与特殊 token 清洗、
# 已知密钥值遮盖、每条消息的时间标签、USER.md 时区行。参数全在 policies/safety.toml，经 design.policy("safety") 现取。
# 用法：wrap_external(text, label, lang)；wrap_user_context(source, text, lang)；Redactor(app).redact(text)；time_tag(ts, tz, lang)；client_tz(v) / device_tag(ts, tz, client, lang)。
# 标记折叠表、随机 id 包装与"登记已知密钥精确值再替换"的思路改写自 OpenClaw src/security/external-content.ts、
# src/logging/secret-redaction-registry.ts（MIT，Copyright (c) 2026 OpenClaw Foundation，@c8a27378），许可证全文见仓库根 THIRD_PARTY_NOTICES.md。
from __future__ import annotations

import hashlib
import os
import re
import secrets as _secrets
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..base import clock, design

if TYPE_CHECKING:
    from ..app import App


# 全角 ASCII（U+FF01..U+FF5E）折成半角，CJK / 数学尖括号折成 < >，零宽字符删掉；之后再匹配伪造的标记
_FOLD = {**{c: c - 0xFEE0 for c in range(0xFF01, 0xFF5F)},
         **{ord(c): "<" for c in "〈《‹«⟨⟪﹤"}, **{ord(c): ">" for c in "〉》›»⟩⟫﹥"},
         **{c: None for c in (0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF, 0x00AD)}}


def _words() -> tuple[str, str, str]:
    p = _p()
    return (str(p.get("injection.external_open", "外部内容")), str(p.get("injection.user_context_open", "用户资料")),
            str(p.get("injection.marker_end", "结束")))


def _fake_re() -> re.Pattern:
    """伪造标记：policy 里的两个标记词（默认值也一直认，改词之后旧写法照样换掉）加 <file> 标签。"""
    ext, ctx, _ = _words()
    words = "|".join(sorted({re.escape(w) for w in (ext, ctx, "外部内容", "用户资料") if w}, key=len, reverse=True))
    # 两个以上尖括号照旧认；只有一个尖括号或缺了收尾的 >（<<<外部内容结束 id="x">）时，要带 id= / 来源= 才算，免得误伤书名号《用户资料》
    attr = r"(id|来源|source)\s*="
    return re.compile(rf"<{{2,}}\s*/?\s*({words})[^<>\n]{{0,80}}(>+|(?=\n|$))"
                      rf"|<+\s*/?\s*({words})[^<>\n]{{0,20}}?{attr}[^<>\n]{{0,80}}(>+|(?=\n|$))"
                      rf"|</?\s*file\b[^>\n]{{0,200}}>", re.I)


def _p():
    return design.policy("safety")


def _lang_key(base: str, lang: str) -> str:
    return f"{base}_{'en' if lang == 'en' else 'zh'}"


def fold(text: str) -> str:
    return text.translate(_FOLD)


def _fold_map(text: str) -> tuple[str, list[int]]:
    """折叠后的文字，以及折叠后每个字符在原文里的下标（零宽字符被删，下标跳过）。"""
    out, idx = [], []
    for i, ch in enumerate(text):
        f = ch.translate(_FOLD)
        for c in f:
            out.append(c)
            idx.append(i)
    return "".join(out), idx


def sanitize(text: str, lang: str = "zh") -> str:
    """S-IJ-9、S-IJ-10：内容里伪造的两种标记和 <file> 标签、模型特殊 token 换成替换词。
    先折叠全角、CJK 尖括号、零宽字符再匹配（变形也认），只替换命中的那几段，其余原文不动。"""
    if not text:
        return text
    p = _p()
    tokens = [t for t in p.get("injection.special_tokens", []) if isinstance(t, str) and t]
    folded, idx = _fold_map(text)
    spans = [m.span() for m in _fake_re().finditer(folded)]
    for t in tokens:
        start = folded.find(t)
        while start != -1:
            spans.append((start, start + len(t)))
            start = folded.find(t, start + len(t))
    for pat in p.get("injection.special_token_patterns", []) or []:  # 带空格、缺竖线的变体：<| im_start |>、<|im_start>、<tool_call >
        try:
            spans += [m.span() for m in re.finditer(pat, folded, re.I)]
        except re.error:
            continue
    if not spans:
        return text
    rep = p.get(_lang_key("injection.token_replacement", lang), "[已移除的特殊标记]")
    merged: list[list[int]] = []
    for a, b in sorted(spans):  # 先把有交叠的命中并成一段：只丢「被包含」的会让后一段超出前一段的尾巴漏过去
        if merged and a < merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    out, pos = [], 0
    for a, b in merged:
        oa, ob = idx[a], idx[b - 1] + 1
        out.append(text[pos:oa] if pos <= oa else "")
        out.append(rep)
        pos = max(pos, ob)
    out.append(text[pos:])
    return "".join(out)


def _new_id() -> str:
    n = _p().get("injection.marker_id_bytes", 4)
    return _secrets.token_hex(max(2, min(int(n), 16)))


def external_blocks(text: str):
    """匹配同一 id 的完整外部引用；供来源判定和长期记忆剥离共用。"""
    ext, _, end = _words()
    pattern = rf'<<<{re.escape(ext)} id="([^"\n]+)">>>\n.*?\n<<<{re.escape(ext + end)} id="\1">>>'
    return re.finditer(pattern, text, re.S)


def has_external(text: str) -> bool:
    return next(external_blocks(text), None) is not None


def without_external(text: str) -> str:
    """外部引用可检索，但不作为关于用户的长期记忆材料。"""
    for match in reversed(list(external_blocks(text))):
        text = text[:match.start()] + text[match.end():]
    return text.strip()


def wrap_external(text: str, label: str, lang: str = "zh") -> str:
    """S-IJ-8：外部内容包成随机 id 的一对标记；id 每次不同，内容里伪造的边界先被 sanitize 换掉。"""
    mid = _new_id()
    ext, _, end = _words()
    head = _p().get("injection.source_prefix", "来源：")
    return f'<<<{ext} id="{mid}">>>\n{head}{label}\n{sanitize(text, lang)}\n<<<{ext}{end} id="{mid}">>>'


def wrap_user_context(source: str, text: str, lang: str = "zh", clean: bool = True) -> str:
    """S-IJ-9：用户自己的常驻资料；policy injection.user_context_marker=false 时只清洗不包。
    clean=False：调用方已经逐段清洗过（runtime_files 自己拼的 <file> 标签要保留）。"""
    body = sanitize(text, lang) if clean else text
    if not _p().get("injection.user_context_marker", True) or not body.strip():
        return body
    _, ctx, end = _words()
    return f'<<<{ctx} 来源="{source}">>>\n{body}\n<<<{ctx}{end}>>>'


def clip(text: str, n: int) -> str:
    """截到 n 字（C5-04）：截断点不落在 `<<<外部内容 id="…">>>` 内部，开闭标记严格成对。
    三步：① 尾部被切了一半的标记前缀整段去掉（半截 `<<<外部内容 id="ab` 比少几个字更糟）；
    ② 正文里没有开标记的悬空闭标记去掉（开始那一段被切走了，留着它就分不清「标记内 / 外」）；
    ③ 只给真正开了没关的 id 补闭标记——补出来的也是完整的开 / 闭一对。"""
    if not text or n <= 0 or len(text) <= n:
        return text
    ext, _, end = _words()
    cut = _complete_tail(text[:n], ext, end)
    opens = re.findall(rf'<<<{re.escape(ext)} id="([^"\n]+)">>>', cut)
    closes = re.findall(rf'<<<{re.escape(ext)}{re.escape(end)} id="([^"\n]+)">>>', cut)
    left = {}
    for i in opens:
        left[i] = left.get(i, 0) + 1
    extra = []
    for i in closes:
        if left.get(i, 0) > 0:
            left[i] -= 1
        else:
            extra.append(i)
    if extra:  # 悬空闭标记：按出现顺序删掉多出来的那几个
        keep = list(closes)
        for i in extra:
            keep.remove(i)
        cut = _drop_closers(cut, ext, end, keep)
    tail = "".join(f'\n<<<{ext}{end} id="{i}">>>' for i, k in left.items() for _ in range(k) if k > 0)
    return cut + "…" + tail


def _complete_tail(cut: str, ext: str, end: str) -> str:
    """尾部若是没写完的标记（`<<<外部内容 id="ab`、`<<<外部内`、`<<<外部内容结束 id="`），整段切掉；
    末尾残存的 `<<<` / `<<` / `<` 也去掉——后面要接 "…" 和补出来的闭标记，留着它就会拼出 `<<<<` 这种不是标记的「标记」。
    只对**看起来像外部内容块**的那几种字开头生效（R5 低危）：正文里普通的 `<<<`（heredoc、herestring、markdown 三分支）
    不是标记，不能当半截标记把正文尾部一起切走。"""
    run = len(cut) - len(cut.rstrip("<"))
    if run:
        start = len(cut) - run
        if run < 3 or _marker_prefix(cut[start:], ext, end):  # 只写了 1~2 个 `<`：可能是标记正在写；三个就要求后面像标记
            return cut[:start]
        return cut
    pos = cut.rfind("<<<")
    if pos != -1 and ">>>" not in cut[pos:] and _marker_prefix(cut[pos:], ext, end):
        return cut[:pos]
    return cut


def _marker_prefix(tail: str, ext: str, end: str) -> bool:
    """这一截 `<<<` 后面是不是（可能是半截的）标记开头字：`外部内容` / `外部内容结束` / `external …` 都算，「 b」「EOF」不算。
    半截的情形（切在 `外部内` 中间）按前缀也算——它确实是标记没写完。"""
    body = tail[3:] if tail.startswith("<<<") else ""
    if not body:
        return True  # 就写到 `<<<`：下一段就是标记开头
    return any(body.startswith(w) or w.startswith(body) for w in (ext, end))


def _drop_closers(cut: str, ext: str, end: str, keep: list[str]) -> str:
    """只留 keep 里那几段闭标记（按出现顺序），其余从正文删掉。"""
    out, pos = [], 0
    for m in re.finditer(rf'<<<{re.escape(ext)}{re.escape(end)} id="([^"\n]+)">>>', cut):
        i = m.group(1)
        if i in keep:
            keep.remove(i)
            continue
        out.append(cut[pos:m.start()])
        pos = m.end()
    out.append(cut[pos:])
    return "".join(out)


def _quote_at(text: str, idx: int) -> str:
    """下标 idx 处的字符落在一对什么引号里（"'"/'"'）；不在引号里返回空串。只认单双引号与反斜杠转义。"""
    state, i = None, 0
    while i <= idx and i < len(text):
        ch = text[i]
        if state is None:
            if ch == "\\":
                i += 2
                continue
            if ch in "'\"":
                state = ch
        elif state == "'":
            if ch == "'":
                state = None
        else:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                state = None
        i += 1
    return state or ""


def _quoted_single(obj: Any, ref: str) -> bool:
    """这个代号是不是落在**单引号**里（shell 不展开单引号里的槽）：只扫字符串叶子。"""
    def scan(text: str, idx: int) -> bool:
        return _quote_at(text, idx) == "'"

    found = False

    def walk(v: Any) -> None:
        nonlocal found
        if found:
            return
        if isinstance(v, str):
            for m in SECRET_REF.finditer(v):
                if (m.group(1) or m.group(2)) == ref and scan(v, m.start()):
                    found = True
                    return
            for m in _SLOT.finditer(v):
                if "SECRET_" + m.group(1)[len(SECRET_ENV_PREFIX):] == ref and scan(v, m.start()):
                    found = True
                    return
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)

    walk(obj)
    return found


def marker_vars() -> dict[str, str]:
    """injection / injection_detached 块里的标记词，和 wrap_external / wrap_user_context 用的是同一组 policy 值。"""
    ext, ctx, end = _words()
    return {"marker_ext": ext, "marker_ctx": ctx, "marker_end": end}


def wrap_list(source: str, text: str, lang: str = "zh") -> str:
    """skill / 连接器列表："- " 开头的条目（描述来自文件）包"用户资料"标记，其余行（系统加的说明、"（暂无）"）原样放在标记外面。"""
    lines = (text or "").split("\n")
    items = [x for x in lines if x.startswith("- ")]
    if not items:
        return text
    rest = [x for x in lines if not x.startswith("- ")]
    return "\n".join([wrap_user_context(source, "\n".join(items), lang)] + rest)


def source_label(key: str, default: str = "") -> str:
    """来源标签（[injection].source_labels）：标记是给模型看的协议，中英文实例同一套。"""
    labels = _p().get("injection.source_labels", {}) or {}
    return str(labels.get(key) or default or key)


def _match(name: str, items: list) -> str | None:
    """name 命中清单里的哪一项：等于它，或它以「.」结尾、name 以它开头。"""
    for x in items or []:
        if isinstance(x, str) and x and (name == x or x.endswith(".") and name.startswith(x)):
            return x
    return None


def external_tool(name: str) -> str | None:
    """这个工具（显示名）的结果一律算外部内容：命中 [injection].external_tools 的哪一项。"""
    return _match(name, _p().get("injection.external_tools", ["web_search", "web_fetch.open", "browser.search", "browser.open"]))


def internal_tool(name: str) -> bool:
    """结果只是用户自己的数据或 Core 内部状态（[injection].internal_tools）。"""
    return _match(name, _p().get("injection.internal_tools", [])) is not None


def external_label(name: str, args: dict, lang: str = "zh", result: Any = None) -> str | None:
    """这次工具调用的结果算不算外部内容；算就返回来源标签，否则 None（[injection] 各列表）。
    artifact.inspect 只给 artifact_id 时看返回里的 path（浏览器下载登记成了产物）。从 Mac 读回的文件和命令输出（带 device_id）按「设备」包。"""
    p = _p()
    args = args or {}
    if hit := external_tool(name):
        return source_label(hit)
    on_device = str(args.get("device_id") or "").strip() not in ("", "workspace")
    if name in ("exec.run", "pam.exec"):  # 显示名；旧名保留一个版本
        return exec_label(str(args.get("command") or ""), str(args.get("cwd") or "")) or (source_label("device", "设备") if on_device else None)
    if name in ("file.read", "pam.read", "artifact.inspect"):
        paths = [str(args.get("path") or "")]
        if isinstance(result, dict):
            paths.append(str(result.get("path") or ""))
        if any(is_external_path(x) for x in paths if x):
            return source_label("file", "文件")
        return source_label("device", "设备") if on_device else None
    if name == "device.invoke" and str(args.get("command") or "") in p.get("injection.external_device_commands", []):
        return source_label("device", "设备")
    return None


def _any(patterns: list, text: str) -> bool:
    for pat in patterns or []:
        try:
            if re.search(pat, text):
                return True
        except re.error:
            continue
    return False


def _ext_dirs() -> list[str]:
    return [x.strip().strip("/") for x in _p().get("injection.external_paths", ["uploads/", "outputs/downloads/", "from-devices/"]) if isinstance(x, str) and x.strip("/ ")]


def is_external_path(path: str) -> bool:
    """用户上传、浏览器下载进工作区的文件（[injection].external_paths 目录，带不带结尾斜杠都算）。
    不分大小写比（G04-F4）：macOS 上 Uploads/x 就是 uploads/x；区分大小写的卷上多标一份外部内容只是更保守，不会漏标。"""
    rel = re.sub(r"^(\./)+", "", path.strip()).lstrip("/").lower()
    return any(rel == d.lower() or rel.startswith(d.lower() + "/") for d in _ext_dirs())


# heredoc 的正文（cat > Info.plist <<'EOF' … EOF）是命令写出去的文件内容，不是在抓网页：plist 的 DTD 网址曾让本机命令的输出被标成「来源：网页」（bugs-0.3.9.2 N16）
_HEREDOC = re.compile(r"<<-?[ \t]*(['\"]?)([A-Za-z_][\w-]*)\1[^\n]*\n.*?^[ \t]*\2[ \t]*$", re.S | re.M)


def exec_label(command: str, cwd: str = "") -> str | None:
    """pam.exec 命令的输出算哪种外部内容：连接器 → 抓网页 → 读上传/下载的文件；都不是返回 None。
    cwd 参数在 connectors/ 或上传、下载目录下也算；命令里 `cd uploads && cat a.txt` 这种不带斜杠的写法也认。"""
    p = _p()
    rel_cwd = re.sub(r"^(\./)+", "", cwd.strip()).strip("/")
    if _any(p.get("injection.external_exec_patterns", []), command) or rel_cwd == "connectors" or rel_cwd.startswith("connectors/"):
        return source_label("exec", "连接器")
    if _any(p.get("injection.external_fetch_patterns", []), _HEREDOC.sub("", command)):
        return source_label("fetch", "网页")
    if rel_cwd and is_external_path(rel_cwd):
        return source_label("file", "文件")
    if any(re.search(rf"(^|[\s'\"=/;&|(]){re.escape(d)}(/|\s|['\";&|)]|$)", command) for d in _ext_dirs()):
        return source_label("file", "文件")
    return None


def secret_patterns(lang: str = "zh") -> str:
    p = _p()
    items = list(p.get("secrets.file_patterns", [])) + list(p.get("secrets.key_patterns", []))
    return ("、" if lang != "en" else ", ").join(items)


def mask(lang: str = "zh") -> str:
    return _p().get(_lang_key("secrets.mask", lang), "[已隐藏]")


def crisis_line(lang: str = "zh") -> str:
    num = str(_p().get(_lang_key("crisis.hotline", lang), "") or "").strip()
    if not num:
        return ""
    default = "可以给他这个热线：{number}。" if lang != "en" else "You can give them this hotline: {number}. "
    tpl = str(_p().get(_lang_key("crisis.line", lang), default) or default)
    try:
        return tpl.format(number=num)
    except (KeyError, IndexError, ValueError):
        return default.format(number=num)


def _forms(v: str) -> list[str]:
    import json

    out = [v]
    for esc in (json.dumps(v, ensure_ascii=False)[1:-1], json.dumps(v)[1:-1]):
        if esc not in out:
            out.append(esc)
    return out


SECRET_REF = re.compile(r"\$\{?(SECRET_[0-9a-f]{8})\}?|\b(SECRET_[0-9a-f]{8})\b")
_REF_ONLY = re.compile(r"SECRET_[0-9a-f]{8}")
SECRET_ENV_PREFIX = "PAM_SECRET_"  # 结构化 Secret 传递用的受控环境变量前缀（执行器往子进程注入真值的唯一通道，C5-15）
_SLOT = re.compile(r"\$\{?(PAM_SECRET_[0-9a-f]{8})\}?")  # 参数模板里的密文槽（就是绑定后的 SECRET_ 代号）
_SHELL_TOOLS = frozenset({"exec.run", "pam.exec"})  # 命令文本要经 shell 解释的工具：真值只走环境变量，绝不拼进命令串


@dataclass(frozen=True)
class SecretBinding:
    """一次调用里「工具 + 参数模板 + 密文引用集」的绑定结果（C5-15）：卡上、审批记录里、执行用的都是同一份模板，
    真值只随 env 走受控通道（oscompat.secret_env_scope），不再把明文插进 shell 命令文本。"""
    args: Any  # 参数模板（审批记录 / 卡 / 哈希都用这一份）：密文引用换成 `${PAM_SECRET_xxxxxxxx}` 槽，绝不含真值
    exec_args: Any  # 交给 handler 的那一份：shell 工具与 args 相同（真值随 env 走）；结构化工具在此把槽换成真值
    env: dict  # 受控环境变量：PAM_SECRET_<代号> -> 真值（只在这条执行链上可见）
    refs: tuple  # 密文引用集（SECRET_<8 位>，去重有序）
    digest: str  # 规范哈希：工具 + 参数模板 + 密文引用集
    missing: tuple = ()  # 库里查不到的代号（执行前拒绝，不静默放行）
    direct: bool = False  # 结构化参数槽是否已就地填真值（shell 工具为 False）
    unsafe: str = ""  # 槽落在单引号里（shell 不会展开）：不能安全替换，调用方必须拒绝执行并让模型改写
    unsafe_refs: tuple = ()  # 上面那句话涉及哪些代号（拒绝结果里点名列出来）

    @property
    def bound(self) -> bool:
        return bool(self.refs)


# 带密文代号的两种「没执行」（R5）：结果里一律有 code + not_run + 给用户的一句人话（user_wording）。
# 为什么拒：单引号里的槽 shell 不展开，命令拿到的是字面量 ${PAM_SECRET_…}，工具却回成功——比拒绝更坏（错凭据、反复登录失败）。
SECRET_UNSAFE_SHELL = "secret_unsafe_shell"
SECRET_UNKNOWN_REF = "secret_unknown_ref"


def unsafe_shell_refusal(binding: "SecretBinding", lang: str = "zh") -> dict:
    """槽落在单引号里 → 拒绝执行的结果（给模型的说清怎么改，给用户的一句话不带技术词）。"""
    refs = ", ".join(binding.unsafe_refs) or ", ".join(binding.refs)
    if lang == "en":
        error = (f"The secret references here are inside single quotes ({refs}): the shell does not expand a slot there, so the command would "
                 "get the literal ${PAM_SECRET_…} and would still look like it worked. Use double quotes, or a tool that takes structured "
                 "arguments — do not splice the secret into the command.")
        wording = "那条命令里的密钥不会生效（写法让它被原样留着），所以这次没有执行。换一种写法我再来一次。"
        hint = "改成双引号包住槽，或换吃结构化参数的工具；不要换一种说法再调一次同一条命令。"
    else:
        error = (f"这些密钥代号写在单引号里（{refs}）：单引号里的槽不会被 shell 展开，命令拿到的是字面量 ${{PAM_SECRET_…}}，"
                 "跑完还会显示成功。改成双引号，或用吃结构化参数的工具——不要把它拼进命令。")
        wording = "那条命令里的密钥不会生效（写法让它被原样留着），所以这次没有执行。换一种写法我再来一次。"
        hint = "改成双引号包住槽，或换吃结构化参数的工具；不要换一种说法再调一次同一条命令。"
    return {"error": error, "code": SECRET_UNSAFE_SHELL, "not_run": True, "user_wording": wording, "hint": hint}


def unknown_ref_refusal(binding: "SecretBinding", lang: str = "zh") -> dict:
    """代号在本地库里查不到（换了设备 / 封存过期）→ 拒绝执行，不退回明文。"""
    refs = ", ".join(binding.missing)
    if lang == "en":
        error = f"The secret reference(s) here are not in this device's vault ({refs}): ask the user for the value again instead of guessing."
        wording = "这次要用的密钥在这台设备上已经查不到了（换过设备或封存过期），所以没有执行；重新给我一次值就行。"
    else:
        error = f"这次调用里的密钥代号在本地库里查不到（{refs}）：不退回明文，也不要自己编一个值；请用户重新给一次。"
        wording = "这次要用的密钥在这台设备上已经查不到了（换过设备或封存过期），所以没有执行；重新给我一次值就行。"
    return {"error": error, "code": SECRET_UNKNOWN_REF, "not_run": True, "user_wording": wording}


def secret_refusal(binding: "SecretBinding", lang: str = "zh") -> dict | None:
    """这次调用要不要在执行前拒掉（R5）：要就把拒绝结果交回，不要返回 None。
    两条判据只在这里判一次：单引号里的槽（unsafe）与查不到的代号（missing）。"""
    if binding.unsafe:
        return unsafe_shell_refusal(binding, lang)
    if binding.missing:
        return unknown_ref_refusal(binding, lang)
    return None


_SECRET_FILE_KEY = re.compile(r"(?:password|passwd|secret|token|key)\w*_file$", re.I)
_WORD = r"[A-Za-z0-9_]"
VAULT_KV = "secrets.vault"
# 哪些代号是**这一版**按格式认出来的（redact 的 secret_spans 命中）：封存过的值再出现时换不换，看的是这份标记，
# 而不是「值本身像不像密钥」那个二次过滤——过滤会把「同一个密码换个地方再出现」漏成明文（C5-03）；
# 可光凭封存过就换也不行：早先版本把 `key: search` 的 search 当值封存过，之后 web_search、research 全被换掉。
VAULT_SPREAD_KV = "secrets.vault.spread"


class Redactor:
    """DEC-130 / S-PV-10：进模型、上屏、入库、写日志之前把密钥遮掉。三类：
    1. 已知值（provider token、连接器各 *password_file / *token_file、MCP env 的 password_file:、[secrets].env_names 和名字像密钥的环境变量）：
       精确值替换成遮盖词；连接器密码短于 min_len 的按整词替换（不在别的词里误伤）。来源按 mtime / 值哈希复查，改了下一次就生效。
    2. 按格式认出来的（credentials.SECRET_PATTERNS：用户贴的、文件和网页里读到的、模型写出来的）：redact() 换成代号 SECRET_<8 位>，
       原值用本机密钥封存进 kv（同 model_sources），执行工具时 reveal_obj() 换回真值——模型拿代号就能把 key 配上，却看不到原文。
    3. 日志、报错、回给端的错误：mask_text() 两类都只换遮盖词，不登记代号。
    只认精确值和格式，编码变形挡不住（见设计文档局限）。"""

    MAX = 512
    VAULT_MAX = 512

    def __init__(self, app: "App", cfg):
        self.app, self.cfg = app, cfg
        self._sig: tuple | None = None
        self._values: list[str] = []
        self._short: re.Pattern | None = None
        self._vault: dict[str, str] | None = None  # 代号 -> 原值
        self._by_value: dict[str, str] = {}
        self._spread: set[str] = set()  # 这一版按格式认出来的值（老版本误封进去的普通单词不在这里，见 redact 的扩散那一段）
        self._strong: set[str] = set()  # 强上下文赋值认出来的值（即使长得像路径 / slug 也要在别处扩散遮罩）
        self._secret_sources: list[Callable[[Path], list[Path]]] = []
        self._files_cache: tuple[tuple, tuple[list[Path], list[Path]]] | None = None

    def add_secret_source(self, fn: Callable[[Path], list[Path]]) -> None:
        """登记一个密钥文件来源：fn(数据目录) 返回一组密钥文件路径（上层装配时登记，如 mcp_client.secret_files）；同一个 fn 重复登记只算一次。"""
        if fn not in self._secret_sources:
            self._secret_sources.append(fn)

    # ---------- 已知值 ----------
    def _config_sig(self, conn) -> tuple:
        """每次调用都 stat 配置文件的 (路径, mtime_ns, size)：文件不变时复用上次解析出的路径清单，改了立刻重算。"""
        paths: list[Path] = []
        if conn is not None:
            try:
                paths.append(Path(conn.config_path))
            except (AttributeError, TypeError, OSError):
                pass
        data_dir = getattr(self.cfg, "data_dir", None)
        if data_dir:
            paths.append(Path(data_dir) / "mcp_servers.toml")
        out = []
        for p in paths:
            try:
                st = p.stat()
                out.append((str(p), st.st_mtime_ns, st.st_size))
            except OSError:
                out.append((str(p), 0, 0))
        return tuple(out)

    def _files(self) -> tuple[list[Path], list[Path]]:
        """(provider / MCP 的密钥文件, 连接器的密码文件)。后者短值也按整词遮。"""
        conn = getattr(self.app, "connectors", None)
        providers = tuple(str(getattr(pr, "token_file", "") or "") for pr in (getattr(self.cfg, "providers", []) or []))
        key = (providers, tuple(self._secret_sources), self._config_sig(conn))
        if self._files_cache is not None and self._files_cache[0] == key:
            return self._files_cache[1]
        out: list[Path] = []
        for pr in getattr(self.cfg, "providers", []) or []:
            if pr.token_file:
                out.append(Path(pr.token_file).expanduser())
        conn_files: list[Path] = []

        def walk(d):
            for k, v in d.items():
                if isinstance(v, dict):
                    walk(v)
                elif isinstance(v, str) and v and _SECRET_FILE_KEY.search(str(k)):
                    conn_files.append(Path(v).expanduser())

        try:
            walk(conn.config() if conn else {})
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 配置读不出就只认别的来源
            pass
        data_dir = getattr(self.cfg, "data_dir", None)
        if data_dir:
            for src in self._secret_sources:
                out.extend(src(Path(data_dir)))
        self._files_cache = (key, (out, conn_files))
        return out, conn_files

    def _env_names(self) -> list[str]:
        """[secrets].env_names 加上名字像密钥的环境变量（key_patterns）；名字清单 5 秒算一次，值每次都核。"""
        import time
        from fnmatch import fnmatchcase

        cached = getattr(self, "_envs", None)
        if cached and time.monotonic() - cached[0] < 5:
            return cached[1]
        named = [e for e in _p().get("secrets.env_names", ["TAVILY_API_KEY"]) if isinstance(e, str)]
        pats = [str(x).upper() for x in _p().get("secrets.key_patterns", []) if isinstance(x, str) and "/" not in str(x)]
        guessed = [k for k in os.environ if any(fnmatchcase(k.upper(), x) for x in pats)]
        out = sorted(set(named + guessed))
        self._envs = (time.monotonic(), out)
        return out

    def _signature(self, files: list[Path], envs: list[str]) -> tuple:
        st = []
        for f in files:
            try:
                s = f.stat()
                st.append((str(f), s.st_mtime_ns, s.st_size))
            except OSError:
                st.append((str(f), 0, 0))
        h = hashlib.sha256("\0".join(f"{e}={os.environ.get(e, '')}" for e in envs).encode()).hexdigest()
        return (tuple(st), h, _p().get("secrets.min_len", 8))

    def values(self) -> list[str]:
        """已知值里够长、按子串遮的那些（长的在前）。"""
        envs = self._env_names()
        files, conn_files = self._files()
        conn = getattr(self.app, "connectors", None)
        extra = [conn.config_path] if conn else []
        data_dir = getattr(self.cfg, "data_dir", None)
        if data_dir:
            extra.append(Path(data_dir) / "mcp_servers.toml")
        sig = self._signature(files + conn_files + extra, envs)
        if sig != self._sig:
            min_len = max(4, int(_p().get("secrets.min_len", 8)))
            vals: set[str] = set()
            short: set[str] = set()
            for f in files + conn_files:
                try:
                    v = f.read_text(encoding="utf-8").strip()
                except OSError:
                    continue
                if len(v) >= min_len:
                    vals.add(v)
                elif len(v) >= 4 and f in conn_files:  # 连接器密码短：整词精确遮（「1234abc」不遮进「x1234abcy」）
                    short.add(v)
            for e in envs:
                v = os.environ.get(e, "").strip()
                if len(v) >= min_len and not v.startswith(("/", "~")) and not any(c.isspace() for c in v):
                    vals.add(v)
            self._values = sorted(vals, key=len, reverse=True)[: self.MAX]
            self._short = (re.compile("|".join(rf"(?<!{_WORD}){re.escape(v)}(?!{_WORD})" for v in sorted(short, key=len, reverse=True)))
                           if short else None)
            self._sig = sig
        return self._values

    # ---------- 代号 ----------
    def _sealer(self):
        return getattr(self.app, "model_sources", None)

    def _load_vault(self) -> dict[str, str]:
        if self._vault is None:
            self._vault = {}
            ms, db = self._sealer(), getattr(self.app, "db", None)
            raw = db.kv_get(VAULT_KV) if db else None
            marked = db.kv_get(VAULT_SPREAD_KV) if db else None
            if raw and ms:
                import json

                try:
                    for ref, sealed in json.loads(raw).items():
                        v = ms._open(ref, sealed)
                        if v:
                            self._vault[ref] = v
                except (ValueError, AttributeError):
                    pass
            self._by_value = {v: k for k, v in self._vault.items()}
            if marked:  # 这一版认过的代号（旧库没有这份标记：里面的值要自己像密钥才扩散）
                import json

                try:
                    doc = json.loads(marked)
                except (ValueError, TypeError):
                    doc = None
                if isinstance(doc, dict):
                    refs = {r for r in doc.get("spread") or [] if isinstance(r, str)}
                    strong_refs = {r for r in doc.get("strong") or [] if isinstance(r, str)}
                else:
                    refs = {r for r in doc or [] if isinstance(r, str)}
                    strong_refs = set()
                self._spread = {self._vault[r] for r in refs if r in self._vault}
                self._strong = {self._vault[r] for r in strong_refs if r in self._vault}
        return self._vault

    def _save_vault(self, vault: dict[str, str]) -> None:
        """把库和「哪些值是这一版认出来的」一起落盘（封存不上不影响本进程内代号可用）。"""
        import json

        ms, db = self._sealer(), getattr(self.app, "db", None)
        if not (ms and db):
            return
        try:
            db.kv_set(VAULT_KV, json.dumps({r: ms._seal(r, v) for r, v in vault.items()}))
            db.kv_set(VAULT_SPREAD_KV, json.dumps({
                "spread": sorted(self._by_value[v] for v in self._spread if v in self._by_value),
                "strong": sorted(self._by_value[v] for v in self._strong if v in self._by_value),
            }))
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 封存失败：本次进程内代号仍可用
            pass

    def _ref_for(self, value: str, *, detected: bool = False, strong: bool = False) -> str:
        import hmac

        vault = self._load_vault()
        changed = False
        if detected and value not in self._spread:  # 按格式认出来的（不是老版本误封的）：之后它在哪儿出现都换
            self._spread.add(value)
            changed = True
        if strong and value not in self._strong:
            self._strong.add(value)
            changed = True
        if changed and value in self._by_value:
            self._save_vault(vault)
        if value in self._by_value:
            return self._by_value[value]
        ms = self._sealer()
        try:
            key = ms._local_key() if ms else b""
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 原 best-effort 捕获，收窄后保持静默
            key = b""
        if not key:  # 没有本机密钥：用进程内随机密钥，不退回固定盐（固定盐的代号能被离线验证猜测的值）；代号只在本进程内有效
            key = self._ephemeral_key = getattr(self, "_ephemeral_key", None) or _secrets.token_bytes(32)
        ref = "SECRET_" + hmac.new(key, value.encode(), hashlib.sha256).hexdigest()[:8]
        vault[ref], self._by_value[value] = value, ref
        while len(vault) > self.VAULT_MAX:
            old = next(iter(vault))
            gone = vault.pop(old)
            self._by_value.pop(gone, None)
            self._spread.discard(gone)
            self._strong.discard(gone)
        self._save_vault(vault)
        return ref

    def reveal(self, text: Any) -> Any:
        """代号换回原值：只在执行工具（写文件、跑命令、发请求）那一刻用，结果回来再遮。"""
        if not isinstance(text, str) or "SECRET_" not in text:
            return text
        vault = self._load_vault()
        return SECRET_REF.sub(lambda m: vault.get(m.group(1) or m.group(2), m.group(0)), text)

    def reveal_obj(self, obj: Any) -> Any:
        """（旧接口，保留给只读用途）代号换回原值。**执行路径不要再用它**：把明文插进参数、尤其是 shell 命令文本，
        就是「卡上写着代号、实际跑的是真密码」的来源（C5-15）。执行走 bind() + oscompat.secret_env_scope()。"""
        if isinstance(obj, str):
            return self.reveal(obj)
        if isinstance(obj, dict):
            return {k: self.reveal_obj(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self.reveal_obj(v) for v in obj]
        return obj

    # ---------- 结构化 Secret 传递 + 审批规范哈希（C5-15） ----------
    def refs(self, obj: Any) -> list[str]:
        """参数里出现的密文引用（SECRET_<8 位>，模板里的 ${PAM_SECRET_<8 位>} 也算），去重、按位置排。"""
        out: list[str] = []

        def walk(v: Any) -> None:
            if isinstance(v, str):
                for m in SECRET_REF.finditer(v):
                    r = m.group(1) or m.group(2)
                    if r not in out:
                        out.append(r)
                for m in _SLOT.finditer(v):
                    r = "SECRET_" + m.group(1)[len(SECRET_ENV_PREFIX):]
                    if r not in out:
                        out.append(r)
            elif isinstance(v, dict):
                for x in v.values():
                    walk(x)
            elif isinstance(v, (list, tuple)):
                for x in v:
                    walk(x)

        walk(obj)
        return out

    def template(self, obj: Any, *, quoted: bool = False) -> Any:
        """参数模板：密文引用换成结构化槽 `${PAM_SECRET_<8 位>}`（幂等）。卡上、审批记录、哈希都看这一份。
        quoted=True（要交给 shell 的工具）：槽外面补一对双引号——展开发生在解析之后，双引号保证值里的 ; | $() 只是
        一个词里的字符，切不开命令行；结构化工具不加引号（那里没有解析面，加了反而把引号写进值里）。"""
        def one(text: str) -> str:
            text = _SLOT.sub(lambda m: "${" + m.group(1) + "}", text)
            out, pos = [], 0
            for m in SECRET_REF.finditer(text):
                slot = "${" + SECRET_ENV_PREFIX + (m.group(1) or m.group(2))[len("SECRET_"):] + "}"
                if quoted and not _quote_at(text, m.start()):
                    slot = '"' + slot + '"'
                out += [text[pos:m.start()], slot]
                pos = m.end()
            return "".join(out) + text[pos:] if out else text

        return self._map(obj, one)

    def approval_digest(self, tool: Any, args: Any) -> str:
        """审批规范哈希：sha256(工具 + 参数模板 + 密文引用集)。与真值无关（真值换了哈希也不变），所以能直接存库、写日志。"""
        import json

        tpl = self.template(args, quoted=str(tool or "") in _SHELL_TOOLS)
        refs = sorted(self.refs(args))
        canon = json.dumps({"tool": str(tool or ""), "template": tpl, "refs": refs},
                           ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(canon.encode("utf-8")).hexdigest()

    def bind(self, tool: Any, args: Any) -> SecretBinding:
        """把一次工具调用的参数绑成「模板 + 受控真值通道」：shell 工具的参数里只留 `${PAM_SECRET_…}` 槽（真值走环境变量），
        结构化工具（不吃 shell）的密文槽就地换成真值（结构化参数槽，没有解析面）。没有密文引用时原样返回。"""
        shell = str(tool or "") in _SHELL_TOOLS
        tpl = self.template(args, quoted=shell)
        refs = self.refs(args)
        digest = self.approval_digest(tool, args)
        if not refs:
            return SecretBinding(args=args, exec_args=args, env={}, refs=(), digest=digest)
        vault = self._load_vault()
        missing = tuple(r for r in refs if r not in vault)
        env = {SECRET_ENV_PREFIX + r[len("SECRET_"):]: vault[r] for r in refs if r in vault}
        unsafe, bad_refs = "", ()
        if shell:
            filled, direct = tpl, False  # 命令文本里只有槽；shell 展开发生在解析之后，值里的元字符改不了命令结构
            bad = sorted({r for r in refs if _quoted_single(tpl, r)})
            unsafe = (f"这些代号写在单引号里（{', '.join(bad)}）：单引号里的槽不会被 shell 展开，密钥拿不到；"
                      "改成双引号，或用结构化参数的工具（不要把它拼进命令）") if bad else ""
            bad_refs = tuple(bad)
        else:
            filled, direct = self._fill(tpl, vault, missing), True  # 结构化参数槽：没有解析面，就地换真值
        return SecretBinding(args=tpl, exec_args=filled, env=env, refs=tuple(refs), digest=digest, missing=missing, direct=direct,
                             unsafe=unsafe, unsafe_refs=bad_refs)

    def _fill(self, obj: Any, vault: dict, missing: tuple) -> Any:
        def one(text: str) -> str:
            return _SLOT.sub(lambda m: vault.get("SECRET_" + m.group(1)[len(SECRET_ENV_PREFIX):], m.group(0)), text)

        return self._map(obj, one)

    @staticmethod
    def _map(obj: Any, fn) -> Any:
        if isinstance(obj, str):
            return fn(obj)
        if isinstance(obj, dict):
            out = {k: Redactor._map(v, fn) for k, v in obj.items()}
            return obj if all(out[k] is obj[k] for k in obj) else out
        if isinstance(obj, list):
            out = [Redactor._map(v, fn) for v in obj]
            return obj if all(a is b for a, b in zip(out, obj)) else out
        if isinstance(obj, tuple):
            return tuple(Redactor._map(v, fn) for v in obj)
        return obj

    # ---------- 遮 ----------
    def batch_redactor(self, lang: str = "zh", *, stash: bool = True) -> Callable[[str], str]:
        """一批字符串共用一个已知值快照和同一个 Redactor 的封存库：快照只取一次，批内每条都走这一个函数。"""
        if not _p().get("secrets.redact", True):
            return lambda text: text
        forms = tuple(form for v in self.values() for form in _forms(v))
        short, m = self._short, mask(lang)

        def one(text: str) -> str:
            return self._redact(text, m, forms, short, stash=stash) if text else text

        return one

    def batch_masker(self) -> Callable[[Any], Any]:
        """一批观察共用一次已知密钥发现。只遮盖，不封存，下批重新核对文件和环境变量。"""
        if not _p().get("secrets.redact", True):
            return lambda obj: obj
        one = self.batch_redactor("zh", stash=False)
        return lambda obj: self._map(obj, one)

    def redact(self, text: Any, lang: str = "zh", *, stash: bool = True) -> Any:
        """stash=True（进模型、上屏、入库）：已知值换遮盖词，按格式认出的换代号；stash=False（日志、报错）：都换遮盖词。"""
        if not isinstance(text, str) or not text or not _p().get("secrets.redact", True):
            return text
        forms = tuple(form for v in self.values() for form in _forms(v))
        return self._redact(text, mask(lang), forms, self._short, stash=stash)

    def _redact(self, text: str, m: str, forms: tuple[str, ...], short: re.Pattern | None, *, stash: bool) -> str:
        from .credentials import looks_non_secret_path_or_slug, replace_spans, secret_spans, secretish, strong_secret_values

        for form in forms:  # 原值，以及 JSON 字符串里的转义形式（值里有引号、反斜杠、非 ASCII 时两者不同）
            if form in text:
                text = text.replace(form, m)
        if short is not None:
            text = short.sub(m, text)
        text = _SLOT.sub(m, text)  # 参数模板里的密文槽在界面 / 入库里也按遮盖词显示（真值不在里面，代号也不必露出来）
        vault = self._load_vault() if (stash or self._vault) else {}
        # 封存过的值在别处再出现也换成代号 / 遮盖词（C5-03）：真被认出来过的（这一版按格式认出的，或本身就像密钥的）不再问第二遍——
        # 那个二次过滤正是「同一个密码换个地方再出现就明文漏出去」的原因。但只在老版本里被封存过、这一版从没认出过的普通单词
        # （key: search 的 search）或历史误封存的工作区路径 / 代码文件名不算：它们在哪儿出现都原样留着。
        # 前后不连着字母数字的限制照旧。
        spread = self._spread if vault else ()
        strong_vals = strong_secret_values(text)
        candidates = set(self._by_value) | strong_vals if vault or strong_vals else set()
        for v in sorted(candidates, key=len, reverse=True):
            if not v or v not in text:
                continue
            strong_hit = v in self._strong or v in strong_vals
            known = v in self._by_value
            if not (strong_hit or (known and not looks_non_secret_path_or_slug(v) and (v in spread or secretish(v)))):
                continue
            if stash:
                rep = self._by_value.get(v) or self._ref_for(v, detected=True, strong=strong_hit)
            else:
                rep = m
            text = re.sub(rf"(?<!{_WORD}){re.escape(v)}(?!{_WORD})", lambda _m, r=rep: r, text)

        def one(v: str) -> str | None:
            if v == m or _REF_ONLY.fullmatch(v) or v in (mask("zh"), mask("en")):
                return None
            return self._ref_for(v, detected=True, strong=v in strong_vals) if stash else m

        return replace_spans(text, secret_spans(text), one)

    def mask_text(self, text: Any, lang: str = "zh") -> Any:
        return self.redact(text, lang, stash=False)

    def redact_obj(self, obj: Any, lang: str = "zh", *, stash: bool = True, fn: Callable[[str], str] | None = None) -> Any:
        """工具参数、tool_calls 这类结构：逐个字符串遮（JSON 字符串形式的 arguments 也是字符串，直接遮）。没有命中原样返回同一个对象。
        fn 传预先建好的批处理函数时直接复用，一次调用只取一次已知值快照。"""
        one = fn if fn is not None else self.batch_redactor(lang, stash=stash)
        if isinstance(obj, str):
            return one(obj)
        if isinstance(obj, dict):
            out = {k: self.redact_obj(v, lang, stash=stash, fn=one) for k, v in obj.items()}
            return obj if all(out[k] is obj[k] for k in obj) else out
        if isinstance(obj, list):
            out = [self.redact_obj(v, lang, stash=stash, fn=one) for v in obj]
            return obj if all(a is b for a, b in zip(out, obj)) else out
        return obj


class StreamRedactor:
    """流式回复逐段遮：尾部还可能是半截密钥的那串（字母数字和 ._-/+=:@~）先扣住，等它结束再遮了放出；前面 64 字留作上下文，
    「Bearer …」「API_KEY=…」这类说法在前、值在后的也认得出。flush() 全放。"""

    _TAILCH = re.compile(r"[A-Za-z0-9._\-/+=:@~$'\"{}]*$")

    def __init__(self, red: Redactor, lang: str = "zh"):
        self.red, self.lang, self.buf, self.ctx = red, lang, "", ""

    def feed(self, x: str) -> str:
        self.buf += x or ""
        tail = self._TAILCH.search(self.buf)
        cut = tail.start() if tail and len(self.buf) - tail.start() <= 4096 else len(self.buf)
        head, self.buf = self.buf[:cut], self.buf[cut:]
        return self._emit(head)

    def flush(self) -> str:
        s, self.buf = self.buf, ""
        return self._emit(s)

    def _emit(self, s: str) -> str:
        if not s:
            return ""
        whole = self.red.redact(self.ctx + s, self.lang)
        out = whole[len(self.ctx):] if whole.startswith(self.ctx) else self.red.redact(s, self.lang)
        self.ctx = (self.ctx + s)[-64:]
        return out


class LogRedactFilter:
    """挂在日志 handler 上：消息和异常文字都先 mask_text 再写（N-D31-03）。"""

    def __init__(self, red: Redactor):
        self.red = red

    def filter(self, record) -> bool:
        try:
            msg = record.getMessage()
            red = self.red.mask_text(msg)
            if red != msg or record.args:
                record.msg, record.args = red, None
            if record.exc_info and not record.exc_text:
                import logging

                record.exc_text = logging.Formatter().formatException(record.exc_info)
            if record.exc_text:
                record.exc_text = self.red.mask_text(record.exc_text)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as e:  # 遮盖出错：宁可不写原文也不能把没遮的密钥写进日志（只留一行说明，日志本身不丢）
            record.msg, record.args, record.exc_info, record.exc_text = f"[日志遮盖出错（{type(e).__name__}），原文已省略]", None, None, None
        return True


_APP_OF: Callable[[], Any] | None = None  # 崩溃钩子拿 Redactor 用：启动时装钩子，App 开好后再登记取法（C5-06）


def scrub_text(text: str, red: "Redactor | None" = None) -> str:
    """崩溃堆栈 / 未捕获异常里的文字脱敏（C5-06）：有 Redactor 就走它（已知值 + 格式 + 已封存代号）；
    没有（App 还没开就崩）就用格式规则 + 名字像密钥的环境变量值，绝不因为「拿不到 App」就不遮。"""
    if not text:
        return text
    if red is not None:
        try:
            return red.mask_text(text)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 遮盖本身出错也不能把原文写出去
            pass
    from .credentials import redact_secrets

    out = redact_secrets(text)
    try:
        pats = [str(x).upper() for x in _p().get("secrets.key_patterns", []) if isinstance(x, str) and "/" not in str(x)]
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 原 best-effort 捕获，收窄后保持静默
        pats = []
    for name, value in list(os.environ.items()):
        if not value or len(value) < 8 or any(c.isspace() for c in value):
            continue
        if any(_fnmatch(name.upper(), pat) for pat in pats) and value in out:
            out = out.replace(value, mask("zh"))
    return out


def _fnmatch(name: str, pat: str) -> bool:
    from fnmatch import fnmatchcase

    return fnmatchcase(name, pat)


def install_excepthook(app_getter: Callable[[], Any] | None = None, stream: Any = None) -> Callable:
    """启动即装：未捕获异常（httpx 的连接错误会把整个 URL / 请求头 / token 带进异常串）落 stderr 之前先脱敏，
    之后才进日志文件（C5-06）。app_getter 返回 App（拿它的 Redactor）；返回 None 时用格式规则 + 环境变量值遮。
    返回装上去的钩子（测试可直接调用它，不必造真崩溃）。"""
    import traceback

    global _APP_OF
    if app_getter is not None:
        _APP_OF = app_getter

    def hook(exc_type, exc, tb) -> None:
        app = None
        try:
            app = _APP_OF() if _APP_OF is not None else None
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # App 还没装配好：退回格式规则
            app = None
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        try:
            text = scrub_text(text, getattr(app, "redactor", None))
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # best-effort: 遮不住就只写异常类型，不写原文
            text = f"{getattr(exc_type, '__name__', 'Exception')}: [崩溃信息脱敏失败，原文已省略]\n"
        try:
            (stream or sys.stderr).write(text if text.endswith("\n") else text + "\n")
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # best-effort: stderr 都写不进去（已被关闭），不再抛
            pass

    sys.excepthook = hook
    return hook


def _tz_name(tz: tzinfo, dt: datetime) -> str:
    return getattr(tz, "key", None) or dt.strftime("UTC%z")


def weekday(dt: datetime, lang: str = "zh") -> str:
    names = _p().get(_lang_key("time_tag.weekdays", lang), [])
    if isinstance(names, list) and len(names) == 7:
        return str(names[dt.weekday()])
    return dt.strftime("%a")


def readable_time(ts: float | None, tz: tzinfo, lang: str = "zh", ref: float | None = None) -> str | None:
    """工具交给模型的时间（MC25：提醒回执里出现「Asia/Shanghai」、+08:00）：按他的时区写成能直接念给他的话，不带时区名和偏移。
    今天 / 明天 / 昨天 21:00；其余「11月12日 周四 09:00」，跨年带年份。英文：today 21:00 / Thu, Nov 12 09:00。
    ref 不给时「今天」取 pam.base.clock（评测冻结时钟下是冻结那一天），事件本身的时刻 ts 不动。"""
    if not ts:
        return None
    dt = datetime.fromtimestamp(ts, tz=tz)
    today = (datetime.fromtimestamp(ref, tz=tz) if ref is not None else clock.now_local(tz)).date()
    hm = dt.strftime("%H:%M")
    days = (dt.date() - today).days
    zh = lang == "zh"
    rel = {0: ("今天", "today"), 1: ("明天", "tomorrow"), -1: ("昨天", "yesterday")}.get(days)
    if rel:
        return f"{rel[0 if zh else 1]} {hm}"
    if zh:
        year = f"{dt.year}年" if dt.year != today.year else ""
        return f"{year}{dt.month}月{dt.day}日 {weekday(dt, lang)} {hm}"
    year = f" {dt.year}" if dt.year != today.year else ""
    return f"{dt.strftime('%a')}, {dt.strftime('%b')} {dt.day}{year} {hm}"


def iso_local(app: "App", ts: float | None, fmt: str | None = None) -> str | None:
    """给模型 / 给人看的时刻按所在地（user_tz）写（G-C8-04）：默认 ISO 到分钟并带偏移（2026-11-12T09:00+08:00）；给了 fmt 按 strftime 写。"""
    if not ts:
        return None
    dt = datetime.fromtimestamp(ts, tz=user_tz(app))
    return dt.strftime(fmt) if fmt else dt.isoformat(timespec="minutes")


def tag_ts(ts: float, tz: tzinfo) -> float:
    """时间标签取哪个时刻：默认就是消息自己的 created_at（入库的真实钟，不动）。
    评测核把「今天」冻住时（PAM_TEST_MODE=1 + PAM_TEST_NOW，见 pam.base.clock）改用冻结的现在——**仅测试模式**。
    为什么可以冻：标签只进发给模型的消息、不入库（to_openai 里加的），消息的 created_at 一个字节都不改；
    不冻的话 12-04 的用例在 12-07 跑，模型看到自己那条「今天」的消息标着 12-07，于是把 12-07 当成今天。"""
    frozen = clock.frozen_now(tz)
    return frozen.timestamp() if frozen is not None else ts


def time_tag(ts: float, tz: tzinfo, lang: str = "zh") -> str:
    """S-TM-1：[2026-10-30 周五 14:05 Asia/Shanghai]；星期由代码算，格式取 [time_tag].format_*。
    时刻经 tag_ts：冻结模式下是冻结的现在（仅测试模式），其余情况就是传进来的 ts。"""
    dt = datetime.fromtimestamp(tag_ts(ts, tz), tz=tz)
    fmt = _p().get(_lang_key("time_tag.format", lang), "[{date} {weekday} {hm} {tz}]")
    try:
        return fmt.format(date=dt.strftime("%Y-%m-%d"), weekday=weekday(dt, lang), hm=dt.strftime("%H:%M"), tz=_tz_name(tz, dt))
    except (KeyError, IndexError, ValueError):
        return f"[{dt.strftime('%Y-%m-%d %H:%M')} {_tz_name(tz, dt)}]"


def client_tz(value: Any) -> str | None:
    """S-TM-11：端上报的设备时区（IANA 名）。不是合法 IANA 名、或 policy 关掉时返回 None，不报错。"""
    if not _p().get("time_tag.client_enabled", True) or not isinstance(value, str):
        return None
    v = value.strip()
    if not v or len(v) > 64 or "/" not in v and v not in ("UTC", "GMT"):
        return None
    try:
        ZoneInfo(v)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None
    return v


def device_tag(ts: float, tz: tzinfo, client: str | None, lang: str = "zh") -> str:
    """S-TM-11：设备时区和他的时区在这一刻偏移不同时，返回设备那边的时间标签；相同或没有就返回空串。"""
    if not client:
        return ""
    try:
        ctz = ZoneInfo(client)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return ""
    here, there = datetime.fromtimestamp(ts, tz=tz), datetime.fromtimestamp(ts, tz=ctz)
    if here.utcoffset() == there.utcoffset():
        return ""
    fmt = _p().get(_lang_key("time_tag.client_format", lang), "[{date} {weekday} {hm} {tz}]")
    try:
        return fmt.format(date=there.strftime("%Y-%m-%d"), weekday=weekday(there, lang), hm=there.strftime("%H:%M"), tz=client)
    except (KeyError, IndexError, ValueError):
        return f"[{there.strftime('%Y-%m-%d %H:%M')} {client}]"


def device_tag_example(ts: float, tz: tzinfo, lang: str = "zh") -> str:
    """date_time 块里设备时间的示例：取一个和他的时区偏移不同的地方（policy [time_tag].client_example_zones 依次试）。"""
    for z in _p().get("time_tag.client_example_zones", ["America/Los_Angeles", "Asia/Shanghai"]):
        got = device_tag(ts, tz, str(z), lang)
        if got:
            return got
    return ""


def now_text(tz: tzinfo, lang: str = "zh") -> str:
    """S-TM-10：系统提示兜底那行的"现在"，星期按实例语言。
    时钟走 pam.base.clock：评测核冻结时（PAM_TEST_MODE=1 + PAM_TEST_NOW）是冻结那一天；没冻结就是本模块的 datetime.now(tz)。
    冻不冻只由 clock.frozen_now 判（env 判断不在调用点再抄一份），但没冻结时走本模块这个 datetime——它是可替换的钟，
    「跨轮时间在走」的用例（prefix 缓存：现在几点只在本轮上下文里变）靠它把两轮之间推过去。"""
    frozen = clock.frozen_now(tz)
    dt = frozen if frozen is not None else datetime.now(tz)
    return f"{dt.strftime('%Y-%m-%d %H:%M')} {weekday(dt, lang)}"


def fixed_offset_note(tz: tzinfo, lang: str = "zh") -> str:
    """生效的时区是固定偏移（USER.md 写了「UTC-5」，没有夏令时规则）时给模型的一句提醒（G-C8-19）；IANA 名、UTC 返回空串。"""
    if getattr(tz, "key", None) or not isinstance(tz, timezone) or tz.utcoffset(None) == timedelta(0):
        return ""
    note = str(_p().get(_lang_key("timezone.fixed_offset_note", lang), "") or "")
    return note.replace("{tz}", str(tz)) if note else ""


def tz_prompt_label(lang: str = "zh") -> str:
    """date_time 块让模型写进 USER.md 的行首（[timezone].prompt_label_*）；tz_from_user_md 一定认它。"""
    default = "Timezone: " if lang == "en" else "时区："
    return str(_p().get(_lang_key("timezone.prompt_label", lang), default) or default)


_IANA = re.compile(r"(?<![A-Za-z0-9_/+\-])([A-Za-z][A-Za-z0-9_\-]*(?:/[A-Za-z0-9_+\-]+)+)(?![A-Za-z0-9_/])")
_OFFSET = re.compile(r"(?<![A-Za-z])(?:UTC|GMT)\s*(?:([+\-−])\s*(\d{1,2})(?::?(\d{2}))?)?(?![A-Za-z0-9])", re.I)
_MD = re.compile(r"[*`]+|__")  # 加粗、行内代码；单个下划线是 IANA 名的一部分（Buenos_Aires），不去


def _labels() -> list[str]:
    p = _p()
    out = [tz_prompt_label("zh"), tz_prompt_label("en")]
    out += [x for x in p.get("timezone.user_md_labels", ["时区：", "时区:", "Timezone:"]) if isinstance(x, str)]
    seen, res = set(), []
    for x in out:
        k = x.strip().rstrip("：:").strip().lower()
        if k and k not in seen:
            seen.add(k)
            res.append(k)
    return res


def parse_tz_value(value: str) -> tzinfo | None:
    """时区行冒号后面的值：先找 IANA 名（"上海（Asia/Shanghai）"也认）；再认 UTC / GMT / UTC+8 / GMT-05:30 这类偏移；
    最后查 [timezone].aliases（"北京时间" → Asia/Shanghai）。都不是返回 None。"""
    v = _MD.sub("", value or "").strip()
    if not v:
        return None
    for m in _IANA.finditer(v):
        try:
            return ZoneInfo(m[1])
        except (ValueError, KeyError, OSError, ZoneInfoNotFoundError):
            continue
    m = _OFFSET.search(v)
    if m:
        if not m[1]:
            return ZoneInfo("UTC")
        h, mi = int(m[2]), int(m[3] or 0)
        if h > 14 or mi >= 60:
            return None
        sign = -1 if m[1] in "-−" else 1
        return timezone(sign * timedelta(hours=h, minutes=mi))
    aliases = _p().get("timezone.aliases", {}) or {}
    for k in sorted(aliases, key=len, reverse=True):
        if k and k.lower() in v.lower():
            try:
                return ZoneInfo(str(aliases[k]))
            except (ValueError, KeyError, OSError, ZoneInfoNotFoundError):
                return None
    return None


def tz_from_user_md(text: str) -> tzinfo | None:
    """S-TM-9：USER.md 里"时区：<值>" / "Timezone: <值>" 的行。标签后冒号全半角都认，加粗、列表符号去掉再比；
    值见 parse_tz_value。空行和解析不了的行跳过、接着往下找；有几行能解析就取最后一行（后台新写的在后面）。"""
    p = _p()
    if not text or not p.get("timezone.from_user_md", True):
        return None
    labels = _labels()
    found: tzinfo | None = None
    for line in text.splitlines():
        s = _MD.sub("", line).strip().lstrip("-+>• ").strip()
        low = s.lower()
        for lab in labels:
            if not low.startswith(lab):
                continue
            rest = s[len(lab):].lstrip()
            if not rest or rest[0] not in "：:":
                continue
            got = parse_tz_value(rest[1:])
            if got is not None:
                found = got
            break
    return found


def user_tz(app: "App") -> tzinfo:
    """S-TM-9 唯一时区：所在地（最近在用的设备，手机在线以手机为准，R3-29 / location.py）→ USER.md 的时区行 → [schedule] timezone → 本机时区。
    USER.md 记的是他自己说的长期时区，比部署时写的配置新，所以排在配置前面。tasks / proactive / memory / diary / 时间标签都调它。"""
    from ..base import location
    from ..base import schedule as sch

    here = location.zone(app)
    if here is not None:
        return here
    ws = getattr(app, "ws", None)
    if ws is not None:
        try:
            got = tz_from_user_md(ws.read("USER.md"))
        except OSError:
            got = None
        if got is not None:
            return got
    return sch.get_tz(getattr(app.cfg, "timezone", None) or None)
