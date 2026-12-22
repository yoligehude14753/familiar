# 读图 / 录音转文字 / 本机 agent hook 的入库 HTTP 入口（POST /v1/ingest/*、GET /v1/ingest/image/{id}）。
# 用法：add_routes(router, app)（gateway.make_app 里调用）。
from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

from aiohttp import web

from ..base import disk
from ..identity import trust
from ..identity.auth import AuthError
from .http_common import auth_error, err

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.ingest_http")
IMAGE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


async def prepare_image_response(req: web.Request, response: web.StreamResponse) -> None:
    if req.path.startswith("/v1/ingest/image/"):
        response.headers.update(IMAGE_HEADERS)


class IngestHttp:
    """入库 4 个处理器。"""

    def __init__(self, app: "App"):
        self.app = app

    async def h_agent_hook(self, req: web.Request) -> web.Response:
        if trust.origin_of(req, self.app).public():
            return err(403, "denied", "只接受本机 agent 的 hook")
        return await self.app.agent_ingest.h_hook(req)

    async def h_ingest_image_put(self, req: web.Request) -> web.Response:
        """POST /v1/ingest/image?source=<源 id>&name=<名字>：body 是 JPEG 原始字节（≤3 MB）。回 {raw_ref}，设备随后在 sources.publish 的观察里带上它。"""
        from ..ingest import images

        try:
            trust.bearer(req, self.app)
        except AuthError as e:
            return auth_error(e)
        if self.app.background.paused():  # D14：后台总暂停时图片上传也停，设备这一轮到此为止、不记已读，恢复后接着传
            if why := disk.low(self.app, "background"):  # 盘到了 critical 一档也算总暂停：照实说是空间不够
                return err(507, "disk_full", why)
            return err(503, "background_paused", "后台已暂停")
        if (req.content_length or 0) > images.MAX_BYTES:
            return err(413, "too_large", "图片不能超过 3 MB，先缩小")
        try:
            data = await req.read()
        except web.HTTPRequestEntityTooLarge:
            return err(413, "too_large", "图片不能超过 3 MB，先缩小")
        try:
            ref = images.save(self.app.ingest, req.query.get("source", ""), req.query.get("name", ""), data)
        except disk.NoSpace as e:
            return err(507, "disk_full", str(e))
        except KeyError:
            return err(404, "not_found", "数据源没登记")
        except PermissionError:
            return err(409, "read_disabled", "这个数据源的读取已关闭")
        except ValueError as e:
            code = str(e)
            if code == "too_large":
                return err(413, "too_large", "图片不能超过 3 MB，先缩小")
            if code == "unsupported":
                return err(415, "unsupported", "只收 JPEG")
            return err(400, "bad_request", "source 或 name 不合规")
        return web.json_response({"raw_ref": ref})

    async def h_ingest_media_put(self, req: web.Request) -> web.Response:
        """POST /v1/ingest/media?source=<源 id>&name=<名字>[&device_id=]：multipart，meta（JSON：kind audio / video、name、observed_at 毫秒、duration_ms、
        fresh、frames_text）+ 可选 audio（16 kHz 单声道 16 位 PCM，只要开头 media_text.max_seconds 秒）。回 {queued: true}；闲时转成文字后写成一条观察。"""
        from ..ingest import media_text

        try:
            trust.bearer(req, self.app)
        except AuthError as e:
            return auth_error(e)
        if self.app.background.paused():
            return err(503, "background_paused", "后台已暂停")
        cap = media_text.max_bytes() + media_text.RATE * 2
        meta: dict = {}
        pcm = b""
        try:
            reader = await req.multipart()
            while (part := await reader.next()) is not None:
                if part.name == "meta":
                    raw = bytearray()
                    while chunk := await part.read_chunk(16 * 1024):  # 边读边限：最多读 META_MAX + 1 字节，超了不再往内存里收
                        raw += chunk
                        if len(raw) > media_text.META_MAX:
                            return err(413, "too_large", "meta 太大")
                    meta = json.loads(bytes(raw) or b"{}")
                elif part.name == "audio":
                    buf = bytearray()
                    while chunk := await part.read_chunk(256 * 1024):
                        buf += chunk
                        if len(buf) > cap:
                            return err(413, "too_large", "音频太长，只传开头一段")
                    pcm = bytes(buf)
        except (ValueError, AssertionError, KeyError):
            return err(400, "bad_request", "要 multipart：meta（JSON）+ 可选 audio")
        except ConnectionError:  # 手机传到一半断线（切网、息屏、反代掐连接）：对端已经不在了，不是服务端错误，记一行 INFO 就够
            log.info("媒体上传中途断线，丢弃这次半截的包（source=%s name=%s）", req.query.get("source", ""), req.query.get("name", ""))
            return err(499, "client_closed", "上传中途连接断了")
        if not isinstance(meta, dict):
            return err(400, "bad_request", "meta 要是对象")
        try:
            media_text.save(self.app, req.query.get("source", ""), req.query.get("name", ""), meta, pcm, req.query.get("device_id") or None)
        except disk.NoSpace as e:
            return err(507, "disk_full", str(e))
        except KeyError:
            return err(404, "not_found", "数据源没登记")
        except PermissionError:
            return err(409, "read_disabled", "这个数据源的读取或录音转文字已关闭")
        except ValueError as e:
            if str(e) == "too_large":
                return err(413, "too_large", "音频太长，只传开头一段")
            return err(400, "bad_request", "source、name 或 kind 不合规")
        return web.json_response({"queued": True})

    async def h_ingest_image_get(self, req: web.Request) -> web.StreamResponse:
        """GET /v1/ingest/image/{观察 id}：原始仓里那张缩过的图。图已删（敏感、过期、整源删除）回 404。"""
        from ..ingest import images

        try:
            trust.bearer(req, self.app)
        except AuthError as e:
            return auth_error(e)
        p = images.path_of(self.app.ingest, req.match_info["id"])
        if p is None:
            return err(404, "not_found", "原图不在了")
        return web.FileResponse(p, headers={"Content-Type": "image/jpeg", "X-Content-Type-Options": "nosniff", **IMAGE_HEADERS})


def add_routes(router, app: "App") -> None:
    h = IngestHttp(app)
    router.add_post("/v1/ingest/agent_hook", h.h_agent_hook)  # 本机 agent 会话结束 hook 回调（agent_ingest）
    router.add_post("/v1/ingest/image", h.h_ingest_image_put)  # 读图：设备把缩过的截图 / 照片（JPEG）放进原始仓（ingest/images.py）
    router.add_get("/v1/ingest/image/{id}", h.h_ingest_image_get)  # 记忆页「看原图」：按观察 id 取回
    router.add_post("/v1/ingest/media", h.h_ingest_media_put)  # 录音和视频转成文字：设备传开头一段音频 + 说明，闲时转（ingest/media_text.py）
