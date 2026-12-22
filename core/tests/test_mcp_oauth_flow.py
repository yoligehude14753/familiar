# MCP 远程服务登录在 Core 这一侧的判定（不连网、不起服务）：
#   ① failure_kind 认得出「服务要登录」——SDK 自己的 MCPError（code -32010 / 提到 oauth）要归到 needs_login，
#      否则会掉进 handshake，服务页写成「服务没有正常响应」，登录按钮永远不出现。
#   ② connectors.login_save：端上在本机走完浏览器授权后交来的令牌 / 客户端注册 / 授权服务器元数据，校验后落盘。
#   ③ 续期：重启后 provider 要带着存下的过期时间和换令牌地址，到授权服务器（不是 MCP 服务域名）去续。
# 跑：uv run pytest tests/test_mcp_oauth_flow.py
from types import SimpleNamespace

import pytest

from pam.tools.mcp.mcp_client import failure_kind
from pam.tools.mcp.mcp_oauth import LoginPayloadError, MCPOAuth, _make_provider


class _SdkMCPError(Exception):
    """替身：模拟 SDK 的 mcp.shared.exceptions.MCPError（同名、带 code 属性）。
    真模块名是 mcp.shared.exceptions，这里只对齐 failure_kind 依赖的两点：类型名和 code。"""

    def __init__(self, msg: str = "", code: int | None = None):
        super().__init__(msg)
        self.code = code


_SdkMCPError.__name__ = "MCPError"


class TestFailureKindForLogin:
    def test_sdk_oauth_required_means_needs_login(self):
        """SDK 抛 -32010（oauth required）要归 needs_login，服务页才会给「登录」按钮。"""
        assert failure_kind(_SdkMCPError("oauth required", code=-32010)) == "needs_login"

    def test_sdk_error_text_mentioning_oauth_means_needs_login(self):
        """有的服务不填 code，只在正文里说 oauth：认正文。"""
        assert failure_kind(_SdkMCPError("Server requires OAuth authorization")) == "needs_login"

    def test_plain_sdk_error_stays_handshake(self):
        """别的 SDK 错误不能被误判成要登录：没有 oauth 字样、code 也不是 -32010 时按原路走。"""
        assert failure_kind(_SdkMCPError("connection closed mid-stream")) != "needs_login"

    def test_local_mcp_error_keeps_its_own_kind(self):
        """本文件自己的 MCPError 有自己的 kind，不能被 SDK 那条规则抢走。"""
        from pam.tools.mcp.mcp_client import MCPError

        assert failure_kind(MCPError("boom", kind="timeout")) == "timeout"


FEISHU_METADATA = {
    "issuer": "https://accounts.feishu.cn/mcp",
    "authorization_endpoint": "https://accounts.feishu.cn/oauth/v2/mcp/authorize",
    "token_endpoint": "https://accounts.feishu.cn/oauth/v3/token",
    "registration_endpoint": "https://open.feishu.cn/open-apis/app/v1/dcr",
    "response_types_supported": ["code"],
}


def _login_payload(**overrides) -> dict:
    """端上走完浏览器授权后交给 Core 的样子（飞书真实元数据，令牌是假的）。"""
    payload = {
        "tokens": {"access_token": "access-1", "token_type": "Bearer", "expires_in": 7200, "refresh_token": "refresh-1"},
        "client": {"client_id": "cli_test", "redirect_uris": ["http://127.0.0.1:53122/callback"], "token_endpoint_auth_method": "none"},
        "metadata": FEISHU_METADATA,
    }
    payload.update(overrides)
    return payload


@pytest.fixture
def oauth_service(tmp_path) -> MCPOAuth:
    return MCPOAuth(SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path)))


class TestLoginSave:
    def test_save_stores_tokens_client_and_metadata(self, oauth_service):
        """端上交来的令牌、客户端注册、授权服务器元数据都要存下：续期要用 refresh_token、client_id 和 token_endpoint。"""
        oauth_service.save("feishu", _login_payload())
        stored = oauth_service.load("feishu")
        assert oauth_service.has_tokens("feishu")
        assert stored["tokens"]["refresh_token"] == "refresh-1"
        assert stored["client"]["client_id"] == "cli_test"
        assert stored["metadata"]["token_endpoint"] == "https://accounts.feishu.cn/oauth/v3/token"
        assert stored["expires_at"] > 0

    def test_save_binds_client_to_issuer(self, oauth_service):
        """客户端注册要记上发它的授权服务器，否则 SDK 下次 401 时以为换了服务器、把注册信息清掉。"""
        oauth_service.save("feishu", _login_payload())
        assert oauth_service.load("feishu")["client"]["issuer"] == "https://accounts.feishu.cn/mcp"

    def test_file_is_private(self, oauth_service):
        oauth_service.save("feishu", _login_payload())
        assert oauth_service.storage_path("feishu").stat().st_mode & 0o777 == 0o600

    @pytest.mark.parametrize("broken", [
        {"tokens": None},
        {"client": {"redirect_uris": ["http://127.0.0.1/callback"]}},
        {"metadata": {"issuer": "https://accounts.feishu.cn/mcp"}},
        {"metadata": {**FEISHU_METADATA, "token_endpoint": "http://accounts.feishu.cn/oauth/v3/token"}},
    ])
    def test_bad_payload_is_rejected_and_keeps_old_tokens(self, oauth_service, broken):
        """缺令牌、缺 client_id、缺换令牌地址、换令牌地址不是 https：拒收，原来存的令牌不动。"""
        oauth_service.save("feishu", _login_payload())
        with pytest.raises(LoginPayloadError):
            oauth_service.save("feishu", _login_payload(**broken))
        assert oauth_service.load("feishu")["tokens"]["access_token"] == "access-1"


class TestRefreshAfterRestart:
    async def test_provider_restores_expiry_and_token_endpoint(self, oauth_service):
        """重启后 SDK 只从存储读令牌和客户端：过期时间和换令牌地址要由我们装回去，
        否则不会主动续期，或者续到 <MCP 服务域名>/token 这个错地址（飞书的授权服务器在 accounts.feishu.cn）。"""
        oauth_service.save("feishu", _login_payload())
        provider = _make_provider(oauth_service, "feishu", "https://mcp.feishu.cn/mcp")
        await provider._initialize()
        context = provider.context
        assert context.token_expiry_time == pytest.approx(oauth_service.load("feishu")["expires_at"])
        assert context.can_refresh_token()
        assert provider._get_token_endpoint() == "https://accounts.feishu.cn/oauth/v3/token"

    async def test_expired_token_triggers_refresh_at_authorization_server(self, oauth_service):
        """令牌过期：下一次请求前先拿 refresh_token 去授权服务器换新的。"""
        payload = _login_payload()
        oauth_service.save("feishu", payload)
        record = oauth_service.load("feishu")
        record["expires_at"] = 1.0
        oauth_service.write("feishu", record)
        provider = _make_provider(oauth_service, "feishu", "https://mcp.feishu.cn/mcp")
        await provider._initialize()
        assert not provider.context.is_token_valid()
        refresh_request = await provider._refresh_token()
        assert str(refresh_request.url) == "https://accounts.feishu.cn/oauth/v3/token"
        assert b"grant_type=refresh_token" in refresh_request.content
        assert b"refresh_token=refresh-1" in refresh_request.content

    async def test_refreshed_tokens_update_stored_expiry(self, oauth_service):
        """续期成功后新令牌和新过期时间一起落盘，下次重启照样按时续。"""
        from mcp.shared.auth import OAuthToken

        oauth_service.save("feishu", _login_payload())
        storage = oauth_service.storage("feishu")
        await storage.set_tokens(OAuthToken(access_token="access-2", token_type="Bearer", expires_in=3600, refresh_token="refresh-2"))
        stored = oauth_service.load("feishu")
        assert stored["tokens"]["access_token"] == "access-2"
        assert stored["metadata"]["token_endpoint"] == FEISHU_METADATA["token_endpoint"]
        assert stored["expires_at"] > 0
