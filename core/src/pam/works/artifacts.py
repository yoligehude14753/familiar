# 产物（构件）：create_artifact 写 workspace/artifacts/<id>-<slug>.<ext> 并入 artifacts 表，git 记录。
# 回复结束时 collect() 把这一轮新写出的用户可见文件（outputs/、artifacts/ 下的文件，或别处的 pptx/docx/pdf/图片等）登记成产物并建 file 卡；
# 卡片数据 card() 给端上显示文件名、大小、页数、简述，下载走 GET /v1/artifacts/{id}/file。
# 用法：app.artifacts.create(title, content, kind="markdown"); .publish(rel, sid) 登记已有文件并建卡；.collect(sid, since); .card(row); .list(); .show(id)
# 分享 .share(id, link=True) / .unshare(id) / .shares()（进回收站、彻底删除、恢复都撤掉只读链接）；导出 await .export(id, "pdf"|"zip"|"original")；回收站 .trash(id) / .trashed() / .restore(id)（deleted=2，30 天后可清；deleted=1 是彻底删除）
from __future__ import annotations

import sqlite3
import asyncio
import base64
import io
import json
import logging
import mimetypes
import os
import re
import zipfile
from html import unescape
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit
from xml.parsers import expat

from ..base import jsonx
from ..chat import user_text
from ..conf import familiar_env
from ..store.db import dumps, new_id, now
from ..store.events import ARTIFACTS_UPDATED

if TYPE_CHECKING:
    from ..app import App
    from ..store.events import EventBus
    from ..store.workspace import Workspace
    from ..store.db import DB

log = logging.getLogger("pam.works.artifacts")

EXT = {"markdown": "md", "md": "md", "text": "txt", "csv": "csv", "json": "json", "html": "html", "code": "txt", "svg": "svg"}
# artifact.create 的 ext（AP-22）：kind=code 按代码语言落后缀；不认识的语言才退回 .txt
CODE_EXT = {"py", "js", "ts", "tsx", "jsx", "sh", "css", "json", "yaml", "yml", "xml", "sql", "go", "rs", "java", "kt", "swift",
            "c", "h", "cpp", "hpp", "cs", "rb", "php", "lua", "r", "toml", "ini", "dart", "scala", "vue", "svelte", "txt", "svg"}
CODE_ALIAS = {"python": "py", "javascript": "js", "typescript": "ts", "bash": "sh", "shell": "sh", "zsh": "sh", "golang": "go",
              "rust": "rs", "kotlin": "kt", "c++": "cpp", "csharp": "cs", "c#": "cs", "ruby": "rb", "text": "txt", "plain": "txt"}


MAX_AUTO_SVG_BYTES = 2 * 1024 * 1024
MAX_AUTO_SVG_DEPTH = 128


def is_svg_document(content: str) -> bool:
    """仅自动识别预算内的完整 SVG，不限制显式指定的文件格式。"""
    if not isinstance(content, str) or not content or len(content) > MAX_AUTO_SVG_BYTES:
        return False
    if len(content.encode("utf-8")) > MAX_AUTO_SVG_BYTES:
        return False
    depth = 0

    def start(name, attrs):
        nonlocal depth
        if depth == 0 and name != "http://www.w3.org/2000/svg\x1fsvg" and name.lower() != "svg":
            raise ValueError("not an SVG root")
        depth += 1
        if depth > MAX_AUTO_SVG_DEPTH:
            raise ValueError("SVG nesting limit exceeded")

    def end(name):
        nonlocal depth
        depth -= 1

    def reject_declaration(*args):
        raise ValueError("DTD and entity declarations are not allowed")

    # 在进入内部子集前拒绝 DTD，注释和 CDATA 中的字面量不触发声明回调。
    parser = expat.ParserCreate(namespace_separator="\x1f")
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.StartDoctypeDeclHandler = reject_declaration
    parser.EntityDeclHandler = reject_declaration
    parser.UnparsedEntityDeclHandler = reject_declaration
    parser.NotationDeclHandler = reject_declaration
    parser.ExternalEntityRefHandler = reject_declaration
    try:
        parser.Parse(content, True)
    except (expat.ExpatError, ValueError):
        return False
    return True


def code_ext(ext: str | None) -> str | None:
    """artifact.create 的 ext：小写、去点、认常见语言名；不在 CODE_EXT 里返回 None（调用方退回 .txt）。"""
    e = (ext or "").strip().lower().lstrip(".")
    e = CODE_ALIAS.get(e, e)
    return e if e in CODE_EXT else None
# 自动登记：这两个目录下的文件都算；别处只认这些交付物后缀（写 .md/.html 草稿、抓下来的网页不算，除非放进 outputs/）
OUTPUT_DIRS = ("outputs", "artifacts")
DELIVERABLE = {".pptx", ".ppt", ".key", ".docx", ".doc", ".pdf", ".xlsx", ".xls", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg",
               ".zip", ".epub", ".mp3", ".m4a", ".wav", ".mp4", ".mov"}
WRITTEN_EXT = {".md", ".html", ".htm", ".csv"}  # pam.write 直接写出的文本交付物
TEXT_EXT = {".md", ".markdown", ".txt", ".csv", ".json", ".html", ".htm", ".xml", ".yaml", ".yml", ".py", ".js", ".ts", ".css", ".sh", ".log",
            *(f".{e}" for e in CODE_EXT)}
# 不扫描：隐藏目录（.git/.npm/.cache/.local…）、依赖与缓存、记忆与后台管线自己写的目录
PRUNE = {"node_modules", "__pycache__", "venv", "site-packages", "dist-packages"}
# sites/：create_web_static 托管的网页，整站登记一次；uploads/：用户发来的附件，不算产物；phone/：手机操作过程留的截图（last_screen.jpg），不是交付物（MC18）
PRUNE_TOP = {"memory", "dreams", "skills", "connectors", "goals", "tmp", "temp", "sites", "uploads", "phone"}
# 内部固定文件名 → 给他看的标题（MC18：产物页出现英文「last screen」）
INTERNAL_STEMS = {"last_screen": {"zh": "手机最后一屏", "en": "Phone's last screen"}}
HASH_MAX = 256 * 1024 * 1024  # 比这大的文件不算指纹（读一遍太慢），只按路径去重


def file_sha256(p: Path) -> str | None:
    import hashlib

    try:
        if not 0 < p.stat().st_size <= HASH_MAX:  # 空文件不算指纹：所有空文件指纹都一样
            return None
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None
SKIP_NAME = re.compile(r"(\.bak[^/]*|\.tmp|\.part|\.crdownload|~|\.lock|\.pyc)$|^~\$|^\.")
STANDING_NAME = re.compile(r"^[A-Z][A-Z0-9_]*\.md$")  # 根目录的 SOUL.md、STUDYING.md 这类常驻文件
MAX_PER_TURN, MAX_WALK, MAX_OVERFLOW = 12, 20000, 200  # 清单卡最多再登记 200 个
MIME = {".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation", ".ppt": "application/vnd.ms-powerpoint",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", ".doc": "application/msword",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xls": "application/vnd.ms-excel",
        ".key": "application/vnd.apple.keynote", ".pdf": "application/pdf", ".md": "text/markdown", ".markdown": "text/markdown",
        ".csv": "text/csv", ".html": "text/html", ".htm": "text/html", ".txt": "text/plain", ".json": "application/json",
        ".svg": "image/svg+xml", ".webp": "image/webp", ".zip": "application/zip", ".epub": "application/epub+zip",
        ".m4a": "audio/mp4", ".mp3": "audio/mpeg", ".wav": "audio/wav", ".mp4": "video/mp4", ".mov": "video/quicktime",
        ".ogg": "audio/ogg", ".oga": "audio/ogg", ".opus": "audio/ogg", ".flac": "audio/flac", ".aac": "audio/aac", ".webm": "video/webm",
        ".m4v": "video/mp4", ".rar": "application/vnd.rar", ".7z": "application/x-7z-compressed"}
KIND_OF_EXT = {".md": "markdown", ".markdown": "markdown", ".html": "html", ".htm": "html", ".csv": "csv", ".json": "json", ".txt": "text", ".svg": "svg"}
PAGE_UNIT = {".pptx": "slides", ".pdf": "pages", ".docx": "pages", ".xlsx": "sheets", ".html": "slides", ".htm": "slides", ".csv": "rows"}


# 产物类型（artifacts-list §B4、media-file-packages MF-02，自定）：两端只按 type 查图标与颜色。
# doc|slides|sheet|web|code|image|pdf|audio|video|archive|file；FileCard、附件、artifacts.list 用同一个 type_of
AUDIO_EXT = (".mp3", ".m4a", ".wav", ".ogg", ".oga", ".aac", ".flac", ".opus")
VIDEO_EXT = (".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi")
ARCHIVE_EXT = (".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz")
TYPE_OF_EXT = {**{e: "doc" for e in (".md", ".markdown", ".txt", ".docx", ".doc", ".rtf", ".odt", ".pages")},
               **{e: "slides" for e in (".pptx", ".ppt", ".key", ".odp")},
               **{e: "sheet" for e in (".xlsx", ".xls", ".csv", ".tsv", ".ods", ".numbers")},
               **{f".{e}": "code" for e in CODE_EXT - {"txt"}},  # 和 CODE_EXT 同一张表（web highlight.ts、Android CodeHl 也认这些）
               **{e: "audio" for e in AUDIO_EXT}, **{e: "video" for e in VIDEO_EXT}, **{e: "archive" for e in ARCHIVE_EXT},
               ".pdf": "pdf"}
_HTML_TYPE: dict[tuple[str, int], str] = {}  # (路径, mtime) -> slides / web；只在内存里记


_SLIDE_CLASS = re.compile(r"""(?i)class=["'](?:[^"']*\s)?slide(?:\s[^"']*)?["']""")
_REVEAL = re.compile(r"""(?i)class=["'](?:[^"']*\s)?reveal(?:\s[^"']*)?["']""")


def slide_count(text: str) -> int:
    """HTML 演示的页数：class 里有独立的 slide 一词的元素个数；reveal.js 结构（class=reveal）再数 <section>。
    普通网页的多个 <section> 不算页（artifacts-list 审查：落地页、报告页不能判成幻灯片）。"""
    n = len(_SLIDE_CLASS.findall(text))
    if not n and _REVEAL.search(text):
        n = len(re.findall(r"(?i)<section[\s>]", text))
    return n


def _html_type(p: Path, mtime: int) -> str:
    key = (str(p), mtime)
    if key not in _HTML_TYPE:
        try:
            with open(p, "rb") as f:
                text = f.read(256 << 10).decode("utf-8", "replace")
        except OSError:
            text = ""
        _HTML_TYPE[key] = "slides" if slide_count(text) > 1 else "web"
    return _HTML_TYPE[key]


def type_of(kind: str, p: Path, mime: str, mtime: int = 0) -> str:
    ext = p.suffix.lower()
    if mime.startswith("image/"):
        return "image"
    if ext not in TYPE_OF_EXT and mime.startswith(("audio/", "video/")):
        return mime.split("/")[0]
    if kind in ("web_static", "web_app"):  # create_web / create_app 的网站入口：网页，不按内容猜
        return "web"
    if kind == "code":  # artifact.create(kind=code) 写的是 .txt，先认 kind（规格 B4），不能按后缀落成文档
        return "code"
    if ext in (".html", ".htm"):
        return _html_type(p, mtime)
    if ext in TYPE_OF_EXT:
        return TYPE_OF_EXT[ext]
    if kind in ("markdown", "text"):
        return "doc"
    return "file"


def slug(s: str) -> str:
    s = re.sub(r"[^\w一-鿿]+", "-", s.strip().lower()).strip("-")
    return s[:40] or "artifact"


def mime_of(name: str) -> str:
    ext = Path(name).suffix.lower()
    got = MIME.get(ext) or mimetypes.guess_type(name)[0]
    if not got and ext.lstrip(".") in CODE_EXT:  # .kt .rs .swift 这类代码文件系统表里没有：按文本给，不当二进制
        return "text/plain"
    return got or "application/octet-stream"


def download_name(name: str) -> str:
    """artifact.create 存的 art_<id>-<slug>.<ext> 去掉 id 前缀，给用户看 / 存盘用。"""
    return re.sub(r"^art_[0-9a-f]{12}-", "", name) or name


SHARE_OF, SHARE_TOKEN, TRASHED_AT = "artifacts.share:", "artifacts.share_token:", "artifacts.trashed_at:"  # kv：产物 -> 分享 token、token -> 产物、移进回收站的时间
GUEST_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{24}")
GUEST_VIEW_MAX_BYTES = 2 * 1024 * 1024
SHARE_EXPIRES = "artifacts.share_expires:"  # kv：产物 -> 分享链接到期时间（秒）；只对 config.toml [permissions] share_link_ttl_days > 0 时新建的链接写，旧链接没有这个键 = 不过期
SHARED_AT = "artifacts.shared_at:"  # kv：产物 -> 开始分享的时间（设置 › 数据控制「分享出去的链接」按它排）
TRASH_DAYS = 30
TEXT_LIMIT = 1 << 20  # artifacts.get 文本上限 1 MiB（自定）

# 产物交付方 / 访客查看通道的插件登记：这里只认通用 owner，具体能力（哪些产物能走访客读取、分享页地址、
# 卡片旧字段、版本绑定规则等）由插件在装配时登记进来；普通 HTML 只有登记了 owner hook 才能走访客通道。
_DELIVERY_OWNERS: dict[str, Any] = {}


def register_delivery_owner(owner: str, hooks: Any) -> None:
    """登记一个交付归属的 owner hooks（同名覆盖）。"""
    _DELIVERY_OWNERS[owner] = hooks


def reset_delivery_owners() -> None:
    _DELIVERY_OWNERS.clear()


def delivery_owner_hooks(owner: str | None) -> Any | None:
    return _DELIVERY_OWNERS.get(owner) if owner else None


def delivery_owner_items() -> list[tuple[str, Any]]:
    return list(_DELIVERY_OWNERS.items())


def _hook(hooks: Any, name: str, *args: Any, default: Any = None) -> Any:
    fn = getattr(hooks, name, None) if hooks is not None else None
    return fn(*args) if callable(fn) else default


def relay_origin(url: str) -> str:
    """中继地址只取 origin（契约：fragment 里的 relay 不带 path、不带尾斜杠），浏览器自己拼 /h/<host_id>/v1/noise。
    只接受 https 和 wss，中继统一按 HTTPS origin 传给查看器。"""
    try:
        parts = urlsplit(str(url or "").strip())
        host = parts.hostname or ""
    except ValueError:
        return ""
    if parts.scheme not in ("https", "wss") or not host or parts.username or parts.password:
        return ""
    try:
        port = parts.port
    except ValueError:  # 端口不是数字
        return ""
    if ":" in host and not host.startswith("["):  # IPv6 字面量
        host = f"[{host}]"
    return f"https://{host}{f':{port}' if port and port != 443 else ''}"


from ..base.textread import decode as decode_text  # noqa: E402  端上预览和模型读文件同一套编码处理


class UploadNotArtifact(ValueError):
    """用户上传的文件不能登记成产物（产品定义：上传文件不能变成产物）。"""

    def __init__(self, rel: str):
        super().__init__(f"{rel} 是用户发来的附件，不能登记成产物或发成文件卡：原件他在聊天里已经能看到；"
                         "要交付改过的版本，就另存成新文件（例如 outputs/ 下）再发")


def read_text_capped(p: Path, limit: int = TEXT_LIMIT) -> tuple[str, bool]:
    """读文本文件的开头 limit 字节：返回 (文本, 是否截断)。截在多字节字符中间时丢掉末尾残字。"""
    try:
        with open(p, "rb") as f:
            b = f.read(limit + 1)
    except OSError:
        return "", False
    cut = len(b) > limit
    if not cut:
        return decode_text(b), False
    b = b[:limit]
    for k in range(4):  # 截在 UTF-8 多字节中间：往前退几个字节再解
        try:
            return b[:len(b) - k].decode("utf-8"), True
        except UnicodeDecodeError:
            continue
    return decode_text(b), True


def is_text(name: str) -> bool:
    return Path(name).suffix.lower() in TEXT_EXT


def _xml_text(blob: bytes, n: int = 3) -> str:
    runs = [unescape(t).strip() for t in re.findall(r"<a:t>([^<]*)</a:t>|<w:t[^>]*>([^<]*)</w:t>", blob.decode("utf-8", "replace")) for t in t if t]
    return " ".join(r for r in runs[:n] if r)[:120]


def inspect(p: Path) -> dict:
    """页数（幻灯片 / 页 / 工作表 / 行）与一句简述；读不出来就空着，不影响卡片。"""
    ext, out = p.suffix.lower(), {}
    try:
        if ext in (".pptx", ".docx", ".xlsx"):
            with zipfile.ZipFile(p) as z:
                names = z.namelist()
                if ext == ".pptx":
                    slides = sorted((n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)), key=lambda n: int(re.findall(r"\d+", n)[-1]))
                    out["pages"] = len(slides)
                    if slides:
                        out["summary"] = _xml_text(z.read(slides[0]))
                elif ext == ".docx":
                    m = re.search(rb"<Pages>(\d+)</Pages>", z.read("docProps/app.xml")) if "docProps/app.xml" in names else None
                    if m:
                        out["pages"] = int(m.group(1))
                    if "word/document.xml" in names:
                        out["summary"] = _xml_text(z.read("word/document.xml"), 8)
                else:
                    out["pages"] = sum(1 for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n))
        elif ext == ".pdf":
            head = p.read_bytes()[: 8 << 20]
            n = len(re.findall(rb"/Type\s*/Page(?![s\w])", head))
            if n:
                out["pages"] = n
        elif ext in (".html", ".htm", ".md", ".markdown", ".csv", ".txt"):
            text = p.read_bytes()[: 1 << 20].decode("utf-8", "replace")
            if ext in (".html", ".htm"):
                m = re.search(r"(?is)<title[^>]*>(.*?)</title>", text)
                if m:
                    out["summary"] = unescape(re.sub(r"\s+", " ", m.group(1))).strip()[:120]
                n = slide_count(text)
                if n > 1:
                    out["pages"] = n
            elif ext == ".csv":
                out["pages"] = max(0, text.count("\n") - 1)
            else:
                line = next((ln.strip().lstrip("#").strip() for ln in text.splitlines() if ln.strip()), "")
                out["summary"] = line[:120]
    except (OSError, zipfile.BadZipFile, KeyError, ValueError):
        pass
    if out.get("pages"):
        out["page_unit"] = PAGE_UNIT.get(ext, "pages")
    return out


# ---------- HTML 相对路径资源内联（artifacts-preview C1 C2 §5）----------
# 预览在沙箱 iframe（srcdoc）/ WebView 里打开，相对路径的图片、css、js 加载不了：登记时把工作区里的这些文件直接写进 HTML。
# 只认工作区内、不以 . 开头的文件；外链、data:、#锚点不动；找不到或超上限的原样留着。sites/ 下的网页由站点地址提供相对路径，不内联。
INLINE_MAX_FILE, INLINE_MAX_TOTAL, INLINE_MAX_HTML = 2 << 20, 8 << 20, 5 << 20
_SCHEME = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|//|#)", re.I)
_ATTR = r"""\s{name}\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>"']+))"""
_SCRIPT = re.compile(r"(?is)<script\b([^>]*?)" + _ATTR.format(name="src") + r"([^>]*)>\s*</script\s*>")
_LINK = re.compile(r"(?is)<link\b[^>]*>")
_MEDIA = re.compile(r"(?is)<(?:img|source|audio|video|input)\b[^>]*>")  # 整个标签；里面的 src、poster、srcset 逐个处理
_MEDIA_ATTR = re.compile(r"(?is)\s(src|poster|srcset)\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>\"']+))")
_SRCSET_URL = re.compile(r"(^|,)(\s*)(\S+)")  # srcset 每一项：逗号后的第一段非空白是网址，后面是 2x / 480w
_STYLE = re.compile(r"(?is)(<style\b[^>]*>)(.*?)(</style\s*>)")
_STYLE_ATTR = re.compile(r"""(?is)(\sstyle\s*=\s*)("[^"]*"|'[^']*')""")
_CSS_URL = re.compile(r"""(?i)url\(\s*(?:"([^"]*)"|'([^']*)'|([^)'"\s]+))\s*\)""")


def _attr(tag: str, name: str) -> str | None:
    m = re.search(_ATTR.format(name=name), tag, re.I)
    return None if not m else unescape(next(g for g in m.groups() if g is not None))


class _Inliner:
    def __init__(self, root: Path, base: Path):
        self.root, self.base, self.used = root.resolve(), base, 0

    def file(self, ref: str, base: Path | None = None) -> Path | None:
        ref = unescape(ref or "").strip()
        if not ref or _SCHEME.match(ref):
            return None
        ref = re.split(r"[?#]", ref, 1)[0]
        if not ref:
            return None
        from urllib.parse import unquote

        ref = unquote(ref)
        for cand in ([self.root / ref.lstrip("/")] if ref.startswith("/") else [(base or self.base) / ref, self.root / ref]):
            try:
                p = cand.resolve()
                rel = p.relative_to(self.root)
            except (OSError, ValueError):
                continue
            if any(part.startswith(".") for part in rel.parts) or not p.is_file():
                continue
            size = p.stat().st_size
            if size > INLINE_MAX_FILE or self.used + size > INLINE_MAX_TOTAL:
                return None
            self.used += size
            return p
        return None

    def data_uri(self, ref: str, base: Path | None = None) -> str | None:
        p = self.file(ref, base)
        if not p:
            return None
        mime = mime_of(p.name)
        if mime == "application/octet-stream":
            mime = {".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf", ".otf": "font/otf"}.get(p.suffix.lower(), mime)
        return f"data:{mime};base64," + base64.b64encode(p.read_bytes()).decode("ascii")

    def css(self, text: str, base: Path) -> str:
        def sub(m: re.Match) -> str:
            ref = next(g for g in m.groups() if g is not None)
            uri = self.data_uri(ref, base)
            return f"url({uri})" if uri else m.group(0)
        return _CSS_URL.sub(sub, text)

    def html(self, text: str) -> str:
        def script(m: re.Match) -> str:
            ref = next(g for g in m.groups()[1:4] if g is not None)
            p = self.file(ref)
            if not p:
                return m.group(0)
            body = p.read_text("utf-8", "replace").replace("</script", "<\\/script")
            return f"<script{m.group(1)}{m.group(5)}>{body}</script>"

        def link(m: re.Match) -> str:
            tag = m.group(0)
            rel, href = (_attr(tag, "rel") or "").lower().split(), _attr(tag, "href")
            if not href:
                return tag
            if "stylesheet" in rel:
                p = self.file(href)
                if not p:
                    return tag
                media = _attr(tag, "media")
                body = self.css(p.read_text("utf-8", "replace"), p.parent).replace("</style", "<\\/style")
                return (f'<style media="{media}">' if media else "<style>") + body + "</style>"
            if "icon" in rel:
                uri = self.data_uri(href)
                return tag.replace(re.search(_ATTR.format(name="href"), tag, re.I).group(0), f' href="{uri}"', 1) if uri else tag
            return tag

        def srcset_url(m: re.Match) -> str:
            url = m.group(3)
            tail = url[len(url.rstrip(",")):]
            uri = self.data_uri(unescape(url.rstrip(",")))
            return m.group(1) + m.group(2) + uri + tail if uri else m.group(0)

        def media_attr(m: re.Match) -> str:
            name, val = m.group(1).lower(), next(g for g in m.groups()[1:4] if g is not None)
            if name == "srcset":
                new = _SRCSET_URL.sub(srcset_url, unescape(val))
                return m.group(0) if new == unescape(val) else f' {m.group(1)}="{new}"'
            uri = self.data_uri(val)
            return f' {m.group(1)}="{uri}"' if uri else m.group(0)

        def media(m: re.Match) -> str:
            return _MEDIA_ATTR.sub(media_attr, m.group(0))

        text = _SCRIPT.sub(script, text)
        text = _LINK.sub(link, text)
        text = _MEDIA.sub(media, text)
        text = _STYLE.sub(lambda m: m.group(1) + self.css(m.group(2), self.base) + m.group(3), text)
        return _STYLE_ATTR.sub(lambda m: m.group(1) + m.group(2)[0] + self.css(m.group(2)[1:-1], self.base) + m.group(2)[0], text)


def inline_assets(text: str, root: Path, base: Path) -> str:
    """HTML 里工作区内相对路径的资源（img/source/audio/video/input 的 src、poster、srcset，同一标签里的几个属性都处理；link stylesheet / icon，script src，css url()）改成内联。
    先按 HTML 所在目录找，再按工作区根找；单个文件最多 2 MiB、一份 HTML 合计 8 MiB，超出的不动。"""
    return _Inliner(root, base).html(text)


class Artifacts:
    def __init__(self, app: "App", db: "DB", ws: "Workspace", bus: "EventBus"):
        self.app = app
        self.db = db
        self.ws = ws
        self.bus = bus
        # 同一份产物的改动版本号（T-028）：用户恢复 / 删除 / 移进回收站 / 从回收站拿回、以及每次改完都 +1。
        # Familiar 改产物时开头记下、写回前再比：变了就是改的过程中别处动过它，丢掉这次的结果按最新的来，用户的操作不等、不被冲掉
        self._gen: dict[str, int] = {}
        self._lifecycle: dict[str, int] = {}
        self._edit_locks: dict[str, asyncio.Lock] = {}

    def generation(self, artifact_id: str) -> int:
        return self._gen.get(artifact_id, 0)

    def bump(self, artifact_id: str) -> None:
        self._gen[artifact_id] = self._gen.get(artifact_id, 0) + 1

    def lifecycle(self, artifact_id: str) -> int:
        """删除 / 回收站 / 恢复的生命周期代次（普通内容更新不递增）：锁前快照用它拒绝跨删除周期的旧请求。"""
        return self._lifecycle.get(artifact_id, 0)

    def _touch_lifecycle(self, artifact_id: str) -> None:
        self._lifecycle[artifact_id] = self._lifecycle.get(artifact_id, 0) + 1

    def edit_lock(self, artifact_id: str) -> asyncio.Lock:
        """Familiar 自己（几个会话、子任务）改同一份产物时排着改，后一个读到的是前一个改完的；用户的操作不经这把锁。"""
        return self._edit_locks.setdefault(artifact_id, asyncio.Lock())

    def overtaken(self, artifact_id: str, gen: int) -> str:
        """从记下 gen 以来这份产物被别处动过：返回给模型的说明，没动过返回空串。"""
        row = self.db.one("SELECT deleted FROM artifacts WHERE artifact_id=?", (artifact_id,))
        if not row or row["deleted"]:
            return "改的过程中用户把这份产物删了（或移进了回收站），按用户的为准，这次的改动没有保存。不要再改它，也不要另做一份，除非用户要"
        if self.generation(artifact_id) != gen:
            return "改的过程中这份产物被动过了（用户恢复了某一版，或别处刚改过），按最新的为准，这次的改动没有保存。先 artifact.inspect 看现在的内容，再照它重新改"
        return ""

    def create(self, title: str, content: str, kind: str = "markdown", session_id: str | None = None, ext: str | None = None) -> dict:
        """普通产物。ext 指定代码语言后缀，HTML 相对资源内联。"""
        return self._create(title, content, kind, session_id, ext, delivery_owner=None)

    def create_for_delivery(self, title: str, content: str, kind: str, *, session_id: str | None, delivery_owner: str,
                            defer_version: list | None = None) -> dict:
        """由指定模块自行交付的产物，创建时登记归属，避免再次触发主动投递。"""
        if not delivery_owner or not delivery_owner.strip():
            raise ValueError("自行交付的产物必须指定交付方")
        return self._create(title, content, kind, session_id, None, delivery_owner=delivery_owner,
                            defer_version=defer_version)

    def _create(self, title: str, content: str, kind: str, session_id: str | None, ext: str | None, *,
                delivery_owner: str | None, defer_version: list | None = None) -> dict:
        kind = kind if kind in EXT else "markdown"
        ce = code_ext(ext)
        if kind in ("code", "text", "markdown") and ce in (None, "txt") and is_svg_document(content):
            kind = "svg"
        elif ce and kind == "markdown" and ext:
            kind = "code"
        suffix = (ce or EXT[kind]) if kind == "code" else EXT[kind]
        aid = new_id("art")
        rel = f"artifacts/{aid}-{slug(title)}.{suffix}"
        if kind == "html":
            content = inline_assets(content, self.ws.root, self.ws.path("artifacts"))
        deferred_added = False
        try:
            self.ws.write(rel, content)
            if isinstance(defer_version, list):
                defer_version.append((f"artifact: {title}", [rel]))
                deferred_added = True
                verr = None
            else:
                verr = self.ws.version(f"artifact: {title}", paths=[rel])
            with self.db.write() as c:
                c.execute("INSERT INTO artifacts(artifact_id,title,kind,path,session_id,created_at,sha256,meta) VALUES(?,?,?,?,?,?,?,?)",
                          (aid, title, kind, rel, session_id, now(), file_sha256(self.ws.path(rel)),
                           self._origin_meta(session_id, delivery_owner, title=title)))
            self.bus.emit(ARTIFACTS_UPDATED, {"artifact_id": aid, "change": "created"})
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError,
                sqlite3.DatabaseError, sqlite3.InterfaceError):
            # 首次写入后登记/插入/提交事件失败：刚写的工作区文件不能留下成孤儿 HTML（删除后重建同一路径规则）。
            if deferred_added and isinstance(defer_version, list) and defer_version and defer_version[-1][1] == [rel]:
                defer_version.pop()
            try:
                self.ws.path(rel).unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return {"artifact_id": aid, "title": title, "path": rel, "chars": len(content),
                **({"version_error": verr + "。文件本身已经存好；回复里照实告诉用户这一版在历史版本里看不到"} if verr else {})}

    PATCH_COLS = frozenset({"meta", "title", "session_id"})

    def patch(self, artifact_id: str, **cols) -> int:
        """改一个产物行的列（meta / title / session_id；别的列不让外面改）。返回改到的行数。"""
        bad = set(cols) - self.PATCH_COLS
        if bad or not cols:
            raise ValueError(f"artifacts 不能改这些列：{sorted(bad) or '没给列'}")
        with self.db.write() as c:
            return c.execute(f"UPDATE artifacts SET {', '.join(f'{k}=?' for k in cols)} WHERE artifact_id=?", (*cols.values(), artifact_id)).rowcount

    def is_upload(self, rel: str) -> bool:
        """用户发来的附件（uploads/ 下，或 uploads 表里登记过的路径）。"""
        from ..ingest.uploads import UPLOAD_DIR

        return rel.split("/", 1)[0] == UPLOAD_DIR or bool(self.db.one("SELECT 1 AS x FROM uploads WHERE path=? LIMIT 1", (rel,)))

    def register(self, rel: str, session_id: str | None = None, title: str | None = None, kind: str | None = None, same_content: bool = False) -> dict:
        """把工作区里已有的文件登记成产物（同一路径只登记一次，返回已有那行）。HTML 的相对路径资源先内联（sites/ 下的除外）。
        same_content：回复结束时自动收集的（collect）——同一份内容换了路径（下载目录、outputs/ 各一份）也只登记一次（MC18）；
        生成工具、主动产出显式登记的不并（两次生成的内容可能逐字节相同，却是两份成果）。没给标题时由文件名得出，内部文件名（last_screen）换成本地化的说法。"""
        p = self.ws.path(rel)
        rel = p.relative_to(self.ws.root.resolve()).as_posix()
        if self.is_upload(rel):
            raise UploadNotArtifact(rel)
        self._inline_file(p, rel)
        row = self.db.one("SELECT * FROM artifacts WHERE path=? AND deleted=0 ORDER BY created_at LIMIT 1", (rel,))
        if row:
            return row
        if not p.is_file():
            raise FileNotFoundError(rel)
        digest = file_sha256(p)
        if same_content and digest and (same := self._same_content(digest, p)):
            return same
        aid = new_id("art")
        kind = kind or KIND_OF_EXT.get(p.suffix.lower(), p.suffix.lower().lstrip(".") or "file")
        with self.db.write() as c:
            c.execute("INSERT INTO artifacts(artifact_id,title,kind,path,session_id,created_at,sha256,meta) VALUES(?,?,?,?,?,?,?,?)",
                      (aid, title or self.stem_title(p.stem), kind, rel, session_id, now(), digest, self._origin_meta(session_id, delivery_owner=None)))
        self.bus.emit(ARTIFACTS_UPDATED, {"artifact_id": aid, "change": "created"})
        return self.db.one("SELECT * FROM artifacts WHERE artifact_id=?", (aid,))

    # ---------- 出处（T-146）：产物来自哪段对话或哪个目标 ----------
    def origin(self, session_id: str | None) -> dict:
        """顺着会话往上找出处：会话 context 带 goal_id（目标的每一圈、点子执行）→ {goal_id}；用户看得到的对话 → {session_id}；
        子 agent、内部会话往 parent 找，最多 6 层。找不到给 {}。"""
        from ..chat.session_store import VISIBLE_KINDS

        sid = session_id
        for _ in range(6):
            s = self.db.one("SELECT session_id,kind,parent_id,context FROM sessions WHERE session_id=?", (sid,)) if sid else None
            if not s:
                return {}
            try:
                ctx = json.loads(s["context"] or "{}")
            except ValueError:
                ctx = {}
            if isinstance(ctx, dict) and ctx.get("goal_id"):
                return {"goal_id": ctx["goal_id"]}
            if s["kind"] in VISIBLE_KINDS:
                return {"session_id": sid}
            if s["kind"] == "task" and s["parent_id"] and self.db.one("SELECT 1 AS x FROM goals WHERE goal_id=?", (s["parent_id"],)):
                return {"goal_id": s["parent_id"]}
            sid = s["parent_id"]
        return {}

    def _origin_meta(self, session_id: str | None, delivery_owner: str | None, *, title: str | None = None) -> str | None:
        """登记时就记下出处（目标每一圈的内部会话之后会被清掉，到时再找就找不到了）：meta.goal_id / meta.source_session_id。"""
        o = self.origin(session_id)
        meta = {"goal_id": o["goal_id"]} if "goal_id" in o else {"source_session_id": o["session_id"]} if o else {}
        if delivery_owner:
            meta["delivery_owner"] = delivery_owner
            extra = _hook(delivery_owner_hooks(delivery_owner), "initial_meta", title, default=None)
            if isinstance(extra, dict):
                meta.update(extra)
        return dumps(meta) if meta else None

    @staticmethod
    def _meta(a: dict) -> dict:
        try:
            meta = json.loads(a.get("meta") or "{}")
        except ValueError:
            return {}
        return meta if isinstance(meta, dict) else {}

    def source(self, a: dict) -> dict | None:
        """端上「来自…」：{kind:"goal", goal_id, title, gone} 或 {kind:"session", session_id, session_kind, title, gone}；没有出处给 None。
        gone=true：来源已删除（目标删了、对话删了），端上写明、不能点。旧数据没记 meta 的现找。"""
        meta = self._meta(a)
        o = {"goal_id": meta["goal_id"]} if meta.get("goal_id") else {"session_id": meta["source_session_id"]} if meta.get("source_session_id") else None
        if o is None:
            o = self.origin(a.get("session_id"))
            if not o:
                return {"kind": "session", "session_id": a["session_id"], "title": None, "gone": True} if a.get("session_id") else None
        if "goal_id" in o:
            g = self.db.one("SELECT title FROM goals WHERE goal_id=?", (o["goal_id"],))
            return {"kind": "goal", "goal_id": o["goal_id"], "title": g["title"] if g else None, "gone": not g}
        s = self.db.one("SELECT kind,title FROM sessions WHERE session_id=?", (o["session_id"],))
        return {"kind": "session", "session_id": o["session_id"], "session_kind": s["kind"] if s else None,
                "title": (s["title"] or None) if s else None, "gone": not s}

    def for_goal(self, goal_id: str, limit: int = 30) -> list[dict]:
        """目标页「做出的文件」：登记时记了这个目标的、目标每一圈的会话里做的、主动产出挂在这个目标上的，新的在前。"""
        rows = self.db.all(
            "SELECT * FROM artifacts WHERE deleted=0 AND ("
            f"{jsonx.sql_meta('meta', '$.goal_id')}=? OR session_id IN "
            "(SELECT session_id FROM sessions WHERE (kind='task' AND parent_id=?) OR json_extract(context,'$.goal_id')=?)) "
            "ORDER BY created_at DESC LIMIT ?", (goal_id, goal_id, goal_id, limit * 2))
        out = []
        for a in self.unique(rows)[:limit]:
            info = self.file_info(a)
            out.append({"artifact_id": a["artifact_id"], "title": self.shown_title(a), "kind": a["kind"], "created_at": int(a["created_at"] * 1000),
                        "type": type_of(a["kind"], self.ws.path(a["path"]), info["mime"], info["mtime"]), "file": info})
        return out

    def _same_content(self, digest: str, p: Path) -> dict | None:
        """已登记、同一种文件（后缀相同）且内容一模一样（指纹相同、文件还在且大小没变）的那个产物。"""
        size, ext = p.stat().st_size, p.suffix.lower()
        for a in self.db.all("SELECT * FROM artifacts WHERE sha256=? AND deleted=0 ORDER BY created_at", (digest,)):
            try:
                q = self.ws.path(a["path"])
                if q.suffix.lower() == ext and q.stat().st_size == size:
                    return a
            except (OSError, ValueError):
                continue
        return None

    def stem_title(self, stem: str) -> str:
        """文件名 → 标题：内部固定文件名（手机操作留的 last_screen 等）换成本地化的说法，其余去掉内部编号、下划线。"""
        from ..base import locale as i18n

        key = re.sub(r"[-_\s]+", "_", stem.strip().lower())
        if key in INTERNAL_STEMS:
            return INTERNAL_STEMS[key].get(i18n.effective(self.app), INTERNAL_STEMS[key]["zh"])
        return user_text.title(re.sub(r"[-_]+", " ", user_text.strip_internal(stem)).strip() or stem)

    def shown_title(self, a: dict) -> str:
        """端上显示的标题：旧数据里按内部文件名起的英文标题（「last screen」）也换成本地化说法。"""
        t = a.get("title") or ""
        return self.stem_title(t) if re.sub(r"[-_\s]+", "_", t.strip().lower()) in INTERNAL_STEMS else user_text.title(t)

    def _inline_file(self, p: Path, rel: str) -> None:
        from .builders import SITES_DIR

        if p.suffix.lower() not in (".html", ".htm") or rel.split("/", 1)[0] == SITES_DIR or not p.is_file():
            return
        try:
            if p.stat().st_size > INLINE_MAX_HTML:
                return
            text = p.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            return
        out = inline_assets(text, self.ws.root, p.parent)
        if out != text:
            p.write_text(out, encoding="utf-8")

    def publish(self, rel: str, session_id: str | None, title: str | None = None, kind: str | None = None, **extra) -> dict:
        """生成工具（docx/pptx/xlsx/pdf 等）、浏览器下载用的稳定入口：把工作区里的文件登记成产物并建文件卡。
        返回 {artifact_id, presentation_id, embed_token, file}；卡先不绑定，本轮回复结束时挂到回复上（没写 token 也挂），同一轮 collect 不会再给它建卡。
        extra 并进卡片数据（例如 source="browser"、source_url）。同一路径只登记一次（title 以第一次为准）。"""
        a = self.register(rel, session_id=session_id, title=title, kind=kind)
        card = {**self.card(a), **extra}
        p = self._file_card(card, session_id)
        return {"artifact_id": a["artifact_id"], "presentation_id": p["presentation_id"], "embed_token": p["embed_token"], "file": card}

    def _file_card(self, card: dict, session_id: str | None) -> dict:
        return self.app.presentations.create("file", card, session_id)

    def file_info(self, a: dict) -> dict:
        """不打开文件的那部分信息（列表用）：name、ext、mime、size、url、viewer（html / image 可在应用内预览）。"""
        p = self.ws.path(a["path"])
        try:
            st = p.stat()
            size, mtime = st.st_size, int(st.st_mtime * 1000)
        except OSError:
            size = mtime = 0
        ext, mime = p.suffix.lower(), mime_of(p.name)
        d = {"name": download_name(p.name), "ext": ext.lstrip("."), "mime": mime, "size": size, "mtime": mtime, "url": f"/v1/artifacts/{a['artifact_id']}/file",
             "viewer": "html" if ext in (".html", ".htm") else "image" if mime.startswith("image/") else ""}
        from .builders import BAD_NAME, SITES_DIR, site_files, site_key, site_tag, site_token, site_url
        from .office_preview import PREVIEW_EXT, THUMB_EXT

        if ext in PREVIEW_EXT and size:  # office：应用内预览页（静态 HTML）与缩略图（artifact-builders）
            d["preview_url"] = f"/v1/artifacts/{a['artifact_id']}/preview"
        if ext in THUMB_EXT and size:  # 聊天卡 / 网格上方的首页缩略内容：pptx、docx、pdf（artifacts-preview AP-50）
            d["thumb_url"] = f"/v1/artifacts/{a['artifact_id']}/thumb"

        tok = site_token(a["path"])
        meta = self._meta(a)
        if ext == ".svg":
            d["type"] = "image"
        if not tok and (ext == ".svg" or meta.get("renamed") or meta.get("title_source") == "auto"):
            from .builders import file_name

            title = re.sub(r"(?i)\.svg$", "", a["title"]) if ext == ".svg" else a["title"]
            d["name"] = d["download_name"] = file_name(title, d["ext"]).removesuffix(".")
        if tok:  # create_web_static 的网页：卡片打开 site_url；下载是整站 zip（只有一个文件时就是那个 html）
            root = self.ws.path(f"{SITES_DIR}/{tok}")
            files = site_files(root) if p.is_file() else []
            many = len(files) > 1
            d.update(viewer="site", site_url=site_url(a["path"], site_tag(root) if files else None, site_key(self.app, tok)), files=len(files), size=sum(f["size"] for f in files) or size,
                     download_name=(BAD_NAME.sub(" ", a["title"]).strip()[:80] or "site") + (".zip" if many else ext),
                     download_mime="application/zip" if many else mime)
        return d

    def card(self, a: dict) -> dict:
        """file 卡数据：file_info + artifact_id/title/path/kind + pages（+page_unit：slides/pages/sheets/rows）、summary。"""
        d = {"artifact_id": a["artifact_id"], "title": self.shown_title(a), "path": a["path"], "kind": a["kind"], **self.file_info(a)}
        p = self.ws.path(a["path"])
        d.setdefault("type", type_of(a["kind"], p, d["mime"], d["mtime"]))
        if d["size"]:
            d.update(inspect(p))
            if d["ext"] == "zip" and "files" not in d:  # 压缩包：条目数（MF-04，字段名同网页产物的 files）
                from ..base.archive import count

                if (n := count(p)) is not None:
                    d["files"] = n
        return d

    def sync_generated_update(self, artifact_id: str, *, title: str, language: str | None = None,
                              year: int | None = None, sha256: str | None = None,
                              delivery_owner: str | None = None) -> dict | None:  # default-ok: None = 不覆盖已有归属（普通产物无 owner）
        """原地重发自动生成产物后同步库行：自动标题随语言更新，用户主动改名保留；同时记录内容版本。

        返回 None 表示产物已不在（用户删除优先）。这里的读写都在调用方（rpc）的发布锁与写事务里；
        title_source/renamed 是迁移判据：早期记录 set_title 已写 renamed=true，新数据两者都写。"""
        with self.db.write() as c:
            row = c.execute("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=0", (artifact_id,)).fetchone()
            if not row:
                return None
            row = dict(row)
            meta = self._meta(row)
            if delivery_owner:
                meta["delivery_owner"] = delivery_owner
            owner = meta.get("delivery_owner")
            hooks = delivery_owner_hooks(owner)
            user_named = meta.get("renamed") is True or meta.get("title_source") == "user"
            stored_title = str(row["title"] or "") if user_named else title
            version = int(meta.get("report_version") or 0) + 1
            updates = {
                "title_source": "user" if user_named else "auto",
                "auto_title": title,
                "report_version": version,
                "report_sha256": sha256,
            }
            if user_named:
                meta["renamed"] = True
            if language:
                updates["report_language"] = language
            if year:
                updates["report_year"] = int(year)
            fn = getattr(hooks, "auto_title", None) if hooks is not None else None
            if callable(fn):
                got = fn(meta, title, language=language, year=year, sha256=sha256, user_named=user_named,
                         row_title=str(row["title"] or ""))
                if isinstance(got, tuple) and len(got) >= 2:
                    stored_title = str(got[0])
                    if isinstance(got[1], int):
                        version = got[1]
                        updates["report_version"] = version
                    if len(got) > 2 and isinstance(got[2], dict):
                        updates.update(got[2])
            meta.update(updates)
            c.execute("UPDATE artifacts SET title=?, sha256=?, meta=? WHERE artifact_id=? AND deleted=0",
                      (stored_title, sha256, dumps(meta), artifact_id))
            return {"title": stored_title, "sha256": sha256, "report_version": version, "meta": meta}

    def preview(self, a: dict, n: int = 200) -> str:
        """文本产物的开头；二进制文件（pptx/pdf/图片…）不读内容，返回空。"""
        if not is_text(a["path"]):
            return ""
        p = self.ws.path(a["path"])
        try:
            with open(p, "rb") as f:
                return f.read(n * 4).decode("utf-8", "replace")[:n]
        except OSError:
            return ""

    def files_since(self, since: float) -> list[str]:
        """工作区里 since 之后写出的用户可见文件（相对路径，按修改时间先后）。"""
        root = self.ws.root.resolve()
        found: list[tuple[float, str]] = []
        walked = 0
        for d, dirs, files in os.walk(root):
            rel_d = Path(d).relative_to(root).as_posix()
            top = rel_d.split("/", 1)[0] if rel_d != "." else ""
            dirs[:] = [x for x in dirs if not x.startswith(".") and x not in PRUNE and not (rel_d == "." and x in PRUNE_TOP)]
            for f in files:
                walked += 1
                if walked > MAX_WALK:
                    return [r for _, r in sorted(found)]
                if SKIP_NAME.search(f) or (rel_d == "." and STANDING_NAME.match(f)):
                    continue
                if top not in OUTPUT_DIRS and Path(f).suffix.lower() not in DELIVERABLE:
                    continue
                full = Path(d) / f
                try:
                    st = full.lstat()
                except OSError:
                    continue
                if not full.is_file() or full.is_symlink() or st.st_size == 0 or st.st_mtime < since:
                    continue
                found.append((st.st_mtime, (Path(rel_d) / f).as_posix() if rel_d != "." else f))
        return [r for _, r in sorted(found)]

    def _carded(self, aid: str, sid: str, since: float) -> bool:
        """这一轮里这个产物已经有文件卡 / 简报卡：本会话的、另一个可见会话的（并发的旁聊）、定时任务的（结果发进主聊天时带过去），
        或后台管线建的（session 为空，例如夜间学习的简报信，由主动推送决定怎么发）。子 agent 会话里的卡不算（用户看不到）。"""
        in_bundle = (
            "EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(p.data) AND "
            "json_type(p.data, '$.artifact_ids')='array' THEN p.data END, '$.artifact_ids') "
            "WHERE json_each.value=?)"
        )
        in_images = (
            "EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(p.data) AND "
            "json_type(p.data, '$.images')='array' THEN p.data END, '$.images') "
            "WHERE json_each.type='object' AND json_extract(json_each.value, '$.artifact_id')=?)"
        )
        return bool(self.db.one(
            "SELECT 1 AS x FROM presentations p LEFT JOIN sessions s ON s.session_id=p.session_id WHERE p.created_at>=? "
            f"AND ({jsonx.sql_meta('p.data', '$.artifact_id')}=? OR {in_bundle} OR {in_images}) "
            "AND p.kind IN ('file','letter','image','html_widget') "
            "AND (p.session_id=? OR p.session_id IS NULL OR s.kind IN ('main','side','feed','idea','goal','task')) LIMIT 1",
            (since, aid, aid, aid, sid)))

    def collect(self, session_id: str, since: float, written: set[str] | frozenset = frozenset()) -> list[dict]:
        """回复结束时：since 之后新写出的文件登记成产物，并在本会话建 file 卡（未绑定，随后由 presentations.bind 挂到这条回复）。
        written：本轮 pam.write 写过的路径，其中的 .md/.html/.csv 即使不在 outputs/ 下也算交付物（记忆、常驻文件除外）。
        模型已用 artifact.create 建过卡的不重复建。返回新建的卡。"""
        rels = self.files_since(since)
        for w in sorted(written):
            top = w.split("/", 1)[0]
            if (w not in rels and Path(w).suffix.lower() in WRITTEN_EXT and top not in PRUNE_TOP and not top.startswith(".")
                    and not ("/" not in w and STANDING_NAME.match(w)) and not SKIP_NAME.search(Path(w).name)):
                rels.append(w)
        out, extra = [], []
        for rel in rels:
            if len(extra) >= MAX_OVERFLOW:
                break
            if self.db.one("SELECT MIN(deleted) AS d FROM artifacts WHERE path=? AND deleted IN (0, 2)", (rel,))["d"] == 2:
                continue  # 用户删进回收站的文件还在原处，被这一轮碰到也不再登记成新产物（bugs-0.3.9.2 N12）
            try:
                a = self.register(rel, session_id=session_id, same_content=True)
            except (OSError, ValueError):
                continue
            if self._carded(a["artifact_id"], session_id, since):
                continue
            if len(out) < MAX_PER_TURN:
                out.append(self._file_card(self.card(a), session_id))
            else:  # 第 12 张以后不建卡，登记照做（进产物页），回复末尾补一张清单卡（MF-05）
                extra.append(a)
        if extra:
            out.append(self._file_card(self.bundle_card(extra, session_id), session_id))
        return out

    def bundle_card(self, rows: list[dict], session_id: str | None) -> dict:
        """超过 MAX_PER_TURN 的清单卡：viewer=bundle、count、前几个文件名；端上写“另外 {n} 个文件”，点开进产物页。
        artifact_ids 带上全部 id（_carded 按 data 里的 id 去重，下一轮不会再给它们建卡）。"""
        names = [download_name(Path(a["path"]).name) for a in rows]
        return {"viewer": "bundle", "type": "file", "count": len(rows), "names": names[:5], "session_id": session_id,
                "artifact_ids": [a["artifact_id"] for a in rows], "title": "", "name": "", "ext": "", "size": 0, "url": ""}

    def list(self) -> list[dict]:
        return self.db.all("SELECT * FROM artifacts WHERE deleted=0 ORDER BY created_at DESC")

    def _fingerprint(self, a: dict) -> str | None:
        try:
            return file_sha256(self.ws.path(a["path"]))
        except ValueError:
            return None

    def backfill_fingerprints(self) -> None:
        """没有指纹的旧行启动时补一次存起来；之后 unique 只在内存里补算，不写库。"""
        fill = [(h, a["artifact_id"]) for a in self.db.all("SELECT artifact_id, path FROM artifacts WHERE sha256 IS NULL AND deleted=0") if (h := self._fingerprint(a))]
        if fill:
            with self.db.write() as c:
                c.executemany("UPDATE artifacts SET sha256=? WHERE artifact_id=?", fill)

    def unique(self, rows: list[dict]) -> list[dict]:
        """同一份内容只列一次（MC18：旧数据里同一个 ZIP 登记了两遍）：置顶的那条优先，否则留最早登记的。"""
        for a in rows:
            if not a.get("sha256"):
                a["sha256"] = self._fingerprint(a)

        def key(a: dict) -> str | None:
            return a["sha256"] + Path(a["path"]).suffix.lower() if a.get("sha256") else None

        best: dict[str, dict] = {}
        for a in rows:
            k = key(a)
            if k and (k not in best or (bool(a["pinned"]), -a["created_at"]) > (bool(best[k]["pinned"]), -best[k]["created_at"])):
                best[k] = a
        return [a for a in rows if not key(a) or best[key(a)] is a]

    def list_items(self) -> list[dict]:
        """产物列表（artifacts.list）：file_info + type、pinned、updated_at（文件 mtime，读不到用 created_at）、preview；
        排序：置顶在前（按置顶时间新到旧），其余按 updated_at 新到旧。"""
        out = []
        toks = self._share_tokens()
        for a in self.unique(self.list()):
            info = self.file_info(a)
            created = int(a["created_at"] * 1000)
            tok = toks.get(a["artifact_id"])
            share_url = self.share_url(tok) if tok else None
            sha = self._content_sha(a) or a.get("sha256")
            owner, hooks = self._guest_view_owner(a["artifact_id"], a)
            meta = self._meta(a) if owner else {}
            card_fields = _hook(hooks, "list_fields", meta, default=None) if owner else {}
            if card_fields is None:
                card_fields = _hook(hooks, "card_meta", meta, default={}) if owner else {}
            out.append({"artifact_id": a["artifact_id"], "title": self.shown_title(a), "kind": a["kind"], "created_at": created,
                        "updated_at": info["mtime"] or created, "pinned": bool(a["pinned"]), "_pinned_at": a.get("pinned_at") or 0,
                        "type": type_of(a["kind"], self.ws.path(a["path"]), info["mime"], info["mtime"]),
                        "preview": self.preview(a), "shared": bool(tok),
                        **({"sha256": sha} if sha else {}),
                        **(dict(card_fields) if isinstance(card_fields, dict) else {}),
                        **({"share_url": share_url} if share_url else {}),
                        "available": bool(share_url), "copyable": bool(share_url),
                        "visitor_url": share_url,
                        **({"unavailable": "no_public_base"} if tok and not share_url else {}),
                        "session_id": a.get("session_id"), "source": self.source(a), **info})
        out.sort(key=lambda d: (d["pinned"], d["_pinned_at"], d["updated_at"]), reverse=True)
        for d in out:
            del d["_pinned_at"]
        return out

    def _live(self, artifact_id: str) -> dict:
        a = self.db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=0", (artifact_id,))
        if not a:
            raise KeyError("产物不存在或已删除")
        return a

    def file_of(self, artifact_id: str) -> tuple[Path, str]:
        """产物的文件：(盘上路径, 用户看到的文件名)。已删除 / 不存在 KeyError（只读，给「把产物交给网页上传框」这类按 id 取文件的入口）。"""
        a = self._live(artifact_id)
        return self.ws.path(a["path"]), self.file_info(a)["name"]

    TITLE_MAX = 80

    def set_title(self, artifact_id: str, title: str) -> str:
        """只改标题（T-414，DEC-110）：记 meta.renamed/title_source=user，之后文件名和下载名按标题给；文件本身不改名、内容不动。返回整理后的标题。"""
        t = re.sub(r"\s+", " ", str(title or "")).strip()
        if not t:
            raise ValueError("标题不能是空的")
        if len(t) > self.TITLE_MAX:
            raise ValueError(f"标题最多 {self.TITLE_MAX} 个字")
        a = self.db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted IN (0, 2)", (artifact_id,))
        if not a:
            raise KeyError("产物不存在或已删除")
        with self.db.write() as c:
            c.execute("UPDATE artifacts SET title=?, meta=? WHERE artifact_id=?",
                      (t, dumps({**self._meta(a), "renamed": True, "title_source": "user"}), artifact_id))
        return t

    def rename(self, artifact_id: str, title: str) -> dict:
        """产物菜单、预览页的「重命名」：改标题，发 artifacts.updated{change:"renamed"}，已挂出的文件卡换成新标题。"""
        from .builders import refresh_cards

        self._live(artifact_id)
        self.set_title(artifact_id, title)
        self.bus.emit(ARTIFACTS_UPDATED, {"artifact_id": artifact_id, "change": "renamed"})
        refresh_cards(self.app, artifact_id)
        a = self._live(artifact_id)
        return {"artifact_id": artifact_id, "title": self.shown_title(a), "file": self.file_info(a)}

    def pin(self, artifact_id: str, pinned: bool = True) -> dict:
        self._live(artifact_id)
        with self.db.write() as c:
            c.execute("UPDATE artifacts SET pinned=?, pinned_at=? WHERE artifact_id=?", (int(pinned), now() if pinned else None, artifact_id))
        self.bus.emit(ARTIFACTS_UPDATED, {"artifact_id": artifact_id, "change": "pinned"})
        return {"artifact_id": artifact_id, "pinned": pinned}

    @property
    def NO_PUBLIC_BASE(self) -> str:
        from ..base import locale

        if locale.effective(self.app) == "en":
            return "The Agent Computer has no public address yet. In Settings › Devices, turn on “Reach this computer when you're away”."
        return "Agent Computer 还没有对外地址，请在 设置 › 设备 里打开「在外面也能连回电脑」。"

    def _content_sha(self, a: dict) -> str | None:
        try:
            return file_sha256(self.ws.path(a["path"]))
        except (OSError, ValueError, TypeError):
            return None

    def _guest_view_owner(self, artifact_id: str, row: dict | None = None) -> tuple[str | None, Any]:
        """这个产物能不能走访客只读通道：只认登记了 owner hook 且 hook 认可归属的产物；普通 HTML 不行。"""
        a = row or self.db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=0", (artifact_id,))
        if not a:
            return None, None
        meta = self._meta(a)
        owner = meta.get("delivery_owner")
        hooks = delivery_owner_hooks(owner)
        if not hooks or not _hook(hooks, "can_guest_view", a, meta, default=False):
            return None, None
        return owner, hooks

    def guest_view_owner(self, artifact_id: str, row: dict | None = None) -> tuple[str | None, Any]:
        return self._guest_view_owner(artifact_id, row)

    def guest_view_for_mode(self, mode: Any) -> dict | None:
        """按访客协议 mode 找登记的 owner（返回 owner / hooks / token 正则 / 最大字节数）。"""
        if not isinstance(mode, str) or not mode:
            return None
        for owner, hooks in _DELIVERY_OWNERS.items():
            if _hook(hooks, "viewer_mode", default=None) != mode:
                continue
            return {"owner": owner, "hooks": hooks,
                    "token_re": getattr(hooks, "token_re", GUEST_TOKEN_RE),
                    "max_bytes": _hook(hooks, "max_bytes", default=GUEST_VIEW_MAX_BYTES)}
        return None

    def _share_version_mismatch(self, row: dict, current_sha: str | None, *, presentation_id: str | None,
                                expected_sha256: str | None, require_version_binding: bool = False) -> bool:
        """按 owner hook 核对版本绑定的分享；普通产物只做显式哈希核对。"""
        owner, hooks = self._guest_view_owner(row["artifact_id"], row)
        if not owner:
            if expected_sha256 is not None:
                expected = str(expected_sha256 or "").strip().lower()
                if not expected or not current_sha or expected != current_sha:
                    return True
            return False
        meta = self._meta(row)
        versioned = bool(_hook(hooks, "is_version_bound", meta, default=False))
        if require_version_binding and versioned and presentation_id is None and expected_sha256 is None:
            return True
        if presentation_id is not None:
            if not isinstance(presentation_id, str) or not presentation_id.strip():
                return True
            p = self.db.one("SELECT * FROM presentations WHERE presentation_id=?", (presentation_id,))
            if not p or p.get("kind") != "html_widget" or p.get("data") is None:
                return True
            try:
                data = json.loads(p.get("data") or "{}")
            except (TypeError, ValueError):
                return True
            if not isinstance(data, dict) or not _hook(hooks, "card_matches", data, row["artifact_id"], default=data.get("artifact_id") == row["artifact_id"]):
                return True
            stored = str(data.get("artifact_sha256") or "").strip().lower()
            if not stored or not current_sha or stored != current_sha:
                return True
        if expected_sha256 is not None:
            expected = str(expected_sha256 or "").strip().lower()
            if not expected or not current_sha or expected != current_sha:
                return True
        return False

    def share(self, artifact_id: str, link: bool = False, public: bool = False, *,
              presentation_id: str | None = None,  # default-ok: 可选旧卡版本核对标识，None=不指定卡片
              expected_sha256: str | None = None,
              require_version_binding: bool = False) -> dict:
        """应用内链接（不带访问令牌）：打开的人要能进 Familiar 才看得到。
        地址按 access.open_base 选（allow_lan 默认 False：局域网 / tailnet 地址只在同一张 Wi-Fi 里通，不进分享链接）；
        public=True（请求是从公网入口连进来的）且允许公网时改用公网 https 入口，离开家里网络也能打开。
        「只局域网」时不给公网入口，中继地址始终不给。
        link=True（端上「转发」、模型的 artifact.share）：另给只读分享链接 share_url = /v1/shared/<token>（能力地址，拿到就能看，unshare 撤销；同一产物重复分享给同一个 token）。
        share_url 给别人用，地址按 share_base（不含局域网，允许公网时先用公网入口）。没要 link 但已经分享过的，也带上 shared / share_url，菜单据此显示「已分享 · 停止分享」。
        没有对外地址（base 为空）时按 projects.py 的写法不拼：不给 url / path / share_url，不建分享 token（不置 shared），回 {ok: False, error: "no_public_base", message}。
        登记的访客查看 owner（meta.delivery_owner + hook）：这台机器没公网入口但中继活跃时，share_url 换成网页版查看地址
        （见 guest_view_url），token 照常建，端上「转发」拿到的就是这条。"""
        row = self._live(artifact_id)
        current_sha = self._content_sha(row)
        tok = self._live_token(artifact_id)
        if self._share_version_mismatch(row, current_sha, presentation_id=presentation_id,
                                        expected_sha256=expected_sha256,
                                        require_version_binding=require_version_binding):
            from ..base import locale as i18n

            owner, hooks = self._guest_view_owner(artifact_id, row)
            message = _hook(hooks, "share_conflict_message", i18n.effective(self.app), default="") if owner else ""
            return {"ok": False, "error": "stale", "code": "stale", "stale": True, "conflict": True,
                    "message": message, "artifact_id": artifact_id,
                    **({"presentation_id": presentation_id} if isinstance(presentation_id, str) and presentation_id else {}),
                    "shared": bool(tok), "available": False, "copyable": False, "visitor_url": None,
                    "app_url_available": False, "unavailable": "stale",
                    **({"expected_sha256": str(expected_sha256).strip().lower()} if expected_sha256 is not None else {}),
                    **({"artifact_sha256": current_sha} if current_sha else {})}
        base = self.app.access.open_base(prefer_public=public)
        owner, hooks = self._guest_view_owner(artifact_id, row)
        guest = bool(owner)
        if not base and not (guest and self._relay_view()):  # 空 base 拼出来的只是相对路径：谁拿去都打不开，别生成、别置 shared
            return {"ok": False, "error": "no_public_base", "message": self.NO_PUBLIC_BASE,
                    "artifact_id": artifact_id, "shared": bool(tok),
                    "available": False, "copyable": False, "visitor_url": None,
                    "app_url_available": False, "unavailable": "no_public_base"}
        out = {"ok": True, "shared": False}
        if base:  # 应用内链接（要从 Familiar 里打开）：只有真入口时才有，中继网页地址不是应用内链接
            path = f"/#/artifacts?a={artifact_id}"
            out.update(url=base + path, path=path)
        if link and not tok:
            import secrets

            tok = secrets.token_urlsafe(18)
            self.db.kv_set(SHARE_OF + artifact_id, tok)
            self.db.kv_set(SHARE_TOKEN + tok, artifact_id)
            self.db.kv_set(SHARED_AT + artifact_id, str(now()))
            days = float(getattr(self.app.cfg, "share_link_ttl_days", 0) or 0)  # Q23：新装默认 7 天过期；旧配置 0 = 不过期（旧行为）
            if days > 0:
                self.db.kv_set(SHARE_EXPIRES + artifact_id, str(now() + days * 86400))
            self.bus.emit(ARTIFACTS_UPDATED, {"artifact_id": artifact_id, "change": "shared"})
        view_field = "viewer_url"
        if tok:
            view = self.guest_view_url(artifact_id) if guest else None  # 访客网页地址：有公网入口就是普通分享链接，只有中继就是查看器页
            share = self.share_url(tok) if base else None
            view_field = _hook(hooks, "share_view_field", default="viewer_url") if guest else "viewer_url"
            if view:
                out[str(view_field)] = view
            if share:
                out.update(share_url=share, share_path=f"/v1/shared/{tok}", shared=True)
            elif view:  # 只有中继：这条网页地址本身就是给朋友的分享链接
                out.update(share_url=view, shared=True)
        visitor_url = out.get("share_url") or (out.get(str(view_field)) if tok and guest else None) or None
        available = bool(out.get("url") or visitor_url)
        out.update(ok=available, available=available, copyable=available,
                   visitor_url=visitor_url, app_url_available=bool(out.get("url")))
        if not available:
            out.update(error="no_public_base", message=self.NO_PUBLIC_BASE, unavailable="no_public_base")
        return out

    def is_shared(self, artifact_id: str) -> bool:
        """这个产物现在有没有分享链接（给工具的审批判断用，不用调用方去读 kv）。"""
        return self._live_token(artifact_id) is not None

    def _relay_view(self) -> tuple[str, str] | None:
        """访客网页地址的两个来源：(站点地址, 中继 origin)。没公网入口、中继活跃、站点地址与中继地址都认得出来时才有值。
        站点地址的唯一来源是 familiar.env 的 PAM_SITE_URL（默认值见配置表）；中继只认 cfg.relay_active。"""
        cfg = self.app.cfg
        if self.app.access.mode() == "lan" or not cfg.relay_active:  # 只局域网 / 有 https 公网入口时不提供 relay 访客页
            return None
        site = (familiar_env.get("PAM_SITE_URL", cfg.data_dir) or "").rstrip("/")
        relay = relay_origin(cfg.relay_url)
        return (site, relay) if site.startswith("https://") and relay else None

    def guest_view_url(self, artifact_id: str) -> str | None:
        """登记了访客查看 hook 的产物在浏览器里打开一次的地址（给朋友用，不装 Familiar 也能看）。
        有公网入口：普通只读分享链接 <公网入口>/v1/shared/<token>；
        没公网入口但中继活跃：<PAM_SITE_URL>/<viewer_page>#<provider fragment>
        （relay 只放 origin，查看器自己拼 wss://<relay host>/h/<host_id>/v1/noise；fragment 不进请求行和 referer）。
        产物不在了（deleted=1/2）、不是登记的访客产物、token 撤销或过期 → None。"""
        owner, hooks = self._guest_view_owner(artifact_id)
        if not owner:
            return None
        tok = self._live_token(artifact_id)
        if not tok:
            return None
        base = self.share_base()
        if base:
            return f"{base}/v1/shared/{tok}"
        relay_view = self._relay_view()
        if not relay_view:
            return None
        site, relay = relay_view
        page = _hook(hooks, "viewer_page", default=None)
        frag = _hook(hooks, "viewer_fragment", tok, default=None)
        if not page or not frag:
            return None
        return f"{site}{page}#{frag}"

    def _live_token(self, artifact_id: str) -> str | None:
        """这个产物现在还有效的分享 token；到期的当场撤销（发 unshared）并返回 None。
        「是否已分享」只看这一个函数：share / is_shared / shares / shared 都调它，不再各自读 kv。"""
        tok = self.db.kv_get(SHARE_OF + artifact_id)
        if not tok:
            return None
        exp = self.db.kv_get(SHARE_EXPIRES + artifact_id)
        if exp and float(exp) <= now():  # 到期：链接作废，要再分享得重新生成
            self._revoke(artifact_id)
            self.bus.emit(ARTIFACTS_UPDATED, {"artifact_id": artifact_id, "change": "unshared"})
            return None
        return tok

    def share_base(self) -> str:
        """只读分享链接的地址前缀：**不含局域网 / tailnet**（access.open_base 默认 allow_lan=False）。
        分享链接是发给别人的，http://192.168.x.x 只有同一张 Wi-Fi 里的人打得开；这里优先公网 https 入口。"""
        return self.app.access.open_base(prefer_public=True)

    def share_url(self, token: str | None) -> str | None:
        """只读分享链接的完整地址；这台电脑还没有对外地址（share_base 回空串）时给 None：不拼 /v1/shared/<tok> 这种裸路径。"""
        aid = self.db.kv_get(SHARE_TOKEN + token) if token else None
        # 撤销 / 过期 / 已删除的令牌不给地址：artifacts.get 直接拿 _share_tokens 里的令牌来问这里。
        if not aid or self._live_token(aid) != token:
            return None
        row = self.db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=0", (aid,))
        if not row:
            return None
        owner, _ = self._guest_view_owner(row["artifact_id"], row)
        if owner:
            if viewer := self.guest_view_url(row["artifact_id"]):
                return viewer
        base = self.share_base() if token else ""
        return f"{base}/v1/shared/{token}" if base else None

    def _share_tokens(self) -> dict[str, str]:
        """还在有效期内的分享：artifact_id -> token（过期的在这里当场撤掉，不再算作 shared）。"""
        n = len(SHARE_OF)
        out = {}
        for r in self.db.all("SELECT key, value FROM kv WHERE substr(key,1,?)=?", (n, SHARE_OF)):
            aid = r["key"][n:]
            if tok := self._live_token(aid):
                out[aid] = tok
        return out

    def _revoke(self, artifact_id: str) -> bool:
        tok = self.db.kv_get(SHARE_OF + artifact_id)
        if tok:
            self.db.kv_set(SHARE_TOKEN + tok, None)
            self.db.kv_set(SHARE_OF + artifact_id, None)
        self.db.kv_set(SHARED_AT + artifact_id, None)
        self.db.kv_set(SHARE_EXPIRES + artifact_id, None)
        return bool(tok)

    def unshare(self, artifact_id: str) -> dict:
        """撤销只读分享链接；回收站里的也能撤。没分享过也返回 shared=false；彻底删除了 / 不存在抛 KeyError。"""
        if not self.db.one("SELECT 1 AS x FROM artifacts WHERE artifact_id=? AND deleted IN (0, 2)", (artifact_id,)):
            raise KeyError("产物不存在或已删除")
        revoked = self._revoke(artifact_id)
        if revoked:
            self.bus.emit(ARTIFACTS_UPDATED, {"artifact_id": artifact_id, "change": "unshared"})
        return {"artifact_id": artifact_id, "shared": False, "revoked": revoked}

    def shares(self) -> list[dict]:
        """分享出去的只读链接（设置 › 数据控制）：还在的产物，最近分享的在前。每项 artifact_id、title、kind、type、share_url、shared_at（秒）。
        没有对外地址时（纯本机核）不给 share_url：不拼 /v1/shared/<tok> 这种裸路径，这行照样列着，用户还能「停止分享」。
        登记了访客查看的产物在中继活跃时给网页版查看地址。"""
        toks = {aid: tok for aid in self._share_tokens() if (tok := self._live_token(aid))}
        if not toks:
            return []
        out = []
        for a in self.db.all(f"SELECT * FROM artifacts WHERE deleted=0 AND artifact_id IN ({','.join('?' * len(toks))})", tuple(toks)):
            info = self.file_info(a)
            at = float(self.db.kv_get(SHARED_AT + a["artifact_id"]) or a["created_at"])
            url = self.share_url(toks[a["artifact_id"]])
            out.append({"artifact_id": a["artifact_id"], "title": self.shown_title(a), "kind": a["kind"],
                        "type": type_of(a["kind"], self.ws.path(a["path"]), info["mime"], info["mtime"]),
                        "shared": True, "available": bool(url), "copyable": bool(url), "visitor_url": url,
                        **({"share_url": url} if url else {"unavailable": "no_public_base"}),
                        "shared_at": at})
        return sorted(out, key=lambda d: d["shared_at"], reverse=True)

    def shared(self, token: str) -> dict | None:
        """分享 token -> 还在的产物行（回收站里、已删除的返回 None）；网关的 /v1/shared/<token> 用。"""
        aid = self.db.kv_get(SHARE_TOKEN + (token or "")) if token else None
        if not aid or self._live_token(aid) != token:
            return None
        return self.db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=0", (aid,))

    def shared_guest_html(self, token: str) -> bytes | None:
        """只访客通道返回一份有效的自包含 HTML：产物必须属于登记的访客 owner，正文交给 owner hook 处理。"""
        row = self.shared(token) if isinstance(token, str) else None
        if not row:
            return None
        owner, hooks = self._guest_view_owner(row["artifact_id"], row)
        if not owner:
            return None
        token_re = getattr(hooks, "token_re", GUEST_TOKEN_RE)
        if not token_re.fullmatch(token):
            return None
        max_bytes = _hook(hooks, "max_bytes", default=GUEST_VIEW_MAX_BYTES)
        path = self.ws.path(row["path"])
        try:
            if not path.is_file() or path.stat().st_size > max_bytes:
                return None
            body = path.read_bytes()
        except OSError:
            return None
        if not body or len(body) > max_bytes:
            return None
        # Sharing, expiry or deletion can change while the file is being read.
        latest = self.shared(token)
        if (not latest or latest["artifact_id"] != row["artifact_id"] or latest["path"] != row["path"]
                or self._guest_view_owner(latest["artifact_id"], latest)[0] != owner):
            return None
        shared = _hook(hooks, "guest_html", body, default=None)
        if not isinstance(shared, (bytes, bytearray)) or not shared or len(shared) > max_bytes:
            return None
        return bytes(shared)

    def export_bytes(self, row: dict, *, include_full_letter: bool | None = None) -> bytes:
        """普通产物读原文，年报默认只导出摘录。PDF 打印器只把本次导出的行传回来。"""
        raw = self.ws.path(row["path"]).read_bytes()
        if include_full_letter is None:
            include_full_letter = row.get("_include_full_letter")
        if include_full_letter is True:
            return raw
        owner, hooks = self._guest_view_owner(str(row.get("artifact_id") or ""), row)
        if not owner:
            return raw
        guest = _hook(hooks, "guest_html", raw, default=None)
        if not isinstance(guest, (bytes, bytearray)) or not guest:
            raise ValueError("导出失败：无法生成分享版本")
        return bytes(guest)

    async def export(self, artifact_id: str, to: str = "original", *, include_full_letter: bool = False) -> dict:
        """导出原格式、PDF 或 ZIP。年报仅在明确选择全文时保留整封信。"""
        from .builders import SITES_DIR, export_pdf, file_name, free_rel, site_token, site_zip

        a = self._live(artifact_id)
        src = self.ws.path(a["path"])
        if not src.is_file():
            raise ValueError("产物的文件不在了")
        ext, tok = src.suffix.lower(), site_token(a["path"])
        if to == "original":
            if include_full_letter is not True and self._guest_view_owner(artifact_id, a)[0]:
                payload = self.export_bytes(a, include_full_letter=False)
                rel = free_rel(self.app, "outputs", file_name(a["title"], ext.lstrip(".")))
                out = self.ws.path(rel)
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(payload)
                return {"path": rel, "format": ext.lstrip("."), "new": True, "kind": a["kind"]}
            return {"path": a["path"], "format": ext.lstrip(".") or "file", "new": False, "kind": None}
        if to == "pdf":
            if ext == ".pdf":
                return {"path": a["path"], "format": "pdf", "new": False, "kind": None}
            if tok or ext not in (".docx", ".pptx", ".xlsx", ".md", ".markdown", ".html", ".htm"):
                raise ValueError("这个产物不能导出 PDF（支持 docx、pptx、xlsx、markdown、html；网页导出用 zip）")
            rel = free_rel(self.app, "outputs", file_name(a["title"], "pdf"))
            out = self.ws.path(rel)
            try:
                pdf_row = {**a, "_include_full_letter": include_full_letter is True}
                await export_pdf(self.app, pdf_row, out, include_full_letter=include_full_letter is True)
            except BaseException:
                out.unlink(missing_ok=True)
                raise
            return {"path": rel, "format": "pdf", "new": True, "kind": "pdf"}
        if to == "zip":
            if ext == ".zip":
                return {"path": a["path"], "format": "zip", "new": False, "kind": None}
            def _pack_single_zip(name: str, payload: bytes) -> bytes:
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                    z.writestr(name, payload)
                return buf.getvalue()

            if tok:
                data = await asyncio.to_thread(site_zip, self.ws.path(f"{SITES_DIR}/{tok}"))
            else:
                payload = self.export_bytes(a, include_full_letter=include_full_letter)
                data = await asyncio.to_thread(_pack_single_zip, download_name(src.name), payload)
            rel = free_rel(self.app, "outputs", file_name(a["title"], "zip"))
            out = self.ws.path(rel)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)
            return {"path": rel, "format": "zip", "new": True, "kind": "zip"}
        raise ValueError("to 只能是 pdf / zip / original")

    def show(self, artifact_id: str) -> dict:
        """预览页用：已删除和不存在一样报 not_found（消息不带 id）；文本最多读 TEXT_LIMIT 字节，超出带 truncated；
        解码先 UTF-8，再 gb18030，都不行替换坏字节（解码错误不进界面）。"""
        a = self.db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=0", (artifact_id,))
        if not a:
            raise KeyError("产物不存在或已删除")
        a["binary"] = not is_text(a["path"])
        a["content"], a["truncated"] = ("", False) if a["binary"] else read_text_capped(self.ws.path(a["path"]), TEXT_LIMIT)
        return a

    def remove(self, artifact_id: str) -> None:
        self.bump(artifact_id)
        self._touch_lifecycle(artifact_id)
        with self.db.write() as c:
            c.execute("UPDATE artifacts SET deleted=1 WHERE artifact_id=?", (artifact_id,))
        self.db.kv_set(TRASHED_AT + artifact_id, None)
        self._revoke(artifact_id)
        self.bus.emit(ARTIFACTS_UPDATED, {"artifact_id": artifact_id, "change": "removed"})

    # ---------- 回收站（deleted=2；文件留在原处，移进时间记 kv，TRASH_DAYS 天后可清，清理另做） ----------
    # 进回收站就撤掉只读分享链接；恢复时也再撤一次（旧数据里进回收站时没撤的），恢复后旧链接不会复活，要分享再转发一次
    def trash(self, artifact_id: str) -> dict:
        a = self._live(artifact_id)
        t = now()
        with self.db.write() as c:
            c.execute("UPDATE artifacts SET deleted=2 WHERE artifact_id=?", (artifact_id,))
        self.bump(artifact_id)
        self._touch_lifecycle(artifact_id)
        self.db.kv_set(TRASHED_AT + artifact_id, str(t))
        self._revoke(artifact_id)
        self.bus.emit(ARTIFACTS_UPDATED, {"artifact_id": artifact_id, "change": "removed"})
        return {"artifact_id": artifact_id, "title": a["title"], "trashed_at": t, "purge_after": t + TRASH_DAYS * 86400}

    def trashed(self) -> list[dict]:
        """回收站里的产物（最近移进的在前）：artifact_id、title、kind、path、trashed_at、purge_after（之后可以彻底清掉）。"""
        out = []
        for a in self.db.all("SELECT * FROM artifacts WHERE deleted=2"):
            t = float(self.db.kv_get(TRASHED_AT + a["artifact_id"]) or a["created_at"])
            out.append({"artifact_id": a["artifact_id"], "title": a["title"], "kind": a["kind"], "path": a["path"],
                        "trashed_at": t, "purge_after": t + TRASH_DAYS * 86400})
        return sorted(out, key=lambda d: d["trashed_at"], reverse=True)

    def restore(self, artifact_id: str) -> dict:
        """从回收站恢复；不在回收站抛 KeyError，文件已经不在抛 ValueError。返回恢复后的产物行。"""
        a = self.db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=2", (artifact_id,))
        if not a:
            raise KeyError("回收站里没有这个产物")
        if not self.ws.path(a["path"]).is_file():
            raise ValueError("产物的文件已经不在了，没法恢复")
        with self.db.write() as c:
            c.execute("UPDATE artifacts SET deleted=0 WHERE artifact_id=?", (artifact_id,))
        self.bump(artifact_id)
        self._touch_lifecycle(artifact_id)
        self.db.kv_set(TRASHED_AT + artifact_id, None)
        self._revoke(artifact_id)
        self.bus.emit(ARTIFACTS_UPDATED, {"artifact_id": artifact_id, "change": "restored"})
        return {**a, "deleted": 0}

    def _can_purge_path(self, artifact: dict) -> bool:
        from .builders import SITES_DIR, site_token

        if token := site_token(artifact["path"]):
            prefix = f"{SITES_DIR}/{token}/"  # 网页清理会删整站，其他页面也必须保留
            return not self.db.one("SELECT 1 FROM artifacts WHERE substr(path,1,?)=? AND artifact_id!=? AND deleted IN (0, 2)",
                                   (len(prefix), prefix, artifact["artifact_id"]))
        return not self.db.one("SELECT 1 FROM artifacts WHERE path=? AND artifact_id!=? AND deleted IN (0, 2)",
                               (artifact["path"], artifact["artifact_id"]))

    def purge_expired(self) -> int:
        """彻底删除回收站里超过 TRASH_DAYS 天的产物，返回清掉的数量。"""
        from .builders import purge as do_purge
        cutoff = now() - TRASH_DAYS * 86400
        expired = [a for a in self.db.all("SELECT * FROM artifacts WHERE deleted=2")
                   if float(self.db.kv_get(TRASHED_AT + a["artifact_id"]) or a["created_at"]) <= cutoff]
        for a in expired:
            self.remove(a["artifact_id"])   # deleted=1，发 artifacts.updated{change:"removed"}
            if self._can_purge_path(a):
                try:
                    do_purge(self.app, a)   # 清理生成的文件（网页整站、outputs/ 等）
                except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RuntimeError,
                        UnicodeError, LookupError, ArithmeticError):  # 既有异常边界，吞错数量由 ratchet_swallow 限制
                    pass
        return len(expired)
