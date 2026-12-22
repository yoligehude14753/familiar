# 飞书连接器的登录：抄的是 lark-cli（larksuite/cli，MIT）里 app_registration.go + device_flow.go 的那套协议，没有改协议、也没有自己发明流程。
# 三步都是飞书开放平台上的公开 HTTP 接口（2026-12-03 实测 accounts.feishu.cn 可达、begin 返回 200）：
#   ① 建应用：POST /oauth/v1/app/registration  action=begin（archetype=PersonalAgent）→ 拿到 device_code 和授权页
#              用户在浏览器里点一次确认后，POST 同一个地址 action=poll → 拿到 client_id / client_secret
#   ② 用户授权：POST /oauth/v1/device_authorization（Basic client_id:client_secret）→ 第二个授权页
#   ③ 换令牌：POST /oauth/v3/token  grant_type=device_code → access_token + refresh_token
# 之所以不用 mcp.feishu.cn：那是飞书的远程 MCP，个人账号在它的授权页就被拒（「飞书个人用户无法使用飞书 MCP」）。
# 之所以不装 lark-cli：它只是上面三个接口的 Go 客户端，协议在 HTTP 层，我们在 Core 里直接说就行（LangBot / MuseBot 也是各自用官方 SDK 直连）。
# 令牌存在 <数据目录>/lark_auth.json（0600）；续期用 refresh_token 打 /oauth/v3/token（grant_type=refresh_token）。
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import httpx

ACCOUNTS = "https://accounts.feishu.cn"
OPEN = "https://open.feishu.cn"
REGISTRATION = f"{ACCOUNTS}/oauth/v1/app/registration"
DEVICE_AUTHORIZATION = f"{ACCOUNTS}/oauth/v1/device_authorization"
TOKEN = f"{ACCOUNTS}/oauth/v3/token"
AUTH_FILE = "lark_auth.json"
# 建应用这一步的协议参数，照抄 lark-cli
BEGIN_FORM = {
    "action": "begin",
    "archetype": "PersonalAgent",
    "auth_method": "client_secret",
    "request_user_info": "open_id tenant_brand",
}
DEFAULT_INTERVAL_S = 5
DEFAULT_EXPIRE_S = 600
# 登录时一次要齐：续期 + 读消息 + 读文档 + 发消息（新应用若是固定权限集，多要会被 invalid_scope 拒，
# begin_device_authorization 会退回只留 offline_access，此时飞书工具会提示缺权限）
DEFAULT_SCOPE = "im:message:readonly im:message docx:document:readonly offline_access"


class LarkAuthError(RuntimeError):
    """登录流程里的可展示错误（飞书返回的 error / 网络不通）。"""


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=20.0)


def _error_text(data: dict) -> str:
    return str(data.get("error_description") or data.get("error") or "飞书没有给出原因")


async def begin_registration() -> dict:
    """① 建应用：返回 {device_code, user_code, verification_url, expires_in, interval}。
    verification_url 是飞书开放平台的通用确认页（open.feishu.cn/page/launcher?user_code=...），不是 CLI 专属页。"""
    async with _client() as client:
        response = await client.post(REGISTRATION, data=BEGIN_FORM)
    try:
        data = response.json()
    except ValueError:
        raise LarkAuthError(f"飞书返回的不是 JSON（HTTP {response.status_code}）") from None
    if response.status_code >= 400 or "error" in data:
        raise LarkAuthError(_error_text(data))
    device_code = str(data.get("device_code") or "")
    verification_url = str(data.get("verification_uri_complete") or data.get("verification_uri") or "")
    if not device_code or not verification_url:
        raise LarkAuthError("飞书没有返回 device_code / 授权地址")
    return {
        "device_code": device_code,
        "user_code": str(data.get("user_code") or ""),
        "verification_url": verification_url,
        "expires_in": int(data.get("expire_in") or data.get("expires_in") or DEFAULT_EXPIRE_S),
        "interval": int(data.get("interval") or DEFAULT_INTERVAL_S),
    }


async def poll_registration(device_code: str) -> dict:
    """① 建应用：用户确认后返回 {state:'pending'|'done'|'denied'|'expired', client_id, client_secret}。
    照抄 lark-cli 的轮询语义：authorization_pending / slow_down 继续等，access_denied / expired_token 终止。"""
    async with _client() as client:
        response = await client.post(REGISTRATION, data={"action": "poll", "device_code": device_code})
    try:
        data = response.json()
    except ValueError:
        raise LarkAuthError(f"飞书返回的不是 JSON（HTTP {response.status_code}）") from None
    code = str(data.get("error") or "")
    if code == "authorization_pending":
        return {"state": "pending"}
    if code == "slow_down":
        return {"state": "pending", "slow_down": True}
    if code == "access_denied":
        return {"state": "denied"}
    if code in ("expired_token", "invalid_grant"):
        return {"state": "expired"}
    if code:
        raise LarkAuthError(_error_text(data))
    client_id = str(data.get("client_id") or "")
    client_secret = str(data.get("client_secret") or "")
    if not client_id or not client_secret:
        return {"state": "pending"}
    user_info = data.get("user_info") if isinstance(data.get("user_info"), dict) else {}
    return {"state": "done", "client_id": client_id, "client_secret": client_secret,
            "open_id": str(user_info.get("open_id") or ""), "tenant_brand": str(user_info.get("tenant_brand") or "")}


async def begin_device_authorization(client_id: str, client_secret: str, scope: str = DEFAULT_SCOPE) -> dict:
    """② 用户授权：返回 {device_code, verification_url, expires_in, interval, scope}。
    应用没有开通某些权限时飞书会回 invalid_scope：退回只要 offline_access 再来一次，登录不至于直接失败。"""
    requested = scope
    if "offline_access" not in scope:
        scope = f"{scope} offline_access".strip()
    try:
        result = await _device_authorization(client_id, client_secret, scope)
    except LarkAuthError as error:
        if requested == "offline_access" or "scope" not in str(error).lower():
            raise
        result = await _device_authorization(client_id, client_secret, "offline_access")
        result["scope_ok"] = False
    result["scope"] = scope if result.get("scope_ok", True) else "offline_access"
    result.pop("scope_ok", None)
    return result


async def _device_authorization(client_id: str, client_secret: str, scope: str) -> dict:
    """设备码授权这一次请求本身（begin_device_authorization 会按需要重试）。"""
    async with _client() as client:
        response = await client.post(DEVICE_AUTHORIZATION, data={"client_id": client_id, "scope": scope},
                                     auth=(client_id, client_secret))
    try:
        data = response.json()
    except ValueError:
        raise LarkAuthError(f"飞书返回的不是 JSON（HTTP {response.status_code}）") from None
    if response.status_code >= 400 or "error" in data:
        raise LarkAuthError(_error_text(data))
    verification_url = str(data.get("verification_uri_complete") or data.get("verification_uri") or "")
    if not verification_url:
        raise LarkAuthError("飞书没有返回授权地址")
    return {"device_code": str(data.get("device_code") or ""), "verification_url": verification_url,
            "expires_in": int(data.get("expires_in") or 240), "interval": int(data.get("interval") or DEFAULT_INTERVAL_S)}


async def poll_token(client_id: str, client_secret: str, device_code: str) -> dict:
    """③ 换令牌：{state:'pending'|'done'|'denied'|'expired', tokens:{...}}。"""
    form = {"grant_type": "urn:ietf:params:oauth:grant-type:device_code", "device_code": device_code,
            "client_id": client_id, "client_secret": client_secret}
    async with _client() as client:
        response = await client.post(TOKEN, data=form)
    try:
        data = response.json()
    except ValueError:
        raise LarkAuthError(f"飞书返回的不是 JSON（HTTP {response.status_code}）") from None
    code = str(data.get("error") or "")
    if code == "authorization_pending":
        return {"state": "pending"}
    if code == "slow_down":
        return {"state": "pending", "slow_down": True}
    if code == "access_denied":
        return {"state": "denied"}
    if code in ("expired_token", "invalid_grant"):
        return {"state": "expired"}
    if code or not data.get("access_token"):
        raise LarkAuthError(_error_text(data))
    return {"state": "done", "tokens": data}


async def refresh(client_id: str, client_secret: str, refresh_token: str) -> dict:
    """续期：和 lark-cli 一样用 refresh_token 打同一个换令牌接口。"""
    form = {"grant_type": "refresh_token", "refresh_token": refresh_token,
            "client_id": client_id, "client_secret": client_secret}
    async with _client() as client:
        response = await client.post(TOKEN, data=form)
    data = response.json() if response.content else {}
    if response.status_code >= 400 or "error" in data:
        raise LarkAuthError(_error_text(data) if isinstance(data, dict) else f"HTTP {response.status_code}")
    return data


# ---------- 令牌存取 ----------

class LarkStore:
    """<数据目录>/lark_auth.json：{app:{client_id,client_secret}, user:{open_id}, tokens:{access_token,refresh_token,expires_at,scope}}。"""

    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / AUTH_FILE

    def load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        temporary.chmod(0o600)
        os.replace(temporary, self.path)

    def save_login(self, client_id: str, client_secret: str, open_id: str, tokens: dict) -> None:
        expires_at = time.time() + int(tokens.get("expires_in") or 0) if tokens.get("expires_in") else None
        self.write({"app": {"client_id": client_id, "client_secret": client_secret},
                    "user": {"open_id": open_id},
                    "tokens": {**{k: tokens.get(k) for k in ("access_token", "refresh_token", "scope", "token_type")},
                               "expires_at": expires_at},
                    "saved_at": time.time()})

    def connected(self) -> bool:
        return bool(self.load().get("tokens", {}).get("access_token"))

    def forget(self) -> None:
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass

    def public(self) -> dict[str, Any]:
        """给界面的：不吐令牌。"""
        data = self.load()
        tokens = data.get("tokens") or {}
        return {"connected": bool(tokens.get("access_token")), "open_id": str((data.get("user") or {}).get("open_id") or "")}


# ---------- 一次登录的状态机（只放内存，Core 重启就重来；前端每 2 秒推进一步） ----------
# 飞书的「建应用」和「授权权限」是两个页面、两次确认，所以分两段：register → authorize。
_LOGIN: dict[str, dict] = {}


def login_reset() -> None:
    _LOGIN.clear()


def login_stage() -> str:
    return str(_LOGIN.get("stage") or "")


async def login_begin() -> dict:
    """点「连接」：开始建应用，返回要打开的飞书确认页。"""
    _LOGIN.clear()
    started = await begin_registration()
    _LOGIN.update({"stage": "register", "device_code": started["device_code"],
                   "expires_at": time.time() + started["expires_in"]})
    return {"state": "pending", "step": "register", "open_url": started["verification_url"],
            "user_code": started["user_code"], "expires_in": started["expires_in"]}


async def login_step(data_dir: Path) -> dict:
    """前端轮询：推进一步。返回 {state: pending|authorize|done|denied|expired|idle, open_url?}。
    authorize 表示「飞书已经建好应用，现在要让用户确认权限」，open_url 是第二个确认页。"""
    stage = login_stage()
    if not stage:
        return {"state": "idle"}
    if time.time() > float(_LOGIN.get("expires_at") or 0):
        _LOGIN.clear()
        return {"state": "expired"}
    if stage == "register":
        result = await poll_registration(str(_LOGIN["device_code"]))
        if result["state"] == "pending":
            return {"state": "pending", "step": "register"}
        if result["state"] in ("denied", "expired"):
            _LOGIN.clear()
            return {"state": result["state"]}
        authorized = await begin_device_authorization(result["client_id"], result["client_secret"])
        _LOGIN.update({"stage": "authorize", "client_id": result["client_id"], "client_secret": result["client_secret"],
                       "open_id": result.get("open_id", ""), "device_code": authorized["device_code"],
                       "expires_at": time.time() + authorized["expires_in"]})
        return {"state": "authorize", "step": "authorize", "open_url": authorized["verification_url"]}
    if stage == "authorize":
        result = await poll_token(str(_LOGIN["client_id"]), str(_LOGIN["client_secret"]), str(_LOGIN["device_code"]))
        if result["state"] == "pending":
            return {"state": "pending", "step": "authorize"}
        if result["state"] in ("denied", "expired"):
            _LOGIN.clear()
            return {"state": result["state"]}
        tokens = result["tokens"]
        store = LarkStore(data_dir)
        store.save_login(str(_LOGIN["client_id"]), str(_LOGIN["client_secret"]), str(_LOGIN.get("open_id") or ""), tokens)
        _LOGIN.clear()
        return {"state": "done", "open_id": store.public()["open_id"]}
    _LOGIN.clear()
    return {"state": "idle"}
