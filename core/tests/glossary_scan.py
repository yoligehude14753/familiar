"""用户可见文案扫描器：从各端源码里抽出「会显示给用户的文字」，查有没有内部自造词。

干什么：术语守卫（test_user_visible_glossary.py）和人工排查共用的扫描器。
怎么跑：python core/tests/glossary_scan.py [--md]      # 打印命中；有命中退出码 1
规则出处：docs/design/glossary.md（禁用词表就是那份术语表的「禁用」栏）。

抽取方式（只看用户能看到的文字，注释/日志/协议字段名不看）：
- web/windows（TS/TSX）、macos 与 ios（Swift，ios 不含 Tests/）：词法扫描，去掉注释，取字符串字面量；JSX 文本（中文）按「去注释后的剩余行」查；
  含 console. / logger. / NSLog / print( 的行视为日志不查，注入进来的 logger（deps.log / logLine）同理。
- android：res/values*/strings*.xml 的 <string>/<item> 文本。
- macOS Localizable.strings：右侧的值。
- site/public：html 去 <style>、注释后的全部文本 + JS 里的字符串。
- core（Python）：ast 取字符串常量，排除 docstring、logging/print 调用的实参、
  以及白名单里登记的「给模型看的内部提示词」文件。
"""
from __future__ import annotations

import ast
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# ---------------------------------------------------------------- 禁用词
# (名字, 正则, 作用语言)  zh 规则对含中文的文本生效，en 规则对「像一句话的英文字符串」生效
# 已“毕业”的词（2026-12-14，beta.28 交付决策）：`同步` / `sync` 不再算内部术词 —— 团队项目的
# 「项目同步包 / Project sync bundle」「打包并同步 / Bundle and sync」是产品设计定的功能名，
# 已随 beta.28 上线在 25 处用户文案里（web/src/i18n/en.ts、web/src/pages/ProjectExport.tsx）。
# 这类“功能名即用户词”的情形按产品口径处理：从禁用词表移除并在评审记录里留痕，不是把门禁关掉；
# 其余内部术语（中继 / 本机核 / 配对码 / Core / relay / local core …）继续拦。
BANNED: list[tuple[str, str, str]] = [
    ("共享中继", r"共享中继", "zh"),
    ("分享通道", r"分享通道", "zh"),
    ("官方通道", r"官方通道", "zh"),
    ("中继", r"中继(?!续)", "zh"),
    ("数据空间", r"数据空间", "zh"),
    ("服务端", r"服务端", "zh"),
    ("网页版本", r"网页版本", "zh"),
    ("混合模式", r"混合模式", "zh"),
    ("协议链接", r"协议链接", "zh"),
    ("本机核", r"本机核", "zh"),
    ("配对码", r"配对码", "zh"),
    ("连接器", r"连接器", "zh"),  # 设置里的入口叫「服务」（Services），0.4.0.1 起；模型读的 prompt / 工具说明里的 connector 术语走白名单
    ("接入码", r"接入码", "zh"),
    ("服务商", r"服务商", "zh"),
    ("接管", r"接管", "zh"),
    ("接过来", r"接过来", "zh"),
    ("转接", r"转接", "zh"),
    ("Core", r"(?<![A-Za-z_])Core(?![A-Za-z_])", "any"),
    ("token", r"(?<![A-Za-z_])[Tt]okens?(?![A-Za-z_])", "any"),
    ("relay", r"(?<![A-Za-z_])[Rr]elay(?:s|ed)?(?![A-Za-z_])", "en"),
    ("official channel", r"(?<![A-Za-z])[Oo]fficial (?:share )?channel", "en"),
    ("takeover", r"(?<![A-Za-z_])(?:[Tt]ake[- ]?over|[Tt]ak(?:e|es|ing) over)(?![A-Za-z_])", "en"),
    ("pairing code", r"(?<![A-Za-z])(?:[Pp]airing|[Aa]ccess) codes?", "en"),
    ("local core", r"(?<![A-Za-z])[Ll]ocal [Cc]ore", "en"),
    ("hybrid mode", r"(?<![A-Za-z])[Hh]ybrid mode", "en"),
    ("protocol link", r"(?<![A-Za-z])[Pp]rotocol link", "en"),
    ("web version", r"(?<![A-Za-z])[Ww]eb version", "en"),
    ("server version", r"(?<![A-Za-z])[Ss]erver version", "en"),
]
_COMPILED = [(n, re.compile(p), lang) for n, p, lang in BANNED]
_CJK = re.compile(r"[\u4e00-\u9fff]")


@dataclass(frozen=True)
class Hit:
    path: str
    line: int
    term: str
    text: str
    end: int = 0

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: [{self.term}] {self.text.strip()[:140]}"


# 抽文字前先抹掉的片段：网址 / 域名 / 链接协议（relay.xxx.uk 是地址不是措辞）、系统设置里的原文按钮名（用户要对着点）、SQL 语句
_NEUTRAL = [
    re.compile(r"https?://\S+|familiar://\S+|\b[\w.-]+\.(?:uk|com|cn|dev|org)(?:/\S*)?"),
    re.compile(r"使用配对码配对设备|Pair device with pairing code"),
    re.compile(r"\{\{[A-Za-z_]+\}\}"),  # 提示词模板占位符 {{token}}
    # 安装脚本 / 命令行 `pam setup status` 的原样输出：AI 助手要对着这几句找成功标志，改词必须连脚本和命令行一起改（见 docs/design/glossary.md「后续项」）
    re.compile(r"Core 已就绪|Core 在运行|连不上本机的 Core|Core is ready|Core is running"),
    re.compile(r"[Tt]rust [Tt]okens?"),  # Chrome 的 Trust Tokens 数据库文件名（隐私文件黑名单里的文件名）
]
_SQL = re.compile(r"^\s*(?:SELECT|INSERT|UPDATE|DELETE|CREATE|ALTER|DROP|PRAGMA|WITH)\b", re.I)


def check_text(text: str) -> list[str]:
    """一段「用户可见文字」里命中的禁用词名。"""
    if _SQL.match(text):
        return []
    for rx in _NEUTRAL:
        text = rx.sub(" ", text)
    out: list[str] = []
    has_cjk = bool(_CJK.search(text))
    sentence_like = has_cjk or bool(re.search(r"[A-Za-z]+[\s(]+[A-Za-z]+", text)) or bool(re.search(r"(?:\{\w*\}|%\d?\$?[sd])\s+[A-Za-z]|[A-Za-z]\s+(?:\{\w*\}|%\d?\$?[sd])", text)) or bool(re.fullmatch(r"[A-Z][a-z]+", text.strip()))
    for name, rx, lang in _COMPILED:
        if lang == "zh" and not has_cjk:
            continue
        if lang in ("en", "any") and not sentence_like:
            continue
        if lang == "en" and has_cjk:
            # 中文句子里夹着的英文词也算（如「Core 版本」），所以 en 规则对中文句子同样生效
            pass
        if rx.search(text):
            out.append(name)
    return out


# ---------------------------------------------------------------- C 系语言（TS/TSX/Swift）词法
# 日志行不算文案（docs/design/glossary.md 总规则 4）：除了 console./logger./print( 这类直呼，还有壳里注入的 logger
# —— Windows 壳的 `deps.log(...)` / `logLine(...)` 只写 %APPDATA%\Familiar\logs\familiar.log，里面照实写「本机核」
# 这类内部词是排障要用的、不上屏；不认这种写法就会把日志当文案拦下来（beta.28 门禁这 7 处假红就是这条）。
_LOG_LINE = re.compile(r"console\.|logger\.|NSLog\(|\bprint\(|os_log|Logger\(|log\.(?:info|warn|error|debug)\(|PamLog\.|\.log\(|\blogLine\(")


def _lex_c_like(src: str, *, swift: bool = False, spans: "list[tuple[int, int]] | None" = None) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """返回 (字符串字面量[(行号, 内容)], 去注释且字符串换成空串后的代码行[(行号, 行)])。"""
    strings: list[tuple[int, str]] = []
    code_lines: list[tuple[int, str]] = []
    i, n, line = 0, len(src), 1
    buf: list[str] = []

    def flush() -> None:
        nonlocal buf
        code_lines.append((line, "".join(buf)))
        buf = []

    while i < n:
        c = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if c == "\n":
            flush()
            line += 1
            i += 1
            continue
        if c == "/" and nxt == "/":
            while i < n and src[i] != "\n":
                i += 1
            continue
        if c == "/" and nxt == "*":
            depth = 1
            i += 2
            while i < n and depth:
                if src[i] == "\n":
                    flush()
                    line += 1
                if swift and src.startswith("/*", i):
                    depth += 1
                    i += 2
                    continue
                if src.startswith("*/", i):
                    depth -= 1
                    i += 2
                    continue
                i += 1
            continue
        if swift and c == '"' and src.startswith('"""', i):
            start_line = line
            j = i + 3
            while j < n and not src.startswith('"""', j):
                if src[j] == "\n":
                    line += 1
                j += 1
            strings.append((start_line, src[i + 3 : j]))
            if spans is not None:
                spans.append((i + 3, j))
            i = j + 3
            buf.append('""')
            continue
        if c == "/" and not swift and nxt not in "/*":
            prev = "".join(buf).rstrip()[-1:] if buf else ""
            tail = "".join(buf).rstrip()
            if prev in ("", "(", ",", "=", ":", "[", "!", "&", "|", "?", "{", "}", ";") or tail.endswith("return"):
                j = i + 1
                in_cls = False
                while j < n and src[j] != "\n":
                    d = src[j]
                    if d == "\\":
                        j += 2
                        continue
                    if d == "[":
                        in_cls = True
                    elif d == "]":
                        in_cls = False
                    elif d == "/" and not in_cls:
                        break
                    j += 1
                if j < n and src[j] == "/":
                    i = j + 1
                    while i < n and src[i].isalpha():
                        i += 1
                    buf.append("/r/")
                    continue
        if c in "\"'`":
            if c == "'" and swift:
                buf.append(c)
                i += 1
                continue
            q = c
            start_line = line
            j = i + 1
            s: list[str] = []
            while j < n:
                d = src[j]
                if d == "\\" and j + 1 < n:
                    s.append(src[j : j + 2])
                    j += 2
                    continue
                if d == "\n":
                    if q != "`":
                        break
                    line += 1
                if d == q:
                    break
                s.append(d)
                j += 1
            body = "".join(s)
            if q == "`":
                body = re.sub(r"\$\{[^}]*\}", "{}", body)
            strings.append((start_line, body))
            if spans is not None:
                spans.append((i + 1, j))
            buf.append(q + q)
            i = j + 1
            continue
        buf.append(c)
        i += 1
    flush()
    return strings, code_lines


def _scan_c_like(path: Path, *, swift: bool = False) -> list[Hit]:
    rel = str(path.relative_to(ROOT))
    src = path.read_text("utf-8", errors="replace")
    if path.suffix == ".html":  # HTML 注释不是界面文字：换成同样行数的空行，行号不变
        src = re.sub(r"<!--.*?-->", lambda m: "\n" * m.group(0).count("\n"), src, flags=re.S)
    lines = src.split("\n")
    strings, code_lines = _lex_c_like(src, swift=swift)
    hits: list[Hit] = []
    seen: set[tuple[int, str]] = set()
    for ln, s in strings:
        raw_line = lines[ln - 1] if ln - 1 < len(lines) else ""
        if _LOG_LINE.search(raw_line):
            continue
        for term in check_text(s):
            if (ln, term) not in seen:
                seen.add((ln, term))
                hits.append(Hit(rel, ln, term, s))
    # JSX 文本 / 去掉字符串后的剩余代码里的中文
    for ln, code in code_lines:
        if not _CJK.search(code):
            continue
        raw_line = lines[ln - 1] if ln - 1 < len(lines) else ""
        if _LOG_LINE.search(raw_line):
            continue
        for term in check_text(code):
            if (ln, term) not in seen:
                seen.add((ln, term))
                hits.append(Hit(rel, ln, term, raw_line))
    return hits


# ---------------------------------------------------------------- Android strings.xml
_XML_ITEM = re.compile(r"<(string|item)\b([^>]*)>(.*?)</\1>", re.S)


def _scan_android_xml(path: Path) -> list[Hit]:
    rel = str(path.relative_to(ROOT))
    src = path.read_text("utf-8", errors="replace")
    src_nc = re.sub(r"<!--.*?-->", lambda m: "\n" * m.group(0).count("\n"), src, flags=re.S)
    hits: list[Hit] = []
    for m in _XML_ITEM.finditer(src_nc):
        text = m.group(3)
        line = src_nc.count("\n", 0, m.start()) + 1
        for term in check_text(text):
            hits.append(Hit(rel, line, term, text))
    return hits


# ---------------------------------------------------------------- macOS Localizable.strings
_STRINGS_KV = re.compile(r'^\s*"((?:[^"\\]|\\.)*)"\s*=\s*"((?:[^"\\]|\\.)*)"\s*;', re.M)


def _scan_localizable(path: Path) -> list[Hit]:
    rel = str(path.relative_to(ROOT))
    src = path.read_text("utf-8", errors="replace")
    hits: list[Hit] = []
    for m in _STRINGS_KV.finditer(src):
        line = src.count("\n", 0, m.start()) + 1
        for text in (m.group(1), m.group(2)):
            for term in check_text(text):
                hits.append(Hit(rel, line, term, text))
    return hits


# ---------------------------------------------------------------- site/public
def _scan_site(path: Path) -> list[Hit]:
    rel = str(path.relative_to(ROOT))
    src = path.read_text("utf-8", errors="replace")
    if path.suffix == ".js":
        return _scan_c_like(path)
    if path.suffix == ".md":
        # 代码块和行内代码是命令/日志原文，不是措辞
        text = re.sub(r"```.*?```", lambda m: "\n" * m.group(0).count("\n"), src, flags=re.S)
        text = re.sub(r"`[^`\n]*`", " ", text)
    else:
        text = re.sub(r"<style\b.*?</style>", lambda m: "\n" * m.group(0).count("\n"), src, flags=re.S)
        text = re.sub(r"<!--.*?-->", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    hits: list[Hit] = []
    for ln, line in enumerate(text.split("\n"), 1):
        # 去掉标签里的 class/id/href/data-* 属性噪声，只留文字和 title/alt/aria/placeholder 之类的可见属性
        vis = re.sub(r"\b(?:class|id|href|src|rel|type|name|data-[\w-]+|style|for|target)=\"[^\"]*\"", "", line)
        for term in check_text(vis):
            hits.append(Hit(rel, ln, term, line))
    return hits


# ---------------------------------------------------------------- core（Python ast）
_PY_LOG_FUNCS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "log", "print", "write"}


class _PyVisible(ast.NodeVisitor):
    def __init__(self) -> None:
        self.found: list[tuple[int, str]] = []
        self._skip: set[int] = set()

    def _mark_docstring(self, node: ast.AST) -> None:
        body = getattr(node, "body", None)
        if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant):
            if isinstance(body[0].value.value, str):
                self._skip.add(id(body[0].value))

    def visit_Module(self, node: ast.Module) -> None:
        self._mark_docstring(node)
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._mark_docstring(node)
        self.generic_visit(node)

    visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._mark_docstring(node)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        f = node.func
        name = f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else "")
        owner = ""
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
            owner = f.value.id
        is_log = (name in _PY_LOG_FUNCS and owner in {"log", "logger", "logging", "_log", "_logger", "LOG", "LOGGER", "sys", "stderr"}) or name == "print"
        if is_log or name in {"warn", "_dbg", "_debug"} and owner in {"warnings", ""}:
            for sub in ast.walk(node):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                    self._skip.add(id(sub))
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str) and id(node) not in self._skip:
            self.found.append((node.lineno, node.value, getattr(node, "end_lineno", node.lineno) or node.lineno))


def _scan_python(path: Path) -> list[Hit]:
    rel = str(path.relative_to(ROOT))
    src = path.read_text("utf-8", errors="replace")
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    v = _PyVisible()
    v.visit(tree)
    hits: list[Hit] = []
    seen: set[tuple[int, str]] = set()
    lines = src.split("\n")
    for ln, s, end in v.found:
        for term in check_text(s):
            # 日志行（logger.xxx 的 f-string 之类漏网）再用文本行兜底
            raw = lines[ln - 1] if ln - 1 < len(lines) else ""
            if re.search(r"\blog(?:ger)?\.(?:debug|info|warning|error|exception)\(", raw):
                continue
            if (ln, term) not in seen:
                seen.add((ln, term))
                hits.append(Hit(rel, ln, term, s.replace("\n", " "), end))
    return hits


# ---------------------------------------------------------------- 提示词/模板文件（core/src/pam/prompts/**/*.md）
def _scan_plain(path: Path) -> list[Hit]:
    rel = str(path.relative_to(ROOT))
    hits: list[Hit] = []
    for ln, line in enumerate(path.read_text("utf-8", errors="replace").split("\n"), 1):
        for term in check_text(line):
            hits.append(Hit(rel, ln, term, line))
    return hits


# ---------------------------------------------------------------- 功能模块登记（core/src/pam/modules/REGISTRY.toml）
# 设置 › 管理里的功能名和一句话说明（name_zh / summary_zh / name_en / summary_en …）直接显示给用户；注释和 owns / jobs 等键是内部写法，不扫。
_TOML_TEXT = re.compile(r"^\s*[A-Za-z_]+_(?:zh|en)\s*=\s*\"((?:[^\"\\\\]|\\\\.)*)\"")


def _scan_registry(path: Path) -> list[Hit]:
    rel = str(path.relative_to(ROOT))
    hits: list[Hit] = []
    for ln, line in enumerate(path.read_text("utf-8", errors="replace").split("\n"), 1):
        m = _TOML_TEXT.match(line)
        if m:
            hits += [Hit(rel, ln, term, line) for term in check_text(m.group(1))]
    return hits


# ---------------------------------------------------------------- 文件清单
def _glob(pattern: str) -> list[Path]:
    return sorted(p for p in ROOT.glob(pattern) if p.is_file())


def _ios_skip(p: Path) -> bool:
    """iOS 单测（Tests/）和构建产物目录不是用户界面。"""
    parts = set(p.relative_to(ROOT).parts)
    return bool(parts & {"Tests", "build", ".build", "Pods", "DerivedData"})


def user_visible_files() -> list[tuple[str, Path]]:
    out: list[tuple[str, Path]] = []
    out += [("c", p) for p in _glob("web/src/**/*.ts") + _glob("web/src/**/*.tsx")]
    out += [("c", p) for p in _glob("windows/src/**/*.ts")]
    out += [("c", p) for p in _glob("core/src/pam/browser/vnc.html") + _glob("core/src/pam/browser/cast.js")]
    out += [("swift", p) for p in _glob("macos/Sources/**/*.swift")]
    out += [("swift", p) for p in _glob("ios/**/*.swift") if not _ios_skip(p)]
    out += [("loc", p) for p in _glob("macos/Resources/*.lproj/Localizable.strings")]
    out += [("axml", p) for p in _glob("android/app/src/*/res/values*/strings*.xml")]
    out += [("site", p) for p in _glob("site/agent-prompt/*.md")]
    out += [("site", p) for p in _glob("site/public/*.html") + _glob("site/public/_site/*.js") + _glob("site/public/download/*.md")]
    out += [("py", p) for p in _glob("core/src/pam/**/*.py")]
    out += [("plain", p) for p in _glob("core/src/pam/prompts/**/*.md")]
    out += [("registry", p) for p in _glob("core/src/pam/modules/REGISTRY.toml")]
    return out


def scan_all() -> list[Hit]:
    hits: list[Hit] = []
    for kind, p in user_visible_files():
        if kind == "c":
            hits += _scan_c_like(p)
        elif kind == "swift":
            hits += _scan_c_like(p, swift=True)
        elif kind == "loc":
            hits += _scan_localizable(p)
        elif kind == "axml":
            hits += _scan_android_xml(p)
        elif kind == "site":
            hits += _scan_site(p)
        elif kind == "py":
            hits += _scan_python(p)
        elif kind == "plain":
            hits += _scan_plain(p)
        elif kind == "registry":
            hits += _scan_registry(p)
    return hits


def scan_notes(paths: list[str]) -> list[Hit]:
    """发版更新说明（notes-*.txt，一整段话）：整篇当作用户可见文字扫。"""
    hits: list[Hit] = []
    for raw in paths:
        p = Path(raw).expanduser()
        for ln, line in enumerate(p.read_text("utf-8", errors="replace").split("\n"), 1):
            for term in check_text(line):
                hits.append(Hit(str(p), ln, term, line))
    return hits


if __name__ == "__main__":
    if "--notes" in sys.argv:
        files = [a for a in sys.argv[1:] if a != "--notes"]
        found = scan_notes(files)
        for h in found:
            print(h)
        sys.exit(1 if found else 0)
    allhits = scan_all()
    if "--all" not in sys.argv:  # 默认和守卫测试一样扣掉白名单；--all 看原始命中（含白名单里的）
        from test_user_visible_glossary import _allowed  # noqa: E402

        allhits = [h for h in allhits if not _allowed(h)]
    by_file: dict[str, int] = {}
    for h in allhits:
        by_file[h.path] = by_file.get(h.path, 0) + 1
        if "--quiet" not in sys.argv:
            print(h)
    print(f"-- {len(allhits)} hits in {len(by_file)} files", file=sys.stderr)
    sys.exit(1 if allhits else 0)
