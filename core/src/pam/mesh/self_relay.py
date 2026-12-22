# 本机核自助开中继（J4'）：电脑上的 Familiar 只听本机回环时，手机不在同一网络要经中继才连得进来。
# 地址和 /join 的登记口令都在 <数据目录>/familiar.env（配置表 docs/config-table.md：PAM_RELAY_URL / PAM_RELAY_JOIN_TOKEN）：写了就用，没写用配置表默认值，没有优先级叠加；
#   设置 › 设备 › 高级 里的「自建连接地址」（RPC relay.custom.set）改的就是这个文件里的这两行，清空 = 删掉这两行（回到默认）。口令没有默认值：没写就不带口令，中继会拒绝（官方安装包打包时已把它写进默认配置文件）。
# 默认开（11-13 用户：「在外面也能连回电脑不是默认的功能吗？」）：没配 relay_url、没有 https 公网入口、不是只局域网、用户没关过时，
# serve() 起来后 auto_enable() 自动登记并连出，不弹询问；中继只转 Noise 密文（relay_link.py），看不到内容。
# 设置 › 设备 的开关调 relay.disable 后记 kv relay.self_off，之后不再自动开；relay.enable 清掉它。[gateway] relay_auto = false 整个不自动（测试用）。
# 登记走 relay/worker.js 的配对端点：POST <relay>/join（X-Platform-Token）拿接入码 → POST <relay>/register?code= {host_id, pubkey, ts, sig, sig_pub} 换 relay_token。
# 签名（D2）：用本机 <data_dir>/keys/relay_sign_ed25519.key（0600，Ed25519）对 `${code}|${host_id}|${ts}` 签名，中继验签后才发令牌
#   —— 只带 host_id + pubkey 时中继只能证明「这两个数自洽」，谁都能造一对数去占 host_id。pubkey 仍是 Noise 身份键（host_id 由它派生），
#   签名键用途不同，另发 sig_pub 字段让中继验；ts 是发送时刻的秒，中继允许 ±300s（本机时钟跑偏会得到 400 bad signature）。
# 令牌存 <data_dir>/secrets/relay.token（0600），地址存 kv relay.self_url，令牌属于哪个中继存 kv relay.self_token_for；重启照常连，关掉后令牌留着（中继一个 host_id 只能登记一次）。
# config.toml 自己配了 relay_url 的（服务器）不归这里管：relay.enable / relay.disable 返回 configured。
# 用法：app.self_relay.status()；await app.self_relay.enable(url)；await app.self_relay.disable()；serve() 里 attach(gw, stop) / start_auto(jm, stop) / cancel()
from __future__ import annotations

import asyncio
import base64
import ipaddress
import logging
import os
import re
import time
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import aiohttp
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ..base import oscompat
from ..conf import config_table, familiar_env
from ..jobs import bg
from .relay_link import relay_connector, relay_routes

if TYPE_CHECKING:
    from ..app import App
    from ..entry.gateway import Gateway
    from .relay_link import RelayLink

log = logging.getLogger("pam.relay")
KV_URL, KV_TOKEN_FOR, KV_OFF = "relay.self_url", "relay.self_token_for", "relay.self_off"
KEY_URL, KEY_TOKEN, KEY_BACKUP = "PAM_RELAY_URL", "PAM_RELAY_JOIN_TOKEN", "PAM_RELAY_BACKUP_URLS"  # familiar.env 里的变量名（配置表）
TIMEOUT_S = 15
AUTO_RETRY_S = (30, 120, 600)  # 自动登记失败（中继连不上、限流）后隔多久再试，最后一档一直用
# 中继下发的 relay_token：v2 起是 `v2.` + 64 位十六进制（relay-hardening.md §3 的版本前缀 + 域分隔，可无停机轮换）；
# 老中继（或轮换期还没升级的一侧）仍是裸 64 位十六进制——两种都收，写进文件照样当请求参数用。
TOKEN_RE = re.compile(r"^(?:v2\.)?[0-9a-f]{64}$")
SIGN_KEY = "relay_sign_ed25519.key"  # 登记签名私钥（与本机 Noise 身份键分开：那把是 X25519，只能做握手不能签名）


def _b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


class SignKey:
    """本机登记签名密钥。第一次要用时生成 <data_dir>/keys/relay_sign_ed25519.key（0600，32 字节种子）。
    丢了只会让下一次登记重新生成一把：中继只按 host_id 认机器，签名键不参与身份派生（host_id 仍来自 Noise 公钥）。"""

    def __init__(self, data_dir):
        self.path = data_dir / "keys" / SIGN_KEY
        seed = self.path.read_bytes() if self.path.is_file() else b""
        if len(seed) != 32:  # 文件坏了：先留一份 .bad 再换新的，别静默覆盖掉可能还能救的东西
            if self.path.is_file():
                try:
                    oscompat.write_atomic(self.path.with_name(self.path.name + ".bad"), seed, mode=0o600)
                except OSError:
                    pass
                log.warning("登记签名密钥长度不对（%d 字节），已重新生成", len(seed))
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            seed = os.urandom(32)
            oscompat.write_atomic(self.path, seed, mode=0o600)
        self._key = Ed25519PrivateKey.from_private_bytes(seed)
        self.pub = self._key.public_key().public_bytes_raw()

    def sign(self, msg: str) -> str:
        return _b64u(self._key.sign(msg.encode("utf-8")))

    @property
    def pub_b64(self) -> str:
        return _b64u(self.pub)


class RelayError(Exception):
    def __init__(self, code: str, msg: str):
        super().__init__(msg)
        self.code = code


def check_url(raw: str) -> str:
    """只收 https 中继地址（本机回环可用 http，测试和自建中继调试用）；不带账号、查询、片段与路径。"""
    url = str(raw or "").strip().rstrip("/")
    u = urlsplit(url)
    if not u.hostname or u.username or u.password or u.query or u.fragment or u.path not in ("", "/"):
        raise RelayError("bad_request", "远程连接地址要写成 https://域名")
    loopback = u.hostname == "localhost"
    try:
        loopback = loopback or ipaddress.ip_address(u.hostname).is_loopback
    except ValueError:
        pass
    if u.scheme != "https" and not (u.scheme == "http" and loopback):
        raise RelayError("bad_request", "远程连接地址要用 https")
    return url


def resolve_url(app: "App") -> tuple[str, str]:
    """(登记用的中继地址, 来源 file / default)：familiar.env 里写了就是它，没写是配置表默认值。写了但不合格抛 RelayError（不悄悄改用默认的官方地址）。"""
    return check_url(familiar_env.get(KEY_URL, app.cfg.data_dir)), familiar_env.source(KEY_URL, app.cfg.data_dir)


def backup_urls(app: "App") -> list[str]:
    """familiar.env 的 PAM_RELAY_BACKUP_URLS：同一个中继的备用域名（空格 / 逗号分隔），只用来在名册里多给客户端几条入口（客户端挑最快的），
    本机服务不为它们另开连接（同一个 Worker 的另一个域名，进的是同一个房间）。不合格的、重复的、和当前主地址相同的跳过，不影响主地址；没写 = 空。"""
    out: list[str] = []
    main = str(app.cfg.relay_url or "").rstrip("/")
    for raw in familiar_env.get(KEY_BACKUP, app.cfg.data_dir).replace(",", " ").split():
        try:
            u = check_url(raw)
        except RelayError:
            log.warning("PAM_RELAY_BACKUP_URLS 里有不合格的地址，已跳过")
            continue
        if u != main and u not in out:
            out.append(u)
    return out


def join_token(app: "App") -> str:
    """/join 的 X-Platform-Token：familiar.env 的 PAM_RELAY_JOIN_TOKEN（没写 = 空：仓库里没有默认口令）。"""
    return familiar_env.get(KEY_TOKEN, app.cfg.data_dir)


class SelfRelay:
    def __init__(self, app: "App", db, cfg, bus):
        self.app, self.db, self.cfg, self.bus = app, db, cfg, bus
        self.managed = False  # 当前 cfg.relay_url 是不是这里开的
        self.link: "RelayLink | None" = None
        self.task: asyncio.Task | None = None
        self._gw: "Gateway | None" = None
        self._stop: asyncio.Event | None = None

    def adopt(self) -> None:
        cfg, url = self.cfg, self.db.kv_get(KV_URL) or ""
        if not cfg.relay_url and url and self.token_file.is_file():
            cfg.relay_url, cfg.relay_token_file, self.managed = url, str(self.token_file), True

    @property
    def token_file(self):
        return self.cfg.data_dir / "secrets" / "relay.token"

    def _has_https_entry(self) -> bool:
        return any(u.startswith("https://") for u in self.cfg.internet_url.split(","))

    def off_by_user(self) -> bool:
        """用户关过：新版记 kv relay.self_off；旧版关掉时只清地址、令牌留着，同样当关过。"""
        return bool(self.db.kv_get(KV_OFF)) or (not self.db.kv_get(KV_URL) and self.token_file.is_file())

    def status(self) -> dict:
        cfg, ws, d = self.cfg, self.link.ws if self.link else None, self.cfg.data_dir
        try:
            suggested, source, error = *resolve_url(self.app), ""
        except RelayError as e:  # familiar.env 里写的地址不合格：不连、不悄悄改用默认，界面提示地址不对
            suggested, source, error = "", "file", e.code
        # available：这台的开关能不能由用户开关（配置文件管着中继、或有自己的 https 公网入口时不需要也不显示）
        return {"relay_url": cfg.relay_url, "managed": self.managed, "configured": bool(cfg.relay_url and not self.managed),
                "suggested": suggested, "source": source, "error": error, "custom": familiar_env.explicit(KEY_URL, d) or "",
                "custom_key": bool(familiar_env.explicit(KEY_TOKEN, d)), "connected": bool(ws is not None and not ws.closed),
                "available": not (cfg.relay_url and not self.managed) and not self._has_https_entry(),
                "entry": f"{cfg.relay_url}/h/{self.app.keys.host_id}" if cfg.relay_url else ""}

    def start_auto(self, jm, stop: asyncio.Event):
        """默认开（拍式循环，登记名 self_relay_auto）：条件满足就登记 familiar.env 里的（没写是默认）中继并连出；失败按 AUTO_RETRY_S 退避重试，直到成功、条件不满足或 stop。"""
        self._auto_tries, self._auto_first, self.auto_enabled = 0, True, False
        return jm.loop("self_relay_auto", self._auto_beat, every_s=1, stop=stop)

    async def auto_enable(self, stop: asyncio.Event) -> bool:
        """起上面那条循环并等它结束；返回是否开了（命令行 / 测试用，网关里直接 start_auto）。"""
        await self.start_auto(self.app.job_manager, stop)
        return self.auto_enabled

    async def _auto_beat(self):
        """一拍：试一次。返回 bg.END（开了 / 重试也不会好 / 条件不满足）或下一拍等多久。"""
        cfg = self.cfg
        if self._auto_first:
            self._auto_first = False
            await self._follow_file()
        if (not cfg.relay_auto or cfg.relay_url or self._has_https_entry() or self.off_by_user()
                or self.app.access.mode() == "lan"):
            return bg.END
        try:
            await self.enable(resolve_url(self.app)[0], by_user=False)
            log.info("已自动连上中继 %s", cfg.relay_url)
            self.bus.emit("network.updated", {"mode": self.app.access.mode()})
            self.auto_enabled = True
            return bg.END
        except RelayError as e:
            if e.code in ("bad_request", "configured", "relay_claimed"):  # 重试也不会好：记日志，留给用户在设备页处理
                log.warning("自动连中继没成：%s %s", e.code, e)
                return bg.END
            log.info("自动连中继没成，稍后再试：%s %s", e.code, e)
        wait = AUTO_RETRY_S[min(self._auto_tries, len(AUTO_RETRY_S) - 1)]
        self._auto_tries += 1
        return wait

    async def _follow_file(self) -> None:
        """familiar.env 里写了中继地址、而之前（默认 / 以前的写法）登记的是另一个：启动时换过去（用户改了文件就换掉）；换不过去保持原样、记日志。"""
        try:
            want, src = resolve_url(self.app)
        except RelayError as e:
            log.warning("familiar.env 里的中继地址不合法，继续用原来的：%s", e)
            return
        if src != "file" or not self.managed or self.cfg.relay_url == want or self.off_by_user():
            return
        try:
            await self.enable(want, by_user=False)
            log.info("familiar.env 指定了中继，已改连 %s", want)
        except RelayError as e:
            log.warning("familiar.env 指定的中继 %s 没连上，继续用 %s：%s", want, self.cfg.relay_url, e)

    # ---------- 连出 ----------
    def attach(self, gw: "Gateway", stop: asyncio.Event) -> None:
        self._gw, self._stop = gw, stop
        self._spawn()

    def _spawn(self) -> None:
        cfg = self.cfg
        if self._gw is None or self._stop is None or not cfg.relay_active:  # 有 https 公网入口时不连（config.relay_active）
            return
        from .relay_link import RelayLink

        self.link = RelayLink(self._gw)
        self.task = self.link.start(self.app.job_manager, self._stop)

    def cancel(self) -> None:
        if self.task:
            self.task.cancel()
        self.task = self.link = None

    # ---------- 开关 ----------
    async def enable(self, raw_url: str, by_user: bool = True) -> dict:
        url, cfg = check_url(raw_url), self.cfg
        if cfg.relay_url and not self.managed:
            raise RelayError("configured", "这台 Familiar 的远程连接由配置文件管理")
        if not (self.token_file.is_file() and self.db.kv_get(KV_TOKEN_FOR) == url):
            token = await self._register(url)
            self.token_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            tmp = self.token_file.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as w:
                w.write(token)
            tmp.replace(self.token_file)
            self.db.kv_set(KV_TOKEN_FOR, url)
        self.db.kv_set(KV_URL, url)
        if by_user:
            self.db.kv_set(KV_OFF, None)
        self.cancel()
        cfg.relay_url, cfg.relay_token_file, self.managed = url, str(self.token_file), True
        self._spawn()
        return self.status()

    async def set_custom(self, raw_url: str, key: str | None = None) -> dict:
        """设置页「自建连接地址」：把地址写进 familiar.env 的 PAM_RELAY_URL（空 = 删掉这行，回到默认）并让它立刻生效——重新登记 + 重连；
        登记不成就把文件还原、原来的连接不动，抛 RelayError（code 给界面说原因）。用户关着开关时只保存、不连。key = PAM_RELAY_JOIN_TOKEN（自建中继设了才需要；None = 不动，空串 = 删掉这行）。"""
        cfg, d = self.cfg, self.cfg.data_dir
        if cfg.relay_url and not self.managed:
            raise RelayError("configured", "这台 Familiar 的远程连接由配置文件管理")
        url = check_url(raw_url) if str(raw_url or "").strip() else ""
        token = None if key is None else str(key).strip()
        if token and (err := config_table.validate_value(KEY_TOKEN, token)):
            raise RelayError("bad_request", f"访问口令{err}")
        old = {KEY_URL: familiar_env.explicit(KEY_URL, d), KEY_TOKEN: familiar_env.explicit(KEY_TOKEN, d)}
        familiar_env.update(d, {KEY_URL: url or None, **({} if token is None else {KEY_TOKEN: token or None})})
        try:
            if not (self.off_by_user() or self._has_https_entry() or self.app.access.mode() == "lan"):
                await self.enable(resolve_url(self.app)[0], by_user=False)
        except RelayError:
            familiar_env.update(d, old)
            raise
        return self.status()

    async def disable(self) -> dict:
        cfg = self.cfg
        if cfg.relay_url and not self.managed:
            raise RelayError("configured", "这台 Familiar 的远程连接由配置文件管理")
        self.cancel()
        self.db.kv_set(KV_URL, None)
        self.db.kv_set(KV_OFF, "1")  # 用户关的：之后启动不再自动开
        if self.managed:
            cfg.relay_url, cfg.relay_token_file, self.managed = "", "", False
        return self.status()

    async def _register(self, url: str) -> str:
        keys, last = self.app.keys, None
        try:  # 之前登记过（同一台、换了中继地址的记录）：带上原来的令牌，中继允许换码重新登记
            prev = self.token_file.read_text(encoding="utf-8").strip()
        except OSError:
            prev = ""
        for route in relay_routes(self.cfg):
            try:
                async with aiohttp.ClientSession(connector=relay_connector(route), timeout=aiohttp.ClientTimeout(total=TIMEOUT_S)) as s:
                    async with s.post(url + "/join", headers={"X-Platform-Token": join_token(self.app)}) as r:
                        if r.status != 200:
                            raise RelayError("relay_refused", f"远程连接服务不接受登记（/join {r.status}）")
                        code = (await r.json(content_type=None)).get("code") or ""
                    # 每次拿到新码现签：签名绑死这个一次性 code（拿去别的码上无效）和 ts（中继只认 ±300s 内）
                    sign_key = SignKey(self.cfg.data_dir)
                    ts = str(int(time.time()))
                    body = {"host_id": keys.host_id, "pubkey": keys.pub_b64, "ts": ts,
                            "sig": sign_key.sign(f"{code}|{keys.host_id}|{ts}"), "sig_pub": sign_key.pub_b64,
                            **({"prev_token": prev} if prev else {})}
                    async with s.post(url + "/register", params={"code": code}, json=body) as r:
                        if r.status == 400:
                            why = (await r.text())[:80].strip()
                            if "signature" in why:
                                # 这一版客户端已经带签名，中继还说签名不对：只可能是本机时钟跑偏（超出 ±300s）或密钥文件被换过
                                raise RelayError("relay_refused", "远程连接服务不认登记签名（检查本机时钟是否准确）")
                            raise RelayError("relay_refused", f"远程连接服务不接受登记（/register 400 {why}）")
                        if r.status == 409:
                            raise RelayError("relay_claimed", "这台电脑已在这个远程连接服务登记过，但本机找不到当时的令牌")
                        if r.status != 200:
                            raise RelayError("relay_refused", f"远程连接服务不接受登记（/register {r.status}）")
                        token = str((await r.json(content_type=None)).get("relay_token") or "")
                if not TOKEN_RE.match(token):
                    raise RelayError("relay_refused", "远程连接服务没有给出令牌")
                return token
            except RelayError:
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as e:
                last = e
                log.info("登记中继失败（经 %s）：%r", "代理" if route else "直连", e)
        raise RelayError("relay_unreachable", f"连不上远程连接服务：{type(last).__name__}")


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("relay.adopt", "U07-transport-mesh", "recover", "self_relay.adopt", after=("familiar_env.seed",)),
            Service("relay.attach", "U07-transport-mesh", "background", lambda app, ctx: app.self_relay.attach(ctx.gw, ctx.stop), kind="loop",
                    stop="self_relay.cancel", needs_gateway=True),
            Service("relay.auto", "U07-transport-mesh", "background", lambda app, ctx: app.self_relay.start_auto(ctx.jm, ctx.stop), after=("relay.attach",), kind="loop", needs_gateway=True)]
