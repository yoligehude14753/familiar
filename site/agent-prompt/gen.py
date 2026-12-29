#!/usr/bin/env python3
"""「复制给 AI 助手，让它帮我装好」那段话的唯一来源 → 四端常量。

来源：本目录 {server,join}.{zh,en}.md，每份用单独一行 `---` 分三段：
  1. head：没有附带内容时的第一句
  2. headWith：带安装命令（server）或口令 / 链接（join）时的开头，{x} 处填进去
  3. body：「最新版在 {url}，打不开照下面做」+ 一份能独立走完的精简步骤
复制出去的 = (x ? headWith : head) + 空行 + body；{url} 生成时就填好。

生成：web/src/lib/agentPromptText.ts、site/public/_site/agent-prompt.js、
      macos/Sources/PamMac/AgentPromptText.swift、android/app/src/main/java/dev/yoli/pam/ui/AgentPromptText.kt

手工维护的完整版 site/public/download/ai-{server,join}{,.en}.md 是这段话的详细展开：完整版是权威，
精简版从它提炼。两份文档里的命令与地址（安装命令、清单地址、下载地址、脚本行）由 --check-docs
逐字对账，精简步骤里的每一条都必须原样出现在完整版里，改了一边没改另一边就红。

站点地址的两种语义（有意分开，别合并成一个）：
  * `--check` 恒以官方站点 DEFAULT_SITE 渲染再比对四个生成物。CI 里没有构建配置，只有以官方为准，
    「提交里的生成物和来源一致」才是一个确定的命题；配置只该影响产物，不该让来源一致性变成条件判断。
  * 构建（不带 --check）以配置表 PAM_SITE_URL 为准渲染，文案里的官方站点地址（含正文里写的）一并换掉。
    渲完当场断言官方域名零残留（整个 yoliyoli.uk 家族，不只是默认站点）：替换漏了的构建直接失败、不写出生成物。
    这一条是构建面的检查，--check 管不到：--check 只证明「提交里的生成物 = 官方站点渲染的结果」。
  * `--render-with-site URL` 用指定站点渲染到 stdout，不写仓库文件，同样断言零残留；测试用它验配置渲染。

怎么跑：python3 site/agent-prompt/gen.py                改了 .md 后重新生成（按 PAM_SITE_URL）
        python3 site/agent-prompt/gen.py --check        四端生成物和来源不一致时退出码 1（web/test/agentPrompt.test.ts 会跑）
        python3 site/agent-prompt/gen.py --check-docs   手工维护的 ai-*.md 少了或改了精简步骤里的命令 / 地址时退出码 1
"""
import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
DEFAULT_SITE = "https://familiar.yoliyoli.uk"  # 内置默认站点（和各端 endpoints、site/render_site.py 同值）
OFFICIAL_DOMAIN = DEFAULT_SITE.split("//", 1)[1]  # familiar.yoliyoli.uk：站点地址本体
OFFICIAL_FAMILY = OFFICIAL_DOMAIN.split(".", 1)[1]  # yoliyoli.uk：官方域名家族，渲染成别人站点时一个都不许留
KINDS = ("server", "join")
LANGS = ("zh", "en")
NOTE = "由 site/agent-prompt/gen.py 从 site/agent-prompt/*.md 生成，不要手改"
DOCS_NOTICE = "site/agent-prompt/gen.py --check-docs"  # 手工文档的文件头必须留着这句，否则没人知道它受检查
MIN_TOKENS = 4  # 一份精简版至少要有这么多条可核对项，少于这个数说明检查没咬到东西（fail-closed）
sys.path.insert(0, str(ROOT / "core" / "src"))
from pam.conf import config_table  # noqa: E402


def parse_args(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="生成四端 agent prompt 文案常量，并检查手工维护的下载文档与精简步骤一致。")
    ap.add_argument("--check", action="store_true", help=f"只比对四个生成物（恒以官方站点 {DEFAULT_SITE} 渲染），不一致退出码 1")
    ap.add_argument("--check-docs", action="store_true", help="比对 site/public/download/ai-*.md 与 site/agent-prompt/*.md 的精简步骤，不一致退出码 1")
    ap.add_argument("--render-with-site", metavar="URL", default="", help="用指定站点把四个生成物渲染到 stdout，不写仓库文件（测试用）")
    return ap.parse_args(argv)


def build_site() -> str:
    """构建时的站点：构建配置文件里的 PAM_SITE_URL，没写就是官方站点。"""
    return config_table.build_get("PAM_SITE_URL").strip().rstrip("/")


def segments(path: Path) -> tuple[str, str, str]:
    """按单独一行 --- 切三段：head / headWith / body。"""
    parts = path.read_text(encoding="utf-8").split("\n---\n")
    if len(parts) != 3:
        sys.exit(f"{path}: 要用单独一行 --- 分成三段，现在是 {len(parts)} 段")
    return tuple(p.strip("\n") for p in parts)  # type: ignore[return-value]


def load(site: str) -> dict:
    doc_base = site + "/download"
    out = {}
    for kind in KINDS:
        for lang in LANGS:
            src = HERE / f"{kind}.{lang}.md"
            head, head_with, body = segments(src)
            if "{x}" not in head_with:
                sys.exit(f"{src}: 第二段要有 {{x}}")
            url = f"{doc_base}/ai-{kind}{'.en' if lang == 'en' else ''}.md"
            if "{url}" not in body:
                sys.exit(f"{src}: 第三段要有 {{url}}")
            body = body.replace("{url}", url)
            if site != DEFAULT_SITE:
                body = body.replace(DEFAULT_SITE, site).replace(OFFICIAL_DOMAIN, site.split("//", 1)[1])
            out[f"{kind}.{lang}"] = {"head": head, "headWith": head_with, "body": body}
    return out


def swift_str(s: str) -> str:
    if '"""#' in s:
        sys.exit('文案里不能有 """#')
    return '#"""\n' + s + '\n"""#'


def kotlin_str(s: str) -> str:
    if '"""' in s:
        sys.exit('文案里不能有 """')
    return '"""' + s.replace("$", "${'$'}") + '"""'


def render(data: dict) -> dict:
    js = json.dumps(data, ensure_ascii=False, indent=2)
    files = {
        "web/src/lib/agentPromptText.ts": f"// {NOTE}\nexport const AGENT_TEXT: Record<string, {{ head: string; headWith: string; body: string }}> = {js}\n",
        "site/public/_site/agent-prompt.js": f"// {NOTE}\nwindow.FAMILIAR_AGENT_TEXT = {js}\n",
    }
    sw = [f"// {NOTE}", "enum AgentPromptText {", "    static let all: [String: (head: String, headWith: String, body: String)] = ["]
    kt = [f"// {NOTE}", "package dev.yoli.pam.ui", "", "internal object AgentPromptText {",
          "    class Entry(val head: String, val headWith: String, val body: String)", "", "    val all: Map<String, Entry> = mapOf("]
    for key, v in data.items():
        sw.append(f'        "{key}": (\n{swift_str(v["head"])},\n{swift_str(v["headWith"])},\n{swift_str(v["body"])}),')
        kt.append(f'        "{key}" to Entry(\n{kotlin_str(v["head"])},\n{kotlin_str(v["headWith"])},\n{kotlin_str(v["body"])}),')
    sw += ["    ]", "}", ""]
    kt += ["    )", "}", ""]
    files["macos/Sources/PamMac/AgentPromptText.swift"] = "\n".join(sw)
    files["android/app/src/main/java/dev/yoli/pam/ui/AgentPromptText.kt"] = "\n".join(kt)
    return files


def official_residue(files: dict, site: str) -> list[str]:
    """按 site 渲染的结果里残留的官方地址行：替换漏了的地方，直接报出来（构建面不许带官方域名出厂）。

    认整个官方域名家族（yoliyoli.uk），不只是 DEFAULT_SITE：文案里换站点后还留着 relay./www. 这类官方地址，
    对自建站点的人来说同样是指向别人家的入口。
    """
    if site == DEFAULT_SITE:
        return []
    hits = []
    for rel, text in files.items():
        for no, line in enumerate(text.split("\n"), 1):
            if OFFICIAL_FAMILY in line:
                hits.append(f"{rel}:{no}: {line.strip()[:120]}")
    return hits


# ── 手工文档 ←→ 精简步骤 ────────────────────────────────────────────────
# 可核对项只取字面量，不做模糊匹配：行内给出的地址（http/https/familiar://）、引号包起来的命令、
# 缩进写的命令行。比较前只做两件事：去首尾空白、把连续空白合成一个空格（换行算空白）。
URL_RE = re.compile(r"(?:https?://|familiar://)[^\s\u3000-\u303f\u2026\uff00-\uffef()\[\]<>\"'`]+")
QUOTED_RE = re.compile(r"'([^'\n]*)'")
STEP_RE = re.compile(r"^(\d+)\.\s")
INDENTED_CMDS = ("ssh ", "free ", "curl ", "shasum ", "ditto ", "open ", "printf ", "nohup ", "grep ", "cat ", "ls ", "bash ",
                 "set-clipboard", "start-process", "invoke-", "if (", "$m =", "$f =", "$familiar", "m=$", "url=", "sha=")
DOC_STEP_HEAD = re.compile(r"^##\s+(?:第\s*(\d+)\s*步|Step\s*(\d+))\b", re.M)
SHELL_MARKS = set("/\\=$|;<>~")


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip())


def line_tokens(line: str) -> list[str]:
    """一行里的可核对项。<…> 是占位符，不是命令字面量，跳过。"""
    out = [norm(m.group(0)) for m in URL_RE.finditer(line)]
    for m in QUOTED_RE.finditer(line):
        span = m.group(1)
        if len(span) < 4 or (span.startswith("<") and span.endswith(">")):
            continue
        if '"' in span or "→" in span:
            continue
        if set(span) & SHELL_MARKS:
            out.append(norm(span))
    stripped = line.strip()
    if line[:1].isspace() and stripped.lower().startswith(INDENTED_CMDS):
        out.append(norm(stripped))
    return out


def doc_sections(text: str) -> dict[int, str]:
    """完整版里「## 第 N 步」/「## Step N」小节：编号 → 小节正文（归一化）。"""
    out: dict[int, list[str]] = {}
    cur = None
    for line in text.split("\n"):
        m = DOC_STEP_HEAD.match(line)
        if m:
            cur = int(m.group(1) or m.group(2))
            out[cur] = []
            continue
        if line.startswith("## "):
            cur = None
            continue
        if cur is not None:
            out[cur].append(line)
    return {n: norm("\n".join(body)) for n, body in out.items()}


def manual_commands(kind: str, lang: str) -> dict[int, tuple[str, ...]]:
    """只在完整版中展示的命令仍须逐字核对，按步骤检查，不计入精简版的 MIN_TOKENS。"""
    if kind == "join":
        return {3: (
            'curl -fL -o ~/Downloads/Familiar.zip "$URL" && shasum -a 256 ~/Downloads/Familiar.zip | grep -q "$SHA" && echo sha-ok',
            'ditto -x -k ~/Downloads/Familiar.zip /Applications/ && ls -d /Applications/Familiar*.app',
            r'$f = "$env:USERPROFILE\Downloads\Familiar-Setup.exe"',
            r"""$familiar = (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue | Where-Object DisplayName -eq 'Familiar' | Select-Object -First 1).DisplayIcon -replace ',\d+$',''; $familiar""",
        )}
    cli = "~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own"
    address = "<地址>:<端口>" if lang == "zh" else "<address>:<port>"
    return {
        3: ("SSH 'bash -s' <<'EOF'", f'nohup bash -c "$(curl -fsSL {DEFAULT_SITE}/install)" > ~/familiar-install.log 2>&1 < /dev/null &'),
        4: (f"{cli} setup status",),
        5: (f"{cli} setup autosetup", f"{cli} setup discover --lan", f"{cli} setup adopt http://{address}"),
        6: ("cat ~/.pam-own/browser-install.status",),
        7: (f"{cli} pair",),
    }


def doc_problems(kind: str, lang: str) -> list[str]:
    """一对（kind, lang）：精简版第二、三段里的步骤与命令，完整版里少了或改了字就报出来。"""
    src = HERE / f"{kind}.{lang}.md"
    doc = ROOT / f"site/public/download/ai-{kind}{'.en' if lang == 'en' else ''}.md"
    raw = src.read_text(encoding="utf-8")
    if not doc.exists():
        return [f"{doc.relative_to(ROOT)}: 不存在（精简步骤的完整版必须有一份）"]
    doc_text = doc.read_text(encoding="utf-8")
    problems = []
    if DOCS_NOTICE not in doc_text:
        problems.append(f"{doc.relative_to(ROOT)}: 文件头缺「{DOCS_NOTICE}」那句，读者就不知道它受检查")
    body = norm(doc_text)
    sections = doc_sections(doc_text)

    section = 0
    steps: list[tuple[int, int]] = []  # (行号, 步骤号)
    tokens: list[tuple[int, str]] = []
    for no, line in enumerate(raw.split("\n"), 1):
        if line == "---":
            section += 1
            continue
        if section not in (1, 2):  # 只看 headWith 和 body
            continue
        m = STEP_RE.match(line)
        if m and section == 2:
            steps.append((no, int(m.group(1))))
        for tok in line_tokens(line):
            tokens.append((no, tok))

    for no, n in steps:
        if n not in sections:
            problems.append(f"{src.name}:{no}: 精简版有第 {n} 步，完整版没有「第 {n} 步 / Step {n}」小节")
    for n, commands in manual_commands(kind, lang).items():
        for cmd in commands:
            if norm(cmd) not in sections.get(n, ""):
                problems.append(f"{src.name} 对应的 {doc.name} 第 {n} 步缺少完整命令「{cmd}」")
    missing = [(no, tok) for no, tok in tokens if tok not in body]
    for no, tok in missing:
        problems.append(f"{src.name}:{no}: 「{tok}」没有逐字出现在 {doc.name} 里（改了一边没改另一边，或步骤被删了）")
    if len(tokens) < MIN_TOKENS:
        problems.append(f"{src.name}: 只认出 {len(tokens)} 条命令 / 地址，少于 {MIN_TOKENS} 条：检查没咬到东西，先修抽取规则")
    return problems


def check_docs() -> int:
    """四对（kind, lang）全查：手工文档里的命令和地址必须逐字含精简步骤里的每一条。"""
    problems = [p for kind in KINDS for lang in LANGS for p in doc_problems(kind, lang)]
    if problems:
        print("手工维护的 ai-*.md 和 site/agent-prompt/*.md 的精简步骤不一致（完整版是权威，改命令请两边一起改）：")
        print("  " + "\n  ".join(problems))
        return 1
    print("agent-prompt 手工文档：一致（4 份 ai-*.md 的步骤、命令与地址逐字覆盖 site/agent-prompt/*.md）")
    return 0


def main(argv: list[str] | None = None) -> int:
    a = parse_args(sys.argv[1:] if argv is None else argv)
    if a.render_with_site and (a.check or a.check_docs):
        print("--render-with-site 不写文件、不做比对，和 --check / --check-docs 不是一回事", file=sys.stderr)
        return 2
    if a.render_with_site:
        site = a.render_with_site.strip().rstrip("/")
        files = render(load(site))
        hits = official_residue(files, site)
        if hits:
            print(f"按 {site} 渲染还残留官方域名（{OFFICIAL_FAMILY}）：\n  " + "\n  ".join(hits), file=sys.stderr)
            return 1
        for rel, text in files.items():
            print(f"===== {rel} =====")
            print(text)
        return 0
    rc = 0
    if a.check:
        stale = []
        for rel, text in render(load(DEFAULT_SITE)).items():
            p = ROOT / rel
            if not p.exists() or p.read_text(encoding="utf-8") != text:
                stale.append(rel)
        if stale:
            print("和 site/agent-prompt/*.md 不一致，运行 python3 site/agent-prompt/gen.py：\n  " + "\n  ".join(stale))
            rc = 1
        else:
            print("agent-prompt：一致（四端生成物按官方站点渲染比对；手工文档另用 --check-docs）")
    if a.check_docs:
        rc |= check_docs()
    if a.check or a.check_docs:
        return rc
    site = build_site()
    files = render(load(site))
    hits = official_residue(files, site)
    if hits:
        print(f"按 {site} 渲染还残留官方域名（{OFFICIAL_FAMILY}），生成物没写出：\n  " + "\n  ".join(hits), file=sys.stderr)
        return 1
    for rel, text in files.items():
        (ROOT / rel).write_text(text, encoding="utf-8")
    print("agent-prompt：" + ("已生成（按官方站点）" if site == DEFAULT_SITE else f"已生成（站点 {site}）"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
