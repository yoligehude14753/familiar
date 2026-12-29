# 产物 / 附件 / 上传 / 导出 / 分享 / 托管网页的 HTTP 面：原文与下载（Range）、office 预览与缩略图、zip 成员、历史版本、分块上传、导出包、
# 可撤销的只读分享、create_web_static 的站点与页面存盘。用法：add_routes(router, app)（gateway.make_app 里调用）。
from __future__ import annotations

import asyncio
import hashlib
import logging
import mimetypes
import re
import threading
import zipfile
import zlib
from datetime import timezone
from email.utils import formatdate, parsedate_to_datetime
from pathlib import Path
from typing import TYPE_CHECKING

from aiohttp import hdrs, web

from ..base import disk
from ..base.bodyread import read_capped
from ..identity import trust
from ..identity.auth import AuthError
from ..jobs import bg
from .http_common import SANDBOX_HTML as _SANDBOX_HTML, Body, auth_error, byte_range, disposition, err, json_body, send_ranged
from .http_compress import INLINE_MAX, accepted_encodings

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.files_http")


def _zip_files(files: dict) -> bytes:
    """整站 zip 打包是纯 CPU / 内存工作：单列成同步函数交给线程，不在事件循环里做。"""
    import io

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for rel, data in sorted(files.items()):
            z.writestr(rel, data)
    return buf.getvalue()


def _office_preview_errors() -> tuple[type[BaseException], ...]:
    """office 预览解析（python-docx / python-pptx / openpyxl / lxml）与文件读取可能抛出的具体异常。
    解析库在第一次预览时才导入，这里也只在出错路径才导入它们的异常类。"""
    from docx.opc.exceptions import OpcError
    from openpyxl.utils.exceptions import InvalidFileException
    from pptx.exc import PythonPptxError

    return (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, ImportError,
            SyntaxError, zipfile.BadZipFile, OpcError, PythonPptxError, InvalidFileException)


def _thumbnail_errors() -> tuple[type[BaseException], ...]:
    """缩略图渲染失败（PDF / Chromium 缺失 / Playwright 报错）与 office 解析失败的具体异常。"""
    from playwright.async_api import Error as PlaywrightError

    return (*_office_preview_errors(), PlaywrightError)


# create_web_static 托管页面：不透明源（不带 allow-same-origin，读不到本站存的令牌）；web / Android 预览的 iframe sandbox 与此一致
SITE_TAG_SEG, SITE_VER_SEG = re.compile(r"~[A-Za-z0-9]{1,40}"), re.compile(r"@[1-9][0-9]{0,5}")  # 站点地址里的内容指纹段 / 版本段（gateway._site_serve）
SITE_CSP = "sandbox allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox allow-modals allow-downloads"
SHARE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex"}
UPLOAD_BUSY_RETRY_S = 2  # PUT 回 429 too_many_uploads 时的 Retry-After（秒）：写块很快，前面那块写完名额就回来
# 产物原文的缓存策略：**可存 + 每次协商**。`private` 只让端上自己存（中间代理不许存），`max-age=0` 立即过期
# （每次打开都得问一次源），`must-revalidate` 过期后不许拿同时失效的副本顶。产物随时可能是刚重渲染的那一版，
# 所以这里一次都不许「不问就用」；长缓存只给 web/dist 里带 hash 的构建产物（gateway_edge.static_cache_headers）。
ARTIFACT_CACHE = "private, max-age=0, must-revalidate"
# SVG 单独打开也禁脚本。隧道把字节直接交给 Service Worker，避免压缩流被当作图片正文。
SANDBOX_HTML = {**_SANDBOX_HTML, "image/svg+xml": {
    "Content-Security-Policy": _SANDBOX_HTML["image/svg+xml"]["Content-Security-Policy"] + "; script-src 'none'",
    "Cache-Control": ARTIFACT_CACHE + ", no-transform",
}}
CONTENT_ETAG_LEN = 32  # sha256 十六进制前 32 位（128 bit）：碰撞概率可忽略，头上还短
ETAG_CACHE_MAX = 256  # (路径 → 内容哈希) 最多记这么多条：产物很多时只留最近用过的
_ETAG_CHUNK = 1 << 18
_etag_cache: dict[str, tuple[int, int, str]] = {}


def _upload_gate(app: "App", who: dict, scope: str, what: str = "上传文件") -> web.Response | None:
    """上传闸（HTTP 面唯一一处）：按**上传目标归属**判（`identity.principal.require_upload`），这里只做 HTTP 转译。

      · `scope=session`（聊天附件，个人会话）：与 `chat.send` 同档，已认证、不是只读访客就放行；
      · `scope=project`（项目工作区 / 交付物）：仍然是 write 档，平面 B 只读成员 → `403 role_insufficient`。

    状态码只从 `entry/http_status.status_for` 取（同一个码在任何端点都是同一个 status），
    所以这里不写 `err(403, ...)` —— 那是「谁拍脑袋谁定状态」的老写法。
    """
    from ..group_core.errors import GroupError
    from ..identity.principal import principal_of_claims, require_upload
    from .http_status import error_response

    try:
        require_upload(principal_of_claims(app, who), scope=scope, what=what)
    except GroupError as e:
        return error_response(e.code, e.detail or e.message)
    return None


def _if_none_match(req: web.Request, etag: str) -> bool:
    """`If-None-Match` 是否命中（弱比较）：命中就回 304，省掉「文件没改还要重下一份」的那次传输。
    头写坏 / 没有这个头 → 不命中（宁可重发整份，也不能拿一个解析错的头去回 304）。"""
    inm = (req.headers.get("If-None-Match") or "").strip()
    if not inm:
        return False
    want = {t.strip().removeprefix("W/").strip().strip('"') for t in inm.split(",")}
    return "*" in want or etag.strip('"') in want


def _content_etag(p: Path, st, body: bytes | None = None) -> str:
    """强 ETag = 文件**内容** sha256 的前 32 位（带引号，RFC 9110 §8.8.3 的强校验值）。

    WHY 不用 `(mtime, size)` 拼：等长改写（标题改一个字、日期改一位、同大小的一版重渲染）会得到同一个弱指纹，
    端上就拿着旧副本「命中」了——产物恰恰全是这种改动。内容哈希没这个盲区。

    产物都很小（几十~几百 KB），算一次 hash 的钱可忽略；按 `(路径, mtime_ns, size)` 缓存结果，稳定文件的重复
    打开不再读盘。缓存键就用 stat 这两个量：文件一改，mtime 或 size 必变 → 重新算（宁可多算一次，不拿旧值）。
    `body` 给了就直接拿它算（调用方已经把整份正文读进内存时，不再读第二遍）。
    """
    key = str(p)
    cached = _etag_cache.get(key)
    if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]
    if body is None:
        h = hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(_ETAG_CHUNK), b""):
                h.update(chunk)
        digest = h.hexdigest()
    else:
        digest = hashlib.sha256(body).hexdigest()
    etag = f'"{digest[:CONTENT_ETAG_LEN]}"'
    if len(_etag_cache) >= ETAG_CACHE_MAX and key not in _etag_cache:
        _etag_cache.pop(next(iter(_etag_cache)))  # dict 有序：最早进来的那条先走
    _etag_cache[key] = (st.st_mtime_ns, st.st_size, etag)
    return etag


def _read_artifact(p: Path, st) -> tuple[bytes, str]:
    """在同一条工作线程读取正文并计算内容校验值，避免大文件哈希占用事件循环。"""
    body = p.read_bytes()
    return body, _content_etag(p, st, body)


def _modified_since_hit(value: str | None, mtime: float) -> bool:
    """`If-Modified-Since` 是否命中：文件 mtime **不晚于**这个时刻就算没改（秒级截断，与 `Last-Modified` 同精度）。
    头写不出来 / 解析不了 → 不命中（宁可重发整份正文）。"""
    if not value:
        return False
    try:
        since = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return False
    if since is None:
        return False
    if since.tzinfo is None:  # `-0000` 这类：按 UTC 算
        since = since.replace(tzinfo=timezone.utc)
    return int(mtime) <= int(since.timestamp())


def _not_modified(req: web.Request, etag: str, mtime: float) -> bool:
    """这次条件 GET 该不该回 304。

    · `If-None-Match` 在就只认它（RFC 9110 §13.1.3：有它就不看日期），命中按**弱比较**（§13.1.2）；
    · 没有 `If-None-Match` 才看 `If-Modified-Since`；
    · 带 `Range` 的请求一律不参与协商：RFC 9110 §14.2 里 Range 只跟 `If-Range` 搭，把 206 换成 304
      会让客户端拿不到那一段字节（WKWebView 播视频 / 续传全靠这条）。
    """
    if req.headers.get(hdrs.RANGE) is not None:
        return False
    if req.headers.get(hdrs.IF_NONE_MATCH) is not None:
        return _if_none_match(req, etag)
    return _modified_since_hit(req.headers.get(hdrs.IF_MODIFIED_SINCE), mtime)


class _ContentETagFileResponse(web.FileResponse):
    """`FileResponse` 自己在 `_prepare_open_file` 里把 ETag 改写成 `(mtime_ns, size)`（`self.etag = …`）；
    这里让那次改写变成空操作，头里只留按内容算出来的强校验值 —— 否则同一个文件从 `/raw`、`/file`（小文本
    路径）、`/file`（FileResponse 路径）会给出两个不同的 ETag，端上永远命中不了。
    其余行为（Range / If-Range / 206 / 416 / HEAD / 流式读盘 / 404）仍是 `FileResponse` 原样。"""

    etag = property(web.Response.etag.fget, lambda self, value: None,
                    doc="内容哈希强校验值：不许 aiohttp 按 (mtime, size) 覆盖。")


def _version_timestamp(expected_sha: str) -> int:
    """同一内容版本稳定不变的生成时间（不随临时快照创建时间/重复请求变化，供 Last-Modified/If-Range 日期续传）。"""
    return 946684800 + int(str(expected_sha)[:8] or "0", 16) % 315360000


class _SnapshotFileResponse(_ContentETagFileResponse):
    """临时快照文件响应：Range/If-Range/HEAD 仍由 FileResponse 处理，发送结束（含断连异常）后删除快照。"""

    def __init__(self, path, headers: dict, cleanup: str):
        super().__init__(path, headers=headers)
        self._cleanup_path = cleanup
        self._if_range_ok = {headers.get("ETag", ""), headers.get("Last-Modified", "")}
        self._if_range_ok.discard("")

    def _drop_snapshot(self) -> None:
        try:
            import os
            os.unlink(self._cleanup_path)
        except OSError:
            pass

    def __del__(self):
        # 响应构造成功但尚未 prepare 就被取消/丢弃时，由对象生命周期兜底释放临时快照。
        try:
            self._drop_snapshot()
        except (OSError, AttributeError, TypeError, ValueError, RuntimeError):
            pass

    async def prepare(self, request):
        original_headers = None
        try:
            if_range = request.headers.get("If-Range")
            if if_range and if_range.strip() not in self._if_range_ok:
                # 不匹配的旧 ETag/旧日期不能当有效续传：与普通路径一致忽略 Range，返回完整 200；并恢复请求头。
                original_headers = request._headers
                filtered = original_headers.copy()
                filtered.popall("Range", None)
                request._headers = filtered
            return await super().prepare(request)
        except BaseException:
            self._drop_snapshot()
            raise
        finally:
            if original_headers is not None:
                request._headers = original_headers

    async def write(self, data):
        try:
            return await super().write(data)
        finally:
            self._drop_snapshot()

    async def write_eof(self, data=b""):
        try:
            return await super().write_eof(data)
        finally:
            self._drop_snapshot()


def _snapshot_verified_artifact(path, expected_sha: str) -> str | None:
    """流式复制实际读取到的文件到临时快照并同步算 SHA-256；大文件不整份读入内存，返回快照路径或 None（版本不符）。"""
    import hashlib
    import os
    import tempfile
    tmp = ""
    src = None
    dst = None
    try:
        src = path.open("rb")
        fd, tmp = tempfile.mkstemp(prefix="pam-artifact-sha-", suffix=path.suffix)
        dst = os.fdopen(fd, "wb")
        digest = hashlib.sha256()
        while True:
            chunk = src.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            dst.write(chunk)
        dst.close(); dst = None
        src.close(); src = None
        if digest.hexdigest().lower() != expected_sha:
            os.unlink(tmp); tmp = ""
            return None
        ts = _version_timestamp(expected_sha)
        os.utime(tmp, (ts, ts))
        out, tmp = tmp, ""
        return out
    finally:
        for stream in (dst, src):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _unlink_snapshot(path: str | None) -> None:
    """删除临时快照：只当尽力清理，不存在 / 已删除不算错。"""
    if not path:
        return
    try:
        import os
        os.unlink(path)
    except OSError:
        pass


class _SnapshotOwnership:
    """一次复制线程产出的临时快照由谁负责删除。

    复制线程产出快照后 `publish()`：请求还活着就暂存，等成功路径 `claim()` 取走所有权
    （随后由 `_SnapshotFileResponse` 在发送结束 / 失败时删除）；请求已取消 / 超时 / OSError
    则先 `abandon()`，复制线程晚到完成时在 `publish()` 里就地删除——不再另起等待线程，
    因此不占复制线程的 data_controls 名额池，也不会出现 reaper 持票等复制线程拿票的互等。
    所有权切换在锁内一次完成，正在被响应使用的快照不会被晚到清理提前删掉。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._path: str | None = None
        self._abandoned = False
        self._claimed = False

    def publish(self, path: str | None) -> None:
        if not path:
            return
        with self._lock:
            if not self._abandoned and not self._claimed:
                self._path = path
                return
        _unlink_snapshot(path)

    def claim(self) -> str | None:
        with self._lock:
            if self._abandoned or self._claimed:
                return None
            self._claimed = True
            path, self._path = self._path, None
            return path

    def abandon(self) -> None:
        with self._lock:
            self._abandoned = True
            path, self._path = self._path, None
        _unlink_snapshot(path)


_SNAPSHOT_COPY_TASKS: set[asyncio.Task] = set()  # 请求取消后复制任务仍由 shield 保活：留住强引用直到它结束


def _snapshot_copy_done(task: asyncio.Task) -> None:
    _SNAPSHOT_COPY_TASKS.discard(task)
    if not task.cancelled():
        task.exception()  # 取走异常：取消 / 超时后的晚到失败不留下「没人取结果」告警


def _snapshot_job(path, expected_sha: str, ownership: _SnapshotOwnership):
    """线程任务包装：产出快照后按所有权寄存或就地删除（请求取消 / 超时 / 失败时由复制线程自己清理）。"""
    out = None
    try:
        out = _snapshot_verified_artifact(path, expected_sha)
        return out
    finally:
        ownership.publish(out)


class FilesHttp:
    """产物 / 文件 / 上传 / 导出 / 分享 / 站点的处理器。"""

    def __init__(self, app: "App"):
        self.app = app
        self.db, self.ws, self.cfg = app.db, app.ws, app.cfg  # 构造时各存一份（App 里各只赋值一次）；其余服务仍经 app 取
        self._thumb_locks: dict[str, asyncio.Lock] = {}  # 同一产物的缩略图只画一次

    async def h_artifact_raw(self, req: web.Request) -> web.StreamResponse:
        try:
            trust.bearer(req, self.app)
        except AuthError as e:
            return auth_error(e)
        a = self.db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=0", (req.match_info["id"],))
        if not a:
            return err(404, "not_found", "产物不存在")
        from ..works.builders import site_token

        if site_token(a["path"]):  # 网页产物：原文就是托管地址（不带访问令牌）
            raise web.HTTPFound(self.app.artifacts.file_info(a)["site_url"])
        try:
            p = self.ws.path(a["path"])
        except ValueError:
            return err(404, "not_found", "产物文件不存在")
        if not p.exists():
            return err(404, "not_found", "产物文件不存在")
        ctype = mimetypes.guess_type(p.name)[0] or "text/plain"
        if ctype.startswith("text/") or p.suffix in (".md", ".csv", ".json"):
            ctype = ("text/markdown" if p.suffix == ".md" else ctype) + "; charset=utf-8"
        try:
            st = p.stat()
            body, etag = await bg.current().thread(_read_artifact, p, st, kind="data_controls", name="artifact.read")
        except OSError:
            return err(404, "not_found", "产物文件不存在")
        # 产物原文每次都可能是刚改过的那一版：**可存 + 每次协商**（`private, max-age=0, must-revalidate`），
        # ETag 用内容哈希 —— 内容一变 ETag 必变，端上下一次打开就一定拿到新的一份；没变就 304，一个字节都不用下。
        headers = {"Content-Type": ctype, "ETag": etag, "Last-Modified": formatdate(st.st_mtime, usegmt=True),
                   "Cache-Control": ARTIFACT_CACHE, **SANDBOX_HTML.get(ctype.split(";")[0], {})}
        if _not_modified(req, etag, st.st_mtime):
            return web.Response(status=304, headers=headers)
        return web.Response(body=body, headers=headers)

    def _widget_html(self, pid: str, participant_sid: str | None) -> str | None:
        """只读这张卡保存的预览，产物文件可能已被后来的版本覆盖。"""
        from ..chat import chat_clear
        from .participant_http import ParticipantHttp

        with self.db.snapshot():
            try:
                card = self.app.presentations.get(pid)
            except KeyError:
                return None
            if card["kind"] != "html_widget":
                return None
            if participant_sid is not None:
                guests = ParticipantHttp(self.app)
                if card["session_id"] != participant_sid or not guests._live_session(participant_sid):
                    return None
                message = self.db.one(
                    "SELECT role,content,meta FROM messages WHERE message_id=? AND session_id=? AND created_at>?",
                    (card["message_id"], participant_sid, chat_clear.cut(self.db, participant_sid)),
                )
                if not message or not guests._visible_row(message):
                    return None
            html = card["data"].get("html")
            return html if isinstance(html, str) and html else None

    async def h_presentation_html(self, req: web.Request) -> web.Response:
        """设备沿用产物鉴权。访客只能用请求头里的单会话凭据。"""
        from .participant_http import ParticipantHttp

        sid = None
        try:
            trust.bearer(req, self.app)
        except AuthError as e:
            if not req.headers.get(hdrs.AUTHORIZATION, "").lower().startswith("bearer "):
                return auth_error(e)
            try:
                _, guest, denied = ParticipantHttp(self.app)._guest_row(req)
            except AuthError as guest_error:
                return auth_error(guest_error)
            if denied is not None:
                return auth_error(e)
            sid = guest["session_id"]
        html = await self.db.control_read(self._widget_html, req.match_info["presentation_id"], sid)
        if html is None:
            return err(404, "not_found", "网页卡不存在")
        headers = {
            **SANDBOX_HTML["text/html"], "Cache-Control": "private, max-age=31536000, immutable",
            "Vary": "Authorization, Accept-Encoding", "Referrer-Policy": "no-referrer",
            "Content-Type": "text/html; charset=utf-8", "Accept-Ranges": "bytes",
        }
        value = ",".join(req.headers.getall(hdrs.ACCEPT_ENCODING, []))
        encodings = accepted_encodings(value)
        # accepted_encodings 只保留正权重。明确拒绝的编码不能再被通配符或默认值选中。
        for part in value.split(","):
            encodings.setdefault(part.partition(";")[0].strip().lower(), 0.0)
        identity = encodings.get("identity", encodings.get("*", 1.0))
        gzip = encodings.get("gzip", encodings.get("*", 0.0))
        if not identity and not gzip:
            return web.Response(status=406, headers={"Vary": headers["Vary"]})

        # 原生壳按未压缩的 UTF-8 字节分段取。此端点没有 ETag 或 Last-Modified，无法匹配 If-Range。
        raw = html.encode()
        if identity and req.method == "GET" and hdrs.RANGE in req.headers and hdrs.IF_RANGE not in req.headers:
            segment = byte_range(req.headers[hdrs.RANGE], len(raw))
            if segment is False:
                return web.Response(status=416, headers={"Content-Range": f"bytes */{len(raw)}"})
            if segment:
                start, end = segment
                headers["Content-Range"] = f"bytes {start}-{end}/{len(raw)}"
                return web.Response(status=206, body=raw[start:end + 1], headers=headers)
        resp = web.Response(body=raw, headers=headers, zlib_executor_size=INLINE_MAX)
        # HEAD 与完整 GET 选同一种表示，由 aiohttp 计算编码后长度并省略 HEAD 正文。
        if gzip and gzip >= encodings.get("identity", 0.0):
            resp.enable_compression(force=web.ContentCoding.gzip)
        return resp

    async def h_artifact_file(self, req: web.Request) -> web.StreamResponse:
        """GET /v1/artifacts/{id}/file：产物文件原样下载。鉴权同 /raw（Bearer 或 ?access_token=）；Range/If-Range、HEAD 由 FileResponse 处理。
        默认 Content-Disposition: attachment（WKWebView / 浏览器直接存盘）；?inline=1 在线打开，HTML 带 CSP sandbox（不能碰本站存储里的令牌）。"""
        try:
            trust.bearer(req, self.app)
        except AuthError as e:
            return auth_error(e)
        a = self.db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=0", (req.match_info["id"],))
        if not a:
            return err(404, "not_found", "产物不存在")
        return await self._artifact_file(a, inline=req.query.get("inline") in ("1", "true"), req=req)

    async def _artifact_file(self, a: dict, inline: bool = False, req: web.Request | None = None) -> web.StreamResponse:
        """已确认可访问的产物：共用文件下载、Range 和 HTML sandbox 响应。"""
        from ..works.artifacts import download_name, is_text, mime_of

        try:
            p = self.ws.path(a["path"])
        except ValueError:
            return err(404, "not_found", "产物文件不存在")
        if not p.is_file():
            return err(404, "not_found", "产物文件不存在")
        expected_sha = str((req.query.get("sha256") if req is not None else "") or "").strip().lower()
        if expected_sha:
            if not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
                # 非法版本参数沿用旧契约返回 409 stale，不能进入派生时间戳/读取快照后 500。
                return err(409, "stale", "产物内容已经更新，请刷新后再打开或分享")
            import hashlib
            from ..works.artifacts import download_name, is_text, mime_of
            # 版本核对与返回字节必须来自同一份内存快照：先读字节再对哈希，随后只发这份 data，
            # 不给“核对完之后文件被换版”的窗口，也不再次打开路径读到新版。
            try:
                file_size = p.stat().st_size
            except OSError:
                return err(404, "not_found", "产物文件不存在")
            data: bytes | None = None
            snapshot_path: str | None = None
            info = self.app.artifacts.file_info(a)
            name = info.get("download_name") or download_name(p.name)
            ctype = mime_of(p.name)
            if is_text(p.name) or ctype.startswith("text/"):
                ctype += "; charset=utf-8"
            lm_ts = _version_timestamp(expected_sha)
            headers = {"Content-Type": ctype, "Content-Disposition": disposition(name, inline), "X-Content-Type-Options": "nosniff",
                       "Cache-Control": ARTIFACT_CACHE, "Accept-Ranges": "bytes", "ETag": f'"{expected_sha}"',
                       "Last-Modified": formatdate(lm_ts, usegmt=True)}
            headers.update(SANDBOX_HTML.get(ctype.split(";")[0], {}))
            if file_size <= 4 * 1024 * 1024:
                # 小文件走单次 read_bytes + 内存快照（同步点可测，Range 在本分支下面手写返回）。
                try:
                    data = await bg.current().thread(p.read_bytes, kind="data_controls", name="artifact.versioned_read")
                except OSError:
                    return err(404, "not_found", "产物文件不存在")
                if hashlib.sha256(data).hexdigest().lower() != expected_sha:
                    return err(409, "stale", "产物内容已经更新，请刷新后再打开或分享")
            else:
                # 大文件流式写临时快照 + 同流计算 SHA；随后只服务这份快照，避免整份读入内存和换版拼接。
                ownership = _SnapshotOwnership()
                copy_task = asyncio.ensure_future(bg.current().thread(_snapshot_job, p, expected_sha, ownership,
                                                                               kind="data_controls", name="artifact.versioned_copy"))
                _SNAPSHOT_COPY_TASKS.add(copy_task)
                copy_task.add_done_callback(_snapshot_copy_done)
                try:
                    produced = await asyncio.shield(copy_task)
                except asyncio.CancelledError:
                    # 请求取消（含复制线程超时被放弃/任务取消）：复制任务继续跑完，晚到时由复制线程按 abandon 标记清理快照。
                    ownership.abandon()
                    raise
                except TimeoutError:
                    # 后台复制等待超时不是“文件不存在”：线程仍会结束，晚到时由复制线程按 abandon 标记清理快照。
                    ownership.abandon()
                    return err(503, "timeout", "产物读取超时，请稍后重试")
                except OSError:
                    ownership.abandon()
                    return err(404, "not_found", "产物文件不存在")
                if produced is None:
                    ownership.abandon()
                    return err(409, "stale", "产物内容已经更新，请刷新后再打开或分享")
                snapshot_path = ownership.claim()
                if snapshot_path is None:
                    _unlink_snapshot(produced)
                    return err(409, "stale", "产物内容已经更新，请刷新后再打开或分享")
            if snapshot_path is not None:
                try:
                    return _SnapshotFileResponse(snapshot_path, headers=headers, cleanup=snapshot_path)
                except BaseException:
                    try:
                        import os
                        os.unlink(snapshot_path)
                    except OSError:
                        pass
                    raise
            assert data is not None
            body, status = data, 200
            range_header = req.headers.get("Range") if req is not None else None
            if_range = req.headers.get("If-Range") if req is not None else None
            if range_header and (not if_range or if_range.strip() in {headers["ETag"], headers["Last-Modified"]}):
                spec = range_header.strip()[6:].split(",", 1)[0].strip() if range_header.strip().startswith("bytes=") else ""
                try:
                    a, b = (x.strip() for x in spec.split("-", 1))
                    if a == "":
                        n = int(b); start, end = max(0, len(data) - n), len(data) - 1
                    else:
                        start = int(a); end = int(b) if b else len(data) - 1
                    if start < 0 or end < start or start >= len(data):
                        raise ValueError("unsatisfiable")
                    end = min(end, len(data) - 1)
                    body, status = data[start:end + 1], 206
                    headers["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
                except (ValueError, TypeError):
                    headers["Content-Range"] = f"bytes */{len(data)}"
                    return web.Response(status=416, headers=headers)
            if req is not None and req.method == "HEAD":
                headers["Content-Length"] = str(len(body))
                return web.Response(status=status, headers=headers)
            return web.Response(status=status, body=body, headers=headers)
        from ..works.builders import SITES_DIR, site_files, site_token, site_zip

        if tok := site_token(a["path"]):  # 网页产物：在线看跳到托管地址；下载给整站 zip（只有一个文件时给那个 html）
            if inline:
                raise web.HTTPFound(self.app.artifacts.file_info(a)["site_url"])
            root = self.ws.path(f"{SITES_DIR}/{tok}")
            info = self.app.artifacts.file_info(a)
            if len(site_files(root)) > 1:
                return web.Response(body=site_zip(root), headers={"Content-Type": "application/zip", "Content-Disposition": disposition(info["download_name"]),
                                                                  "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-cache"})
        name = download_name(p.name)
        if tok:  # 单文件网页：下载名和卡片上的 download_name（<标题>.html）一致，不是 index.html
            name = info["download_name"]
        elif (renamed := self.app.artifacts.file_info(a).get("download_name")):  # 用户改过标题：下载名跟着标题（T-414）
            name = renamed
        ctype = mime_of(p.name)
        if is_text(p.name) or ctype.startswith("text/"):
            ctype += "; charset=utf-8"
        headers = {"Content-Type": ctype, "Content-Disposition": disposition(name, inline), "X-Content-Type-Options": "nosniff",
                   "Cache-Control": ARTIFACT_CACHE}
        headers.update(SANDBOX_HTML.get(ctype.split(";")[0], {}))
        if req is not None:  # 小文本产物换「完整正文」的 Response，压缩交给 http_compress 中间件（FileResponse 它按设计跳过）
            cast = await self._text_cast(req, p, headers, ctype)
            if cast is not None:
                return cast
        # FileResponse 路径（二进制 / 大文件 / 没要压缩 / 带 Range）：它自己的 ETag 是 (mtime, size) 拼的，与 /raw、
        # 与上面小文本路径对同一个文件必须给出同一个值，所以 ETag 也按内容算；304 在这里先判（理由见 _not_modified）。
        try:
            st = p.stat()
        except OSError:  # stat 不出来就交给 FileResponse，让它照旧 404 / 500
            return web.FileResponse(p, headers=headers)
        etag = await bg.current().thread(_content_etag, p, st, kind="data_controls", name="artifact.etag")
        headers = {**headers, "ETag": etag, "Last-Modified": formatdate(st.st_mtime, usegmt=True)}
        if req is not None and _not_modified(req, etag, st.st_mtime):
            return web.Response(status=304, headers=headers)
        return _ContentETagFileResponse(p, headers=headers)

    async def _text_cast(self, req: web.Request, p: Path, headers: dict, ctype: str) -> web.Response | None:
        """小文本产物（html / md / json / txt / csv / svg / js）改成 `web.Response`：正文进内存，压缩由
        `entry.http_compress` 中间件照常做。返回 None = 不动，仍旧 `FileResponse` 原路径。

        WHY 在这里换 `Response`、而不是在中间件里给 `FileResponse` 开特例：中间件的正确性边界就是「正文已算好」，
        翻 `FileResponse` 的私有字段去读盘会把它变成「半个文件服务」（还得自己重算 Range / If-Range / 206 /
        Last-Modified），而这里头（Content-Type 带 charset、Content-Disposition、`private, max-age=0, must-revalidate`、CSP sandbox）
        本来就已经齐了，换成 `Response` 只是把「正文从哪来」改了一下。压缩策略仍只有中间件一份。

        Range 请求根本不进这里（`text_file_compressible` 先挡），所以换走的只是「整份 GET / HEAD」：
        这之后响应不再带 `Accept-Ranges`，网页正文用不上拖动，视频 / 大文件 / 需要拖动的场景仍在 `FileResponse` 上。
        """
        from .http_compress import add_vary, encode, negotiated, no_transform, text_file_compressible

        try:
            st = p.stat()
        except OSError:
            return None
        if not text_file_compressible(req, ctype, st.st_size):
            return None
        try:
            body, etag = await bg.current().thread(_read_artifact, p, st, kind="data_controls", name="artifact.read")
        except OSError:  # 读不出来：交回 FileResponse，让它照旧 404 / 500
            return None
        # ETag 用**内容**哈希（与 /raw、与 FileResponse 路径同一个值，见 _content_etag）；Last-Modified 保留给
        # 只会发 If-Modified-Since 的老端。
        headers = {**headers, "ETag": etag, "Last-Modified": formatdate(st.st_mtime, usegmt=True)}
        if _not_modified(req, etag, st.st_mtime):  # 二次打开：304 比「重新下一份压好的」省掉整条链路
            return web.Response(status=304, headers=headers)
        if req.method == "HEAD":
            # HEAD 不发正文，但头必须与 GET 一致：CL 给**压缩后**的长度、带上同一个 Content-Encoding。
            # 理由：端上（WKWebView）先 HEAD 再决定怎么下，CL 是它估进度 / 判「打开要多久」的唯一依据；
            # 若这里报原长、GET 却只下发 1/3 字节，进度条会一直卡在 2/3。中间件按约定跳过 HEAD，这份长度只能在此算出
            # （`encode` 与中间件同一个压缩器、同一个 level、`mtime=0`，所以字节与长度完全可复现）。
            if no_transform(headers):
                return web.Response(body=body, headers=headers)
            coding = negotiated(req)
            try:
                packed = await bg.current().thread(encode, body, coding, kind="data_controls", name="artifact.compress")
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, zlib.error):  # 压不出来：按原文发（与 GET 中间件压缩失败时一致）
                log.warning("artifact head precompress failed: %s", p.name, exc_info=True)
                return web.Response(body=body, headers=headers)
            if len(packed) >= len(body):  # 与 http_compress 一致：压完没变小就按原文发
                return web.Response(body=body, headers=headers)
            resp = web.Response(body=packed, headers={**headers, "Content-Encoding": coding})
            add_vary(resp, "Accept-Encoding")
            return resp
        return web.Response(body=body, headers=headers)

    def _source_row(self, req: web.Request):
        """/v1/artifacts/{id}/… 与 /v1/files/{id}/… 共用：鉴权、查产物或附件。返回 ({key, name}, path) 或错误响应。"""
        try:
            trust.bearer(req, self.app)
        except AuthError as e:
            return auth_error(e)
        fid = req.match_info["id"]
        if req.path.startswith("/v1/files/"):
            f = self.app.uploads.get(fid)
            row = {"key": fid, "name": f["name"], "path": f["path"]} if f else None
        else:
            a = self.db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=0", (fid,))
            row = {"key": a["artifact_id"], "name": a["path"].rsplit("/", 1)[-1], "path": a["path"]} if a else None
        if not row:
            return err(404, "not_found", "文件不存在")
        try:
            p = self.ws.path(row["path"])
        except ValueError:
            return err(404, "not_found", "文件不存在")
        if not p.is_file():
            return err(404, "not_found", "文件不存在")
        return row, p

    def _office_row(self, req: web.Request, exts: tuple[str, ...]):
        """preview / thumb 共用：_source_row + 看后缀。返回 ({artifact_id: 缓存键}, path) 或错误响应。"""
        r = self._source_row(req)
        if isinstance(r, web.StreamResponse):
            return r
        row, p = r
        if p.suffix.lower() not in exts:
            return err(404, "not_found", "这个文件没有预览")
        return {"artifact_id": row["key"]}, p

    async def h_member(self, req: web.Request) -> web.StreamResponse:
        """GET /v1/{artifacts|files}/{id}/member?path=：zip 里的单个成员，流式解出、不落盘；头部同 /file（?inline=1、CSP sandbox）。
        支持单段 Range（压缩包里的视频能拖动）。加密 403 encrypted、路径不安全 403 unsafe、解压后过大或压缩比异常 413 too_large、条目没有 404、不是 zip 400。"""
        from ..base.archive import BadArchive, MemberError, is_zip, open_member
        from ..works.artifacts import is_text, mime_of

        r = self._source_row(req)
        if isinstance(r, web.StreamResponse):
            return r
        row, p = r
        member = req.query.get("path", "")
        if not is_zip(row["name"]):
            return err(400, "bad_request", "只能打开 zip 压缩包")
        if not member:
            return err(400, "bad_request", "要给 path")
        try:
            z, info = await asyncio.to_thread(open_member, p, member)
        except BadArchive:
            return err(400, "bad_request", "这个压缩包打不开，可能已损坏")
        except MemberError as e:
            from .http_status import status_for

            status = status_for(e.code, default=403)
            return err(status, e.code, {"not_found": "压缩包里没有这个文件", "too_large": "这个文件太大", "encrypted": "这个文件有密码",
                                             "unsafe": "这个文件的路径不安全"}[e.code])
        name = member.rsplit("/", 1)[-1] or "file"
        ctype = mime_of(name)
        if is_text(name) or ctype.startswith("text/"):
            ctype += "; charset=utf-8"
        headers = {"Content-Type": ctype, "Content-Disposition": disposition(name, req.query.get("inline") in ("1", "true")),
                   "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-cache", **SANDBOX_HTML.get(ctype.split(";")[0], {})}

        def open_at(off: int):
            src = z.open(info)
            if off:
                src.seek(off)  # 压缩过的成员从头解到 off，不落盘
            return src

        try:
            return await send_ranged(req, headers, info.file_size, open_at)
        finally:
            z.close()

    async def h_artifact_preview(self, req: web.Request) -> web.StreamResponse:
        """GET /v1/artifacts/{id}/preview：docx / pptx / xlsx 转成一页静态 HTML（office_preview），图片内嵌 data:；CSP 不许脚本、不许出网。"""
        import asyncio

        from ..works.office_preview import PREVIEW_CSP, PREVIEW_EXT, preview_html

        r = self._office_row(req, PREVIEW_EXT)
        if isinstance(r, web.StreamResponse):
            return r
        _, p = r
        try:
            html = await asyncio.to_thread(preview_html, p)
        except _office_preview_errors():  # 文件坏了：端上退回文件块 + 下载
            log.warning("office preview failed: %s", p.name, exc_info=True)
            return err(422, "unreadable", "这个文件读不出来")
        return web.Response(body=html.encode(), headers={"Content-Type": "text/html; charset=utf-8", "Content-Security-Policy": PREVIEW_CSP,
                                                         "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-cache", "Referrer-Policy": "no-referrer"})

    async def h_artifact_version(self, req: web.Request) -> web.StreamResponse:
        """GET /v1/artifacts/{id}/versions/{n}/file|preview：第 n 版（artifacts.versions）的文件，从工作区 git 取。鉴权同 /file。
        file：头部同 /file（Content-Disposition、?inline=1、HTML 带 CSP sandbox；单个文件支持单段 Range，从 git 流式读），网页给那一版的整站 zip（单文件给 html），?inline=1 时 302 到 @n 预览；
        preview：docx / pptx / xlsx 那一版的静态 HTML，同 /preview。没有这一版 404 not_found。"""
        import tempfile

        from ..works.artifacts import download_name, is_text, mime_of
        from ..works.builders import BAD_NAME, site_key, version_files, versions
        from ..works.office_preview import PREVIEW_CSP, PREVIEW_EXT, preview_html

        try:
            trust.bearer(req, self.app)
        except AuthError as e:
            return auth_error(e)
        a = self.db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=0", (req.match_info["id"],))
        if not a:
            return err(404, "not_found", "产物不存在")
        vs = await asyncio.to_thread(versions, self.app, a)
        n = int(req.match_info["n"])
        if not 1 <= n <= len(vs):
            return err(404, "not_found", "没有这一版")
        v, inline = vs[n - 1], req.query.get("inline") in ("1", "true")
        site = v["src"].endswith("/")
        if not site and req.match_info["what"] == "file":
            size = await asyncio.to_thread(self.ws.size, v["commit"], v["src"])
            if size is None:
                return err(404, "not_found", "这一版的文件读不出来")
            name = Path(v["src"]).name
            ctype = mime_of(name)
            if is_text(name) or ctype.startswith("text/"):
                ctype += "; charset=utf-8"
            headers = {"Content-Type": ctype, "Content-Disposition": disposition(download_name(name), inline), "X-Content-Type-Options": "nosniff",
                       "Cache-Control": "private, no-cache", **SANDBOX_HTML.get(ctype.split(";")[0], {})}
            return await send_ranged(req, headers, size, lambda off: self.ws.open_blob(v["commit"], v["src"], off))
        files = await asyncio.to_thread(version_files, self.app, v)
        if not files:
            return err(404, "not_found", "这一版的文件读不出来")
        if req.match_info["what"] == "preview":
            name, data = next(iter(files.items()))
            if site or Path(name).suffix.lower() not in PREVIEW_EXT:
                return err(404, "not_found", "这个文件没有预览")
            with tempfile.TemporaryDirectory() as d:
                p = Path(d) / name
                p.write_bytes(data)
                try:
                    html = await asyncio.to_thread(preview_html, p)
                except _office_preview_errors():  # 同 /preview：端上退回文件块 + 下载
                    log.warning("office preview failed: %s@%d", name, n, exc_info=True)
                    return err(422, "unreadable", "这个文件读不出来")
            return web.Response(body=html.encode(), headers={"Content-Type": "text/html; charset=utf-8", "Content-Security-Policy": PREVIEW_CSP,
                                                             "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-cache", "Referrer-Policy": "no-referrer"})
        if site:
            if inline:
                entry = "/".join(a["path"].split("/")[2:])
                raise web.HTTPFound(f"/v1/sites/{site_key(self.app, a['path'].split('/')[1])}/@{n}/{entry}")
            base = BAD_NAME.sub(" ", a["title"]).strip()[:80] or "site"
            if len(files) > 1:
                body = await asyncio.to_thread(_zip_files, files)
                return web.Response(body=body, headers={"Content-Type": "application/zip", "Content-Disposition": disposition(f"{base}.zip"),
                                                        "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-cache"})
            files = {f"{base}{Path(a['path']).suffix}": next(iter(files.values()))}
        name, data = next(iter(files.items()))
        ctype = mime_of(name)
        if is_text(name) or ctype.startswith("text/"):
            ctype += "; charset=utf-8"
        headers = {"Content-Type": ctype, "Content-Disposition": disposition(download_name(name), inline), "X-Content-Type-Options": "nosniff",
                   "Cache-Control": "private, no-cache", **SANDBOX_HTML.get(ctype.split(";")[0], {})}
        return web.Response(body=data, headers=headers)

    async def h_artifact_thumb(self, req: web.Request) -> web.StreamResponse:
        """GET /v1/artifacts/{id}/thumb：缩略图 PNG，缓存在 <data_dir>/cache/thumbs/<artifact_id>.png，源文件改过就重画。"""
        from ..works.office_preview import PREVIEW_EXT, THUMB_EXT, placeholder_png, thumbnail

        r = self._office_row(req, tuple(dict.fromkeys(THUMB_EXT + PREVIEW_EXT)))  # xlsx 也走这里，画不出就给占位图
        if isinstance(r, web.StreamResponse):
            return r
        a, p = r
        headers = {"Content-Type": "image/png", "Cache-Control": "private, no-cache", "X-Content-Type-Options": "nosniff"}
        lock = self._thumb_locks.setdefault(a["artifact_id"], asyncio.Lock())  # 附件时键是 file_id（upl_…），缓存文件名不会和产物撞
        try:
            async with lock:
                out = await thumbnail(p, self.cfg.data_dir / "cache" / "thumbs" / f"{a['artifact_id']}.png")
        except _thumbnail_errors():  # Chromium 缺失 / 文件坏了：200 + 类型占位图（不落缓存，下次再试），网格卡不再退成色块报错
            log.warning("thumbnail failed: %s", p.name, exc_info=True)
            return web.Response(body=await asyncio.to_thread(placeholder_png, p.suffix), headers={**headers, "X-Thumb-Placeholder": "1"})
        return web.FileResponse(out, headers=headers)

    async def h_upload_begin(self, req: web.Request) -> web.Response:
        """POST /v1/uploads {name, size, session_id?, scope?, sha256?} → {upload_id, offset:0, chunk_size}；超过 4 GB 413。

        上传按**归属**判闸（`_upload_gate` / `identity.principal.require_upload`）：
          · `scope=session`（缺省；聊天附件，个人会话）→ 已认证、不是只读访客就放行，与 `chat.send` 同档；
          · `scope=project`（项目工作区 / 交付物）→ 要 write 档，平面 B 的只读成员 `403 role_insufficient`。
        带了 `session_id` 时以那个会话的归属为准（项目旁聊 = project）：声明与归属打架回 400 `bad_request`，
        不猜、也不悄悄按其中一个走 —— 否则「声明一档、实际落另一档」就是绕过闸位的那条路。
        """
        from ..ingest.uploads import TooLarge, scope_of_upload
        from ..identity.principal import upload_scope_of

        try:
            who = trust.bearer(req, self.app)
            b = await json_body(req)
            session_id = b.get("session_id") or None
            try:  # 归属：已知归属（会话上下文）> 声明 > 聊天附件
                declared = upload_scope_of(b.get("scope"))
                scope = scope_of_upload(self.app, session_id, declared)
            except ValueError as e:  # scope 写了别的词 / 与那个会话的归属不一致
                return err(400, "bad_request", str(e))
            denied = _upload_gate(self.app, who, scope, "上传文件")
            if denied is not None:
                return denied
            return web.json_response(self.app.uploads.begin(str(b.get("name") or ""), int(b.get("size") or 0), session_id,
                                                            str(b.get("sha256") or "") or None, scope))
        except AuthError as e:
            return auth_error(e)
        except disk.NoSpace as e:
            return err(507, "disk_full", str(e))
        except (TooLarge, ValueError, TypeError):
            return err(413, "too_large", "文件太大或大小不对")

    async def h_upload_status(self, req: web.Request) -> web.Response:
        try:
            trust.bearer(req, self.app)
            return web.json_response(self.app.uploads.status(req.match_info["id"]))
        except AuthError as e:
            return auth_error(e)
        except KeyError:
            return err(404, "not_found", "上传已过期或不存在，从头开始")

    async def h_upload_cancel(self, req: web.Request) -> web.Response:
        """DELETE /v1/uploads/{id} → {ok:true}：删会话和已收到的字节。不存在、过期或已传完（会话已删，文件已是附件）回 404。"""
        try:
            trust.bearer(req, self.app)
            await self.app.uploads.cancel(req.match_info["id"])
            return web.json_response({"ok": True})
        except AuthError as e:
            return auth_error(e)
        except KeyError:
            return err(404, "not_found", "上传已过期或不存在")

    async def h_upload_chunk(self, req: web.Request) -> web.Response:
        """PUT /v1/uploads/{id}?offset=N（可带 X-Chunk-Sha256）：offset 不等于已收到的字节数回 409 {offset}；
        内容校验没过回 422 {offset}（chunk_corrupt 重传这一块，checksum_mismatch 从 0 重传）；传满返回带 file 的结果，已传满的再 PUT 回同一个结果。

        闸位与 begin 同一个（`_upload_gate`），scope 取**这个会话 begin 时定下的归属**（不是请求里再传一个）：
        挡住「先按聊天附件建会话、后把自己升成只读成员再传」，也挡住「拿聊天附件的会话id 去传项目文件」。
        会话已经不在（过期 / 传完）时 `scope_of` 给兜底 session，404 仍由 append 判（已传满的会话照旧回同一个结果）。"""
        from ..ingest.uploads import Corrupt, Mismatch, TooLarge, TooMany
        from ..identity.principal import UPLOAD_SCOPE_SESSION

        try:
            who = trust.bearer(req, self.app)
            scope = self.app.uploads.scope_of(req.match_info["id"], UPLOAD_SCOPE_SESSION)
            denied = _upload_gate(self.app, who, scope, "上传文件")  # 建会话那一关判过；这一关挡住「先建会话、后改角色」
            if denied is not None:
                return denied
            return web.json_response(await self.app.uploads.append(req.match_info["id"], int(req.query.get("offset", "-1")), Body(req.content),
                                                                   req.headers.get("X-Chunk-Sha256") or None))
        except AuthError as e:
            return auth_error(e)
        except KeyError:
            return err(404, "not_found", "上传已过期或不存在，从头开始")
        except TooMany as e:  # 只是同时写块的太多：端上等 Retry-After 原地重试同一块，不换路、不算失败（S07-F1）
            busy = err(429, "too_many_uploads", f"同时最多传 {e.args[0]} 个文件，等前面的传完再传")
            busy.headers["Retry-After"] = str(UPLOAD_BUSY_RETRY_S)
            return busy
        except Mismatch as m:
            return web.json_response({"error": {"code": "offset_mismatch", "message": "从 offset 接着传"}, "offset": m.args[0]}, status=409)
        except Corrupt as c:
            return web.json_response({"error": {"code": c.args[0], "message": "内容校验没过，从 offset 重传"}, "offset": c.args[1]}, status=422)
        except (TooLarge, ValueError):
            return err(413, "too_large", "这一块太大或超出文件大小")

    async def h_file_get(self, req: web.Request) -> web.StreamResponse:
        """GET /v1/files/{id}：附件原样取回，头部规则同 /v1/artifacts/{id}/file。"""
        from ..works.artifacts import is_text, mime_of

        try:
            trust.bearer(req, self.app)
        except AuthError as e:
            return auth_error(e)
        f = self.app.uploads.get(req.match_info["id"])
        if not f:
            return err(404, "not_found", "附件不存在")
        try:
            p = self.ws.path(f["path"])
        except ValueError:
            return err(404, "not_found", "附件不存在")
        if not p.is_file():
            return err(404, "not_found", "附件不存在")
        ctype = mime_of(f["name"])
        if is_text(f["name"]) or ctype.startswith("text/"):
            ctype += "; charset=utf-8"
        headers = {"Content-Type": ctype, "Content-Disposition": disposition(f["name"], req.query.get("inline") in ("1", "true")),
                   "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-cache"}
        headers.update(SANDBOX_HTML.get(ctype.split(";")[0], {}))
        return web.FileResponse(p, headers=headers)

    async def h_export_get(self, req: web.Request) -> web.StreamResponse:
        """GET /v1/exports/{export_id}：导出包（只留最新一份 exp_）和自动备份 bak_ 下载，鉴权同 /v1/files。
        bak_ 给的是全面遮过密钥的副本（data.backups.download 先做好；直接来要的旧端这里现做）。"""
        from ..datalife.data_controls import NoSpace, backup_download, export_path, download_name

        try:
            who = trust.bearer(req, self.app)
        except AuthError as e:
            return auth_error(e)
        if not trust.allows(who, "owner_device"):  # 内部登录（VNC 查看器等）、混合模式对端不能下载导出包和备份（R3-37）
            from .http_status import error_response

            return error_response("forbidden", "这个登录不能下载数据")
        eid = req.match_info["id"]
        p = export_path(self.app, eid)
        if not p and eid.startswith("bak_"):
            try:
                await asyncio.to_thread(backup_download, self.app, eid)
            except KeyError:
                pass
            except NoSpace as e:
                return err(507, "disk_full", str(e))
            p = export_path(self.app, eid)
        if not p:
            return err(404, "not_found", "导出包不存在")
        headers = {"Content-Type": "application/zip", "Content-Disposition": disposition(download_name(self.app, int(p.stat().st_mtime * 1000))),
                   "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-cache"}
        return web.FileResponse(p, headers=headers)

    async def h_shared(self, req: web.Request) -> web.StreamResponse:
        """只读能力地址：每个文件请求都检查分享与删除状态；不跳到原站点地址、不注入或写入站点 storage。"""
        from ..works.builders import site_token

        token = req.match_info["token"]
        a = self.app.artifacts.shared(token)
        if not a:
            return web.Response(status=404, headers=SHARE_HEADERS)
        tok, tail = site_token(a["path"]), req.match_info.get("tail")
        owner, _hooks = self.app.artifacts.guest_view_owner(a["artifact_id"], a)
        if tok:
            if tail is None:
                return web.HTTPFound(f"{req.path}/", headers=SHARE_HEADERS)
            try:
                root = self._site_root(tok)
            except ValueError:
                return web.Response(status=404, headers=SHARE_HEADERS)
            resp = self._site_serve(req, a, tok, root, tail, f"/v1/shared/{req.match_info['token']}", redirect_headers=SHARE_HEADERS, shared=True)
        elif tail is not None:
            return web.Response(status=404, headers=SHARE_HEADERS)
        elif owner:
            body = await self._shared_guest_body(token)
            if not body:
                return web.Response(status=404, headers=SHARE_HEADERS)
            resp = (await self._shared_guest_download(req, a, body) if req.query.get("download")
                    else await self._shared_guest_preview(req, a, body))
            if resp is None:
                return web.Response(status=404, headers=SHARE_HEADERS)
        elif not req.query.get("download") and (resp := await self._shared_preview(a)) is not None:
            pass
        else:
            resp = await self._artifact_file(a, inline=not req.query.get("download"))
        resp.headers.update(SHARE_HEADERS)
        return resp

    async def _shared_guest_body(self, token: str) -> bytes | None:
        try:
            return await bg.current().thread(self.app.artifacts.shared_guest_html, token,
                                             kind="data_controls", name="artifact.read")
        except (OSError, ValueError, TypeError, KeyError):
            return None

    async def _shared_guest_preview(self, req: web.Request, a: dict, body: bytes) -> web.Response | None:
        """直连分享的访客页面加一个官网入口，报告本体和下载链接保持分离；正文统一来自 shared_guest_html。"""
        from html import escape
        from ..conf import familiar_env

        try:
            html = body.decode("utf-8")
        except UnicodeDecodeError:
            return None

        # 生成器只会写 zh/en。未知值按中文入口处理，不从用户原文猜语言。
        match = re.search(r"<html\b[^>]*\blang=[\"']([^\"']+)", html, re.IGNORECASE)
        lang = "en" if match and str(match.group(1)).lower().startswith("en") else "zh"
        site = (familiar_env.get("PAM_SITE_URL", self.cfg.data_dir) or "").rstrip("/")
        href = f"{site}/download?lang={lang}" if site else f"/download?lang={lang}"
        label = "Download Familiar" if lang == "en" else "下载 Familiar"
        previous, following = ("Previous page", "Next page") if lang == "en" else ("上一页", "下一页")
        cta = (
            "<aside aria-label=\"Familiar\" style=\"position:fixed;top:12px;left:50%;"
            "transform:translateX(-50%);z-index:2147483647;padding:8px 12px;"
            "border:1px solid #eedcc6;border-radius:999px;background:#fffaf2;"
            "box-shadow:0 4px 18px #0002;font:600 13px system-ui,sans-serif;\">"
            f"<a href=\"{escape(href, quote=True)}\" target=\"_blank\" rel=\"noopener noreferrer\" "
            "style=\"color:#9c480d;text-decoration:none;white-space:nowrap;\">"
            f"{label}</a></aside>"
            '<nav id="guest-pages" hidden>'
            f'<button type="button" id="guest-prev" aria-label="{previous}" title="{previous}">←</button>'
            '<span id="guest-count" aria-live="polite"></span>'
            f'<button type="button" id="guest-next" aria-label="{following}" title="{following}">→</button>'
            '</nav>'
        )
        body_match = re.search(r"<body\b[^>]*>", html, re.IGNORECASE)
        if body_match:
            html = html[:body_match.end()] + cta + html[body_match.end():]
        else:
            html = cta + html
        return web.Response(
            body=html.encode("utf-8"),
            headers={"Content-Type": "text/html; charset=utf-8", "X-Content-Type-Options": "nosniff",
                     **SANDBOX_HTML["text/html"]},
        )

    async def _shared_guest_download(self, req: web.Request, a: dict, body: bytes) -> web.Response:
        """访客查看产物的下载路径：和预览共用 shared_guest_html 的正文（已隐藏私密正文），保留 Range / ETag / 304。"""
        from ..works.artifacts import download_name

        info = self.app.artifacts.file_info(a)
        name = info.get("download_name") or download_name(a.get("path") or "file.html")
        etag = f'"{hashlib.sha256(body).hexdigest()[:CONTENT_ETAG_LEN]}"'
        headers = {"Content-Type": "text/html; charset=utf-8", "Content-Disposition": disposition(name, False),
                   "X-Content-Type-Options": "nosniff", "Cache-Control": ARTIFACT_CACHE,
                   "Accept-Ranges": "bytes", "ETag": etag}
        headers.update(SANDBOX_HTML.get("text/html", {}))
        try:
            st = self.ws.path(a["path"]).stat()
        except (OSError, ValueError):
            st = None
        if st is not None:
            headers["Last-Modified"] = formatdate(st.st_mtime, usegmt=True)
            if _not_modified(req, etag, st.st_mtime):
                return web.Response(status=304, headers=headers)
        data, status = body, 200
        range_header = req.headers.get(getattr(hdrs, "RANGE", "Range"))
        if range_header and range_header.strip().startswith("bytes="):
            spec = range_header.strip()[6:].split(",", 1)[0].strip()
            try:
                left, right = (part.strip() for part in spec.split("-", 1))
                if left == "":
                    n = int(right)
                    start, end = max(0, len(body) - n), len(body) - 1
                else:
                    start = int(left)
                    end = int(right) if right else len(body) - 1
                if start < 0 or end < start or start >= len(body):
                    raise ValueError("unsatisfiable")
                end = min(end, len(body) - 1)
                data, status = body[start:end + 1], 206
                headers["Content-Range"] = f"bytes {start}-{end}/{len(body)}"
            except (ValueError, TypeError):
                headers["Content-Range"] = f"bytes */{len(body)}"
                return web.Response(status=416, headers=headers)
        if req.method == "HEAD":
            headers["Content-Length"] = str(len(data))
            return web.Response(status=status, headers=headers)
        return web.Response(status=status, body=data, headers=headers)

    async def _shared_preview(self, a: dict) -> web.Response | None:
        """分享链接打开 docx / pptx / xlsx：手机浏览器多半不能直接看 office 文件，先给预览页（同 /preview），顶上一行「下载原文件」（?download=1）。
        读不出来返回 None，照常给原文件。"""
        from html import escape

        from ..works.artifacts import download_name
        from ..works.office_preview import PREVIEW_CSP, PREVIEW_EXT, preview_html

        try:
            p = self.ws.path(a["path"])
        except ValueError:
            return None
        if p.suffix.lower() not in PREVIEW_EXT or not p.is_file():
            return None
        try:
            html = await asyncio.to_thread(preview_html, p)
        except _office_preview_errors():
            log.warning("shared preview failed: %s", p.name, exc_info=True)
            return None
        bar = ("<div style='position:sticky;top:0;z-index:9;display:flex;gap:12px;align-items:center;justify-content:space-between;"
               "padding:10px 16px;background:#fffaf2;color:#49250f;border-bottom:1px solid #eedcc6;font-size:14px'>"
               f"<span style='overflow:hidden;text-overflow:ellipsis;white-space:nowrap'>{escape(download_name(p.name))}</span>"
               "<a href='?download=1' style='flex:none;color:#9c480d;text-decoration:none'>下载原文件</a></div>")
        html = re.sub(r"(?i)<body[^>]*>", lambda m: m.group(0) + bar, html, count=1)
        return web.Response(body=html.encode(), headers={"Content-Type": "text/html; charset=utf-8", "Content-Security-Policy": PREVIEW_CSP,
                                                         "X-Content-Type-Options": "nosniff"})

    async def h_site(self, req: web.Request) -> web.StreamResponse:
        """GET /v1/sites/<token>/<path>：create_web_static 的网页。地址里的 token（secrets.token_urlsafe(18)：18 字节 = 144 bit 随机，编码后 24 个字符）就是凭证，iframe / 外部浏览器都能直接开；
        产物删除后 404。全部响应带 CSP sandbox（脚本跑在不透明源里，读不到本站存储）、no-referrer（token 不经 Referer 外泄）、noindex。"""
        from ..works.builders import site_dir

        key, tail = req.match_info["token"], req.match_info.get("tail")
        tok = site_dir(self.app, key) or ""  # 换过地址的网页：地址里是新 key，目录名不变；旧地址 None
        if tail is None:
            if not self._site_row(tok):
                return self._site_gone()
            raise web.HTTPMovedPermanently(f"{req.path}/")
        a = self._site_row(tok)
        if not a:
            return self._site_gone()
        return self._site_serve(req, a, tok, self._site_root(tok), tail, f"/v1/sites/{key}", storage_url=f"/v1/sites/{key}/.storage")

    def _site_serve(self, req: web.Request, a: dict, tok: str, root: Path, tail: str, base: str, storage_url: str | None = None,
                    redirect_headers: dict | None = None, shared: bool = False) -> web.StreamResponse:
        """站点地址的第一段：~<指纹>/ = 现在的文件（指纹只用来让地址随内容变，CDN 和 WebView 不会拿旧的 js/css）；@<n>/ = 第 n 版（只读，页面数据不写回）；
        没有这一段的旧地址打开网页时 302 到带现在指纹的地址，其余文件照常给。"""
        from ..works.builders import site_tag

        seg, slash, rest = tail.partition("/")
        if SITE_TAG_SEG.fullmatch(seg) or SITE_VER_SEG.fullmatch(seg):
            if not slash:
                raise web.HTTPFound(f"{req.path}/", headers=redirect_headers)
            if seg.startswith("@"):
                if shared:  # 只读分享链接：只给现在这一版，不能翻旧版，也不带主人存在网页里的数据
                    return self._site_gone(missing=True)
                return self._site_version_file(req, a, tok, root, int(seg[1:]), rest)
            return self._site_file(a, root, rest, storage_url, req)
        p = self._site_target(a, root, tail)
        if p is not None and p.suffix.lower() in (".html", ".htm"):
            raise web.HTTPFound(f"{base}/~{site_tag(root)}/{tail}" + (f"?{req.query_string}" if req.query_string else ""),
                                headers=redirect_headers or {"Cache-Control": "no-cache", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex"})
        return self._site_file(a, root, tail, storage_url, req)

    @staticmethod
    def _site_target(a: dict, root: Path, tail: str) -> Path | None:
        try:
            p = (root / (tail or a["path"].split("/", 2)[2])).resolve()
            if p.is_dir():
                p = (p / "index.html").resolve()
            rel = p.relative_to(root)
        except (OSError, ValueError):
            return None
        return p if p.is_file() and not any(x.startswith(".") for x in rel.parts) else None

    def _site_cors(self, req: web.Request | None) -> dict:
        """托管网页的 CORS：只有带 Origin 的请求才回。不透明源（sandbox 页面 Origin: null）保持 `*`（不带凭证）；
        具名来源只反射 trust.origin_ok 认的合法来源（本机 / 局域网 / 配置入口 / 壳内包页），不反射任意外站，
        也不对带 Origin 的请求一律回 `*`（P0-4）。"""
        origin = (req.headers.get("Origin") or "").strip() if req is not None else ""
        if not origin:
            return {}
        if origin.lower() == "null":
            return {"Access-Control-Allow-Origin": "*", "Vary": "Origin"}
        if trust.origin_ok(self.app, trust.origin_of(req, self.app), req.path):
            return {"Access-Control-Allow-Origin": origin, "Vary": "Origin"}
        return {}

    @staticmethod
    def _site_headers(name: str, cors: dict | None = None) -> dict:
        from ..works.artifacts import is_text, mime_of

        ctype, suf = mime_of(name), Path(name).suffix
        if is_text(name) or ctype.startswith("text/") or suf in (".js", ".mjs", ".css", ".svg"):
            ctype = {".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css"}.get(suf, ctype) + "; charset=utf-8"
        return {"Content-Type": ctype, "X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache",
                "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex",
                **(cors or {}),
                "Content-Security-Policy": SITE_CSP}

    @staticmethod
    def _html_response(req: web.Request | None, body: bytes, headers: dict) -> web.Response:
        """注入过的 HTML：ETag 按响应内容算，If-None-Match 对得上回 304。"""
        etag = '"' + hashlib.sha1(body).hexdigest()[:20] + '"'
        headers = {**headers, "ETag": etag}
        if req is not None and etag in [x.strip() for x in req.headers.get("If-None-Match", "").split(",")]:
            return web.Response(status=304, headers={k: v for k, v in headers.items() if k != "Content-Type"})
        return web.Response(body=body, headers=headers)

    def _site_file(self, a: dict, root: Path, tail: str, storage_url: str | None = None, req: web.Request | None = None) -> web.StreamResponse:
        """站点内的单个公开文件；只有原站点入口才注入 localStorage 代存。"""
        from ..works.builders import inject_storage

        p = self._site_target(a, root, tail)
        if p is None:
            return self._site_gone(missing=True)
        headers = self._site_headers(p.name, self._site_cors(req))
        if storage_url and p.suffix.lower() in (".html", ".htm"):
            return self._html_response(req, inject_storage(p.read_bytes(), root, storage_url), headers)
        return web.FileResponse(p, headers=headers)

    def _site_version_file(self, req: web.Request, a: dict, tok: str, root: Path, n: int, tail: str) -> web.StreamResponse:
        """第 n 版里的文件（从工作区 git 取）；网页注入只读的页面数据（看得到现在存的，不写回）。"""
        import posixpath

        from ..works.builders import SITES_DIR, inject_storage, versions

        vs = versions(self.app, a)
        if not 1 <= n <= len(vs):
            return self._site_gone(missing=True)
        commit, base = vs[n - 1]["commit"], f"{SITES_DIR}/{tok}/"
        rel = posixpath.normpath(tail or a["path"].split("/", 2)[2])
        rel = "index.html" if rel == "." else rel
        if rel.startswith("/") or any(x.startswith(".") for x in rel.split("/")):  # 含 ..、隐藏文件
            return self._site_gone(missing=True)
        files = set(self.ws.tree(commit, base))
        path = base + rel
        if path not in files and f"{path}/index.html" in files:
            path = f"{path}/index.html"
        data = self.ws.show(commit, path) if path in files else None
        if data is None:
            return self._site_gone(missing=True)
        headers = self._site_headers(path, self._site_cors(req))
        if path.endswith((".html", ".htm")):
            return self._html_response(req, inject_storage(data, root, ""), headers)
        return web.Response(body=data, headers=headers)

    def _site_gone(self, missing: bool = False) -> web.Response:
        """托管网页打不开时给用户看的页（不是 JSON）：网页删了 / 这个页面不在网页里。文案跟 Core 的界面语言。"""
        from html import escape

        from ..base import locale as i18n

        zh = i18n.effective(self.app) == "zh"
        msg = ("这个页面不在网页里" if missing else "这个网页已删除") if zh else ("This page isn't part of the site" if missing else "This web page was deleted")
        sub = ("检查一下链接。" if missing else "网页已删除，可以请助理重新做一个。") if zh else \
            ("Check the link." if missing else "This page was deleted. You can ask your assistant to recreate it.")
        body = (f"<!doctype html><html lang='{'zh-CN' if zh else 'en'}'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
                f"<title>{escape(msg)}</title><body style='margin:0;font:15px/1.6 -apple-system,\"PingFang SC\",\"Segoe UI\",sans-serif;color:#49250f;background:#fffaf2'>"
                f"<main style='max-width:560px;margin:72px auto;padding:0 24px;text-align:left'><h1 style='font-size:20px;margin:0 0 8px'>{escape(msg)}</h1>"
                f"<p style='margin:0;color:#694a37'>{escape(sub)}</p></main></body></html>")
        return web.Response(status=404, body=body.encode(), headers={"Content-Type": "text/html; charset=utf-8", "Content-Security-Policy": SITE_CSP,
                                                                     "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex", "Cache-Control": "no-cache"})

    def _site_row(self, tok: str) -> dict | None:
        from ..works.builders import SITE_TOKEN, SITES_DIR

        if not SITE_TOKEN.match(tok):
            return None
        prefix = f"{SITES_DIR}/{tok}/"
        return self.db.one("SELECT * FROM artifacts WHERE kind IN ('web_static','web_app') AND deleted=0 AND substr(path,1,?)=? LIMIT 1", (len(prefix), prefix))

    def _site_root(self, tok: str):
        from ..works.builders import SITES_DIR

        return self.ws.path(f"{SITES_DIR}/{tok}")

    async def h_site_storage(self, req: web.Request) -> web.StreamResponse:
        """POST /v1/sites/<token>/.storage：托管页面的 localStorage 整份存盘（JSON 对象，≤2 MB）。和 GET 一样只凭 token；
        204 存上了；413 超过上限；400 不是 JSON 对象；507 磁盘满；500 别的写盘错误（页面里的提示按这些码写）。
        页面来自不透明源（Origin: null），body 是 text/plain（简单请求，不走预检）。"""
        from ..works.builders import SITE_STORE_MAX, site_dir, site_store_write

        cors = {"Cache-Control": "no-store", **self._site_cors(req)}
        tok = site_dir(self.app, req.match_info["token"]) or ""
        if not self._site_row(tok):
            return web.Response(status=404, headers=cors)
        if (req.content_length or 0) > SITE_STORE_MAX:
            return web.Response(status=413, headers=cors)
        raw = await read_capped(req.content, SITE_STORE_MAX)
        if len(raw) > SITE_STORE_MAX:
            return web.Response(status=413, headers=cors)
        try:
            ok = site_store_write(self._site_root(tok), raw)
        except OSError as e:  # 磁盘满（507）或别的写盘错误：页面据此提示没存上（T-415）
            log.warning("网页数据没存上：%s", e)
            return web.Response(status=507 if e.errno == 28 else 500, headers=cors)
        return web.Response(status=204 if ok else 400, headers=cors)


def add_routes(router, app: "App", *, group: bool = True) -> None:
    """挂这一面的全部入口。group=False = 这一份构建里没有 Group（PAM_GROUP=0，entry/gateway_edge.make_app 传进来）：
    **一条路由都不减**（变体契约：Group 的差别在处理器分支，不在路由表），只换 /v1/shared/ 的处理器 ——
    Group 的访客只读端点不可达，三条 pattern 直接挂 0.6.1 的产物分享处理器（h_shared），
    这样 0.6.1 的产物分享链接照常能开，也不把 share_sync 那一组代码拉进这个构建。
    /v1/artifacts/{id}/member、/v1/files/{id}/member 是 zip 里单个成员的流式下载（个人功能），照样挂。"""
    h = FilesHttp(app)
    router.add_get("/v1/artifacts/{id}/raw", h.h_artifact_raw)
    router.add_get("/v1/artifacts/{id}/file", h.h_artifact_file)  # 下载（Range、Content-Disposition）；?inline=1 在线看
    router.add_get("/v1/presentations/{presentation_id}/html", h.h_presentation_html)
    router.add_get("/v1/artifacts/{id}/preview", h.h_artifact_preview)  # docx/pptx/xlsx 转成的静态 HTML（应用内预览，不跑脚本）
    router.add_get("/v1/artifacts/{id}/thumb", h.h_artifact_thumb)  # pptx 首页 / docx 首屏 / pdf 首页 PNG 缩略图
    router.add_get(r"/v1/artifacts/{id}/versions/{n:[1-9][0-9]{0,5}}/{what:file|preview}", h.h_artifact_version)  # 历史版本的文件 / office 预览
    # 可撤销的只读分享（0.6.1 产物）与 Group 项目级只读链接共用 /v1/shared/ 前缀：分发只在 shared_router 一处，
    # 按 token 查一次 share_links 决定交给谁（与注册顺序解耦；不再有两条同 pattern 的 add_get 互相遮蔽）。
    if group:
        from .shared_router import register_shared_routes

        register_shared_routes(router, app, h.h_shared)
    else:  # 无 Group 版：三条 pattern 一模一样，处理器只留 0.6.1 的产物分享（Group 分支不可达、路由表不变）
        from .shared_router import SHARED_PATHS

        for path in SHARED_PATHS:
            router.add_get(path, h.h_shared)
    router.add_post("/v1/uploads", h.h_upload_begin)  # 上传一律走续传会话：开始（POST /v1/files 整传已删）
    router.add_get("/v1/uploads/{id}", h.h_upload_status)  # 已收到多少字节
    router.add_put("/v1/uploads/{id}", h.h_upload_chunk)  # 一块：?offset=<已收到字节数>，body 原样
    router.add_delete("/v1/uploads/{id}", h.h_upload_cancel)  # 上传中移除：删半截，不等 24 小时清理
    router.add_get("/v1/files/{id}", h.h_file_get)  # 附件取回（Range、Content-Disposition）；?inline=1 在线看
    router.add_get("/v1/files/{id}/preview", h.h_artifact_preview)  # 附件的 office 预览 / 缩略图（同产物版，MF-10）
    router.add_get("/v1/files/{id}/thumb", h.h_artifact_thumb)
    router.add_get("/v1/files/{id}/member", h.h_member)  # zip 附件的单个成员（MF-04）
    router.add_get("/v1/artifacts/{id}/member", h.h_member)  # zip 产物的单个成员：?path=<条目路径>，流式解出，不支持 Range
    router.add_get("/v1/exports/{id}", h.h_export_get)  # 数据控制「下载你的数据」：data.export 生成的 zip（Range、Content-Disposition）
    router.add_post("/v1/sites/{token}/.storage", h.h_site_storage)  # 托管页面的 localStorage 存盘（builders.STORAGE_SHIM）
    router.add_get("/v1/sites/{token}", h.h_site)  # create_web_static 托管的静态网页（能力地址，不带访问令牌）
    router.add_get("/v1/sites/{token}/{tail:.*}", h.h_site)
