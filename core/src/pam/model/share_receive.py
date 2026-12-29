# 共享算力·接收方（proto/CONTRACT.md「共享算力 v1」接收方 HTTP）：拿别人给的口令去中继兑换，得到绑定本机设备的会话 token。
# 分享方给的一般是一条一次性算力链接 https://<站点>/s#FAMILIAR-…（默认 30 天到期，也有的长期有效）：整条粘进来就行，
#   口令取法见 find_code（链接、familiar://share?code=… 深链、光口令都认）；一条链接只给一台设备，兑过的人再兑拿回同一份授权。
# token 只存在 Core（model_sources 用同一套 ChaCha20-Poly1305 封存），作为「设置 › 模型」里 type=share 的来源参与使用顺序：
# 每次请求按设备密钥签名（Provider.sign），额度用完 / 分享方不在线时冷却这条来源立刻用下一个（Provider.cool），被踢、撤销、过期时标出来要重新输口令。
# 设备密钥 <data_dir>/keys/share_ed25519.key（32 字节 Ed25519 种子，0600），分享方 Core 用同一把。通道地址见 share_relay.py（familiar.env 的 PAM_SHARE_RELAY_URL）。
# 用法：r = ShareRelay(app)；await r.redeem(code, name)；r.signer(token) / cool_policy(...) 交给 Provider。
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Callable
from urllib.parse import unquote, urlsplit

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ..base import locale
from ..compute_share import codes as _codes
from . import share_relay

log = logging.getLogger("pam.share_receive")

if TYPE_CHECKING:
    from ..app import App

# 口令的常量与归一化只有一处来源：pam.compute_share.codes（它读 proto/codes.json 生成的随包数据）。
# 这里保留同名别名只是为了不动调用点，不再自己写一份字母表 / 前缀 / 长度。
CROCKFORD = _codes.ALPHABET
PREFIX = _codes.PREFIX
BODY_LEN = _codes.BODY_LEN
GROUP = _codes.GROUP
# 会话已经不能用、要重新输口令的错误码（CONTRACT：invalid_token / revoked / kicked / expired）
DEAD = {"invalid_token", "revoked", "kicked", "expired"}
CN_TZ = timezone(timedelta(hours=8))  # daily_tokens 按 Asia/Shanghai 自然日
TIMEOUT = 20
RETRY_S = (0.5, 1.5)  # 连不上 / 超时 / 网关 5xx 时重试 2 次的间隔
# 用户点着按钮在等的（兑换 / 预览 / 确认加入）：连重试合计不超过这么久，要比端上的请求超时（30 s）短，
# 否则端上先超时，只剩一个一闪而过的提示，按钮转一圈恢复原样，用户不知道差哪一步
INTERACTIVE_S = 24.0
# 单次「连上」最多等这么久：国内直连 CF 约三分之一请求连不上，卡 20 秒才放弃，24 秒的窗口里只够试一次；6 秒没连上就换下一次，窗口里能试 3 次
CONNECT_S = 6.0
# 通道允许签名时间差 300 秒（relay/share/worker.js SKEW）；比它小一截（留给网络来回）才算「这台电脑的时间真不准」
CLOCK_SKEW_S = 240.0
UNREACHABLE = "连不上通道，请检查网络后重试"
CLOCK_OFF = "Agent Computer 的日期和时间不准，请在系统设置里开启自动校时后重试。"
SLOW = "通道 {0} 秒没回应"  # 怎么办由端上按 code（timeout）接着说


class ShareError(ValueError):
    def __init__(self, code: str, message: str, status: int | None = None):
        super().__init__(message)
        self.code, self.status = code, status
        self.reason: str | None = None  # owner_limit 的细分原因码（见 OWNER_REASONS）
        self.expires_at: float | None = None  # pending：等分享方同意到什么时候（秒）


def norm_code(code: str) -> str | None:
    """CONTRACT norm(code)：去空白和 -、大写、去前缀、O→0、I/L→1，剩 BODY_LEN 位 Crockford；不合格返回 None。

    实现直接委托给 pam.compute_share.codes.norm（按契约 normalize 数组的顺序执行），这里不再抄一份。
    """
    try:
        return _codes.norm(code)
    except ValueError:
        return None


def pretty_code(code: str) -> str:
    n = norm_code(code)
    return PREFIX + "-" + "-".join(n[i:i + GROUP] for i in range(0, BODY_LEN, GROUP)) if n else str(code)


# 链接里的口令：官方口令页 <站点>/s#<口令>（分享方 Core 的 share.create 直接给出这条）、
#   深链 familiar://share?code=<口令>；后面可能还跟着 &from=… / &amt=…（都在 # 后面，不发给服务器）。
_IN_LINK = re.compile(r"(?:#|[?&]code=)([^&#\s]+)", re.I)
# 一段话里断词用：中文标点 / 引号 / 括号都算隔开
_SPLIT = re.compile(r"[\s,，、。;；:：!！?？\"'“”‘’()（）\[\]【】<>《》]+")
# 最后一招：直接在整段文字里按口令形状扫（同 web findCode / Android ShareCode.find / macOS FirstOpen.codePattern）。
# 前缀是本档前缀 + 历史前缀（长度降序，长的先试），组间只认连字符变体 —— 屏 / 转发文本里常见 U+2011 与全角 －，
# 它们既不是 _SPLIT 的断点、也不该让整段匹配失败。连字符字符类与 ops/ci/gen_codes.py 的 SEP_CLASS 一致。
# 组间分隔里**没有空白**（SEP_CLASS 有、这里故意不要）：真实口令的分组只可能是连字符，而一句话里的四个英文单词
# （Familiar will work fine when used）会被「空白也算分隔」读成 FAMILIAR-W111-W0RK-F1NE-WHEN。
# 手打空格的形态（familiar x524 0mva c7w1 e2qa）不靠这一招：find_code 第一行 norm_code 就把空白全去掉命中了。
_SEP = r"[\-\u2010-\u2013\u2212\uFF0D]"
# 前缀前后不能紧贴字母数字：XFAMILIAR-… 里的 FAMILIAR-… 不是用户的口令（拼在别的词里的不算）
_CODE_SHAPE = re.compile(
    r"(?<![0-9A-Za-z])(?:" + "|".join(re.escape(p) for p in _codes.all_prefixes()) + r")"
    r"(?:" + _SEP + r"*[" + CROCKFORD + r"OIL]{" + str(GROUP) + r"}){" + str(BODY_LEN // GROUP) + r"}(?![0-9A-Za-z])",
    re.I,
)
# 整段里的空白：手打空格的形态（familiar x524 0mva c7w1 e2qa）走的是下面第一条路（norm_code 去掉空白）。
_WS = re.compile(r"\s")


def _space_form_is_code_like(text: str) -> bool:
    """带空白的手打形态和一句英文在归一化层长得一模一样：去掉空白后都是 BODY_LEN 位合法字符、正好一段口令
    （FAMILIAR will work fine when → WILLWORKFINEWHEN，will→W111、work→W0RK、fine→F1NE 折完刚好对得上）。
    只能按内容分辨，判据只有一条：**带空白的形态必须有数字**。
      · 代价：80 bit 随机口令 16 位里一位数字都没有的概率约 0.25%，这 0.25% 手打成空格分组时 Core 这一侧不认。
      · 为什么不再用「压根不用折 O/I/L」兜那 0.25%：那是给散文开口子 —— 一句普通英文（如 "apps keep data safe"）
        同样一位都不用折，等于把「16 个字母的英文」全放过去；只有数字能把它和口令分开。
        （反证：FAMILIAR HKWQ PTHM RJXV BGSN 这种无数字空格形态现在 return None。）
      · 手输无数字口令由 Web 输入框负责（web/src/lib/codes.generated.ts 的 findCode 按形状扫、不做这条内容判定）；
        链接 / 连写 / 连字符形态的分组分隔明确，也没有这个歧义，不做这个检查。
    取舍：宁可让 Core 少认那 0.25%（Web 端还能兜、链接形态不受影响），也不能把一句英文当成口令发给中继。"""
    body = re.sub(r"[\s\-\u2010-\u2013\u2212\uFF0D]", "", text).upper()
    for p in _codes.all_prefixes():
        if body.startswith(p):
            body = body[len(p):]
            break
    return any(c in "0123456789" for c in body)


def find_code(text: str | None) -> str | None:
    """从用户实际拿到的整段东西里取口令，返回规范展示形（FAMILIAR-XXXX-…）；认不出返回 None。
    认：光口令、官方算力链接 https://<站点>/s#FAMILIAR-…（带 ?channel= / &from= / &amt= 也行）、
    familiar://share?code=… 深链、口令夹在一句转发话中间。分享方现在给的是整条链接，不该让用户自己剪出中间那段。
    连字符不限于 ASCII：U+2010…U+2013、U+2212、U+FF0D（全角 －）都当连字符（见 compute_share.codes._strip_space_dash），
    所以屏幕 / 转发文本里被换成 U+2011 的旧口令、全角输入法打出来的 － 都能直接命中。"""
    if not isinstance(text, str) or not text.strip():
        return None
    if c := norm_code(text):
        # 整段本身就（去掉空白后）是一段口令：带空白的是手打空格分组，和一句英文分不开，按内容再判一次
        if not _WS.search(text.strip()) or _space_form_is_code_like(text):
            return pretty_code(c)
    link = None
    for m in _IN_LINK.finditer(text):
        if c := norm_code(unquote(m.group(1))):
            link = link or pretty_code(c)
    if link:
        return link
    for piece in _SPLIT.split(text.strip()):  # 没有 # 的形状（口令被粘在一句话里、%2D 编码的旧链接）：按整块试
        if c := norm_code(unquote(piece)):
            return pretty_code(c)
    for m in _CODE_SHAPE.finditer(text):  # 整段中文邀请里口令紧贴着汉字、或夹着 &from=（_SPLIT 切不开）：按形状直接扫
        if c := norm_code(m.group(0)):
            return pretty_code(c)
    return None


def _b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


class Device:
    """本机共享算力设备密钥。device_id = base32(sha256(公钥)[:10]) 小写 16 位。"""

    def __init__(self, path: Path):
        if path.is_file() and len(path.read_bytes()) == 32:
            seed = path.read_bytes()
        else:
            from ..base import oscompat

            if path.is_file():  # 文件在但长度不对：换新密钥会让「我的分享号」变掉，先留一份 .bad 再生成，并记日志
                bad = path.with_name(path.name + ".bad")
                try:
                    oscompat.write_atomic(bad, path.read_bytes(), mode=0o600)
                except OSError:
                    log.warning("设备密钥文件损坏且备份失败：%s", path, exc_info=True)
                log.error("设备密钥文件长度不对，已备份为 %s 并重新生成；「我的分享号」会变", bad.name)
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            oscompat.write_atomic(path, os.urandom(32), mode=0o600)  # 刷盘后换名：断电后不会剩空文件、把分享号换掉
            seed = path.read_bytes()
        self._key = Ed25519PrivateKey.from_private_bytes(seed)
        self.pub = self._key.public_key().public_bytes_raw()
        self.device_id = base64.b32encode(hashlib.sha256(self.pub).digest()[:10]).decode().lower()

    def headers(self, method: str, path: str, body: bytes = b"") -> dict:
        ts, nonce = str(int(time.time())), secrets.token_hex(16)
        msg = f"familiar-share-v1\n{method.upper()}\n{path}\n{ts}\n{nonce}\n{hashlib.sha256(body).hexdigest()}"
        return {"X-Familiar-Device": self.device_id, "X-Familiar-Pub": _b64u(self.pub), "X-Familiar-Ts": ts,
                "X-Familiar-Nonce": nonce, "X-Familiar-Sig": _b64u(self._key.sign(msg.encode()))}


def clock_skew(headers) -> float | None:
    """分享通道响应头 Date 减去本机现在的秒数（正 = 本机慢）；没有 / 解析不了返回 None（没法判断就不说是时钟的事）。"""
    from email.utils import parsedate_to_datetime
    try:
        d = parsedate_to_datetime(headers.get("date") or "")
        return d.timestamp() - time.time() if d is not None else None
    except (TypeError, ValueError):
        return None


def parse_error(status: int, text: str) -> tuple[str, str, str | None]:
    """中继错误体 {"error":{"code","message","reason","type":"familiar_share"}} → (code, message, reason)；不是这个格式按 HTTP 状态给。
    reason = owner_limit 的细分原因码（分享方 Core 给的 daily_limit / total_limit / owner_quota_short），只认 OWNER_REASONS 里的码。"""
    try:
        e = json.loads(text).get("error") or {}
        if isinstance(e, dict) and e.get("code"):
            reason = e.get("reason")
            return str(e["code"]), str(e.get("message") or e["code"]), reason if reason in OWNER_REASONS else None
    except (ValueError, AttributeError):
        pass
    return f"http_{status}", f"通道返回 HTTP {status}", None


RELAY_DOWN = "共享通道暂时不可用，请稍后再试。"
# 一次性算力链接已经被别人兑换过（默认人数 1）。中继本地先拦时说「这个共享的人数满了」，分享方 Core 也会回自己的原话；
# 两种都不如直接说清该怎么办：这条链接不要再试了，找分享的人再生成一条。
ONE_SHOT_TAKEN = "一条链接只给一台设备。此链接已被使用，请对方再生成一条新链接。"
# 分享方 Core 自己判的额度类原因（429 → 中继 owner_limit + reason）：只读这个码，不读 message 里的话（规矩《共享额度兑换》漏洞 1；老版本分享方 / 通道不给码就是通用 owner_limit，不去猜）
OWNER_REASONS = ("daily_limit", "total_limit", "owner_quota_short", "no_model")


def state_code(state: str | None, reason: str | None = None) -> str | None:
    """分享来源当前状态的稳定码（给端上按码映射文案，端上不再读 state_msg 里的中文）：
    state 本身就是码，只有 owner_limit 再带 reason 细分（owner_quota_short = 剩余额度不够这次请求）；其余 = state 原样。state_msg 只作显示。"""
    return "owner_quota_short" if state == "owner_limit" and reason == "owner_quota_short" else state


def share_error_text(code: str, lang: str, reason: str | None = None) -> str:
    """只展示本地按错误码生成的说明。中继返回的原文可能包含调试信息。"""
    from .model_errors import SHARE_CODES, message

    if code == "owner_limit" and reason in OWNER_REASONS:
        code = reason
    texts = {
        "wrong_code": ("口令不对", "Check the compute code and try again."),
        "bad_code": ("口令格式不对", "Enter a valid compute link or code."),
        "no_relay": ("请在 设置 › 模型 › 共享算力 中设置通道。", "Set up a channel in Settings › Models › Shared compute."),
        "clock": (CLOCK_OFF, "The clock on the Agent Computer is off. Turn on automatic date and time and try again."),
        "unreachable": (UNREACHABLE, "Could not reach the sharing service. Check the Agent Computer’s connection and try again."),
        "relay_down": (RELAY_DOWN, "The sharing service is unavailable. Try again later."),
        "redeemers_full": (ONE_SHOT_TAKEN, "Another device has used this single-device link. Ask for a new link."),
        "pending": ("已发给对方确认，同意后自动生效", "Waiting for approval. The share will start once approved."),
        "bad_response": ("无法读取共享信息，请稍后再试。", "Could not read the share information. Try again later."),
        "owner_offline": ("分享方现在不在线", "The person sharing is offline."),
        "owner_quota_short": ("剩余额度不够这次请求", "The remaining allowance is too small for this request."),
        "kicked": ("分享方已把你移出这个共享", "You were removed from this share."),
        "revoked": ("分享方已停止这个共享", "The owner stopped sharing."),
        "daily_limit": ("今天的额度已用完", "Today’s allowance has been used up."),
        "no_model": ("分享方暂无可用模型。", "The person sharing has no available model."),
    }
    if code in texts:
        return texts[code][lang == "en"]
    return message(SHARE_CODES.get(code, "share_error"), lang)


def refine(status: int, code: str, msg: str, reason: str | None = None, *, lang: str = "zh") -> tuple[str, str]:
    """只按中继的稳定码细分原因。超时时长由本地计时生成。"""
    if code == "owner_limit" and reason in ("daily_limit", "total_limit"):
        code = reason
    if code.startswith("http_") and (status == 429 or status >= 500):
        code = "relay_down"
    if code == "timeout" and status == 0:
        return code, msg
    return code, share_error_text(code, lang, reason)


def until_tomorrow(now: float | None = None) -> float:
    """到明天 00:00（Asia/Shanghai）还有几秒。"""
    t = datetime.fromtimestamp(now or time.time(), CN_TZ)
    nxt = (t + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(60.0, (nxt - t).total_seconds())


def cool_seconds(code: str) -> float | None:
    """这条共享来源该冷却多久（None = 按普通错误处理）。冷却期间用下一个来源，到期自动切回。"""
    if code in ("daily_limit", "device_daily_limit"):
        return until_tomorrow()
    if code == "total_limit":
        return 3600.0  # 分享方可能加额度：一小时后再试；其间后台按节奏刷新额度，加了就立即解除冷却（model_sources.share_quota）
    if code in DEAD:
        return 365 * 86400.0  # 不会自己恢复：等用户重新输口令或删掉
    if code == "busy":
        return 5.0
    if code == "owner_limit":
        return 30.0
    if code in ("owner_offline", "owner_error", "owner_timeout", "relay_down"):
        return 60.0
    return None


class ShareRelay:
    def __init__(self, app: "App"):
        self.app, self.cfg = app, app.cfg
        self._device: Device | None = None
        self._transport: httpx.AsyncBaseTransport | None = None  # 测试注入
        # 到分享通道的长连接池（P15）：peek → redeem → quota 原来是三次独立的 httpx.AsyncClient，
        # 每次都要重新做一遍 TCP + TLS（国内到 CF 单次握手 1–8 秒，一条算力链接点下来白等 4–10 秒）。
        # 现在整条链接复用同一个池：同一个事件循环里的 keep-alive 连接直接接着用。
        self._client: httpx.AsyncClient | None = None
        self._client_loop: asyncio.AbstractEventLoop | None = None

    @property
    def device(self) -> Device:
        if self._device is None:  # 第一次兑换才生成密钥
            self._device = Device(self.cfg.data_dir / "keys" / "share_ed25519.key")  # 和分享方 compute_share/link.py 同一把：「我的分享号」= 这个 device_id
        return self._device

    def my_id(self) -> str | None:
        """「我的分享号」：密钥已经有了才给，读接口不建密钥（密钥由 ensure_device 在启动 / 改通道时建）。"""
        f = self.cfg.data_dir / "keys" / "share_ed25519.key"
        return self.device.device_id if self._device is not None or (f.is_file() and f.stat().st_size == 32) else None

    def ensure_device(self) -> None:
        if self.relay_url():
            self.device

    def relay_url(self) -> str:
        """通道地址（familiar.env 的 PAM_SHARE_RELAY_URL，见 share_relay.py）；写了多个只用第一个。
        没写这一行就是配置表里的默认官方分享通道：朋友给的口令就是在它上面建的，填口令那一步直接能兑换，分享方也一样默认用它；写成空 = 明确不用，回 no_relay。"""
        return share_relay.current(self.app)

    def base_url(self, relay: str) -> str:
        return f"{relay}/share/v1"  # LLMClient 拼 /chat/completions

    def _http(self) -> httpx.AsyncClient:
        """共享连接池：同一事件循环、同一个客户端；循环换了（脚本里常见的多 loop）就重建，旧的不留着漏连接。"""
        loop = asyncio.get_running_loop()
        if self._client is None or self._client_loop is not loop or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(TIMEOUT, connect=CONNECT_S), trust_env=False, transport=self._transport,
                                             limits=httpx.Limits(max_connections=8, max_keepalive_connections=4, keepalive_expiry=60))
            self._client_loop = loop
        return self._client

    async def aclose(self) -> None:
        """Core 退出 / 设置换通道时收掉连接池（没建过就什么都不做）。"""
        c, self._client, self._client_loop = self._client, None, None
        if c is not None and not c.is_closed:
            try:
                await c.aclose()
            except (httpx.HTTPError, OSError, RuntimeError):  # 关连接失败不影响任何用户可见的东西
                pass

    @staticmethod
    def _text(r: httpx.Response) -> str:
        """响应体按 UTF-8 解（错了再退 replace）：通道 / 分享方回的说明是中文，
        跟着 HTTP 头猜编码会落到 GBK 把「10 秒」这种字吞成乱码（Windows 上尤其明显）。"""
        try:
            return r.content.decode("utf-8")
        except UnicodeDecodeError:
            return r.content.decode("utf-8", "replace")

    async def _call(self, method: str, relay: str, path: str, body: dict | None = None, token: str | None = None,
                    deadline: float | None = None) -> dict:
        """deadline：loop.time() 的截止点（用户在等的调用用 INTERACTIVE_S 算），到点不再重试，回 timeout / unreachable 和能照着做的话。"""
        if not relay:
            raise ShareError("no_relay", share_error_text("no_relay", locale.effective(self.app)))
        raw = json.dumps(body, ensure_ascii=False).encode() if body is not None else b""
        sign_path = urlsplit(relay).path.rstrip("/") + path
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        left = lambda: float("inf") if deadline is None else deadline - loop.time()  # noqa: E731
        for attempt in range(len(RETRY_S) + 1):
            # 国内直连 CF 约三分之一请求超时（11-05 实测）：连不上 / 超时 / 网关 5xx 重试，每次重新签名（中继 300 s 内不收重复 nonce）。
            # 兑换、额度、退出都可安全重试：同一设备重复兑换只换新 token，不多占人数
            headers = {"Content-Type": "application/json", **self.device.headers(method, sign_path, raw)}
            if token:
                headers["Authorization"] = f"Bearer {token}"
            more = attempt < len(RETRY_S)
            try:
                total = min(TIMEOUT, max(1.0, left()))
                t1 = loop.time()
                # 连接池复用：不每次新建 AsyncClient（那等于每次重做 TCP+TLS 握手）；超时仍然按这一次的窗口收紧
                r = await self._http().request(method, relay + path, content=raw or None, headers=headers,
                                               timeout=httpx.Timeout(total, connect=min(CONNECT_S, total)))
                spent = (loop.time() - t1) * 1000
                if spent > 10_000:  # 慢请求留一条日志：用户说「要等十几秒」时能查到是哪一步、哪个通道
                    log.info("共享算力：%s %s 慢（HTTP %s，%.0f ms）", method, path, r.status_code, spent)
                log.debug("共享算力：%s %s 完成（HTTP %s，%.0f ms）", method, path, r.status_code, spent)
            except httpx.HTTPError as e:
                if more and left() > RETRY_S[attempt] + 2:
                    log.info("共享算力：%s %s 失败（%s），%.1f 秒后重试（第 %d 次）", method, path, type(e).__name__,
                             RETRY_S[attempt], attempt + 1)
                    await asyncio.sleep(RETRY_S[attempt])
                    continue
                if isinstance(e, httpx.TimeoutException) and not isinstance(e, httpx.ConnectTimeout):  # 连上了但一直不回
                    slow = "No response from the sharing service after {0} seconds." if locale.effective(self.app) == "en" else SLOW
                    raise ShareError("timeout", slow.format(round(loop.time() - t0))) from e
                log.info("共享算力：连不上分享通道（%s）", type(e).__name__)  # 异常类名只进日志，不给用户看（ConnectTimeout 之类对用户没意义）
                raise ShareError("unreachable", share_error_text("unreachable", locale.effective(self.app))) from e
            if r.status_code >= 400:
                code, _, reason = parse_error(r.status_code, self._text(r))
                if code == "bad_signature":
                    # 通道对「时间差超过 300 秒 / nonce 重复 / 签名不对」都回 bad_signature，不能一律说成「时间不准」（11-15 sunny：Mac 与它只差 2 秒也被这么说）。
                    # 只有响应头 Date 和本机差得多才说时钟；否则当一次网络抖动：新 nonce 重签再试，试完还不行说「连不上，再试一次」
                    skew = clock_skew(r.headers)
                    if skew is not None and abs(skew) > CLOCK_SKEW_S:
                        raise ShareError("clock", share_error_text("clock", locale.effective(self.app)), r.status_code)
                    log.info("共享算力：分享通道回 bad_signature，本机与通道时间差 %s 秒，不是时钟问题", "未知" if skew is None else round(skew))
                    if more and left() > RETRY_S[attempt] + 2:
                        await asyncio.sleep(RETRY_S[attempt])
                        continue
                    raise ShareError("unreachable", share_error_text("unreachable", locale.effective(self.app)), r.status_code)
                if r.status_code in (502, 503, 504) and code not in DEAD and code != "owner_offline" and more and left() > RETRY_S[attempt] + 2:
                    await asyncio.sleep(RETRY_S[attempt])
                    continue
                err = ShareError(code, share_error_text(code, locale.effective(self.app), reason), r.status_code)
                err.reason = reason
                raise err
            break
        try:
            return json.loads(self._text(r))
        except ValueError as e:
            raise ShareError("bad_response", share_error_text("bad_response", locale.effective(self.app))) from e

    async def redeem(self, code: str, name: str | None = None, relay: str | None = None, user: str | None = None,
                     deadline: float | None = None) -> dict:
        """relay 不给用当前设置的中继；官方免费算力（pam.free_compute）给官方分享通道。user：用户的称呼，分享方的接收方列表里显示。
        deadline 见 _call（用户点着按钮等的传，后台等分享方同意的不传）。
        code 可以是光口令，也可以是分享方给的那整条链接（find_code 取里面的口令）。
        只认 find_code 认出来的：**没有「认不出就按原文硬来」的回退** —— norm_code 会老实去掉空白，
        一句英文（"Familiar will work fine when" → WILLWORKFINEWHEN，正好 16 位）就这么被凑成口令发给中继。
        认不出直接 bad_code（端上按码提示「口令格式不对」），一个网络请求都不发。"""
        code = find_code(code)
        if not code:
            raise ShareError("bad_code", share_error_text("bad_code", locale.effective(self.app)))
        body: dict = {"code": code}
        if name:
            body["name"] = name[:40]
        if user:
            body["user"] = user[:20]
        relay = (relay or self.relay_url()).rstrip("/")
        res = await self._call("POST", relay, "/share/redeem", body, deadline=deadline)
        if isinstance(res.get("error"), dict) and res["error"].get("code") == "pending":  # 202：分享方开了「要我同意」
            e = ShareError("pending", share_error_text("pending", locale.effective(self.app)), 202)
            exp = res.get("expires_at")
            e.expires_at = float(exp) / (1000 if float(exp) > 1e11 else 1) if isinstance(exp, (int, float)) else None
            raise e
        if not res.get("token"):
            raise ShareError("bad_response", share_error_text("bad_response", locale.effective(self.app)))
        return {**res, "relay": relay}

    async def peek(self, code: str, relay: str | None = None, deadline: float | None = None) -> dict:
        """兑换前确认用：中继只查这份分享（谁分享的、额度、到期、分享方在不在线），不建成员、不发会话 token、不作废已有的 token。
        旧分享通道没有这个接口时抛 ShareError(code="no_peek")，调用方退回旧做法。
        code 同 redeem：光口令或整条算力链接都行；回包里 limits.expires_at 是这条链接的到期（null = 长期有效）。
        也同 redeem：只认 find_code 认出来的，认不出直接 bad_code，不把原文往下送（见 redeem 的说明）。"""
        code = find_code(code)
        if not code:
            raise ShareError("bad_code", share_error_text("bad_code", locale.effective(self.app)))
        relay = (relay or self.relay_url()).rstrip("/")
        try:
            res = await self._call("POST", relay, "/share/peek", {"code": code}, deadline=deadline)
        except ShareError as e:
            if e.code in ("not_found", "http_404", "http_405"):
                raise ShareError("no_peek", str(e), e.status) from e
            raise
        if not res.get("share_id"):
            raise ShareError("bad_response", share_error_text("bad_response", locale.effective(self.app)))
        return {**res, "relay": relay}

    async def quota(self, relay: str, token: str) -> dict:
        return await self._call("GET", relay, "/share/v1/quota", token=token)

    async def leave(self, relay: str, token: str) -> None:
        await self._call("POST", relay, "/share/leave", {}, token=token)

    def signer(self, relay: str) -> Callable[[str, str, bytes], dict]:
        """给 Provider.sign：LLMClient 每次请求前用（method, 完整 url, 请求体字节）算签名头。"""
        def sign(method: str, url: str, body: bytes) -> dict:
            return self.device.headers(method, urlsplit(url).path, body)
        return sign
