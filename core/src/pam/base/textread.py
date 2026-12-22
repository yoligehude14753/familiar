# file.read 读文本给模型：编码回落同端上预览（UTF-8 → gb18030 → 替换坏字节，artifacts.decode_text）；按行流式读，几 GB 的日志也不整份进内存；
# 读取分页最多 policies/tools.toml 的 result_max_lines 行；正文按 JSON 转义后的 UTF-8 字节计，result_max_bytes 减去说明余量。
# 只给整行（第一行自己就超上限时才按字节截这一行、不切断多字节字符）；截断时写明截在哪一行、后面还剩多少、用 offset 从哪接着读（G-D02-07 / G-D02-12 / G-D31-16）。
# 用法：textread.read_file(path, offset, limit) -> dict；textread.select(lines, offset, limit) 给已在内存里的文本（Mac 节点读回的）用
from __future__ import annotations

import codecs
import json
from pathlib import Path
from typing import Iterable, Iterator

from .textclip import tool_result_limits, utf8_head, utf8_len

PAGE_ENVELOPE_BYTES = 2048  # 给 JSON 字段、续读说明、路径和外部来源标记留位；执行器仍按最终正文判定。
LINE_LIMIT = 400  # 不给 limit 时一次读这么多行（给了也不超过 result_max_lines）
SNIFF = 64 * 1024  # 判断编码 / 二进制看开头这么多字节
COUNT_MAX = 256 * 1024 * 1024  # 比这大的文件不再数总行数（数一遍太慢），只报还剩多少字节
UTF16_MAX = 8 * 1024 * 1024  # UTF-16 文本按行切不了字节，只整份解码这么大以内的
LEGACY_OFFICE = (".doc", ".xls", ".ppt")
_BOMS = ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16"))


def sniff(head: bytes) -> str | None:
    """看开头一段定编码：有 BOM 按 BOM；带 NUL 的算二进制（None）；整段能按 UTF-8 解（末尾残字不算错）就 UTF-8，否则 gb18030，再不行 UTF-8 替换坏字节。"""
    for bom, enc in _BOMS:
        if head.startswith(bom):
            return enc
    if b"\x00" in head:
        return None
    for enc in ("utf-8", "gb18030"):
        try:
            codecs.getincrementaldecoder(enc)().decode(head, final=False)
            return enc
        except UnicodeDecodeError:
            continue
    return "utf-8"


def decode(b: bytes) -> str:
    """整段字节解成文本：UTF-8 → gb18030 → UTF-8 替换坏字节（端上预览 artifacts.get 也是这一套）。"""
    for enc in ("utf-8", "gb18030"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", "replace")


def _decode(raw: bytes, enc: str) -> str:
    return raw.decode(enc, "replace").rstrip("\r\n").rstrip("\r")


def _iter_bytes_lines(f, enc: str, cap: int) -> Iterator[tuple[str, bool]]:
    """逐行出 (文本, 这一行是否完整)。单行超过 cap 字节很多的只解前面一段、其余字节跳过，内存只跟 cap 走。"""
    lmax = cap * 4 + 8  # 非 UTF-8 编码解成 UTF-8 后字节数会变，多读一些，保证够截出 cap 字节
    while True:
        raw = f.readline(lmax)
        if not raw:
            return
        if raw.endswith(b"\n") or len(raw) < lmax:
            yield _decode(raw, enc), True
            continue
        while (more := f.readline(1 << 20)) and not more.endswith(b"\n"):
            pass
        yield _decode(raw, enc), False


def _limits(limit: int | None, cap: int | None) -> tuple[int, int]:
    """行数：给了 limit 用它、没给用 LINE_LIMIT，都不超过 result_max_lines；字节上限没指定就用 result_max_bytes 减去说明余量。"""
    caps = tool_result_limits()
    lines = min(max(1, int(limit or LINE_LIMIT)), caps["max_lines"])
    return lines, max(1, int(cap if cap is not None else caps["max_bytes"] - PAGE_ENVELOPE_BYTES))


def select(lines: Iterable[tuple[str, bool] | str], offset: int = 1, limit: int | None = LINE_LIMIT, cap: int | None = None) -> dict:
    """从第 offset 行起最多取 limit 行、cap 个 JSON 转义后的 UTF-8 字节（cap 不给用 result_max_bytes 减去说明余量），只取整行。返回 {first, last, content, stopped}：
    stopped = None（取到头了） / "limit"（够行数了，后面还有） / ("cap", 行号, 这一行给了多少字节, 这一行字节数或 None=超长没读完, 是否截了这一行)。
    放不下的那一行整行不给（下次从它读）；只有它是这次的第一行（自己就超上限）才按字节截、不切断多字节字符，下次跳过它。
    lines 可迭代 (文本, 是否完整) 或纯文本；取完后迭代器停在下一行之前，调用方接着数剩下的。"""
    off = max(1, int(offset or 1))
    limit, cap = _limits(limit, cap)
    out: list[str] = []
    used, n, stopped = 0, 0, None
    for item in lines:
        text, whole = (item, True) if isinstance(item, str) else item
        n += 1
        if n < off:
            continue
        if len(out) >= limit:
            stopped = "limit"
            break
        width = utf8_len(json.dumps(text, ensure_ascii=False)) - 2
        room = cap - used - (2 if out else 0)
        if width > room or not whole:
            if out:
                stopped = ("cap", n, 0, utf8_len(text) if whole else None, False)
            else:
                head = utf8_head(text, cap)
                lo, hi = 0, len(head)
                while lo < hi:
                    mid = (lo + hi + 1) // 2
                    if utf8_len(json.dumps(head[:mid], ensure_ascii=False)) - 2 <= cap:
                        lo = mid
                    else:
                        hi = mid - 1
                head = head[:lo]
                out.append(head)
                stopped = ("cap", n, utf8_len(head), utf8_len(text) if whole else None, True)
            break
        out.append(text)
        used += width + (2 if len(out) > 1 else 0)
    return {"first": off, "last": off + len(out) - 1, "content": "\n".join(out), "stopped": stopped, "seen": n, "cap": cap}


def _note(sel: dict, total: int | None, rest_bytes: int | None) -> dict:
    """截断 / 没读完时给模型的说明：截在哪、还剩多少、下次从哪接着读。读到文件末尾不加任何字段。"""
    st = sel["stopped"]
    if st is None:
        return {}
    last = sel["last"]
    left = f"后面还有 {total - last} 行" if total is not None else (f"后面还有约 {rest_bytes} 字节" if rest_bytes is not None else "后面还有内容")
    if st == "limit":
        return {"truncated": True, "next_offset": last + 1, "note": f"只读到第 {last} 行，{left}没读；用 offset={last + 1} 接着读。"}
    _, ln, given, width, line_cut = st
    if line_cut:  # 单行本身就超过上限：再从这一行读也是同样截法，跳到下一行
        rest_ln = f"后面还有 {total - ln} 行" if total is not None else left
        size = f"共 {width} 字节" if width is not None else f"超过 {given} 字节"
        return {"truncated": True, "next_offset": ln + 1, "line_incomplete": True,
                "note": f"第 {ln} 行太长（{size}），只给了前 {given} 字节，这一行剩下的要用 exec.run 分段取；{rest_ln}没读，用 offset={ln + 1} 接着读。"}
    return {"truncated": True, "next_offset": ln,
            "note": f"内容超过 {sel['cap']} 字节上限，只给到第 {last} 行（都是整行）；{left}没读；用 offset={ln} 接着读。"}


def _count_rest(f, size: int) -> tuple[int | None, int]:
    """从当前位置数到文件末尾还有几行（大文件不数，只给剩余字节）。"""
    pos = f.tell()
    rest = max(size - pos, 0)
    if size > COUNT_MAX:
        return None, rest
    n, last = 0, b""
    while chunk := f.read(1 << 20):
        n += chunk.count(b"\n")
        last = chunk[-1:]
    if rest and last != b"\n":
        n += 1
    return n, rest


def read_file(p: Path, offset: int = 1, limit: int | None = LINE_LIMIT, cap: int | None = None) -> dict:
    """工作区文本文件 -> {lines:"a-b/总行数", content, encoding?, truncated?, next_offset?, note?}；二进制返回 {"binary": True, "bytes": n}。"""
    limit, cap = _limits(limit, cap)
    size = p.stat().st_size
    with open(p, "rb") as f:
        enc = sniff(f.read(SNIFF))
        if enc is None:
            return {"binary": True, "bytes": size}
        if enc == "utf-16":
            if size > UTF16_MAX:
                return {"binary": True, "bytes": size, "encoding": enc}
            f.seek(0)
            rows = f.read().decode("utf-16", "replace").splitlines()
            sel = select(rows, offset, limit, cap)
            total = len(rows)
            rest_bytes = None
        else:
            f.seek(len(codecs.BOM_UTF8) if enc == "utf-8-sig" else 0)
            it = _iter_bytes_lines(f, "utf-8" if enc == "utf-8-sig" else enc, cap)
            sel = select(it, offset, limit, cap)
            n = sel["seen"]
            if sel["stopped"] is None:
                total, rest_bytes = n, 0
            else:  # 迭代器停在第 n 行读完之后（「limit」时第 n 行读了没给），从这里数到末尾
                after, rest_bytes = _count_rest(f, size)
                total = None if after is None else n + after
    out = {"lines": f"{sel['first']}-{sel['last']}/{total if total is not None else '?'}", "content": sel["content"],
           "first": sel["first"], "last": sel["last"], "total_lines": total, "next_offset": None}
    if enc not in ("utf-8", "utf-8-sig"):
        out["encoding"] = enc
    if sel["last"] < sel["first"] and sel["stopped"] is None:
        out["note"] = f"文件只有 {total} 行，offset={sel['first']} 已经超出。"
        return out
    return {**out, **_note(sel, total, rest_bytes)}


def read_lines(text: str, offset: int = 1, limit: int | None = LINE_LIMIT, cap: int | None = None) -> dict:
    """已经在内存里的文本（Mac 节点 fs.read 读回的）：同样的截断说明。"""
    rows = text.splitlines()
    sel = select(rows, offset, limit, cap)
    out = {"lines": f"{sel['first']}-{sel['last']}/{len(rows)}", "content": sel["content"],
           "first": sel["first"], "last": sel["last"], "total_lines": len(rows), "next_offset": None}
    return {**out, **_note(sel, len(rows), None)}
