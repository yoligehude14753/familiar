# 身份内核：access / refresh 令牌只存 sha256，refresh 用一次就轮换；设备凭据 device_secret（pds_…）长期有效。
# 只有 4 条合法通道（全端 0 口令、0 恢复码、0 的 6 位跨设备确认）：
#   ① POST /v1/auth/login 本机免登录（[auth] auto_login + trust.auto_login_ok：Core 本机直接发来的、还没有主人时直连来的首台设备）；
#   ② Noise /v1/noise 兑换 1 天一次性加入链接（familiar://join#… 或 <https_entry>#join=…）→ access + refresh + device_secret；
#   ③ POST /v1/auth/device 用 device_secret 换令牌（清缓存 / 7 天回收后无感自愈）；
#   ④ POST /v1/auth/refresh 长期令牌轮换。
# 服务器安装脚本内部还有 claim（不向用户暴露，见 redeem_claim）。
# 用法：Auth(app).login(node_id, platform, display_name)；.check_access(token)；设备表 .devices() / .remove_device(node_id)
from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import itertools
import json
import re
import secrets
import sqlite3
from urllib.parse import urlsplit
from typing import TYPE_CHECKING

from .auth_security import Throttle, events as login_events
from ..conf import enterprise_policy
from ..conf.config import KINDS, url_scheme
from ..store.db import new_id, now
from ..store.events import DEVICE_REMOVED

NATIVE_VERIFY = ("macos", "android")  # 能在设备上弹系统验证的端：带 verify.device 就算验过（data_controls 的数据导出 / 删除用）
_TAILNET = ipaddress.ip_network("100.64.0.0/10")  # Tailscale / CGNAT 网段
_RELAY_PATH = re.compile(r"/h/[a-z2-7]{16}/?$")


def ip_kind(host: str | None) -> str:
    """按 IP 网段判断：回环 local、100.64/10 tailscale、私网 lan、其他公网 IP public；不是 IP 为空串。"""
    try:
        ip = ipaddress.ip_address((host or "").strip("[]").split("%")[0])
    except ValueError:
        return ""
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_loopback:
        return "local"
    if ip.version == 4 and ip in _TAILNET:
        return "tailscale"
    return "lan" if ip.is_private else "public"


def _host(h: str) -> str:
    """名册 URL 里的主机字面量：IPv6 补方括号（RFC 3986，ip_kind 的判断照样吃裸地址）。已带括号的、IPv4、域名原样返回。"""
    h = str(h or "").strip()
    if h.startswith("[") and h.endswith("]"):
        return h
    return f"[{h}]" if ":" in h else h


def url_kind(url: str, default: str = "public") -> str:
    """名册地址的类型：中继路径 relay；主机是 IP 按网段；域名用 default（配置项决定：监听地址 lan、公网入口 public）。"""
    if _RELAY_PATH.search(url):
        return "relay"
    return ip_kind(urlsplit(url).hostname) or default


_LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")  # 只指本机自己的主机名（名册里回环地址的三种写法）

# devices.build 的「端没报」取值（FIX-BUILD-META）：hello 里没有 build（老端 / 纯浏览器 / macOS 壳没给）时显式记这个，
# 不写 NULL。NULL 在这张表里还有一个意思——「这台设备还没连过一次」，两者混在一起，设备页和 behind 判定都分不出
# 「端报不出来」和「从没连过」。也绝不拿 Core 自己的版本号或发版清单里的 build 顶上去冒充端上报的值。
UNKNOWN_BUILD = "unknown"


def stored_build(build) -> str:
    """hello 上报的 build 落库前的唯归一：去空白、截 64 字、端没报就 UNKNOWN_BUILD（不写 NULL）。

    两条写路径（note_connection 单写 / note_hello 合并写）共用这一处，免得同一次 hello 因为走哪条路而落出
    两种值——FIX-BUILD-META 的真值语义和 FIX-CONN-CAPACITY 的单事务写法必须同时成立。"""
    return str(build or "").strip()[:64] or UNKNOWN_BUILD

# 加入链接（二维码）里的分档：本机回环 / 局域网 / tailnet / 「出门也能连」（公网 https + 中继）。
# tailscale 单独一档：它几乎连不上手机，不能占掉局域网那条唯一的位子（`_JOIN_TIER_KEEP` 是按档的上限，不是「每档一条」）。
_JOIN_TIER = {"local": 0, "lan": 1, "tailscale": 2, "public": 3, "relay": 3}
# 每档最多留几条：局域网 3 条（双网卡 Mac 的 en0 / en1 各一条，手机连哪张网卡都扫得进来）；
# tailnet 1 条（一台机器基本只有一个 tailnet 地址，且手机多半连不上）；公网 https / 中继 / 备用域名同属一档 2 条。
_JOIN_TIER_KEEP = {0: 1, 1: 3, 2: 1, 3: 2}


def join_entries(roster: list[dict]) -> list[dict]:
    """加入链接（二维码）里的入口：按档留前几条（见 `_JOIN_TIER_KEEP`），顺序不变、URL 去重。
    原因：整份名册（局域网 + 公网 + 备用域名 + 中继…）编进二维码要 500+ 字节、QR 版本 18 以上，手机摄像头在正常距离下一个模块只有 1 px 多，扫不出。
    只留一条局域网会让双网卡机器（en0 上班网 / en1 家里网、或有线 + 无线）只发出默认路由那张网卡的地址，
    手机连在另一张网卡的 Wi-Fi 上时扫码必失败——所以局域网留到 3 条，下一档（公网 + 中继）留 2 条，tailnet 单独一档。
    名册只是「先连哪里」：新设备握手成功后 hello_ok.auth 带完整名册，所以链接里的入口够连上第一次就行。"""
    out, seen, kept = [], set(), {}
    for r in roster:
        tier = _JOIN_TIER.get(r.get("kind"), 3)
        url = str(r.get("url") or "")
        if url in seen or kept.get(tier, 0) >= _JOIN_TIER_KEEP[tier]:
            continue
        seen.add(url)
        kept[tier] = kept.get(tier, 0) + 1
        out.append(r)
    return [{"url": r["url"], "kind": r["kind"]} for r in out]


def _remote_entries(entries: list[dict]) -> list[dict]:
    """发给别的设备的名册：去掉本机回环（kind = local，或主机就是 127.0.0.1 / localhost / ::1）。
    别的设备照回环地址连只会连到它自己那台机器上的 Familiar（或什么都不通）；过滤完一条不剩就返回空列表——
    「纯回环核」要不要把回环那条补回来由 pairing_roster 判（那是唯一一处例外，见那里的说明）。
    中继条目在这层不过滤：它是 <relay_url>/h/<host_id> 走 Noise 的一条路，不是本机监听地址（自建中继可能就挂在回环反代上）。
    但「发给别的设备的中继入口是不是回环」由 pairing_roster 再判一次——见那里的说明。"""
    out = []
    for r in entries:
        kind = _join_kind(r)
        if kind == "local":
            continue
        if kind != "relay" and urlsplit(r["url"]).hostname in _LOOPBACK_HOSTS:
            continue
        out.append(r)
    return out


SHARE_CODE_MAX = 200  # 加入载荷可选键 s 的上限（算力口令本体只有 16 位，200 字只用来挡端上 / 脚本的错值；二维码也编不下更长的）
ABSENT: object = object()  # share_code_of 的「这个键没给」哨兵：缺省 → 不写 s；显式给 null 属于非法值


def share_code_of(value: object = ABSENT) -> str:
    """加入载荷可选键 s 的取值口径（RPC 与 CLI 共用这一份，别各写一遍）：
    键没给或空串 → ""（不写这个键，载荷与改动前逐字节相同）；键给了就必须是字符串、不含控制字符（换行 / 制表符这类），
    剪首尾空白后不超过 SHARE_CODE_MAX 字。显式给 null / False / 0 / [] / {} 一律算非法值——它们不会被悄悄当成「没给」，
    否则一个坏请求会照常签发、白占一个待用名额。不合格抛 ValueError，调用方按自己的错误码包出去。"""
    if value is ABSENT or value == "":
        return ""
    if not isinstance(value, str):
        raise ValueError("share_code 要写成字符串")
    text = value.strip()
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise ValueError("share_code 只能是一行文字（不含换行、制表符这类控制字符）")
    if len(text) > SHARE_CODE_MAX:
        raise ValueError(f"share_code 太长（最多 {SHARE_CODE_MAX} 字）")
    return text


def join_payload(auth, token: str, remote: bool = False, *, roster: list[dict] | None = None,
                 platform: str = "", share_code: str = "") -> "tuple[dict, list[dict]]":
    """加入链接的载荷（familiar://join#… 与 <https_entry>#join=… 共用一份定义）：{v, t, r(名册), k(Core 公钥), h(host_id)} 和精简后的名册。
    share_code（可选键 s，跨端契约见 CONTRACT-1plusn §3.1 / proto/CONTRACT.md「首次打开引导」旁的 Join 载荷一节）：
    这台 1 还没配模型时，把朋友的算力链接码一起带过去，端上配对成功后直接挂载，不再让人手贴第二条链接（全链路 ≤ 1 次输入）。
    空串 = 不写这个键，载荷与今天逐字节相同（老端忽略未知键，也照旧能解老载荷）。
    remote=True：链接是给别的机器用的，回环地址通常对它没用，一律去掉；去掉之后一条都不剩就交出空名册（r: []）。
    纯回环核（只有 127.0.0.1 这一条）是例外：名册由调用方从 pairing_roster 取（它会把回环那条补回来），
    端和 Core 在同一台电脑上就照它连。空名册时 nodes_rpc 的 devices.pairing.create 回 no_reachable_entry，
    让界面说清「局域网没就绪、也没有公网或中继」——那一支只在「名册里有中继但中继没连上」这类真没路的情况才走到。
    roster：调用方已经取好的名册快照（未截断）。给了就用它，不再读第二次——一次 RPC 里链接 / 网页链接 / 线路状态必须是同一份名册，
    否则换 Wi-Fi 的那一瞬间会拼出「名册里有局域网、链接里没有」的废码。platform：按端挑入口（公网明文入口只给 android）。"""
    if roster is None:
        roster = auth.pairing_roster(platform) if remote else auth.roster(platform)
    entries = join_entries(roster)
    payload = {"v": 1, "t": token, "r": entries, "k": auth.app.keys.pub_b64, "h": auth.app.keys.host_id}
    if share_code:
        payload["s"] = share_code
    return payload, entries


def join_web_link(payload: dict, roster: list[dict]) -> str:
    """通用链接（H5 网页版 / 手机扫码直接打开）：名册里第一条 kind == "public" 且 https:// 的入口 + #join=<b64u>。
    名字里的 roster 必须是**未截断**的配对名册：https 入口和中继同属「出门也能连」那一档，截断之后可能正好把它切掉，
    于是明明有 https 入口却给不出网页链接。严格排除 relay：中继只转发 /h/<host_id>/v1/(noise|health)，浏览器打开只会白屏 404。
    没有 https 公网入口（纯局域网、只开中继、本机回环核）时返回 ""：那条链接在手机上根本打不开网页，端上继续只出二维码。"""
    entry = next((r["url"] for r in roster if r.get("kind") == "public" and str(r.get("url") or "").startswith("https://")), "")
    return f"{entry.rstrip('/')}#join={join_b64u(payload)}" if entry else ""


def _join_kind(entry: dict) -> str:
    """名册条目的 kind（local = 本机回环：只在 Core 自己这台机器上有意义，绝不出现在发给别的设备的链接里）。"""
    return str(entry.get("kind") or "")


def join_b64u(payload: dict) -> str:
    """载荷编成 base64url（去掉 = 填充，链接里省几个字节；解码方按需补回）。"""
    import base64

    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


NOISE_ENTRY_PLATFORMS = ("android",)  # 公网明文入口只下发给这些端：它们钉着 Core 公钥才连它、令牌不明文发（Android AuthApi.noiseOnly）；web / macOS 还没有这道闸


def plain_public(url: str) -> bool:
    """公网明文入口：http:// 且主机是公网 IP 字面量（http://203.0.113.7:28810）。域名和私网地址不算。"""
    u = urlsplit(url)
    return u.scheme == "http" and ip_kind(u.hostname) == "public"


if TYPE_CHECKING:
    from ..app import App

PLATFORMS = ("macos", "android", "ios", "web", "windows", "linux")
FAMILIES = ("phone", "computer")
PHONE_PLATFORMS = ("android", "ios")
# 不算设备的登录（A4:settings-devices §9.2-9.3）：云端浏览器接管页、联调脚本。照常签发令牌，但不进 devices 表
INTERNAL_NODES = ("vnc-viewer", "drv-chat")
PAIRING_TTL_S = 86400  # 加入链接统一 1 天：设置里现生成的、终端 pam pair、手机「发到电脑」同一个有效期
PAIRING_TTL_MAX_S = 86400  # 端上发给自己另一台设备的加入链接（手机首屏「发到电脑」）最长 1 天
PAIRING_MAX = 5
PAIRING_REPLAY_S = 60  # 兑换成功后这么久内，同一台设备（node_id + platform）拿同一个加入码再来算重放：hello_ok 在网络上丢了，手机重连时不该被拒
HOST_ID_RE = re.compile(r"[a-z2-7]{16}")  # keys.py 的 host_id 形状：设备绑定的是哪台 Familiar，只认这个


def default_family(platform: str) -> str:
    return "phone" if platform in PHONE_PLATFORMS else "computer"


class AuthError(Exception):
    """code: unauthorized / bad_request / not_configured / device_removed / device_revoked / wrong_core"""

    def __init__(self, code: str, message: str, **extra):
        super().__init__(message)
        self.code = code
        self.extra = extra  # 一并放进 HTTP 错误体的字段（口令错：left 还能试几次；too_many：retry_after_s）


SCRYPT_N = {"scrypt": 2**14, "scrypt15": 2**15}  # 存储串第一段 = 版本：scrypt 是旧库里的 2**14（继续能验），新写的一律 scrypt15
SCRYPT_CUR = "scrypt15"


def _scrypt(passphrase: str, salt: bytes, n: int = SCRYPT_N[SCRYPT_CUR]) -> bytes:
    return hashlib.scrypt(passphrase.encode(), salt=salt, n=n, r=8, p=1, dklen=32, maxmem=128 * 1024 * 1024)


def _hash_secret(secret: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{SCRYPT_CUR}${salt.hex()}${_scrypt(secret, salt).hex()}"


def _check_secret(raw: str, secret: str) -> bool:
    """验存储串 `版本$盐$摘要`，早先版本（scrypt，n=2**14）和新版都认。"""
    ver, salt, digest = raw.split("$")
    return hmac.compare_digest(_scrypt(secret or "", bytes.fromhex(salt), SCRYPT_N[ver]).hex(), digest)


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


_DEVICE_ROW = {
    # devices 一行在「登记一台还没登录过的设备」时的样子（属主写法：identity/auth.py 是 devices 的唯一写口）。
    # 键与 store/db.py 的 DDL 列名一致；可空列留 None（NULL），NOT NULL 的 created_at 由调用方给。
    "node_id": "",
    "platform": "",
    "device_family": "",
    "display_name": "",
    "custom_name": None,
    "last_seen_at": None,
    "removed_at": None,
    "created_at": 0.0,
    "build": None,
    "route": None,
    "seen_route": None,
    "connected_at": None,
    "approved_by": None,
    "approved_at": None,
    "approved_route": None,
    "member_id": None,
}


def _device_columns(c) -> list[tuple[str, str, bool, object]]:
    """devices 表**实际**有哪些列：(名字, 声明类型, 是否 NOT NULL, 默认值)。
    老库和新库的列不完全一样（0.6.1 没有 member_id，以后的版本可能再加），所以列清单从 PRAGMA 读、不手写。"""
    return [(r[1], (r[2] or "").upper(), bool(r[3]), r[4]) for r in c.execute("PRAGMA table_info(devices)").fetchall()]


def _not_null_default(decl: str):
    """表里 NOT NULL 又没写默认值的列（不是我们认识的列）：按声明类型给一个能过约束的值，不猜业务含义。"""
    if "INT" in decl:
        return 0
    if any(k in decl for k in ("REAL", "FLOA", "DOUB", "NUM", "DEC")):
        return 0.0
    if "BLOB" in decl:
        return b""
    return ""


def insert_device_row(c, node_id: str, member_id: str, at: float) -> None:
    """往 devices 写一整行（bind_devices_member 的建行路径，也是 devices 的标准 upsert）。
    列清单按表实际列走（_device_columns），NOT NULL 的列一定有值：认识的列取默认，created_at 取 at，
    剩下表里 NOT NULL 又没默认值的列按类型补 0 / 0.0 / ''（0.6.1 老库和新库都写得进，不缺列也不缺值）。
    已经存在的 node_id 只改 member_id（其余列是登录 / 改名 / 上报写的，这里不覆盖）。"""
    row = {**_DEVICE_ROW, "node_id": node_id, "member_id": member_id, "created_at": float(at)}
    info = _device_columns(c)
    for name, decl, not_null, default in info:
        if name not in row and not_null and default is None:
            row[name] = _not_null_default(decl)  # 表里有、我们还不认识的 NOT NULL 列：补一个过约束的值
    cols = [name for name, _decl, _not_null, _default in info if name in row]  # 只写表里真有的列（老库可能少 member_id）
    sql = f"INSERT INTO devices({','.join(cols)}) VALUES({','.join('?' for _ in cols)})"
    if "member_id" in cols:  # 老库还没跑 M2 的补列（store/team.store.ensure_schema）时没有这一列：那就不谈冲突更新
        sql += " ON CONFLICT(node_id) DO UPDATE SET member_id=excluded.member_id"
    c.execute(sql, tuple(row[name] for name in cols))


def bind_devices_member(c, member_id: str = "mem_owner", node_id: str | None = None) -> int:  # default-ok: 设备绑定：不传=这次不绑节点（绑定是显式动作）
    """设备归哪个成员（Group T-110 迁移 M2 / T-112 邀请兑换）：devices 的属主是 identity.auth，这句写入只在这里。
    node_id 为空：把所有还没有成员的旧设备绑给 member_id（M2；member_id IS NULL 才写，重复调不覆盖后来改绑的）；
    给了 node_id：只绑这一台，设备行还不存在就顺手建（邀请兑换：设备和成员的绑定是同一件事）。返回动了几行。

    建行不走手写的三列 INSERT：0.6.1 老库的 devices 上 NOT NULL 列（真实的 0.6.1 DDL 是 created_at，升级过的库还可能多出别的）
    一旦漏给就 IntegrityError，而这句是启动迁移 M2 与邀请兑换的必经之路 —— 所以统一走 insert_device_row（按实际列 + 默认值）。"""
    if node_id is None:
        return c.execute("UPDATE devices SET member_id=? WHERE member_id IS NULL", (member_id,)).rowcount or 0
    if c.execute("UPDATE devices SET member_id=? WHERE node_id=?", (member_id, node_id)).rowcount:
        return 1
    insert_device_row(c, node_id, member_id, now())
    return 1


OWNER_MEMBER_ID = "mem_owner"
"""本机主人的成员号（与 team.store.OWNER_MEMBER_ID 是同一份事实，两处同值）。
identity 不能 import team：team.store 反过来要本文件的 bind_devices_member（devices 的属主写口只在这里）。
所以这个常量在这里再写一遍、由 tests/group/test_identity_plane.py 钉住两处同值。"""

MEMBER_CLAIM_KEYS = ("plane", "member_id", "team_id", "project_roles", "member_status")
"""某台设备的成员关系在 claims 里占的键（WP-02 身份平面）：refresh_claims 先删这几个再按库现读重填。"""


def member_claims(db, node_id: str) -> dict:
    """这台设备的成员关系 → claims 片段（契约 A 的平面 B 唯一来源；WP-02 / REV-02 的落地口）。

    链路：`devices.member_id` → `members`（team_id / role / status）→ `project_members`（项目级档位）。
    三种结果，一个字都不猜：
      · 设备没有 member_id（0.6.1 老库还没跑迁移 M2、或刚配对还没绑成员）→ `{}`：claims 里不带成员信息，
        `resolve_principal` 落平面 A `local_owner`（0.6.1 行为逐字不变，**本机主人不降权**）；
      · 成员是本机主人（`mem_owner`）→ `{"plane": "local_owner", member_id, team_id}`：显式标平面 A。
        主人身份不因为设备换了名字 / 角色列被改窄而降权（REV-02 坑①：Group 权限不许反向限制本机主人）；
      · 其他成员 → `{member_id, team_id, project_roles, member_status}`：`resolve_principal` 据此落平面 B
        `team_member`。`project_roles` 里 `*` 是团队级默认档（`members.role`），项目级条目（`project_members`）
        优先于它（与 `ProjectPolicyEngine.role_for` 同一口径）。`member_status` 让挂起 / 已离开的成员当场被拒
        （`member_suspended` / `member_left`，都是 403）。
    表可能还没建（新数据目录、第一个 group RPC 之前）：按「没有成员关系」处理，不抛、不缓存。
    每次判定现读一遍（三张小表的索引查询）：成员改档 / 邀请兑换之后，同一条连接的下一个请求就是新平面。
    """
    from ..group_core.principal import tier_of

    nid = str(node_id or "")
    if not nid:
        return {}
    try:
        dev = db.one("SELECT member_id FROM devices WHERE node_id=?", (nid,))
    except sqlite3.Error:
        return {}
    mid = str((dev or {}).get("member_id") or "").strip()
    if not mid:
        return {}
    try:
        row = db.one("SELECT member_id, team_id, role, status FROM members WHERE member_id=?", (mid,))
    except sqlite3.Error:
        return {}
    if not row:
        return {}  # 成员行没了（删库 / 迁移没跑）：不猜，按没有成员关系处理
    team_id = str(row.get("team_id") or "")
    if mid == OWNER_MEMBER_ID:
        return {"plane": "local_owner", "member_id": mid, "team_id": team_id}

    default_tier = tier_of(row.get("role"))
    roles: dict[str, str] = {}
    if default_tier is not None:
        roles["*"] = default_tier.value
    try:
        for r in db.all("SELECT project_id, role FROM project_members WHERE member_id=?", (mid,)):
            pid, tier = str(r.get("project_id") or ""), tier_of(r.get("role"))
            if pid and tier is not None:
                roles[pid] = tier.value
    except sqlite3.Error:
        pass  # 项目表还没建 / 老库没有这一列：团队级默认档照样够用
    out = {"plane": "team_member", "member_id": mid, "team_id": team_id, "project_roles": roles}
    status = str(row.get("status") or "active")
    if status:
        out["member_status"] = status
    return out


_SECRET_SEQ = itertools.count()  # 设备凭据的进程内单调序号（同一毫秒也能排出谁先谁后）


class Auth:
    def __init__(self, app: "App", db, cfg, bus):
        self.app, self.db, self.cfg, self.bus = app, db, cfg, bus
        if (nodes := getattr(app, "nodes", None)) is not None:  # 节点登记时补设备页的行（设备表归这里）
            nodes.on_register.append(self.note_node)
        self.revoked_hooks: list = []  # 令牌被成批吊销（改口令、移除设备）后调：网关据此马上断开用这些令牌连着的连接
        self.throttle = Throttle(app.db)

    def revoked(self, delay_s: float = 0.0) -> None:
        """delay_s > 0（有事件循环时）：库里已经吊销，只把「断开连着的连接」往后推一点——让回复和安全通知先发出去（登出、退出其他设备、恢复）。"""
        if delay_s > 0:
            try:
                asyncio.get_running_loop().call_later(delay_s, self.revoked)
                return
            except RuntimeError:
                pass
        for f in self.revoked_hooks:
            f()

    # ---------- owner ----------
    def owner_id(self) -> str:
        oid = self.db.kv_get("owner.id")
        if not oid:
            oid = new_id("own")
            self.db.kv_set("owner.id", oid)
        return oid

    def unowned(self) -> bool:
        """还没有主人：一台设备都没登记过（移除过的也算登记过）。只有这时局域网直连来的首台设备能免登录接入。"""
        return self.db.one("SELECT 1 FROM devices LIMIT 1") is None

    # ---------- owner claim（一次性首次登录） ----------
    def set_claim(self, claim_secret: str, ttl_s: int = 86400) -> None:
        """存一次性 claim：scrypt 哈希 + 过期时间 + 失败计数。默认 24 小时。"""
        if len(claim_secret) < 16:
            raise ValueError("claim 至少 16 个字符")
        expires = int((now() + ttl_s) * 1000)
        self.db.kv_set("owner.claim", _hash_secret(claim_secret))
        self.db.kv_set("owner.claim_expires", str(expires))
        self.db.kv_set("owner.claim_fails", "0")

    def verify_claim(self, claim_secret: str) -> bool:
        """校验 claim：检查哈希、过期、失败次数。成功不清除——一次性 claim 的消费由兑换方（redeem_claim）在签发同一事务里做，
        不能在这里先烧掉（签发失败 / 被准入拒绝时 claim 必须还在）。失败计次，5 次后作废；计数在自己的短事务里提交，
        不会因为调用方随后抛认证错误被回滚掉。"""
        raw = self.db.kv_get("owner.claim")
        if not raw:
            return False
        expires_str = self.db.kv_get("owner.claim_expires")
        if not expires_str or int(now() * 1000) > int(expires_str):
            self.clear_claim()
            return False
        fails = int(self.db.kv_get("owner.claim_fails") or "0")
        if fails >= 5:
            self.clear_claim()
            return False
        if _check_secret(raw, claim_secret or ""):
            return True
        with self.db.write() as c:  # 一次提交写「失败次数」和（到 5 次时）作废，不依赖调用方那个可能回滚的事务
            self.db.kv_set_tx(c, "owner.claim_fails", str(fails + 1))
            if fails + 1 >= 5:
                self.clear_claim()
        return False

    def _consume_claim(self, claim_secret: str) -> bool:
        """调用方写事务里的最后一步：确认比较的还是同一份未消费的 claim，是就删掉并返回 True。
        不在写事务里就拒绝——消费必须和签发一起提交。"""
        if not self.db.in_write():
            raise RuntimeError("claim 的消费必须和签发在同一个写事务里")
        raw = self.db.kv_get("owner.claim")
        expires_str = self.db.kv_get("owner.claim_expires")
        if not raw or not expires_str or int(now() * 1000) > int(expires_str):
            return False
        if int(self.db.kv_get("owner.claim_fails") or "0") >= 5:
            return False
        if not _check_secret(raw, claim_secret or ""):
            return False
        self.clear_claim()
        return True

    def clear_claim(self) -> None:
        """删除 claim（用过一次、过期或失败太多次后）。"""
        self.db.kv_set("owner.claim", None)
        self.db.kv_set("owner.claim_expires", None)
        self.db.kv_set("owner.claim_fails", None)

    def claim_pending(self) -> bool:
        """是否有未过期的 claim 等待使用。"""
        raw = self.db.kv_get("owner.claim")
        if not raw:
            return False
        expires_str = self.db.kv_get("owner.claim_expires")
        if not expires_str:
            return False
        return int(now() * 1000) <= int(expires_str)

    def redeem_claim(self, claim: str, node_id: str, platform: str, display_name: str = "", device_family: str = "",  # default-ok: 只是设备档案字段，不参与判定
                     *, internal: bool = False, rejoin: bool = False, route: str = "") -> dict:
        """一次性 owner claim 兑换（首次登录）：只接受非空 claim，只走 Noise；失败没有回退到口令 / auto_login 的路。
        claim 的消费、node_id 占用判定、设备登记、令牌签发在同一个写事务里提交；猜错的计次在事务外先提交（不能被回滚吃掉）。
        被移除的设备按 rejoin 的现行语义重新连接；已被在用身份占用的 node_id 一律 node_taken。"""
        if not isinstance(claim, str) or not claim:
            raise AuthError("unauthorized", "claim 无效、已过期或已用过")
        if not node_id or platform not in PLATFORMS:
            raise AuthError("bad_request", f"需要 node_id，platform 取 {PLATFORMS}")
        if not self.verify_claim(claim):
            raise AuthError("unauthorized", "claim 无效、已过期或已用过")
        as_internal = internal or node_id in INTERNAL_NODES
        with self.db.write():
            self.owner_id()
            if not as_internal:
                self._require_joinable(node_id)  # 同一事务里判占用：并发两个连接不能都签成这个身份
                self._check_removed(node_id, rejoin)
            if not self._consume_claim(claim):  # 事务里再确认还是同一份未消费的 claim，再删
                raise AuthError("unauthorized", "claim 无效、已过期或已用过")
            fresh = not self.has_live_tokens(node_id)
            if not as_internal:
                self.upsert_device(node_id, platform, display_name, device_family)
            out = self._issue(node_id, platform, display_name or node_id, internal=as_internal, remote=True, with_secret=True)
            if not as_internal:
                self.db.after_commit(lambda: self.joined(node_id, platform, display_name, "claim", route, fresh=fresh))
        return out

    # ---------- 设备配对 ----------
    def _pairings(self) -> dict[str, dict]:
        pairings = json.loads(self.db.kv_get("devices.pairing") or "{}")
        t = int(now() * 1000)
        return {h: v for h, v in pairings.items() if v["expires_at"] > t}

    def _save_pairings(self, c, pairings: dict[str, dict]) -> None:
        if pairings:
            self.db.kv_set("devices.pairing", json.dumps(pairings))
        else:
            self.db.kv_del("devices.pairing")

    def create_pairing(self, by_node_id: str, ttl_s: int = PAIRING_TTL_S) -> dict:
        # 领域层守卫（P1-6）：上界唯一真源是 PAIRING_TTL_MAX_S，CLI / RPC / 端上谁传都逃不掉；非法值不落库、不占名额
        if not isinstance(ttl_s, int) or isinstance(ttl_s, bool) or not 60 <= ttl_s <= PAIRING_TTL_MAX_S:
            raise AuthError("bad_request", f"ttl_s 取 60–{PAIRING_TTL_MAX_S} 秒")
        ttl_s = int(ttl_s)
        with self.db.write() as c:
            pairings = self._pairings()
            if by_node_id == "cli":  # pam pair 再出一个：上一个作废，不占名额
                pairings = {h: v for h, v in pairings.items() if v.get("by") != "cli"}
            if len(pairings) >= PAIRING_MAX:
                soonest = min(int(v.get("expires_at", 0)) for v in pairings.values()) / 1000 - now()  # 最早过期的那个腾出位子
                raise AuthError("too_many", "待使用的加入码太多，等它们过期再试", retry_after_s=max(1, int(soonest) + 1))
            token = "ppt_" + secrets.token_urlsafe(24)
            pairings[_h(token)] = {"expires_at": int((now() + ttl_s) * 1000), "by": by_node_id}
            self._save_pairings(c, pairings)
        return {"token": token, "expires_in": ttl_s}

    def pairing_pending(self) -> int:
        return len(self._pairings())

    def redeem_pairing(self, token: str, node_id: str, platform: str, display_name: str = "", device_family: str = "", route: str = "") -> dict:
        """兑换一次性加入码：占用判定、删码、设备登记、令牌签发都在这一个写事务里提交（两个库连接也不能同时用同一个 node_id 加入，
        冲突时 node_taken 且码不被消费）。同一台设备 60 秒内的重放按现行语义替换上一对令牌，不重复登记、不记加入事件。"""
        if not node_id or platform not in PLATFORMS:
            raise AuthError("bad_request", f"需要 node_id，platform 取 {PLATFORMS}")
        if not isinstance(token, str) or not token:
            raise AuthError("unauthorized", "加入码无效、已过期或已用过")
        import logging

        plog = logging.getLogger("pam.auth")
        digest = _h(token)
        replay = None
        with self.db.write() as c:
            pairings = self._pairings()
            hit = next((h for h in pairings if hmac.compare_digest(h, digest)), None)
            if hit is None:
                replay = self._replayable(digest, node_id, platform)
                if replay is None:
                    plog.info("加入码被拒 node=%s 原因=无效、过期或已用过", node_id)
                    raise AuthError("unauthorized", "加入码无效、已过期或已用过")
            by = ""
            if replay is None:
                self._require_joinable(node_id)  # 已被在用身份占用：node_taken，码不删、设备不建
                by = str(pairings[hit].get("by") or "")
                del pairings[hit]
                self._save_pairings(c, pairings)
            self.owner_id()
            if replay is not None:  # 重放只补发没送到的令牌，从不把被移除的设备放回来
                self._check_removed(node_id, False)
            else:  # 新兑换：被移除的设备按现行语义算重新连接
                self._check_removed(node_id, True)
            fresh = not self.has_live_tokens(node_id)
            if replay is not None:
                # 重放：同一台设备 60 秒内再来（上一次的 hello_ok 多半没到手机）。上一对令牌从没到过手机，和新的签发一起作废
                self._revoke_hashes(c, replay["hashes"])
                out = self._issue(node_id, platform, display_name or node_id, remote=True, with_secret=True)
                # 重放记录里的摘要跟着这一次的提交走：提交失败时库里那一对旧令牌还在（事务回滚），记录也必须还指着它们，
                # 否则下一次重放作废的是一对从未提交过的摘要，旧令牌继续有效，两枚同时可用
                self.db.after_commit(lambda: replay.update(hashes=[_h(out["access_token"]), _h(out["refresh_token"])]))
                at = replay["at"]
                self.db.after_commit(lambda: plog.info("加入码重放命中 node=%s（距首次兑换 %.0f 秒）", node_id, now() - at))
                return out
            self.upsert_device(node_id, platform, display_name, device_family)
            out = self._issue(node_id, platform, display_name or node_id, remote=True, with_secret=True)
            self.db.after_commit(lambda: self._remember_redeemed(digest, node_id, platform, out))  # 只在提交成功后发布
            self.db.after_commit(lambda: plog.info("加入码兑换 node=%s", node_id))
            self.db.after_commit(lambda: self.joined(node_id, platform, display_name, "pairing", route, by="" if by == "cli" else by, fresh=fresh))
        return out

    # 刚兑换过的加入码（只在内存里，只存摘要和令牌摘要；进程重启就忘，窗口只有 60 秒）
    def _recent(self) -> dict[str, dict]:
        recent = self.__dict__.setdefault("_recent_redeemed", {})
        t = now()
        for h in [h for h, v in recent.items() if t - v["at"] > PAIRING_REPLAY_S]:
            del recent[h]
        return recent

    def _remember_redeemed(self, digest: str, node_id: str, platform: str, out: dict) -> None:
        self._recent()[digest] = {"node_id": node_id, "platform": platform, "at": now(), "hashes": [_h(out["access_token"]), _h(out["refresh_token"])]}

    def _replayable(self, digest: str, node_id: str, platform: str) -> dict | None:
        """60 秒内同一台设备（node_id、platform 都一样）拿同一个码再来；别的设备、超过 60 秒都不行。
        上一次签发的令牌有一条被作废过也不行：移除设备、退出其他设备、改口令都会作废令牌，这期间主人的处置不能被一次重放绕过。"""
        v = self._recent().get(digest)
        if v is None or v["node_id"] != node_id or v["platform"] != platform:
            return None
        marks = ",".join("?" * len(v["hashes"]))
        if self.db.one(f"SELECT 1 FROM auth_tokens WHERE revoked=1 AND token_hash IN ({marks}) LIMIT 1", tuple(v["hashes"])):
            return None
        return v

    def _revoke_hashes(self, c, hashes: list[str]) -> None:
        """在调用方的写事务里作废上一对令牌（重放时和新的签发一起提交，失败不会先把原可用令牌废掉）。"""
        c.executemany("UPDATE auth_tokens SET revoked=1 WHERE token_hash=?", [(h,) for h in hashes])

    def pairing_link(self, token: str, remote: bool = False, *, roster: list[dict] | None = None, share_code: str = "") -> str:
        """原生端用的加入链接：<scheme>://join#<b64u>（scheme 取自配置档 identity.url_scheme）。remote=True：给别的机器的（服务器终端 pam pair 打印的）。
        roster：调用方已取好的名册快照（见 join_payload）。share_code：可选键 s，同一条链接把算力链接码一起带过去（见 join_payload）。"""
        return f"{url_scheme()}://join#" + join_b64u(join_payload(self, token, remote, roster=roster, share_code=share_code)[0])

    def pairing_web_link(self, token: str, *, roster: list[dict] | None = None, share_code: str = "") -> str:
        """通用链接（H5 网页版 / 手机扫码直接打开）：名册里第一条 kind == "public" 且 https:// 的入口 + #join=<b64u>，
        载荷与 familiar://join#… 完全一致（同一份 v/t/r/k/h，可选 s），H5 擦掉 hash 后照样走 Noise 兑换 + /v1/auth/device 种 Cookie。
        入口从**未截断**的配对名册里挑（join_web_link 的说明）：public 与 relay 同档，截断后 https 入口可能被切掉。"""
        raw = roster if roster is not None else self.pairing_roster()
        payload, _ = join_payload(self, token, True, roster=raw, share_code=share_code)
        return join_web_link(payload, raw)

    def pairing_roster(self, platform: str = "") -> list[dict]:
        """发给别的设备的入口（devices.pairing.create 的 roster / 链接、pam pair）：完整名册去掉本机回环。
        只要还有一条非回环入口（局域网 / tailnet / 公网 / 中继），回环那条一律不出现——别的设备照 127.0.0.1 连只会连到它自己那台机器（P1-3 / F10）。
        **纯回环核**（只监听 127.0.0.1，没配局域网 / 公网 / 中继：`--host 127.0.0.1` 起的本机核、「只在这台电脑上自己用」）是唯一的例外：
        这时名册里本来就只剩回环那一条，滤掉之后一条不剩，链接里 `r: []` 端上无地址可连 —— 于是把回环条目交出去（FIX-BUILD-META / D2-05）。
        端和这台 Core 在同一台电脑上（Mac 壳内 web / 本机浏览器 / adb reverse 的手机）照 127.0.0.1 就真能连上，这是可用的一条路，不是废码。
        名册里还有中继条目时**不**这样退回：那种码端也连不上，照旧返回 []，由调用方回 no_reachable_entry / relay_* 说清原因。
        platform：按端挑入口（"android" 才带公网明文入口）；空串 = 与端无关的那份。
        回环中继（自建中继挂在 127.0.0.1 的反代上）在这一层剔掉：Core 自己的名册（auth.roster）照旧留着它，
        但别的设备打开 https://127.0.0.1/… 只会连到它自己那台机器。"""
        raw = self.roster(platform, remote=True)
        out = [r for r in _remote_entries(raw)
               if not (_join_kind(r) == "relay" and urlsplit(r["url"]).hostname in _LOOPBACK_HOSTS)]
        if out:
            return out
        # 纯回环核：raw 里只剩 kind=local 的回环条目（roster(remote=True) 只有在没有别的入口时才留着它）
        return raw if raw and all(_join_kind(r) == "local" for r in raw) else []

    def pairing_link_for_device(self, token: str, *, roster: list[dict] | None = None, share_code: str = "") -> str:
        """「添加手机或电脑」生成的加入链接（devices.pairing.create 用）：链接要发给**另一台**设备，一律按 remote=True 拼，
        有非回环入口时绝不带 127.0.0.1 / ::1 / localhost（P1-3 / F10）；纯回环核（见 pairing_roster）例外，回环是它唯一的路。
        等价 pairing_link(token, remote=True)。share_code：可选键 s（见 join_payload）。"""
        return self.pairing_link(token, remote=True, roster=roster, share_code=share_code)

    # ---------- 令牌 ----------
    # ---------- 设备凭据（device_secret）：同一台手机丢了令牌也能自己回来 ----------
    # 令牌存在浏览器里，站点数据一清就没了，而 Core 只会把它当成"新设备"，要另一台设备批准。
    # 这里在登录/加入成功时额外发一张长期凭据（pds_…），端上存本地 + 让 Core 同时种一个 HttpOnly cookie：
    # cookie 受的清理规则和 localStorage 不同（iOS 的 7 天清理针对脚本可写存储，cookie 不在其列），
    # 所以"同一台手机"在清缓存之后通常还能自己认回来。注意：用户"清除站点数据"会把两样都清掉，那时要重新用一条加入链接（或让别的设备再生成一条）。
    # 细节见 docs/design/device-secret.md。
    DEVICE_SECRET_KV = "device.secret."

    DEVICE_SECRET_KEEP = 5  # 每台设备只留最近几张：换机/重装时旧的会自然淘汰，不至于无限堆

    def _mint_device_secret(self, node_id: str) -> str:
        secret = "pds_" + secrets.token_urlsafe(32)
        key = self.DEVICE_SECRET_KV + _h(secret)  # 键 = 前缀 + 凭据哈希；下面写库时用同一段字面前缀，门禁能静态认出属主
        # 值写成 <node_id>|<ms>|<seq>：要按签发先后淘汰旧凭据，又不给 kv 加新表。
        # seq 是同进程内的单调序号：同一毫秒连发多张时（登录 / 凭据换令牌都是一次网络往返）也能排出真正的先后，
        # 淘汰只按 (ms, seq) 排，最新那张永远留着；重启后 seq 归零，ms 仍然把新旧分开。
        self.db.kv_set(self.DEVICE_SECRET_KV + _h(secret), f"{node_id}|{int(now() * 1000)}|{next(_SECRET_SEQ)}")
        mine = [(self._secret_order(v), k) for k, v in self.db.kv_scan(self.DEVICE_SECRET_KV)
                if k != key and (v.split("|", 1)[0] if "|" in v else v) == node_id]
        for _, k in sorted(mine, reverse=True)[self.DEVICE_SECRET_KEEP - 1:]:
            self.db.kv_del(self.DEVICE_SECRET_KV + k[len(self.DEVICE_SECRET_KV):])
        return secret

    @staticmethod
    def _secret_order(value: str) -> "tuple[int, int]":
        """kv 值 -> 排序键 (毫秒, 序号)；老格式（只有 <node_id>|<ms>）的序号按 0 算。"""
        parts = value.split("|")
        ms = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        seq = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        return ms, seq

    def device_secret_owner(self, secret: str) -> str | None:
        """凭据 -> node_id；不认的凭据返回 None（不抛：调用方决定怎么回）"""
        if not isinstance(secret, str) or not secret.startswith("pds_"):
            return None
        v = self.db.kv_get(self.DEVICE_SECRET_KV + _h(secret))
        if not v:
            return None
        return v.split("|", 1)[0] if "|" in v else v

    def drop_device_secrets(self, node_id: str) -> int:
        """作废这台设备的全部凭据（登出、移除设备时调）：凭据能换令牌，留着就等于没登出"""
        n = 0
        for k, v in self.db.kv_scan(self.DEVICE_SECRET_KV):
            if (v.split("|", 1)[0] if "|" in v else v) == node_id:
                self.db.kv_del(self.DEVICE_SECRET_KV + k[len(self.DEVICE_SECRET_KV):])
                n += 1
        return n

    @staticmethod
    def _valid_display_name(node_id: str, display_name: str | None) -> str:
        """有效设备名：去空白后非空、且不是 node_id（等于 node_id 时设备页按「未命名设备」显示）。"""
        name = str(display_name or "").strip()
        return name if name and name != node_id else ""

    def _resolved_display_name(self, node_id: str, display_name: str | None) -> str:
        """凭据换令牌时定下设备名：明确给了有效新名就用它；没给（空串 / None）时保留库里已有有效名，
        绝不用 owner / node_id 覆盖（E2E-Sunny：配对记下的 sunny_friend 曾被种 cookie 的请求冲成 win-…）；
        库里也没有有效名才回落到 node_id。"""
        given = self._valid_display_name(node_id, display_name)
        if given:
            return given
        row = self.device(node_id)
        old = self._valid_display_name(node_id, row["display_name"] if row else "")
        return old or node_id

    def redeem_device_secret(self, secret: str, node_id: str, platform: str, display_name: str | None,
                             device_family: str, *, local: bool = True, route: str = "", bound: str = "") -> dict:
        """同一台设备用凭据换一对新令牌：不验口令、不需要别的设备批准。
        node_id 以凭据里记的为准（端上可能只丢了一部分存储、重新生成了 node_id），回包里带 node_id 让端改回来。
        平台 / 设备类型只认服务端 devices 表里登记的那一份：报文里的 platform / device_family 不采信，
        否则一台 android 设备拿着自己的 device_secret 自称 platform=macos 就能拿到 mac_device 权限（P0-5）。"""
        owner = self.device_secret_owner(secret)
        if not owner:
            raise AuthError("unauthorized", "这台设备的凭据不认了，请重新登录")
        self.check_bound(bound)
        if platform and platform not in PLATFORMS:
            raise AuthError("bad_request", f"platform 取 {PLATFORMS}")
        row = self.device(owner) or {}
        stored = str(row.get("platform") or "").strip()
        if stored not in PLATFORMS:
            # 没有服务端持久化平台（旧库坏行 / 非设备凭据）→ fail closed，绝不拿报文里的值顶上去
            raise AuthError("unauthorized", "这台设备的平台没有登记，请重新登录")
        family = str(row.get("device_family") or "").strip()
        if family not in FAMILIES:
            family = default_family(stored)
        self._check_removed(owner, False)
        self.owner_id()
        name = self._resolved_display_name(owner, display_name)
        self.upsert_device(owner, stored, name, family)
        out = self._issue(owner, stored, name, remote=not local, with_secret=True)
        out["node_id"] = owner
        self.joined(owner, stored, name, "device_secret", route, fresh=False)
        return out

    def _issue(self, node_id: str, platform: str, display_name: str, *, internal: bool = False, remote: bool = False,
               with_secret: bool = False) -> dict:
        # 签发令牌前先过撤销名单：登录 / 凭据换令牌 / 刷新 / 加入码最终都落在这里，一处就够
        self._assert_device_not_revoked(node_id)
        # 设备身份的平台以服务端持久化的 devices.platform 为准：已有设备不能借新签发把平台标签改成别的
        # （旧 token 行里带的自报平台也不认；内部登录不进设备表，保留调用方给的平台）
        if not internal and platform in PLATFORMS:
            stored = self._persisted_platform(node_id)
            if stored:
                platform = stored
        cfg, t = self.cfg, now()
        access, refresh = "pat_" + secrets.token_urlsafe(32), "prt_" + secrets.token_urlsafe(32)
        with self.db.write() as c:
            for tok, kind, ttl in ((access, "access", cfg.access_ttl_s), (refresh, "refresh", cfg.refresh_ttl_s)):
                c.execute("INSERT INTO auth_tokens(token_hash,kind,node_id,platform,display_name,expires_at,created_at,internal) VALUES(?,?,?,?,?,?,?,?)",
                          (_h(tok), kind, node_id, platform, display_name, t + ttl, t, int(internal)))
        out = {"access_token": access, "refresh_token": refresh, "expires_in": int(cfg.access_ttl_s), "owner_id": self.owner_id(),
               "roster": self.roster(platform, remote=remote), "core_pub": self.app.keys.pub_b64, "host_id": self.app.keys.host_id}
        if with_secret and not internal:
            out["device_secret"] = self._mint_device_secret(node_id)
        return out

    def check_bound(self, bound) -> None:
        """设备说「我加入的是 host_id=<bound> 那台 Familiar」（login / refresh 的 bound 字段，Noise hello 的 bound）：
        不是这台就拒绝（wrong_core），绝不给它签令牌——设备一旦加入某台 Familiar 就只连它，不会因为落到另一台（本机开发核、旧进程、别人的）上就悄悄换过去。
        没带、或不是 host_id 的形状（老端 / 坏值）：不拦，行为同以前。claim、加入链接是用户明确要加入这台，不走这里。"""
        b = str(bound or "").strip().lower()
        if HOST_ID_RE.fullmatch(b) and b != self.app.keys.host_id:
            raise AuthError("wrong_core", "这台设备已经加入了另一台 Familiar", host_id=self.app.keys.host_id)

    def roster(self, platform: str = "", *, remote: bool = False) -> list[dict]:
        """客户端可试的地址，按优先级：局域网 / tailnet 监听地址（含 lan_listener 动态探测到的私网地址）→ public_url →
        国内入口 cn_url（带 region = "cn"）→ 公网入口 internet_url。
        只有回环地址时退回 http://<hosts[0]>:<port>（本机核）。
        监听地址优先读 gateway 实际在服务的那批（app.gw_live_hosts，entry/gateway.py 的 _open_sites 挂上的）：配置里写着、
        但这台机器的网卡上此时并不存在的地址（tailnet 掉登录、换网后网卡重命名）绑不上、已从监听集合里剔掉，
        再照配置念只会让名册里永久留一条连不上的入口；没有这个属性（进程内构造的 App / 命令行一次性命令）就改读 cfg.gw_hosts。
        platform：签发令牌时传。公网明文入口（access.noise_urls）只给 NOISE_ENTRY_PLATFORMS，排在 https 入口后面（同档，客户端谁先探通用谁）。
        局域网排在最前：同一张 Wi-Fi 下 20 ms 直连，公网 / 中继只在出门时才用得上。"""
        cfg = self.cfg
        live = getattr(self.app, "gw_live_hosts", None)
        hosts = [str(h or "") for h in (cfg.gw_hosts if live is None else live)]
        # 监听地址里的非回环项 + gateway 动态探测到的私网地址（app.lan_hosts，entry/lan_listener.py）：去重保序，后者补在后面
        lan: list[str] = []
        for h in [*hosts, *(getattr(self.app, "lan_hosts", None) or [])]:
            h = str(h or "")
            if h and h not in _LOOPBACK_HOSTS and h not in lan:
                lan.append(h)
        lan.sort(key=lambda h: ip_kind(h) == "tailscale")  # tailnet（100.64/10）排在局域网后面：手机多半连不上 tailnet
        urls: list[tuple[str, str]] = [(f"http://{_host(h)}:{cfg.gw_port}", ip_kind(h) or "lan") for h in lan]
        # (url, kind)：kind 按配置项来源给（public_url 是域名时按公网算，填了 public_url_kind 以它为准），IP 地址按网段
        if cfg.public_url:
            urls.append((cfg.public_url, cfg.public_url_kind if cfg.public_url_kind in KINDS else url_kind(cfg.public_url)))
        if not urls:  # 一条监听地址都没有（配置空 / 实际一个都没起来）：退回配置第一条，名册不至于空着
            first = (hosts or list(cfg.gw_hosts) or ["127.0.0.1"])[0]
            urls.append((f"http://{_host(first)}:{cfg.gw_port}", ip_kind(first) or "lan"))
        # 名册始终完整、不按联网方式删（D28）：「只局域网」时公网入口照样列着，由 Core 拒绝公网进来的连接（gateway lan_only）；
        # 删掉的话切回「局域网和公网」后，一直连着的设备拿不到公网入口，出门就连不上
        # 区域 cn 的入口（[gateway] cn_url：国内云主机转发回来的）排在局域网 / tailnet 后面、https 公网入口前面：国内网络里它最近，同档客户端按探测代价选，代价相当时落在它上面。
        # http://公网IP:端口 的只给 NOISE_ENTRY_PLATFORMS（令牌不明文发）；没配 cn_url 时公网明文入口照旧排在 https 入口后面
        cn = [u for u in cfg.cn_urls if not plain_public(u) or platform in NOISE_ENTRY_PLATFORMS]
        regions = {u: "cn" for u in cn}
        urls += [(u, "public") for u in cn]
        urls += [(u, "public") for u in self.app.access.public_urls()]  # 公网入口和中继跟着当前对外服务的那台走（relay_link）
        if platform in NOISE_ENTRY_PLATFORMS:
            urls += [(u, "public") for u in self.app.access.noise_urls()]
        if cfg.relay_active:  # 没有 https 公网入口的机器才有中继，排最后：只走 Noise WS
            urls.append((f"{cfg.relay_url}/h/{self.app.keys.host_id}", "relay"))
            # 备用域名（同一个中继的另一个域名，进同一个房间）：同档入口，客户端按各自网络挑最快的；本机服务只开主地址那一条连接
            from ..mesh.self_relay import backup_urls  # 函数内导入：self_relay 间接依赖 auth，顶层导入会成环

            urls += [(f"{b}/h/{self.app.keys.host_id}", "relay") for b in backup_urls(self.app)]
        seen: set[str] = set()
        uniq = [(u, k) for u, k in urls if not (u in seen or seen.add(u))]
        if remote and any(k != "local" for _, k in uniq):
            # 发给别的机器的名册里，这台 Familiar 自己的回环地址对它没用，还可能是它自己机器上的另一个 Familiar（本机开发核 / 另一份数据）：有别的地址就不带
            uniq = [(u, k) for u, k in uniq if k != "local"]
        return [{"core_id": cfg.core_id, "url": u, "priority": i, "kind": k, **({"region": regions[u]} if u in regions else {})}
                for i, (u, k) in enumerate(uniq)]

    def login(self, node_id: str, platform: str, display_name: str = "", device_family: str = "",
              internal: bool = False, rejoin: bool = False, *, allow_auto: bool = True,
              local: bool = True, route: str = "", bound: str = "") -> dict:
        """本机免登录（allow_auto 由 trust.auto_login_ok 的真实来源结果决定：Core 本机直接发来的，或还没有主人时直连来的首台设备）。
        口令已物理删除：allow_auto 为假时这里没有第二条路，直接 unauthorized，让端走加入链接或设备凭据。
        bound：设备已加入的那台 Familiar 的 host_id（check_bound）。internal：不算设备的登录（不进 devices 表）；rejoin：被移除的设备重新连接。
        local=False（局域网 / 隧道 / 公网来的 HTTP 登录）：internal 或内部节点名一律不认——否则谁都能自称内部、拿一枚不进设备表的令牌。
        一次性 claim 不在这里：它只有一条路 Auth.redeem_claim（避免空 claim 落回这里的免登录）。"""
        if not node_id or platform not in PLATFORMS:
            raise AuthError("bad_request", f"需要 node_id，platform 取 {PLATFORMS}")
        self.check_bound(bound)
        if not allow_auto:
            # 没有口令、没有 6 位确认：这台设备只能拿加入链接（Noise）或自己的设备凭据换令牌
            raise AuthError("unauthorized", "这台设备要用加入链接或本机设备凭据登录")
        as_internal = internal or node_id in INTERNAL_NODES
        if as_internal and not local:
            raise AuthError("unauthorized", "不算设备的内部登录只接受本机发起的请求")
        if not as_internal and not self.has_live_tokens(node_id):
            self._check_device_room()
        self.owner_id()  # [auth] auto_login：单用户免登录（owner 没有就建）
        fresh = not self.has_live_tokens(node_id)
        if not as_internal:
            self._check_removed(node_id, rejoin)
            self.upsert_device(node_id, platform, display_name, device_family)
        out = self._issue(node_id, platform, display_name or node_id, internal=as_internal, remote=not local, with_secret=True)
        if not as_internal:
            self.joined(node_id, platform, display_name, "local" if local else "open", route, fresh=fresh)
        return out

    def login_approved(self, node_id: str, platform: str, display_name: str = "", device_family: str = "", replace: bool = False) -> dict:
        """新设备登录被已登录设备批准（6 位确认已删除，保留这条域方法供安装脚本 / 内部审批用）：不验口令；被移除过的设备视为重新连接。
        replace：替换申请（设备令牌丢了 / 作废了，docs/design/identity-system.md）：先吊销这个 node_id 现有的全部令牌，再签发新的，已连着的旧连接随之断开。
        申请创建时查过占用，但等到批准时身份可能已被链接 / claim 先占用：非替换批准在签发同一事务里再判一次（node_taken），
        不覆写已有在用身份、不签第二个主体；只有另一台设备批准的替换申请才能吊销旧令牌。"""
        self.owner_id()
        with self.db.write() as c:
            if not replace:
                self._require_joinable(node_id)
            self._check_removed(node_id, True)
            self.upsert_device(node_id, platform, display_name, device_family)
            if replace:
                c.execute("UPDATE auth_tokens SET revoked=1 WHERE node_id=? AND revoked=0", (node_id,))
            out = self._issue(node_id, platform, display_name or node_id, remote=True, with_secret=True)
        if replace:
            self.revoked()
        return out

    def set_approval(self, node_id: str, by: str, route: str) -> None:
        """新设备登录被批准：记下哪台设备（by = 它的 node_id）、什么时候、请求从哪条路线来（设备页显示「由 … 允许」）。"""
        with self.db.write() as c:
            c.execute("UPDATE devices SET approved_by=?, approved_at=?, approved_route=? WHERE node_id=?", (by or None, now(), route or None, node_id))

    def refresh(self, refresh_token: str, node_id: str, bound: str = "", remote: bool = False) -> dict:
        self.check_bound(bound)
        # 被移除的设备：令牌已随移除吊销，先查移除标记，回 403 device_removed 而不是 401（CONTRACT「登录」）
        own = self.db.one("SELECT node_id FROM auth_tokens WHERE token_hash=? AND kind='refresh'", (_h(refresh_token or ""),))
        if own and own["node_id"] == node_id:
            self._check_removed(node_id, False)
        try:
            row = self._row(refresh_token, "refresh")
        except AuthError:
            self._log_refresh_reject(refresh_token, node_id)
            raise
        if row["node_id"] != node_id:
            self._log_refresh_reject(refresh_token, node_id)
            raise AuthError("unauthorized", "refresh_token 不属于这个 node_id")
        with self.db.write() as c:  # 一枚刷新令牌只能换一次：认领和作废是同一句（并发两次刷新，后到的这句改不到行，不签第二对令牌）
            if not c.execute("UPDATE auth_tokens SET revoked=1 WHERE token_hash=? AND revoked=0", (_h(refresh_token),)).rowcount:
                self._log_refresh_reject(refresh_token, node_id)
                raise AuthError("unauthorized", "登录凭据无效或已过期")
        return self._issue(node_id, row["platform"], row["display_name"], internal=bool(row["internal"]), remote=remote)

    def _log_refresh_reject(self, refresh_token: str, node_id: str) -> None:
        """刷新被拒时记下原因类别（不记令牌本身）：unknown = 库里没有这枚（端拿着别处 / 旧库签发的）、revoked = 已被轮换或吊销（端手里是过期副本）、
        expired = 过期、node_mismatch = 令牌属于别的 node_id。端只看到 401，排查「重启 / 升级后设备卡在连不上」全靠这一行。"""
        import logging

        row = self.db.one("SELECT node_id, revoked, expires_at, created_at FROM auth_tokens WHERE token_hash=? AND kind='refresh'", (_h(refresh_token or ""),))
        if not row:
            reason, age = "unknown", ""
        elif row["node_id"] != node_id:
            reason, age = "node_mismatch", ""
        elif row["revoked"]:
            reason, age = "revoked", f" 签发于 {int(now() - row['created_at'])} 秒前"
        else:
            reason, age = "expired", ""
        logging.getLogger("pam.auth").info("刷新令牌被拒 node=%s 原因=%s%s", node_id or "-", reason, age)

    def _row(self, token: str, kind: str) -> dict:
        row = self.db.one("SELECT * FROM auth_tokens WHERE token_hash=? AND kind=?", (_h(token or ""), kind))
        if not row or row["revoked"] or row["expires_at"] < now():
            self._log_access_reject(token, kind)
            raise AuthError("unauthorized", "登录凭据无效或已过期")
        return row

    def _log_access_reject(self, token: str, kind: str) -> None:
        """访问令牌被拒时记一行原因类别（不记令牌本身），与刷新对称。

        端上只看到 401（响应体 110 B）；没有这行日志时，「设备卡在连不上」只能靠反查 auth_tokens 定责
        ——例如 K20 验收里那条直连上传的 401，事后要读库才知道是 unknown（别的核签发 / 旧族被清）。
        reason 口径与 `_log_refresh_reject` 一致：unknown / revoked / expired / empty。
        """
        import logging

        if not token:
            reason = "empty"
        else:
            row = self.db.one("SELECT revoked, expires_at FROM auth_tokens WHERE token_hash=? AND kind=?", (_h(token), kind))
            if not row:
                reason = "unknown"
            elif row["revoked"]:
                reason = "revoked"
            else:
                reason = "expired"
        logging.getLogger("pam.auth").info("访问令牌被拒 kind=%s 原因=%s", kind, reason)

    def check_access(self, token: str) -> dict:
        """令牌 → 这是谁：`{node_id, platform, display_name}` + 成员关系（有的话）；无效抛 AuthError。

        成员关系（WP-02 身份平面：设备令牌必须落到真实成员角色）——`member_claims` 的结果并进来：
          · 没有成员关系 → 不带 member 字段 → `resolve_principal` 落平面 A `local_owner`（本机主人不降权）；
          · 只读成员 → `{member_id, team_id, project_roles: {"*": "read"}, member_status}` → 平面 B
            `team_member` + read 档 → 写操作在判定层就是 `403 role_insufficient`；
          · `write` 成员 → 同一个平面、`write` 档 → 能写。
        令牌本身不带成员信息（令牌是「这台设备登录过」的凭据，不是身份快照）：改档 / 邀请兑换立刻生效，
        端上不用重新登录，也不会因为升级前签的令牌丢掉既有身份。
        """
        if token.startswith("pct_"):
            return self.app.hybrid.identity.check_access(token)
        r = self._row(token, "access")
        # 紧急撤销要「下一次请求就断」：令牌签名还在有效期内也不认（撤销是治理动作，不等它自然过期）
        self._assert_device_not_revoked(r["node_id"])
        # 平台从服务端设备表现读（查不到再退回令牌行）：早先版本签发时可能被报文里的 platform 污染，
        # 权限判断（mac_device）只看这份经过服务端持久化绑定的平台，不再把令牌里的展示标签当授权凭证。
        stored = self._persisted_platform(r["node_id"]) if not r["internal"] else ""
        platform = stored or r["platform"]
        out = {"node_id": r["node_id"], "platform": platform, "display_name": r["display_name"],
               "platform_verified": bool(stored),
               **({"internal": True} if r["internal"] else {})}
        out.update(self.member_claims(r["node_id"]))
        return out

    def _persisted_platform(self, node_id: str) -> str:
        """设备表里服务端持久化的平台；行不存在 / 没登记 / 不在枚举里返回空串（调用方 fail closed）。"""
        if not node_id:
            return ""
        row = self.device(node_id)
        platform = str((row or {}).get("platform") or "").strip()
        return platform if platform in PLATFORMS else ""

    def member_claims(self, node_id: str) -> dict:
        """这台设备的成员关系（模块级 `member_claims` 的绑定版）：每次判定现读，不缓存。"""
        return member_claims(self.db, node_id)

    def refresh_claims(self, claims) -> dict:
        """把一份 claims 的成员关系现读重填（`principal_of_connection` 每条连接都走这一步）。

        为什么不能只在登录时填一次：邀请兑换、成员改档、把设备从只读改成可写，都是**连接还连着**时发生的。
        claims 在握手时被拷进 `conn.who`，不刷新的话同一条连接会用旧平面一直判到端上重连——
        那正是「只读成员照样能写」的另一半。这里只换成员那几个键，platform / internal / node_id 原样不动。
        Familiar 互联的 `pct_` 身份（platform=core）与人机无关，原样返回。
        """
        who = dict(claims or {})
        node_id = str(who.get("node_id") or "")
        if not node_id or who.get("platform") == "core":
            return who
        for key in MEMBER_CLAIM_KEYS:
            who.pop(key, None)
        who.update(self.member_claims(node_id))
        return who

    def _assert_device_not_revoked(self, node_id: str) -> None:
        """全局合规策略的撤销名单里有没有这台设备：有 → 401 device_revoked。

        读的是中性层 pam.conf.enterprise_policy（FAMILIAR_ENTERPRISE_POLICY 为准，PAM_ENTERPRISE_POLICY 是别名）：
        identity 是标准版也会装载的内核，按 edition.py 的装配契约不许 import pam.enterprise。
        策略文件读坏了按「没有撤销名单」处理：一个写错的 TOML 不该把整台机器的设备全部踢下线，
        解析错误由管理面（策略写入 / policy show）当面报出来。
        """
        if not node_id:
            return
        try:
            revoked = enterprise_policy.device_revoked(node_id)
        except enterprise_policy.PolicyError:
            return
        if revoked:
            raise AuthError("device_revoked", "这台设备已被管理员撤销，请重新加入", node_id=str(node_id))

    # ---------- 设备（A4:settings-devices §8） ----------
    def _check_removed(self, node_id: str, rejoin: bool) -> None:
        r = self.db.one("SELECT removed_at FROM devices WHERE node_id=?", (node_id,))
        if not r or not r["removed_at"]:
            return
        if not rejoin:
            raise AuthError("device_removed", "这台设备已被移除")
        with self.db.write() as c:
            c.execute("UPDATE devices SET removed_at=NULL WHERE node_id=?", (node_id,))

    def _require_joinable(self, node_id: str) -> None:
        """新加入（claim / 加入码 / 非替换批准）能不能占用这个 node_id：在一段写事务里调，读到的是已提交的最新状态。
        已登记、没被移除、还有有效令牌的身份不能被另一台设备顶替（node_taken）；已移除设备的重连按各通道现行契约（_check_removed）走。"""
        row = self.db.one("SELECT removed_at FROM devices WHERE node_id=?", (node_id,))
        if row and not row["removed_at"] and self.has_live_tokens(node_id):
            raise AuthError("node_taken", "这个设备标识已经登录着，换一个再试")

    def upsert_device(self, node_id: str, platform: str, display_name: str, device_family: str = "") -> None:
        """登记 / 更新设备行。已有身份的 platform、device_family 不被报文覆盖（已确认的占用冲突在这之前就 node_taken 了；
        这里只剩同一身份的重连、补名）：显示名与最近在线照旧更新。"""
        fam = device_family if device_family in FAMILIES else default_family(platform)
        t = now()
        with self.db.write() as c:
            c.execute("INSERT INTO devices(node_id,platform,device_family,display_name,last_seen_at,created_at) VALUES(?,?,?,?,?,?)"
                      " ON CONFLICT(node_id) DO UPDATE SET"
                      " platform=CASE WHEN COALESCE(devices.platform,'')='' THEN excluded.platform ELSE devices.platform END,"
                      " device_family=CASE WHEN COALESCE(devices.device_family,'')='' THEN excluded.device_family ELSE devices.device_family END,"
                      " display_name=COALESCE(NULLIF(excluded.display_name,''), devices.display_name), last_seen_at=excluded.last_seen_at",
                      (node_id, platform, fam, display_name or "", t, t))

    def note_node(self, node_id: str, platform_: str, display_name: str) -> None:
        """节点注册时调（Nodes.on_register）：只更新端上报名，不碰 custom_name；没登录过、只注册了节点的手机 / 电脑首次补一行（不动 removed_at）。"""
        t = now()
        with self.db.write() as c:
            if platform_ in PLATFORMS and node_id not in INTERNAL_NODES:
                c.execute("INSERT OR IGNORE INTO devices(node_id,platform,device_family,display_name,last_seen_at,created_at) VALUES(?,?,?,?,?,?)",
                          (node_id, platform_, default_family(platform_), display_name or "", t, t))
            if display_name:
                c.execute("UPDATE devices SET display_name=? WHERE node_id=?", (display_name, node_id))

    def purge_expired(self, at: float, days: float | None = None) -> dict:
        """删过期超过 days 天的登录令牌行（access / refresh 都算，吊销与否不看；days 不给就取 policies/retention.toml 的 keep_days_after_expiry，默认 7）。
        返回 {deleted}。表很小（每次登录 / 刷新各加两行），一个短写事务够了。"""
        from ..base import design

        days = float(design.policy("retention").get("auth_tokens.keep_days_after_expiry", 7)) if days is None else days
        if days <= 0:
            return {"deleted": 0}
        with self.db.write() as c:
            return {"deleted": c.execute("DELETE FROM auth_tokens WHERE expires_at<?", (at - days * 86400,)).rowcount}

    def device(self, node_id: str) -> dict | None:
        return self.db.one("SELECT * FROM devices WHERE node_id=?", (node_id,))

    def devices(self) -> list[dict]:
        """未移除的设备；name = 用户改的名字或端上报的名字（等于 node_id 时为空，界面显示「未命名设备」）。"""
        out = []
        for r in self.db.all("SELECT * FROM devices WHERE removed_at IS NULL"):
            name = r["custom_name"] or (r["display_name"] if r["display_name"] != r["node_id"] else "") or ""
            out.append({**r, "name": name})
        return out

    def touch_device(self, node_id: str) -> None:
        with self.db.write() as c:
            c.execute("UPDATE devices SET last_seen_at=? WHERE node_id=?", (now(), node_id))

    def note_connection(self, node_id: str, build: str, route: str, seen_route: str) -> None:
        """hello 时记下这台设备的构建号和路线；只更新已登记的设备行。
        build 一律存**端上报的那个值**（原样，hello_meta 已去空白、截 64 字）；端没报就显式存 "unknown"（UNKNOWN_BUILD），
        不写 NULL、也不拿 Core 自己的版本 / 发版清单里的 build 顶替——设备页显示的数字必须能追到这一行 hello。"""
        build = stored_build(build)
        with self.db.write() as c:
            c.execute("UPDATE devices SET build=?, route=?, seen_route=?, connected_at=? WHERE node_id=?",
                      (build, route or None, seen_route or None, now(), node_id))

    def note_hello(self, node_id: str, build: str, route: str, seen_route: str) -> None:
        """hello 的登记写，一行一次 UPDATE：构建号 / 路线 / 连接时刻 / 最后见到。

        和 note_connection + touch_device 分开两次写相比省一笔事务。事务在这条路径上很贵：每笔 BEGIN IMMEDIATE
        + COMMIT 就是一次 fsync，而 hello 跑在事件循环线程上（见 entry/gateway.py `_hello_register`）。

        build 走和 note_connection 同一个归一（stored_build）：端没报就记 UNKNOWN_BUILD 而不是 NULL——合并写省的是
        事务次数，不是真值语义。"""
        t = now()
        with self.db.write() as c:
            c.execute("UPDATE devices SET build=?, route=?, seen_route=?, connected_at=?, last_seen_at=? WHERE node_id=?",
                      (stored_build(build), route or None, seen_route or None, t, t, node_id))

    def rename_device(self, node_id: str, name: str) -> None:
        with self.db.write() as c:
            c.execute("UPDATE devices SET custom_name=? WHERE node_id=?", (name, node_id))

    def remove_device(self, node_id: str) -> None:
        """吊销这个 node_id 的全部令牌，设备行记 removed_at、清 custom_name；它生成的加入码、发起的待确认登录一并作废。"""
        with self.db.write() as c:
            c.execute("UPDATE auth_tokens SET revoked=1 WHERE node_id=?", (node_id,))
            c.execute("UPDATE devices SET removed_at=?, custom_name=NULL WHERE node_id=?", (now(), node_id))
            self.app.nodes.drop(node_id, c=c)
            pairings = self._pairings()
            kept = {h: v for h, v in pairings.items() if v.get("by") != node_id}
            if len(kept) != len(pairings):
                self._save_pairings(c, kept)
        self.drop_device_secrets(node_id)  # 移除设备＝这台机器不再被信任：凭据一起废，留着它就等于还能换令牌
        self.bus.emit(DEVICE_REMOVED, {"node_id": node_id})  # 它拉来的后台候选和接过来的目标由 history_loop 观察到后收起
        self.revoked()

    def has_tokens(self, node_id: str) -> bool:
        """这个 node_id 名下还有没过期的令牌行（已吊销的也算：刚被移除的设备要认得出来）；过期的不算（Auth.purge_expired 本来也会清掉）。"""
        return bool(self.db.one("SELECT 1 FROM auth_tokens WHERE node_id=? AND expires_at>? LIMIT 1", (node_id, now())))

    def has_live_tokens(self, node_id: str) -> bool:
        """还有没吊销、没过期的令牌。"""
        return bool(self.db.one("SELECT 1 FROM auth_tokens WHERE node_id=? AND revoked=0 AND expires_at>? LIMIT 1", (node_id, now())))

    def live_device_count(self) -> int:
        """现在登录着的设备台数（有没吊销、没过期的 access 令牌，不算内部登录）。"""
        row = self.db.one("SELECT COUNT(DISTINCT node_id) AS n FROM auth_tokens WHERE kind='access' AND revoked=0 AND expires_at>? AND internal=0",
                          (now(),))
        return int((row or {}).get("n") or 0)

    def _check_device_room(self) -> None:
        """这台 Familiar 上最多留几台登录着的设备（policies/gateway.toml [limits] devices_max_per_host，默认 16）。
        以前没有上限：任何一条能免登录的路（本机回环直放、还没有主人的窗口期）都能无限铸 device_secret，
        每铸一枚就是一台永久设备，设备页面上还看不出哪台是刚刚冒出来的。到上限时要求先在设备页移除一台，
        不自动挤掉别人的登录（那会让别的端毫无征兆地掉线）。"""
        from ..base import design

        cap = max(1, int(design.policy("gateway").get("limits.devices_max_per_host", 16)))
        have = self.live_device_count()
        if have >= cap:
            raise AuthError("device_limit", f"这台 Familiar 已经登录了 {have} 台设备（上限 {cap}）：先在设备页移除一台再加入")

    # ---------- 登录事件与系统通知（auth_security.py） ----------
    def others_live(self, node_id: str) -> bool:
        """除 node_id 外还有没有登录着的设备（令牌没吊销没过期；不算内部登录）。"""
        return bool(self.db.one("SELECT 1 FROM auth_tokens WHERE node_id!=? AND revoked=0 AND expires_at>? AND internal=0 AND kind IN ('access','refresh') LIMIT 1",
                                (node_id, now())))

    def _device_label(self, node_id: str, fallback: str = "") -> str:
        d = self.device(node_id) if node_id else None
        name = (d.get("custom_name") or d.get("display_name") or "") if d else ""
        name = name or fallback
        return "" if name == node_id else name

    def joined(self, node_id: str, platform: str, display_name: str, method: str, route: str = "", by: str = "", fresh: bool = True) -> None:
        """一台设备成功加入 / 登录：记登录事件；这台之前没有有效令牌（新设备、登出过、被移除过、令牌到期）且还有别的设备登录着，就发系统通知（本机免口令的登录只记事件、不通知：那是本机自己）。
        登录事件写不进去不能挡住登录本身。"""
        try:
            login_events.record(self.app, "device_joined", node_id=node_id, name=self._device_label(node_id, display_name), platform=platform, method=method, route=route,
                                by=by, notify=bool(fresh and method != "local" and self.others_live(node_id)), actor=node_id)
        except Exception:
            import logging

            logging.getLogger("pam.auth").exception("记登录事件失败（%s）", node_id)

    def event(self, kind: str, **kw) -> dict | None:
        try:
            return login_events.record(self.app, kind, **kw)
        except Exception:
            import logging

            logging.getLogger("pam.auth").exception("记登录事件失败（%s）", kind)
            return None

    def _revoke_everyone_but(self, keep_node: str | None) -> None:
        with self.db.write() as c:
            if keep_node:
                c.execute("UPDATE auth_tokens SET revoked=1 WHERE node_id!=?", (keep_node,))
            else:
                c.execute("UPDATE auth_tokens SET revoked=1")
            self.db.kv_del("devices.pairing")  # 丢了的设备生成过的加入链接一并作废
        self.clear_claim()

    # ---------- 登出（M2、M3） ----------
    def logout(self, node_id: str) -> None:
        """登出这台设备：吊销它的全部令牌（访问 + 刷新）、作废它生成的加入链接和待批登录；设备仍留在名册（离线）、不记 removed_at，可以再登录。
        调用方负责在回复发出去之后再调 revoked() 断开它连着的连接。"""
        with self.db.write() as c:
            c.execute("UPDATE auth_tokens SET revoked=1 WHERE node_id=?", (node_id,))
            pairings = self._pairings()
            kept = {h: v for h, v in pairings.items() if v.get("by") != node_id}
            if len(kept) != len(pairings):
                self._save_pairings(c, kept)
        self.drop_device_secrets(node_id)  # 凭据也能换令牌，登出就得一起废
        d = self.device(node_id)
        self.event("logout", node_id=node_id, name=self._device_label(node_id), platform=(d or {}).get("platform") or "", actor=node_id, notify=False)

    def logout_others(self, keep_node: str) -> int:
        """退出所有其他设备：除 keep_node 外所有令牌（含加入链接、待批登录）作废，名册不动。先发通知再吊销。返回被吊销的未过期访问令牌数（大致等于被踢掉的连接数）。"""
        d = self.device(keep_node)
        n = (self.db.one("SELECT COUNT(DISTINCT node_id) AS n FROM auth_tokens WHERE node_id!=? AND revoked=0 AND expires_at>? AND internal=0 AND kind='access'", (keep_node, now())) or {"n": 0})["n"]
        self.event("logout_others", node_id=keep_node, name=self._device_label(keep_node), platform=(d or {}).get("platform") or "", actor=keep_node, notify=True,
                   detail={"devices": int(n)})
        self._revoke_everyone_but(keep_node)
        return int(n)
