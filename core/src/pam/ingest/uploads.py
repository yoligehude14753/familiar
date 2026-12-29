# 用户附件（chat-composer §3）：分块续传（POST /v1/uploads）落盘到工作区 uploads/<日期>/<file_id>-<名字>，登记 uploads 表；
# chat.stream 的 items[{type:"file", file_id}] 在这里解析成消息 meta.attachments；给模型的说明行与图片块也在这里拼。
# 上传一律走续传会话（整传 POST /v1/files 已删）：begin → 按 offset 一块块 PUT（可从 status 查到的 offset 接着传）→ 传满自动登记，结果里的 file 是附件一项。半截存 <data_dir>/upload-sessions/，24 小时不动就删。
# 用法：app.uploads.resolve(ids, session_id, principal) / describe(att, lang) / image_block(att)；begin / append / status
# 归属（`scope`）：每个上传会话在 begin 时定下**这次上传是给谁用的** —— `session`（聊天附件，个人会话）
#   或 `project`（项目工作区 / 交付物）。它决定 `POST /v1/uploads` 走哪一档闸（`identity.principal.require_upload`），
#   也决定这条附件能不能挂到某个会话上（`resolve` 按目标会话的归属重判，不信声明）。
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import logging
import re
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from ..works.artifacts import mime_of
from ..store.db import new_id, now
from ..base.disk import human_size
from ..base.imgmeta import image_size
from ..base.rpc_base import Route
from ..conf import switches
from ..mem import privacy_scope
from . import recognition

if TYPE_CHECKING:
    from ..app import App
    from ..store.workspace import Workspace
    from ..conf.config import Config
    from ..store.db import DB

log = logging.getLogger("pam.uploads")
UPLOAD_DIR = "uploads"
# 只索引含上传编号前缀的消息。LIKE 不分大小写，且下划线是通配符，必要前缀只能取到 upl。
_UPLOAD_REF_POS = """instr(lower(meta), '"upl')"""
MAX_PER_MESSAGE = 10  # 每条消息最多附件数（自定，§3.9）
IMAGE_MIME = {"image/png", "image/jpeg", "image/webp", "image/gif"}
MAX_IMAGE_TO_MODEL = 32 * 1024 * 1024  # 原图超过就不读（不解码），只给说明行；没超过的送前在 scaled_image 里缩
CHUNK = 1 << 16
_BAD = re.compile(r"[/\\\x00-\x1f\x7f]+")


MAX_RESUMABLE_BYTES = 4 * 1024 * 1024 * 1024  # 分块续传单个文件上限（自定）
MAX_CHUNK = 16 * 1024 * 1024  # 单块上限：远低于 Cloudflare 免费版每请求 100 MB
SESSION_TTL_S = 24 * 3600


def scope_for_session(app: "App", session_id: str | None) -> str:
    """某个会话的**上传归属**（全仓唯一的推导处）：项目旁聊 → `project`，其余 → `session`。

    会话还不存在（项目旁聊的第一条消息：会话是那条消息建出来的）→ `session`，由调用方按**声明的**归属走；
    真正挂到项目上的那一步（`resolve`）会按目标会话的归属重判一次，不信任这里的兜底。
    """
    from ..identity.principal import UPLOAD_SCOPE_SESSION, upload_scope_of_context

    if not session_id:
        return UPLOAD_SCOPE_SESSION
    try:
        ctx = app.session_store.session(str(session_id)).get("context")
    except KeyError:  # 会话不存在：没有归属可判，按聊天附件兜底（挂到项目时还会按目标重判）
        return UPLOAD_SCOPE_SESSION
    return upload_scope_of_context(ctx)


def scope_of_upload(app: "App", session_id: str | None, declared: str | None) -> str:
    """这次上传的归属 = **已知的归属**（会话上下文）优先，其次**声明的**归属，最后按聊天附件兜底。

    声明与已知归属打架 → `ValueError`（HTTP 面回 400 `bad_request`）：不猜、也不悄悄按其中一个走，
    否则「声明一个档、实际落到另一个档」就成了绕过闸位的那条路。
    """
    from ..identity.principal import UPLOAD_SCOPE_SESSION

    known = scope_for_session(app, session_id) if session_id else None
    if known and declared and known != declared:
        raise ValueError(f"这次上传的会话属于{'项目' if known == 'project' else '个人聊天'}，scope 要写 {known}")
    return known or declared or UPLOAD_SCOPE_SESSION


class TooLarge(Exception):
    pass


class TooMany(Exception):
    """同时在传的会话数到上限（配置项 PAM_UPLOAD_SESSIONS_MAX）：args = (上限,)。"""


class Mismatch(Exception):
    """块的 offset 和已收到的字节数对不上（客户端按 status 的 offset 重来）。"""


class Corrupt(Exception):
    """内容校验没过：args = (code, offset)。chunk_corrupt 这一块作废、从 offset 重传；checksum_mismatch 整个文件作废、从 0 重传。"""


def _require_attach(principal, scope: str) -> None:
    """把附件挂到某个归属上时的闸：`identity.principal.require_upload` 的同码转译。

    RPC（`chat.stream`）里裸抛 `GroupError` 会被当成内部错误；这里按 `team.rpc.fail` 的口径换成 `RpcError`：
    码逐字保留（`role_insufficient` / `fence_denied` / `readonly_admin_violation`），文案用判定处写的那一句
    （与 `identity.trust.require_workspace_write` 同一写法）。
    """
    from ..base.rpc_base import RpcError
    from ..group_core.errors import GroupError
    from ..identity.principal import require_upload

    try:
        require_upload(principal, scope=scope, what="把附件挂到这里")
    except GroupError as e:
        raise RpcError(e.code or "role_insufficient", e.detail or e.message) from None


def check_count(n: int) -> None:
    """一条消息最多几个附件（块2，C2-03）：唯一的上限口——端上入口、镜像、后台 submit 都走它，超了抛 bad_request。
    以前只在 resolve 里抛 ValueError，绕过 resolve 的路径（镜像 / 后台提交）没有上限。"""
    from ..base.rpc_base import RpcError

    if n > MAX_PER_MESSAGE:
        raise RpcError("bad_request", f"一条消息最多 {MAX_PER_MESSAGE} 个附件")


def clean_name(name: str) -> str:
    """去掉路径分隔符和控制字符，保留中文；空名给 file。"""
    s = _BAD.sub("_", (name or "").strip()).strip(" .")
    return s[-120:] or "file"


def kind_of(mime: str) -> str:
    return "image" if mime in IMAGE_MIME else "file"


def type_label(name: str, mime: str) -> str:
    ext = Path(name).suffix.lstrip(".").upper()
    return ext or (mime.split("/")[-1].upper() if mime else "FILE")


_INFO: dict[tuple[str, int], dict] = {}  # (路径, mtime) -> 页数等，只在内存里记（history 每次回放不重读文件）


def public(att: dict, ws=None) -> dict:
    """端上看到的字段：不带工作区路径。给了 ws 时：图片带 width/height（读文件头，不存库；读不出不带，media-images M3）；
    另补 ext、type、mtime，office/pdf 的 pages/page_unit、preview_url、thumb_url，zip 的 files（media-file-packages MF-10）。"""
    fid, name = att["file_id"], att["name"]
    d = {"file_id": fid, "name": name, "mime": att["mime"], "size": att["size"], "kind": att.get("kind") or kind_of(att["mime"]),
         "url": f"/v1/files/{fid}", "ext": Path(name).suffix.lower().lstrip(".")}
    if ws is None or not att.get("path"):
        return d
    from ..works.artifacts import inspect, type_of
    from ..works.office_preview import PREVIEW_EXT, THUMB_EXT

    try:
        p = ws.path(att["path"])
        st = p.stat()
    except (OSError, ValueError):
        return {**d, "type": type_of("", Path(name), att["mime"])}
    if d["kind"] == "image" and (sz := image_size(p)):
        d |= {"width": sz[0], "height": sz[1]}
    mtime = int(st.st_mtime * 1000)
    d.update(mtime=mtime, type=type_of("", p, att["mime"], mtime))
    ext = p.suffix.lower()
    if st.st_size and (ext in PREVIEW_EXT or ext in THUMB_EXT or ext == ".zip"):
        key = (str(p), mtime)
        if key not in _INFO:
            info = {k: v for k, v in inspect(p).items() if k in ("pages", "page_unit")}
            if ext == ".zip":
                from ..base.archive import count

                if (n := count(p)) is not None:
                    info["files"] = n
            _INFO[key] = info
        d.update(_INFO[key])
        if ext in PREVIEW_EXT:
            d["preview_url"] = f"/v1/files/{fid}/preview"
        if ext in THUMB_EXT:
            d["thumb_url"] = f"/v1/files/{fid}/thumb"
    return d


def describe(att: dict, lang: str, *, uploads: "Uploads | None" = None) -> str:
    """给模型的一行附件说明（只进模型输入，不改库里的 content）。给了 uploads 时附上这个附件的识别结果（recognition.note：正在识别 / 转写 / 图上的字与描述）。"""
    name = str(att.get("name") or att.get("file_id") or "")
    mime = str(att.get("mime") or "application/octet-stream")
    sz = human_size(int(att.get("size") or 0))
    t = type_label(name, mime)
    rel_path = str(att.get("path") or "")
    if lang == "en":
        base = f"[Attachment] {name} ({t}, {sz}) path {rel_path}" if rel_path else f"[Attachment] {name} ({t}, {sz})"
    else:
        base = f"[附件] {name}（{t}，{sz}）路径 {rel_path}" if rel_path else f"[附件] {name}（{t}，{sz}）"
    if uploads is None:
        return base
    scope = privacy_scope.load(uploads.app)
    fid = att.get("file_id")
    row = uploads.get(fid) if fid else None
    created = (row or {}).get("created_at") or att.get("created_at")
    effective_path = (row.get("path") if row else None) or rel_path
    if effective_path:
        full_path = uploads.ws.path(effective_path)
        if scope.path_blocked(full_path):
            return ""
    base = scope.scrub(base, at=created)
    result = recognition.result_for(uploads.app, recognition.UPLOAD, fid, scope=scope) if fid else None
    seen = recognition.note(result, lang)
    return "\n".join(x for x in (base, seen) if x)


IMAGE_FAILED = {"zh": "（图片没能给你看，只有路径）", "en": "(The image couldn't be shown to you; only the path is available)"}


class Uploads:
    def __init__(self, app: "App", db: "DB", cfg: "Config", ws: "Workspace"):
        self.app = app
        self.db = db
        self.cfg = cfg
        self.ws = ws
        db.ensure(f"CREATE INDEX IF NOT EXISTS ix_messages_upload_ref ON messages({_UPLOAD_REF_POS}) WHERE {_UPLOAD_REF_POS} > 0")
        self._locks: dict[str, asyncio.Lock] = {}  # 同一分块会话的写入排成一条：同一 offset 两块同时到只收先到的
        self._appending: set[str] = set()  # 仅实际执行 append 的请求占并发
        self._digest: dict[str, tuple[int, object]] = {}  # upload_id -> (已算到的字节数, sha256)；重启后按 .part 补算

    # ---------- 分块续传 ----------
    def _sess_dir(self) -> Path:
        d = self.cfg.data_dir / "upload-sessions"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _sweep(self) -> None:
        """按「会话」清理：同一个 upload_id 的 .json / .part / .done 一起看，最近一次动过的时间超过 24 小时才删。
        （原来逐文件按各自的 mtime 删：.json 只在 begin 时写一次，传到第 24 小时就被删掉，.part 还在收字节，下一块直接 404 要从头传。）"""
        import time
        last: dict[str, float] = {}
        for f in self._sess_dir().glob("*"):
            try:
                last[f.stem] = max(last.get(f.stem, 0.0), f.stat().st_mtime)
            except OSError:  # 别的请求刚好删掉了它
                continue
        for stem, t in last.items():
            if time.time() - t > SESSION_TTL_S and not (self._locks.get(stem) and self._locks[stem].locked()):
                for ext in ("json", "part", "done"):
                    (self._sess_dir() / f"{stem}.{ext}").unlink(missing_ok=True)
                self._digest.pop(stem, None)
                self._locks.pop(stem, None)

    def begin(self, name: str, size: int, session_id: str | None = None, sha256: str | None = None,
              scope: str | None = None) -> dict:  # default-ok: scope=None = 没声明归属，按会话归属推导、再按聊天附件兜底
        """sha256（可选，整个文件的十六进制摘要）：传满时比对，对不上整个作废、回 checksum_mismatch。
        scope（可选，`session` / `project`）：这次上传的**归属**，见 `scope_of_upload`（已知归属优先，缺省按 session）。"""
        import json
        if not 0 <= size <= MAX_RESUMABLE_BYTES:  # 0 字节也走会话：begin 后 PUT 一个空块就传满
            raise TooLarge(name)
        want = (sha256 or "").strip().lower() or None
        if want and not re.fullmatch(r"[0-9a-f]{64}", want):
            raise ValueError("sha256")
        from ..base import disk

        target = scope_of_upload(self.app, session_id, scope)  # 归属先定下来：闸位由它决定，也写进会话给 append 复判
        self._sweep()
        _, reserved = self._active()
        disk.need(self.app, size + reserved, "upload")  # 已开会话还没写的部分先扣掉，N 个大文件不能一起把盘写满
        uid = f"ups_{new_id('x')[2:]}"
        d = self._sess_dir()
        (d / f"{uid}.json").write_text(json.dumps({"name": clean_name(name), "size": int(size), "session_id": session_id,
                                                   "sha256": want, "scope": target}), encoding="utf-8")
        (d / f"{uid}.part").write_bytes(b"")
        return {"upload_id": uid, "offset": 0, "chunk_size": 8 * 1024 * 1024}

    def max_sessions(self) -> int:
        from ..runtime import vars as rvars

        return int(rvars.resolve("PAM_UPLOAD_SESSIONS_MAX", app=self.app))

    def _active(self) -> tuple[int, int]:
        """(正在 append 的请求数, 有效会话尚未写入的预留字节)。空闲可续传会话保留空间。"""
        import json
        reserved = 0
        for m in self._sess_dir().glob("ups_*.json"):
            try:
                st = m.with_suffix(".part").stat()
                size = int(json.loads(m.read_text(encoding="utf-8"))["size"])
            except (OSError, ValueError, KeyError):
                continue
            reserved += max(0, size - st.st_size)
        return len(self._appending), reserved

    def _check_id(self, uid: str) -> None:
        if not re.fullmatch(r"ups_[0-9a-zA-Z_]+", uid or ""):
            raise KeyError(uid)

    def _meta(self, uid: str) -> dict:
        import json
        self._check_id(uid)
        m = self._sess_dir() / f"{uid}.json"
        if not m.is_file():
            raise KeyError(uid)
        return json.loads(m.read_text(encoding="utf-8"))

    def _done_row(self, uid: str) -> dict | None:
        """已传满的会话留下的原始结果行（`{size, sha256, row}`）；会话还没传满 / 不存在 → None。"""
        import json
        self._check_id(uid)
        m = self._sess_dir() / f"{uid}.done"
        if not m.is_file():
            return None
        return json.loads(m.read_text(encoding="utf-8"))

    def _done(self, uid: str) -> dict | None:
        """已传满的会话：留一份结果 24 小时，最后一块的响应丢了时 status / 重发那一块都能拿回同一个附件，不用从头传。"""
        row = self._done_row(uid)
        if row is None:
            return None
        return {"upload_id": uid, "offset": row["size"], "size": row["size"], "sha256": row.get("sha256"),
                "file": public({**row["row"], "kind": kind_of(row["row"]["mime"])}, self.ws)}

    def scope_of(self, uid: str, default: str | None = None) -> str:
        """这个上传会话声明的**归属**（begin 时定的那个）：`session` / `project`。

        会话不在（过期、传完后 `.json` 已删）→ 用 `default`（调用方给兜底；HTTP 面给 None 就是「没会话，
        交给 append 回 404」）。老端 / 老会话的 .json 里没有这个键 → 按 `session`（聊天附件，与加这个字段前的行为一致）。

        PUT 那一关按它复判：挡住「先按聊天附件建会话、后把自己升成只读成员再传」这类改身份的路子。
        """
        from ..identity.principal import UPLOAD_SCOPE_SESSION, upload_scope_of

        row = self._done_row(uid)
        if row is not None:
            return upload_scope_of((row.get("row") or {}).get("scope")) or UPLOAD_SCOPE_SESSION
        try:
            meta = self._meta(uid)
        except KeyError:
            if default is None:
                raise
            return default
        return upload_scope_of(meta.get("scope")) or UPLOAD_SCOPE_SESSION

    def status(self, uid: str) -> dict:
        self._sweep()
        if done := self._done(uid):
            return done
        meta = self._meta(uid)
        return {"upload_id": uid, "offset": self._part_size(uid), "size": meta["size"]}

    def _part_size(self, uid: str) -> int:
        """已收到的字节数。会话说明在、半截文件没了（传满挪走后登记失败、被清理）：按「会话不存在」处理，端上从头开始，不是 500 卡死。"""
        try:
            return (self._sess_dir() / f"{uid}.part").stat().st_size
        except FileNotFoundError:
            raise KeyError(uid) from None

    async def cancel(self, uid: str) -> None:
        """端上移除还在传的文件：删会话的 .json 和半截 .part。会话不存在（过期、已传完）抛 KeyError；
        传完的那份已是附件（file_id），不归这里删。和 append 抢同一把会话锁：正在写的那一块先写完（或失败退回）再删，不会写进被删掉的文件。"""
        self._check_id(uid)
        lock = self._locks.setdefault(uid, asyncio.Lock())
        async with lock:
            self._meta(uid)
            d = self._sess_dir()
            (d / f"{uid}.part").unlink(missing_ok=True)
            (d / f"{uid}.json").unlink(missing_ok=True)
            self._digest.pop(uid, None)
        self._locks.pop(uid, None)

    async def _hasher(self, uid: str, part: Path, have: int):
        got = self._digest.get(uid)
        if got and got[0] == have:
            return got[1]

        def full():
            h = hashlib.sha256()
            with part.open("rb") as f:
                while b := f.read(1 << 20):
                    h.update(b)
            return h

        h = await asyncio.to_thread(full)  # Core 重启过：按已收到的字节补算一次
        self._digest[uid] = (have, h)
        return h

    async def append(self, uid: str, offset: int, stream, chunk_sha256: str | None = None) -> dict:
        """写一块（stream.read_chunk 流式读）。offset 必须等于已收到的字节数；同一会话的写入串行，同一 offset 后到的那块回 Mismatch。
        一块是整体：读到一半断了、超长、或带了 chunk_sha256 却对不上，都退回这块之前，已收到的不变。
        传满就挪进 uploads/ 登记，返回 {file: public 字段, sha256}；开始时给了 sha256 而对不上，整个作废、抛 Corrupt(checksum_mismatch, 0)。
        已传满的会话再来一块（最后一块的响应丢了重发）直接回同一个结果。"""
        self._sweep()
        if done := self._done(uid):
            return done
        lock = self._locks.setdefault(uid, asyncio.Lock())
        async with lock:
            if done := self._done(uid):
                return done
            meta = self._meta(uid)
            part = self._sess_dir() / f"{uid}.part"
            have = self._part_size(uid)
            if offset != have:
                raise Mismatch(have)
            if len(self._appending) >= self.max_sessions():
                raise TooMany(self.max_sessions())
            self._appending.add(uid)
            try:
                whole = (await self._hasher(uid, part, have)).copy()
                ch = hashlib.sha256()
                n = 0
                with part.open("ab") as f:
                    try:
                        while chunk := await stream.read_chunk(CHUNK):
                            n += len(chunk)
                            if n > MAX_CHUNK or have + n > meta["size"]:
                                raise TooLarge(meta["name"])
                            f.write(chunk)
                            ch.update(chunk)
                            whole.update(chunk)
                        if chunk_sha256 and ch.hexdigest() != chunk_sha256.strip().lower():
                            raise Corrupt("chunk_corrupt", have)
                    except BaseException:
                        f.truncate(have)
                        raise
                have += n
                self._digest[uid] = (have, whole)
                if have < meta["size"]:
                    return {"upload_id": uid, "offset": have, "size": meta["size"]}
                digest = whole.hexdigest()
                if meta.get("sha256") and digest != meta["sha256"]:
                    part.write_bytes(b"")
                    self._digest.pop(uid, None)
                    raise Corrupt("checksum_mismatch", 0)
                return self._finish(uid, meta, part, have, digest)
            finally:
                self._appending.remove(uid)

    def _finish(self, uid: str, meta: dict, part: Path, size: int, digest: str) -> dict:
        import json
        from ..identity.principal import UPLOAD_SCOPE_SESSION, upload_scope_of

        fid = f"upl_{new_id('x')[2:]}"
        rel = f"{UPLOAD_DIR}/{datetime.now().strftime('%Y-%m-%d')}/{fid}-{meta['name']}"
        dest = self.ws.path(rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        part.replace(dest)
        mime = mime_of(meta["name"])
        # 登记时把归属一起记下来：传完之后还要用它判「这条附件能不能挂到那个会话上」（`.json` 这一刻已经删了）
        scope = upload_scope_of(meta.get("scope")) or UPLOAD_SCOPE_SESSION
        if meta.get("session_id"):  # 最后一块收下的这一刻再对齐一次：已知归属（会话上下文）优先于声明（会话不会被改绑，防御性）
            known = scope_for_session(self.app, meta["session_id"])
            if known != scope:
                log.warning("upload %s: 声明的归属 %s 与会话 %s 的归属 %s 不一致，按会话的记", uid, scope, meta["session_id"], known)
                scope = known
        row = {"file_id": fid, "session_id": meta.get("session_id"), "name": meta["name"], "mime": mime, "size": size,
               "path": rel, "created_at": now(), "scope": scope}
        self.put(row)
        d = self._sess_dir()
        # 先写完成标记再做识别（MED-02）：.part 已经挪走，识别出错时要是 .done 还没写，续传再来就拿不回这个已收下的文件
        (d / f"{uid}.done").write_text(json.dumps({"size": size, "sha256": digest, "row": row}), encoding="utf-8")
        (d / f"{uid}.json").unlink(missing_ok=True)
        self._digest.pop(uid, None)
        self._locks.pop(uid, None)
        try:
            self._recognize(row, digest)
        except Exception:  # 识别是附带的：失败不影响「文件已收到」，用户可以重新触发识别
            log.exception("upload %s: 提交媒体识别失败", fid)
        return {"upload_id": uid, "offset": size, "size": size, "sha256": digest, "file": public({**row, "kind": kind_of(mime)}, self.ws)}

    def _recognize(self, row: dict, digest: str) -> None:
        """传满的图片、录音、视频交给媒体识别（用户正在等：urgent）。"""
        from . import media_text

        kind = "image" if kind_of(row["mime"]) == "image" else media_text.media_kind(row["name"], row["mime"])
        if kind is None or (kind != "image" and (not media_text.on(self.app) or not switches.on(media_text.FEATURE))):
            return
        recognition.submit(self.app, owner=recognition.UPLOAD, ref_id=row["file_id"], sha256=digest, kind=kind, path=row["path"], urgent=True)

    COLS = ("file_id", "session_id", "name", "mime", "size", "path", "created_at", "scope")

    def put(self, row: dict) -> None:
        """记一个上传文件的行（别的模块自己落了文件、要登记成上传时用）。row 的键只许是 COLS 里的列。"""
        bad = set(row) - set(self.COLS)
        if bad:
            raise ValueError(f"uploads 没有这些列：{sorted(bad)}")
        ks = list(row)
        with self.db.write() as c:
            c.execute(f"INSERT INTO uploads({','.join(ks)}) VALUES({','.join('?' * len(ks))})", tuple(row.values()))

    def drop(self, file_ids: list[str], c=None) -> None:
        """删这些上传文件的行（文件本身调用方自己处理）。c：已经在写事务里的连接。"""
        rows = [(f,) for f in file_ids]
        if c is not None:
            c.executemany("DELETE FROM uploads WHERE file_id=?", rows)
            return
        with self.db.write() as cx:
            cx.executemany("DELETE FROM uploads WHERE file_id=?", rows)

    def get(self, file_id: str) -> dict | None:
        r = self.db.one("SELECT * FROM uploads WHERE file_id=?", (file_id,))
        return {**r, "kind": kind_of(r["mime"])} if r else None

    def list_for_session(self, session_id: str) -> list[dict]:
        """某个会话里传过的文件（只读，新的在前）：{file_id, name, mime, size, created_at}；上传时没带会话、还没发出去的草稿附件不在内。"""
        rows = self.db.all("SELECT file_id,name,mime,size,created_at FROM uploads WHERE session_id=? ORDER BY created_at DESC, file_id DESC", (session_id,))
        return [dict(r) for r in rows]

    def resolve(self, ids: list[str], session_id: str | None = None, principal=None) -> list[dict]:  # default-ok: principal=None 只给进程内调用；要往项目里挂就必须给主体，否则拒绝
        """chat.stream items 里的 file_id -> 消息 meta.attachments；数量超限 bad_request（check_count），查不到 KeyError。

        给了 session_id：上传时没带会话的附件记到这个会话名下（删会话时按它找没发出去的草稿附件），
        同时**按目标会话的归属重判一次**（`identity.principal.require_upload`）：声明成聊天附件的文件要挂到
        项目旁聊上，就得有 `project` 那一档（write / 本机主人），否则同一个码的 `RpcError`（`role_insufficient`）。
        挂上去的同时把这一行的 scope 改成目标的归属（声明与最终归属在这里对齐，不留「声明的是一档、挂的是另一档」的尾巴）。

        `principal`：调用方的主体（HTTP / 网关来的消息都有）。给 None 的内部调用（报告附件、灵感素材这类
        没有会话归属的路径）不判闸 —— 它们不往任何项目里挂东西。
        """
        from ..identity.principal import UPLOAD_SCOPE_PROJECT

        check_count(len(ids))
        target = scope_for_session(self.app, session_id) if session_id else None
        if target == UPLOAD_SCOPE_PROJECT:
            if principal is None:  # 没有主体的内部调用（导入 / 报告）：项目会话的附件必须由说这话的人自己挂
                raise ValueError("附件要挂到项目会话上，得由这个人的会话自己带过来")
            _require_attach(principal, target)
        out = []
        for fid in ids:
            r = self.get(str(fid))
            if not r:
                raise KeyError("附件不存在")
            out.append({k: r[k] for k in ("file_id", "name", "mime", "size", "path", "kind")})
        if session_id and out:
            with self.db.write() as c:  # 认领草稿附件：会话记到名下，归属按目标会话对齐（上面已经按目标那一档判过闸）
                c.executemany("UPDATE uploads SET session_id=?, scope=? WHERE file_id=? AND session_id IS NULL",
                              [(session_id, target, a["file_id"]) for a in out])
        return out

    def image_restricted(self, att: dict) -> bool:
        """当前隐私策略下这张图片的像素能不能送给模型：文件名 / 本地路径 / 旧识别结果任一命中就撤下原图。"""
        scope = privacy_scope.load(self.app)
        row = self.get(att["file_id"])
        created = (row or {}).get("created_at") or att.get("created_at")
        full_path = self.ws.path(row["path"] if row and row.get("path") else att["path"])
        if scope.path_blocked(full_path):
            return True
        for value in (att.get("name"), att.get("path"), (row or {}).get("name"), (row or {}).get("path")):
            if isinstance(value, str) and value and scope.scrub(value, at=created) != value:
                return True
        result = recognition.result_for(self.app, recognition.UPLOAD, att["file_id"], scope=scope)
        return bool(result and (result.get("_privacy_redacted") or result.get("sensitive")))

    def image_block(self, att: dict) -> dict | None:
        """图片转成 OpenAI image_url 内容块；文件没了、太大、格式不认时返回 None。"""
        if att.get("kind") != "image" or att.get("mime") not in IMAGE_MIME:
            return None
        if self.image_restricted(att):
            return None
        try:
            p = self.ws.path(att["path"])
        except ValueError:
            return None
        try:
            st = p.stat()
        except OSError:
            return None
        if not p.is_file() or st.st_size > MAX_IMAGE_TO_MODEL:
            return None
        got = scaled_image(str(p), st.st_mtime_ns, st.st_size, att["mime"])
        if got is None:
            return None
        mime, data = got
        return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}


SCALE_MAX_SIDE = 1568  # 视觉模型自己也缩到这个长边
SCALE_MAX_PIXELS = 2_000_000  # 4K 截图 8 Mpx、PNG 3–8 MB；2 Mpx + JPEG 85 只有几百 KB，仍看得清
SCALE_MAX_BYTES = 4 * 1024 * 1024  # 缩完还大于这个就不送图


def scaled_file(path: Path) -> tuple[str, str] | None:
    """按文件名定 mime 的 scaled_image（媒体识别读原始仓 / 工作区里的图用）；同步读盘、缩图，调用方放线程里。"""
    st = path.stat()
    return scaled_image(str(path), st.st_mtime_ns, st.st_size, mime_of(path.name))


# 出处：nanoMuse nanomuse/llm/vision.py `_encoded`（GPL-3.0-or-later，commit f86708a）
@lru_cache(maxsize=64)
def scaled_image(path: str, mtime_ns: int, size: int, mime: str) -> tuple[str, str] | None:
    """(mime, base64)：送模型前缩到长边 1568 / 200 万像素以内，EXIF 方向转正；带透明的 PNG 存 PNG，其余 JPEG q85。
    工具循环每一步都重发整段对话，按 (路径, mtime, 大小) 缓存。解不开的图原样送；缩完仍超 4 MB 返回 None。"""
    data = Path(path).read_bytes()
    try:
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(data)) as opened:
            im = ImageOps.exif_transpose(opened)  # 手机照片的旋转记在 EXIF 里
            w, h = im.size
            animated = getattr(opened, "is_animated", False)
            if not animated and (max(w, h) > SCALE_MAX_SIDE or w * h > SCALE_MAX_PIXELS or len(data) > 1024 * 1024
                                 or opened.getexif().get(0x0112, 1) != 1):
                scale = min(1.0, SCALE_MAX_SIDE / max(w, h), (SCALE_MAX_PIXELS / (w * h)) ** 0.5)
                if scale < 1.0:
                    im = im.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.Resampling.LANCZOS)
                out = io.BytesIO()
                if mime == "image/png" and im.mode in ("RGBA", "LA", "P") and _has_alpha(im):
                    im.save(out, format="PNG", optimize=True)
                    mime = "image/png"
                else:
                    im.convert("RGB").save(out, format="JPEG", quality=85, optimize=True)
                    mime = "image/jpeg"
                data = out.getvalue()
    except Exception as e:  # noqa: BLE001  解不开的图原样送
        log.debug("image %s not scaled (%s); sent as is", path, e)
    if len(data) > SCALE_MAX_BYTES:
        return None
    return mime, base64.b64encode(data).decode()


def _has_alpha(im) -> bool:
    try:
        if im.mode == "P":
            return "transparency" in im.info
        return bool(im.getchannel("A").getextrema()[0] < 255)
    except Exception:  # noqa: BLE001
        return False


def routes(app) -> "list[Route]":
    from ..base.rpc_base import RpcError

    async def files_archive(p: dict, conn) -> dict:
        """压缩包条目（MF-04）：{artifact_id} 或 {file_id} -> {entries, total, truncated}；只认 .zip，不是 zip / 损坏 bad_request。"""
        import asyncio

        from ..base.archive import BadArchive, entries, is_zip

        if p.get("artifact_id"):
            try:
                a = app.artifacts._live(str(p["artifact_id"]))
            except KeyError:
                raise RpcError("not_found", "产物不存在") from None
            rel, name = a["path"], a["path"]
        elif p.get("file_id"):
            f = app.uploads.get(str(p["file_id"]))
            if not f:
                raise RpcError("not_found", "附件不存在")
            rel, name = f["path"], f["name"]
        else:
            raise RpcError("bad_request", "要给 artifact_id 或 file_id")
        try:
            path = app.ws.path(rel)
        except ValueError:
            raise RpcError("not_found", "文件不存在") from None
        if not path.is_file():
            raise RpcError("not_found", "文件不存在")
        if not is_zip(name):
            raise RpcError("bad_request", "只能打开 zip 压缩包")
        try:
            return await asyncio.to_thread(entries, path)
        except BadArchive:
            raise RpcError("bad_request", "这个压缩包打不开，可能已损坏") from None

    return [
        Route("files.archive", files_archive, owner="U25-entry-shell", kind="read"),  # 压缩包内容（media-file-packages MF-04）
    ]


def forget(app: "App", scope, cx=None) -> dict[str, int]:
    """遗忘钩子：删会话 / 删消息后，没被任何留下的消息、排着的话用到的附件——工作区里的文件、uploads 登记、缩略图缓存删掉，并发 files.deleted。
    scope.files 是调用方从被删消息里数出来的附件，会话名下的附件（发出去之前就删了会话的草稿附件）这里自己找；scope.result["files"] 留下删掉的 file_id。
    要放在删消息之后做（才看得出还有没有人用）。备份包副本里只动登记，不碰文件。"""
    from ..store.events import FILES_DELETED

    d = scope.conn(app, cx)
    if not (scope.files or scope.sessions) or not d.has("uploads"):
        return {}
    fids = set(scope.files)
    for part in scope.chunks(scope.sessions):
        fids |= {r["file_id"] for r in d.all(f"SELECT file_id FROM uploads WHERE session_id IN ({','.join('?' * len(part))})", part)}
    gone: list[str] = []
    for fid in sorted(fids):
        like = f'%"{fid}"%'
        prefix = f"{_UPLOAD_REF_POS} > 0 AND " if fid.startswith("upl_") else ""
        if d.has("messages") and d.one(f"SELECT 1 AS x FROM messages WHERE {prefix}meta LIKE ? LIMIT 1", (like,)):
            continue
        if d.has("hybrid_inputs") and d.one("SELECT 1 AS x FROM hybrid_inputs WHERE status IN ('queued','running') AND meta LIKE ? LIMIT 1", (like,)):
            continue
        r = d.one("SELECT path FROM uploads WHERE file_id=?", (fid,))
        if not r:
            continue
        if not scope.archive:
            try:
                app.ws.path(r["path"]).unlink(missing_ok=True)
            except (OSError, ValueError):
                log.warning("附件文件删不掉：%s", fid)
            (app.cfg.data_dir / "cache" / "thumbs" / f"{fid}.png").unlink(missing_ok=True)
        with d.write() as c:
            c.execute("DELETE FROM uploads WHERE file_id=?", (fid,))
        gone.append(fid)
        if scope.archive:
            scope.result.setdefault("upload_paths", []).append(r["path"])
    scope.result["files"] = gone
    recognition.release(d, recognition.UPLOAD, gone)
    if gone and not scope.archive:
        scope.after(lambda: app.bus.emit(FILES_DELETED, {"file_ids": gone}))
    return {}
