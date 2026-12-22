# MCP 远程服务的登录令牌：Core 只做接收方和保管方，不发起授权。
# 浏览器授权由各端自己完成（Mac / Windows / Android 在本机 127.0.0.1 随机端口临时监听 /callback，自己发现授权服务器、
# 动态注册、PKCE、拉起系统浏览器、换令牌），然后把令牌、客户端注册信息和授权服务器元数据经 connectors.login_save 交给 Core。
# 为什么不在 Core 做：Core 多半不在用户这台机器上，浏览器回跳到 127.0.0.1 时 Core 收不到；飞书这类服务又只接受回环回调。
# Core 这边负责三件事：
#   ① 存：<数据目录>/mcp_auth/<server>.json（0600；不进工作区、不进导出包、不进日志）；
#   ② 用：起服务时 auth_for() 给 MCP SDK 的 OAuthClientProvider，传输层自动带 Bearer；
#   ③ 续期：令牌快过期时 SDK 用 refresh_token 换新并落盘。SDK 重启后只从存储里读令牌和客户端信息，
#      不知道过期时间、也不知道授权服务器的换令牌地址（会退回 <MCP 服务域名>/token，飞书这类授权服务器在别的域名上就续错地方），
#      所以这两样也存下来，起服务时预先装回 provider。续不上（被吊销 / 失效）→ 握手 401 → 服务页显示「需要登录」，用户再走一遍浏览器授权。
# 用法：app.mcp_oauth.save(server_id, payload) 存端上交来的登录结果；auth_for(app, server_id, url) 起服务时取 provider。
from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ...app import App

log = logging.getLogger("pam.mcp_oauth")

AUTH_DIR = "mcp_auth"
CLIENT_NAME = "Familiar"
SAFE_KEY = re.compile(r"[^A-Za-z0-9_.-]")


class LoginPayloadError(ValueError):
    """端上交来的登录结果缺东西或格式不对（不存、不覆盖已有的令牌）。"""


def safe_key(raw: str) -> str:
    """服务名在文件名里的写法：只留字母数字和 _ . -，其余换成下划线。"""
    return (SAFE_KEY.sub("_", raw) or "server")[:64]


def _expires_at(expires_in: Any) -> float | None:
    """令牌响应里的 expires_in（秒）换成绝对时间；没给或不是正整数就当不知道（不主动续期，等 401）。"""
    return time.time() + expires_in if type(expires_in) is int and expires_in > 0 else None


class MCPOAuth:
    """远程 MCP 服务的令牌保管（一个 App 一个，app.mcp_oauth）。"""

    def __init__(self, app: "App"):
        self.app = app

    # ---------- 存放 ----------
    @property
    def root(self) -> Path:
        return self.app.cfg.data_dir / AUTH_DIR

    def storage_path(self, server_id: str) -> Path:
        return self.root / f"{safe_key(server_id)}.json"

    def load(self, server_id: str) -> dict:
        try:
            data = json.loads(self.storage_path(server_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def write(self, server_id: str, data: dict) -> None:
        """原子替换写入，文件 0600、目录 0700。"""
        path = self.storage_path(server_id)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        temporary_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        temporary_path.chmod(0o600)
        os.replace(temporary_path, path)

    def has_tokens(self, server_id: str) -> bool:
        """存过令牌（过没过期不管，过期由 SDK 拿 refresh_token 自动续）。"""
        tokens = self.load(server_id).get("tokens")
        return bool(isinstance(tokens, dict) and tokens.get("access_token"))

    def forget(self, server_id: str) -> None:
        """退出登录：删掉令牌和注册信息，下次要重新走一遍浏览器授权。"""
        try:
            self.storage_path(server_id).unlink(missing_ok=True)
        except OSError as error:
            log.warning("MCP 登录令牌删不掉（%s）：%s", server_id, error)

    # ---------- 端上交来的登录结果 ----------
    def save(self, server_id: str, payload: dict) -> None:
        """connectors.login_save：校验端上交来的 {tokens, client, metadata, resource_metadata?} 后整份落盘。
        tokens 是授权服务器换令牌接口的原始响应；client 是动态注册拿到的客户端信息；metadata 是授权服务器元数据（RFC 8414），
        续期要用里面的 token_endpoint。任何一样不合格都拒收（LoginPayloadError），不动已有的令牌。"""
        from mcp.shared.auth import OAuthClientInformationFull, OAuthMetadata, OAuthToken, ProtectedResourceMetadata
        from pydantic import ValidationError

        if not isinstance(payload, dict):
            raise LoginPayloadError("登录结果必须是对象")
        try:
            tokens = OAuthToken.model_validate(payload.get("tokens"))
            client = OAuthClientInformationFull.model_validate(payload.get("client"))
            metadata = OAuthMetadata.model_validate(payload.get("metadata"))
            raw_resource_metadata = payload.get("resource_metadata")
            resource_metadata = ProtectedResourceMetadata.model_validate(raw_resource_metadata) if raw_resource_metadata else None
        except ValidationError as error:
            raise LoginPayloadError(f"登录结果格式不对：{error.errors()[0].get('loc')}") from None
        if not str(metadata.token_endpoint).startswith("https://"):
            raise LoginPayloadError("授权服务器的换令牌地址必须是 https")
        if not tokens.access_token:
            raise LoginPayloadError("没有拿到访问令牌")
        # SEP-2352：客户端注册绑定到发它的授权服务器；不记 issuer 的话 SDK 下次遇到 401 会以为换了服务器、把注册信息清掉
        if client.issuer is None:
            client.issuer = str(metadata.issuer)
        record: dict[str, Any] = {
            "tokens": tokens.model_dump(mode="json", exclude_none=True),
            "client": client.model_dump(mode="json", exclude_none=True, by_alias=True),
            "metadata": metadata.model_dump(mode="json", exclude_none=True),
            "expires_at": _expires_at(tokens.expires_in),
            "saved_at": time.time(),
        }
        if resource_metadata is not None:
            record["resource_metadata"] = resource_metadata.model_dump(mode="json", exclude_none=True)
        self.write(server_id, record)
        log.info("MCP 登录令牌已保存：%s（%s续期令牌）", server_id, "带" if tokens.refresh_token else "不带")

    def storage(self, server_id: str):
        """给 SDK 的 TokenStorage：读写同一个 json。续期后 SDK 调 set_tokens，这里顺手更新 expires_at，重启后仍按时续期。"""
        from mcp.client.auth import TokenStorage
        from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
        from pydantic import ValidationError

        service = self

        class FileStorage(TokenStorage):
            async def get_tokens(self) -> OAuthToken | None:
                raw = service.load(server_id).get("tokens")
                if not isinstance(raw, dict):
                    return None
                try:
                    return OAuthToken.model_validate(raw)
                except ValidationError:
                    return None

            async def set_tokens(self, tokens: OAuthToken) -> None:
                data = service.load(server_id)
                data["tokens"] = tokens.model_dump(mode="json", exclude_none=True)
                data["expires_at"] = _expires_at(tokens.expires_in)
                service.write(server_id, data)

            async def get_client_info(self) -> OAuthClientInformationFull | None:
                raw = service.load(server_id).get("client")
                if not isinstance(raw, dict):
                    return None
                try:
                    return OAuthClientInformationFull.model_validate(raw)
                except ValidationError:
                    return None

            async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
                data = service.load(server_id)
                data["client"] = client_info.model_dump(mode="json", exclude_none=True, by_alias=True)
                service.write(server_id, data)

        return FileStorage()


_PROVIDERS: dict[tuple[int, str], object] = {}


def _make_provider(service: MCPOAuth, server_id: str, server_url: str):
    """SDK 的 OAuthClientProvider，初始化时除了令牌和客户端信息，再把存下的过期时间和授权服务器元数据装回去：
    有过期时间才会在过期前主动续期；有元数据才会去对的换令牌地址续期。没有 redirect / callback handler：
    Core 从不自己拉浏览器，续不上时 SDK 抛 OAuthFlowError，failure_kind 归成 needs_login，服务页给「登录」按钮。"""
    from mcp.client.auth import OAuthClientProvider
    from mcp.shared.auth import OAuthClientMetadata, OAuthMetadata, ProtectedResourceMetadata
    from pydantic import ValidationError

    class StoredTokenProvider(OAuthClientProvider):
        async def _initialize(self) -> None:
            await super()._initialize()
            data = service.load(server_id)
            expires_at = data.get("expires_at")
            if isinstance(expires_at, (int, float)):
                self.context.token_expiry_time = float(expires_at)
            try:
                if isinstance(data.get("metadata"), dict):
                    self.context.oauth_metadata = OAuthMetadata.model_validate(data["metadata"])
                    self.context.auth_server_url = str(self.context.oauth_metadata.issuer)
                if isinstance(data.get("resource_metadata"), dict):
                    self.context.protected_resource_metadata = ProtectedResourceMetadata.model_validate(data["resource_metadata"])
            except ValidationError:
                log.warning("MCP 登录信息里的授权服务器元数据读不了（%s），续期会退回默认地址", server_id)

    stored_client = service.load(server_id).get("client") or {}
    redirect_uris = stored_client.get("redirect_uris") or ["http://127.0.0.1/callback"]
    return StoredTokenProvider(
        server_url=server_url,
        client_metadata=OAuthClientMetadata(
            redirect_uris=redirect_uris,
            client_name=CLIENT_NAME,
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            token_endpoint_auth_method=stored_client.get("token_endpoint_auth_method") or "none",
        ),
        storage=service.storage(server_id),
    )


def auth_for(app: "App", server_id: str, server_url: str):
    """起一个远程 MCP 服务时用：存过令牌就回 provider（传输层自动带 Bearer、过期自动续期并落盘），没存过回 None。
    同一个服务重复起（重连）复用同一个 provider：SDK 的 provider 自己缓存当前令牌，并用锁保证同一时刻只续一次。"""
    service: "MCPOAuth | None" = getattr(app, "mcp_oauth", None)
    if service is None or not service.has_tokens(server_id):
        return None
    key = (id(app), server_id)
    if (hit := _PROVIDERS.get(key)) is not None:
        return hit
    provider = _make_provider(service, server_id, server_url)
    _PROVIDERS[key] = provider
    return provider


def forget_provider(app: "App", server_id: str) -> None:
    """重新登录 / 退出登录时丢掉缓存的 provider，免得旧令牌被继续用。"""
    _PROVIDERS.pop((id(app), server_id), None)
