# 别家 AI 导出解析器（C0 设计 §2.1 H）：ChatGPT（conversations.json / 导出 zip）、Claude（claude.ai 导出 zip：conversations.json + memories.json）、
# Gemini（Google Takeout「我的活动 › Gemini Apps」MyActivity.json / .html）、粘贴（别家 AI 列的「关于我」清单）。
# 一个会话一条 kind=conversation（标题、日期、用户自己说的话；助手的回答不收）；Gemini 没有会话边界，按本地日期聚合；
# Claude 的 memories、粘贴的清单一行一条 kind=note（已经是摘要，Summarizer 原样转进 memory_items，不再调模型）。
# ChatGPT 的流式读取与主线回溯沿用最初基础版导入（cursor/memory-import 分支，已删）的做法；不再限 60 个会话（用户定：用足本地 token）。
# 用法：detect(path) -> "chatgpt"|"claude"|"gemini"；parse_chatgpt(path, tz=tz)；parse_paste("...")
from __future__ import annotations

import io
import json
import re
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import IO, Any, Iterator

from . import clip, day_of, html_to_text, hm, observation, one_line, to_epoch

MESSAGE_CHARS = 1500  # 每句用户原话最多留多少字
CONVERSATION_CHARS = 16000
PASTE_LINE_CHARS = 500
PASTE_MAX_LINES = 2000
JSON_OBJECT_MAX = 64 * 1024 * 1024
MAX_UNZIPPED = 4 << 30  # zip 里要读的成员解压后总量上限
_BULLET = re.compile(r"^\s*(?:[-*+•·●]|\d+[.)、．]|[（(]\d+[）)])\s*")


class BadExport(ValueError):
    """认不出的导出文件。"""


# ---------- 读文件 ----------
def iter_json_array(fp: IO[str], chunk: int = 1 << 20) -> Iterator[Any]:
    """流式读顶层 JSON 数组，一次吐一个元素：文件再大内存里也只放当前这一个会话。"""
    dec = json.JSONDecoder()
    buf, pos, eof, started = "", 0, False, False
    while True:
        while True:
            while pos < len(buf) and buf[pos] in " \t\r\n,":
                pos += 1
            if pos < len(buf) or eof:
                break
            buf, pos = "", 0
            part = fp.read(chunk)
            eof = not part
            buf += part
        if pos >= len(buf):
            if not started:
                raise BadExport("文件是空的")
            raise BadExport("文件不完整")
        if not started:
            if buf[pos] != "[":
                raise BadExport("不是会话列表")
            started, pos = True, pos + 1
            continue
        if buf[pos] == "]":
            return
        try:
            obj, end = dec.raw_decode(buf, pos)
        except json.JSONDecodeError as e:
            if eof:
                raise BadExport("文件不是有效的 JSON") from e
            if len(buf) - pos > JSON_OBJECT_MAX:
                raise BadExport("单个会话太大") from e
            buf, pos = buf[pos:], 0
            part = fp.read(chunk)
            eof = not part
            buf += part
            continue
        pos = end
        yield obj


def _members(path: Path, pattern: re.Pattern) -> Iterator[tuple[str, IO[str]]]:
    """zip 里名字匹配 pattern 的成员，或者单个文件本身（名字不查）。"""
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            names = sorted(x for x in z.namelist() if pattern.search(x) and "__MACOSX" not in x)
            total = sum(z.getinfo(n).file_size for n in names)  # 解压炸弹（C12-15）：要读的成员解压后总量设上限
            if total > MAX_UNZIPPED:
                raise BadExport("导出文件解压后太大（超过 %d GB），请从导出里单独取出 conversations.json 再导入" % (MAX_UNZIPPED >> 30))
            for n in names:
                with z.open(n) as raw:
                    yield n, io.TextIOWrapper(raw, encoding="utf-8-sig", errors="replace")
        return
    with path.open(encoding="utf-8-sig", errors="replace") as f:
        yield path.name, f


def _items(raw: Any, pattern: re.Pattern) -> Iterator[tuple[str, Any]]:
    """raw 是已解析的列表 → 原样；是路径 → 流式读 zip / json 里的每个元素。"""
    if isinstance(raw, list):
        for x in raw:
            yield "", x
        return
    p = Path(str(raw)).expanduser()
    for name, fp in _members(p, pattern):
        for x in iter_json_array(fp):
            yield name, x


_CHATGPT = re.compile(r"(^|/)conversations(-\d+)?\.json$")
_CLAUDE_CONV = re.compile(r"(^|/)conversations\.json$")
_CLAUDE_MEM = re.compile(r"(^|/)memories\.json$")
_GEMINI = re.compile(r"(?i)(gemini|bard)[^/]*/MyActivity\.(json|html)$|(^|/)MyActivity\.(json|html)$")


def detect(path: str | Path) -> str:
    """看导出文件长什么样：chatgpt（会话带 mapping）/ claude（带 chat_messages）/ gemini（我的活动，header 是 Gemini Apps / Bard）。认不出 BadExport。"""
    p = Path(str(path)).expanduser()
    if not p.is_file():
        raise BadExport("文件不存在")
    try:
        if zipfile.is_zipfile(p):
            with zipfile.ZipFile(p) as z:
                names = [n for n in z.namelist() if "__MACOSX" not in n]
            if any(_GEMINI.search(n) and re.search(r"(?i)gemini|bard", n) for n in names):
                return "gemini"
        for _, x in _items(p, re.compile(r"(^|/)(conversations(-\d+)?|MyActivity)\.json$")):
            if isinstance(x, dict):
                if "mapping" in x:
                    return "chatgpt"
                if "chat_messages" in x:
                    return "claude"
                if str(x.get("header") or "") in ("Gemini Apps", "Bard", "Gemini") or "Gemini" in str(x.get("products") or ""):
                    return "gemini"
            break
    except BadExport:
        pass
    if p.suffix.lower() in (".html", ".htm") and re.search(r"(?i)gemini|bard", p.read_text(errors="replace", encoding="utf-8")[:20000]):
        return "gemini"
    raise BadExport("认不出是 ChatGPT、Claude 还是 Gemini 的导出")


# ---------- ChatGPT ----------
def chatgpt_user_texts(conv: dict) -> list[str]:
    """一个会话里用户自己说的话：沿 current_node 往回走主线（编辑过的旧分支不算），走不通就按时间排全部节点。"""
    mapping = conv.get("mapping") if isinstance(conv.get("mapping"), dict) else {}
    chain, node, seen = [], conv.get("current_node"), set()
    while isinstance(node, str) and node in mapping and node not in seen:
        seen.add(node)
        chain.append(mapping[node] or {})
        node = (mapping[node] or {}).get("parent")
    nodes = list(reversed(chain)) if chain else sorted((n or {} for n in mapping.values()), key=lambda n: ((n.get("message") or {}).get("create_time") or 0))
    out = []
    for n in nodes:
        m = n.get("message") if isinstance(n.get("message"), dict) else {}
        if (m.get("author") or {}).get("role") != "user" or (m.get("metadata") or {}).get("is_visually_hidden_from_conversation"):
            continue
        c = m.get("content") if isinstance(m.get("content"), dict) else {}
        if c.get("content_type") not in (None, "text", "multimodal_text"):
            continue
        t = one_line(" ".join(p for p in (c.get("parts") or []) if isinstance(p, str)))
        if t:
            out.append(t)
    return out


def _conversation(provider: str, title: str, at: float | None, texts: list[str], tz, cid: str) -> dict:
    title = clip(one_line(title), 80) or "无标题"
    day = day_of(at, tz) if at else ""
    head = f"{provider} 对话「{title}」" + (f"（{day}，用户说了 {len(texts)} 句）" if day else f"（用户说了 {len(texts)} 句）")
    body = "\n".join(f"- {clip(t, MESSAGE_CHARS)}" for t in texts)
    return observation("conversation", f"{head}\n{body}", at, [{"type": "app", "value": provider}], dedup_key=f"{provider}:{cid or title}:{len(texts)}",
                       max_chars=CONVERSATION_CHARS)


def parse_chatgpt(raw: Any, *, tz=None) -> list[dict]:
    out, total = [], 0
    for _, conv in _items(raw, _CHATGPT):
        if not isinstance(conv, dict) or "mapping" not in conv:
            continue
        total += 1
        texts = chatgpt_user_texts(conv)
        if texts:
            at = to_epoch(conv.get("update_time") or conv.get("create_time"))
            out.append(_conversation("ChatGPT", str(conv.get("title") or ""), at, texts, tz, str(conv.get("id") or conv.get("conversation_id") or "")))
    if not total:
        raise BadExport("没有找到 ChatGPT 会话")
    return out


# ---------- Claude ----------
def _claude_text(m: dict) -> str:
    parts = [b.get("text") for b in m.get("content") or [] if isinstance(b, dict) and b.get("type") == "text" and b.get("text")]
    return one_line(" ".join(parts) if parts else str(m.get("text") or ""))


def parse_claude(raw: Any, *, tz=None) -> list[dict]:
    out, total = [], 0
    src = raw if isinstance(raw, list) else Path(str(raw)).expanduser()
    for _, conv in _items(src, _CLAUDE_CONV):
        if not isinstance(conv, dict) or "chat_messages" not in conv:
            continue
        total += 1
        texts = [t for m in conv.get("chat_messages") or [] if isinstance(m, dict) and m.get("sender") in ("human", "user") and (t := _claude_text(m))]
        if texts:
            at = to_epoch(conv.get("updated_at") or conv.get("created_at"))
            out.append(_conversation("Claude", str(conv.get("name") or ""), at, texts, tz, str(conv.get("uuid") or "")))
    if not isinstance(raw, list):  # Claude 的「记忆」：memories.json 里的整段文字，按行收成 note
        for _, mem in _items(src, _CLAUDE_MEM):
            for text in _claude_memories(mem):
                out += parse_paste(text, provider="Claude")
    if not total and not out:
        raise BadExport("没有找到 Claude 会话")
    return out


def _claude_memories(mem: Any) -> list[str]:
    if isinstance(mem, str):
        return [mem]
    if isinstance(mem, dict):
        out = [v for k, v in mem.items() if isinstance(v, str) and "memor" in k]
        for v in mem.values():
            if isinstance(v, dict):
                out += [x for x in v.values() if isinstance(x, str)]
        return out
    return []


# ---------- Gemini ----------
_PROMPTED = re.compile(r"^(?:Prompted|已提问|提问|You said|你说)[:：]?\s*", re.I)


def _gemini_rows(raw: Any) -> Iterator[tuple[float, str]]:
    if isinstance(raw, list):
        entries: Any = raw
    else:
        p = Path(str(raw)).expanduser()
        if p.suffix.lower() in (".html", ".htm") and not zipfile.is_zipfile(p):
            yield from _gemini_html(p.read_text(errors="replace", encoding="utf-8"))
            return
        entries = (x for _, x in _items(p, re.compile(r"(?i)(gemini|bard)[^/]*/MyActivity\.json$|^MyActivity\.json$")))
        if zipfile.is_zipfile(p):
            with zipfile.ZipFile(p) as z:
                for n in z.namelist():
                    if re.search(r"(?i)(gemini|bard)[^/]*/MyActivity\.html$", n):
                        if z.getinfo(n).file_size > MAX_UNZIPPED:
                            raise BadExport("导出文件解压后太大")
                        yield from _gemini_html(z.read(n).decode("utf-8", errors="replace"))
    for e in entries:
        if not isinstance(e, dict):
            continue
        if str(e.get("header") or "") not in ("Gemini Apps", "Bard", "Gemini", "") and "Gemini" not in str(e.get("products") or ""):
            continue
        title = one_line(str(e.get("title") or ""))
        if not _PROMPTED.match(title):
            continue
        at = to_epoch(e.get("time"))
        text = _PROMPTED.sub("", title)
        if at and text:
            yield at, text


def _gemini_html(doc: str) -> Iterator[tuple[float, str]]:
    """Takeout 的 HTML 版：每条活动一个 outer-cell；取「Prompted …」那句和其后的时间行（认不出时间的跳过）。"""
    for cell in re.split(r'(?i)<div class="outer-cell', doc)[1:]:
        text = html_to_text(cell)
        lines = [ln for ln in text.splitlines() if ln.strip()]
        prompt = next((ln for ln in lines if _PROMPTED.match(ln)), "")
        when = next((to_epoch(ln.strip()) for ln in lines if to_epoch(ln.strip())), None)
        if prompt and when:
            yield when, _PROMPTED.sub("", prompt)


def parse_gemini(raw: Any, *, tz=None) -> list[dict]:
    days: dict[str, list[tuple[float, str]]] = defaultdict(list)
    for at, text in set(_gemini_rows(raw)):  # 同一份导出里 JSON 和 HTML 都有时去重
        days[day_of(at, tz)].append((at, text))
    if not days:
        raise BadExport("没有找到 Gemini 的提问记录")
    out = []
    for day, rows in sorted(days.items()):
        rows.sort()
        body = "\n".join(f"- {hm(at, tz)} {clip(t, MESSAGE_CHARS)}" for at, t in rows)
        out.append(observation("conversation", f"Gemini 提问（{day}，共 {len(rows)} 句）\n{body}", rows[-1][0], [{"type": "app", "value": "Gemini"}],
                               dedup_key=f"Gemini:{day}:{len(rows)}", max_chars=CONVERSATION_CHARS))
    return out


# ---------- 粘贴 ----------
def paste_lines(text: str) -> list[str]:
    """别家 AI 的回答 → 一行一条。去掉列表符号和 Markdown 加粗；“工作：”这种小标题行不单独记，拼到下面几条前面；代码围栏里的不收。"""
    out, head, fence, seen = [], "", False, set()
    for ln in (text or "").splitlines():
        if ln.strip().startswith("```"):
            fence = not fence
            continue
        if fence:
            continue
        s = _BULLET.sub("", ln).strip()
        s = re.sub(r"\*\*(.+?)\*\*", r"\1", s).strip("*_ ").strip()
        if not s:
            continue
        if s.startswith("#"):
            head = s.lstrip("#").strip().rstrip("：:")
            continue
        if s.endswith(("：", ":")) and len(s) <= 30:
            head = s.rstrip("：:").strip()
            continue
        if len(s) < 2:
            continue
        line = (f"{head}：{s}" if head and not s.startswith(head) else s)[:PASTE_LINE_CHARS]
        if line not in seen:
            seen.add(line)
            out.append(line)
    return out


def parse_paste(raw: Any, *, provider: str = "", tz=None, observed_at: float | None = None) -> list[dict]:
    text = raw.get("text", "") if isinstance(raw, dict) else str(raw or "")
    provider = provider or (raw.get("provider", "") if isinstance(raw, dict) else "")
    ents = [{"type": "app", "value": provider}] if provider else []
    return [observation("note", ln, observed_at, ents, dedup_key=f"note:{provider}:{ln}") for ln in paste_lines(text)[:PASTE_MAX_LINES]]
