# 共享算力分享方的存储与限额（proto/CONTRACT.md「共享算力 v1」）：分享（口令只存哈希）、兑换人、按自然日（UTC+8）记的用量。
# 限额在这里本地执行一份（relay 也执行一份，哪边先超就按哪边拒）：每日 / 总 token 按整个分享算，人数按没被踢的兑换人算，并发在 forward.py。
# 人数默认是 1（严格一次性兑换，见 ComputeShare.create 的默认值与 join 的一次性判定）：一条链接只给一台设备；
#   max_members > 1 的多人分享照旧能用（以前建的、或显式传人数的），只是不再是默认。
# 方式 mode（用户 11-11 定两种）：quota 按 token 分（必须有 total_tokens 或 daily_tokens）/ unlimited 不限量、只给并发（1 到这台机器名额的一半，见 ComputeShare.unlimited_cap）。
# seat（席位：每人同时 1 个请求，max_members = 席位数）是旧方式，新建页不再给，旧分享照常能用。
# 用量三类：新算的输入（prefill）、命中缓存的输入、输出，都按 1:1 扣额度；prompt_tokens 含命中缓存的那部分，cached_tokens 单记一份给界面分开显示。
# 范围 scope：public（谁拿到口令都能兑换）/ direct（只有 allow 里的兑换方设备 id 能兑换，别的设备一律按算力链接不对处理，不透露分享存在）。
# 用法：s = Store(app)；row = s.create("给小王", {"total_tokens": "100M"})；s.check(share_id, member_id) 不过抛 Denied(status, 中文原因)
from __future__ import annotations

import json
import re
import time

from ..store import ledger
from ..store.db import new_id, now
from . import codes

LIMIT_KEYS = ("daily_tokens", "total_tokens", "expires_at", "max_members", "concurrency")
MODES = ("quota", "seat", "unlimited")
SCOPES = ("public", "direct")
UNITS = {"K": 10**3, "M": 10**6, "B": 10**9}
DEVICE_RE = re.compile(r"^[a-z2-7]{16}$")  # 兑换方设备 id（share-relay：base32(sha256(Ed25519 公钥)[:10]) 小写）
MAX_ALLOW = MAX_MEMBERS = 10  # 人数上限（公开口令的最多几人、指定的人名单），Web / Android / Core 三处一致（G-D27-37）；人数按设备算
DEFAULT_TOTAL = 10_000_000  # 限额方式不填额度时的总量：1000 万 tokens，和界面预设的默认档一致（用户 11-06 定：按预设，不用 PRD 的 10B 例子）
TZ_S = 8 * 3600
SCHEMA = """
CREATE TABLE IF NOT EXISTS share_shares (share_id TEXT PRIMARY KEY, code_hash TEXT NOT NULL UNIQUE, code_hint TEXT NOT NULL,
  label TEXT NOT NULL DEFAULT '', pw TEXT, limits TEXT NOT NULL, created_at REAL NOT NULL, revoked_at REAL,
  mode TEXT NOT NULL DEFAULT 'quota', scope TEXT NOT NULL DEFAULT 'public', allow TEXT NOT NULL DEFAULT '[]', display_name TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS share_members (member_id TEXT PRIMARY KEY, share_id TEXT NOT NULL, device_id TEXT NOT NULL,
  joined_at REAL NOT NULL, kicked_at REAL, name TEXT NOT NULL DEFAULT '', left_at REAL, UNIQUE(share_id, device_id));
CREATE TABLE IF NOT EXISTS share_usage (member_id TEXT NOT NULL, day TEXT NOT NULL, prompt_tokens INTEGER NOT NULL DEFAULT 0,
  completion_tokens INTEGER NOT NULL DEFAULT 0, requests INTEGER NOT NULL DEFAULT 0, last_at REAL, cached_tokens INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(member_id, day));
"""


class Denied(Exception):
    def __init__(self, status: int, msg: str, code: str | None = None):
        super().__init__(msg)
        self.status = status
        self.code = code  # 稳定原因码（daily_limit / total_limit / owner_quota_short）：中继与接收方只读它，不读 msg 里的话


# 一次性分享（默认人数 1）已经被别的设备兑换过：第 2 台设备一律拒（退出 / 被踢之后也不放行，见 Store.join）
ONE_SHOT_TAKEN = "这个分享是一次性的，已经有人兑换过了：一条链接只给一台设备。要让别的设备用，请重新生成一条链接"


def day(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime((ts if ts is not None else now()) + TZ_S))


def tokens(v):
    """token 数：整数，或 "10B" / "500M" / "20K"（单位大小写都行）。"""
    if isinstance(v, str):
        m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([KkMmBb]?)\s*", v)
        if not m:
            raise ValueError(f"额度写成整数或 10B / 500M / 20K：{v}")
        v = float(m.group(1)) * UNITS.get(m.group(2).upper(), 1)
    return v


def check_limits(raw, mode: str = "quota", scope: str = "public", allow=None, max_conc: int | None = None, cap_people: bool = True) -> dict:
    """校验并补全限额：返回 {mode, scope, allow, limits}。max_conc：最多给几个并发（整台机器分出去的合计，两种方式一样，见 ComputeShare.unlimited_cap；新建、改并发时传）。
    cap_people：查人数上限（新建、改人数或名单时；以前建的超过上限的分享改别的项不拦）。"""
    raw = dict(raw or {})
    if not isinstance(raw, dict) or set(raw) - set(LIMIT_KEYS):
        raise ValueError(f"limits 只能有 {', '.join(LIMIT_KEYS)}")
    if mode not in MODES:
        raise ValueError("mode 只能是 quota / seat / unlimited")
    if scope not in SCOPES:
        raise ValueError("scope 只能是 public / direct")
    for k in ("daily_tokens", "total_tokens"):
        if raw.get(k) is not None:
            raw[k] = tokens(raw[k])
    out = {}
    for k in LIMIT_KEYS:
        v = raw.get(k)
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0):
            raise ValueError(f"{k} 必须是正数或 null（不限）")
        if v is None or k == "expires_at":
            out[k] = None if v is None else float(v)
        elif k in ("max_members", "concurrency"):
            if not float(v).is_integer():  # 0.9 人、2.7 个并发不截断：截成 0 谁都用不了，截成 2 也不是他填的数
                raise ValueError(f"{k} 必须是整数")
            out[k] = int(v)
        else:  # token 额度：单位换算后向下取整，至少 1
            if int(v) < 1:
                raise ValueError(f"{k} 至少 1 额度")
            out[k] = int(v)
    if out["expires_at"] is not None and out["expires_at"] <= now():
        raise ValueError("expires_at 必须在将来")
    if mode == "quota" and out["total_tokens"] is None and out["daily_tokens"] is None:
        out["total_tokens"] = DEFAULT_TOTAL
    if mode != "quota" and (out["total_tokens"] is not None or out["daily_tokens"] is not None):
        raise ValueError("席位和无限方式不计量，不能填额度")
    allow = list(dict.fromkeys(allow or []))
    if cap_people and out["max_members"] is not None and out["max_members"] > MAX_MEMBERS:
        raise ValueError(f"最多 {MAX_MEMBERS} 人（按设备算，同一个人两台设备算两人）")
    if scope == "direct":
        if not allow or (cap_people and len(allow) > MAX_ALLOW) or not all(isinstance(d, str) and DEVICE_RE.match(d) for d in allow):
            raise ValueError(f"指定的人要填对方的分享号（16 位小写字母数字，最多 {MAX_ALLOW} 个）")
    elif allow:
        raise ValueError("公开口令不用填 allow")
    if mode == "seat":
        out["max_members"] = out["max_members"] or (len(allow) if scope == "direct" else 1)
        out["concurrency"] = out["max_members"]  # 每人同时 1 个，整个分享最多席位数个
    elif scope == "direct":
        out["max_members"] = None  # 指定的人：名单人数就是上限，不单独存（存了就是派生值，名单加人后会停在旧人数）；实际上限见 effective_limits
    if mode != "seat" and max_conc is not None:  # 两种方式都按这台机器的名额算上限（N-D27-09）
        out["concurrency"] = out["concurrency"] or max_conc
        if out["concurrency"] > max_conc:
            raise ValueError(f"最多给 {max_conc} 个并发")
    return {"mode": mode, "scope": scope, "allow": allow, "limits": out}


def effective_limits(s: dict) -> dict:
    """实际生效的限额：发给中继、给端上显示、兑换时判人数都只用它。指定的人（非席位）的人数上限 = 当前名单人数。"""
    lim = dict(s["limits"])
    if s["scope"] == "direct" and s["mode"] != "seat":
        lim["max_members"] = len(s["allow"])
    return lim


class Store:
    def __init__(self, app):
        self.db = app.db
        self.db.ensure(SCHEMA)
        # 一次性清掉以前存进库的派生人数（指定的人建分享时用名单人数补的 max_members）；之后读取只走 effective_limits。可重跑
        with self.db.write() as c:
            c.execute("UPDATE share_shares SET limits=json_set(limits, '$.max_members', json('null')) "
                      "WHERE scope='direct' AND mode!='seat' AND json_extract(limits, '$.max_members') IS NOT NULL")

    def create(self, label: str, spec: dict, display_name: str = "") -> dict:
        """spec = check_limits(...) 的结果。口令就是唯一密钥，不另设密码（用户 11-06 定）。"""
        code = codes.new_code()
        sid = new_id("share")
        with self.db.write() as c:
            c.execute("INSERT INTO share_shares(share_id,code_hash,code_hint,label,pw,limits,created_at,mode,scope,allow,display_name) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (sid, codes.code_hash(code), codes.hint(code), label, None, json.dumps(spec["limits"]), now(),
                       spec["mode"], spec["scope"], json.dumps(spec["allow"]), display_name))
        return {**self.get(sid), "code": code}

    def get(self, share_id: str) -> dict:
        r = self.db.one("SELECT * FROM share_shares WHERE share_id=?", (share_id,))
        if not r:
            raise KeyError(f"没有分享 {share_id}")
        lim = json.loads(r["limits"])
        exp = lim.get("expires_at")
        status = "revoked" if r["revoked_at"] else "expired" if exp and exp <= now() else "active"
        return {"share_id": r["share_id"], "label": r["label"], "display_name": r["display_name"], "code_hint": r["code_hint"],
                "mode": r["mode"], "scope": r["scope"], "allow": json.loads(r["allow"]), "limits": lim, "status": status, "created_at": r["created_at"], "revoked_at": r["revoked_at"],
                "_code_hash": r["code_hash"]}

    def update(self, share_id: str, label: str | None, spec: dict, display_name: str | None = None) -> None:
        """改限额 / 名单 / 备注；口令、方式、范围不能改（要换就撤销重建）。"""
        with self.db.write() as c:
            c.execute("UPDATE share_shares SET limits=?, allow=?, label=COALESCE(?, label), display_name=COALESCE(?, display_name) WHERE share_id=?",
                      (json.dumps(spec["limits"]), json.dumps(spec["allow"]), label, display_name, share_id))

    def all(self) -> list[dict]:
        return [self.get(r["share_id"]) for r in self.db.all("SELECT share_id FROM share_shares ORDER BY created_at DESC")]

    def revoke(self, share_id: str) -> None:
        self.get(share_id)
        with self.db.write() as c:
            c.execute("UPDATE share_shares SET revoked_at=? WHERE share_id=? AND revoked_at IS NULL", (now(), share_id))

    def delete(self, share_id: str) -> None:
        """连同接收方和用量记录一起删掉（只给已停止 / 已过期的用，调用方先判）。"""
        self.get(share_id)
        with self.db.write() as c:
            c.execute("DELETE FROM share_usage WHERE member_id IN (SELECT member_id FROM share_members WHERE share_id=?)", (share_id,))
            c.execute("DELETE FROM share_members WHERE share_id=?", (share_id,))
            c.execute("DELETE FROM share_shares WHERE share_id=?", (share_id,))

    def member(self, share_id: str, member_id: str) -> dict:
        r = self.db.one("SELECT * FROM share_members WHERE member_id=? AND share_id=?", (member_id, share_id))
        if not r:
            raise KeyError(f"分享 {share_id} 里没有兑换人 {member_id}")
        return r

    def kick(self, share_id: str, member_id: str) -> None:
        self.member(share_id, member_id)
        with self.db.write() as c:
            c.execute("UPDATE share_members SET kicked_at=? WHERE member_id=? AND kicked_at IS NULL", (now(), member_id))

    def kicked(self, share_id: str) -> list[str]:
        return [r["member_id"] for r in self.db.all("SELECT member_id FROM share_members WHERE share_id=? AND kicked_at IS NOT NULL", (share_id,))]

    def _alive(self, share_id: str) -> dict:
        s = self.get(share_id)
        if s["status"] == "revoked":
            raise Denied(401, "分享方已撤销这个分享")
        if s["status"] == "expired":
            raise Denied(410, "这个分享已过期")
        return s

    def redeem(self, share_id: str, device_id: str, name: str = "") -> str:
        return self.join(share_id, device_id, name)[0]

    def join(self, share_id: str, device_id: str, name: str = "") -> tuple[str, str]:
        """同一设备再兑换拿回原来的 member_id（带了称呼就更新）；被踢过的设备不能再进；退出过的回来重新占一个名额。
        一次性分享（人数上限 1）严格一台设备：这份分享只要有过别的设备（退出过、被移出的也算），第 2 台设备一律拒。
        以前只比「现在坐着几个人」（seated），第 1 人退出或被踢之后座位空了，第 2 台设备拿同一个链接就能复兑。
        返回 (member_id, how)：how = "new" 新建 / "back" 退出后回来 / "same" 本来就在（中继超时撤销时按它还原）。"""
        s = self._alive(share_id)
        if s["scope"] == "direct" and device_id not in s["allow"]:
            raise Denied(403, "算力链接不对")  # 不透露分享存在（share-relay wrong_code 同文案）
        old = self.db.one("SELECT * FROM share_members WHERE share_id=? AND device_id=?", (share_id, device_id))
        if old and old["kicked_at"]:
            raise Denied(403, "你已被分享方移出这个分享")
        if old and not old["left_at"]:
            if name and name != old["name"]:
                with self.db.write() as c:
                    c.execute("UPDATE share_members SET name=? WHERE member_id=?", (name, old["member_id"]))
            return old["member_id"], "same"
        cap = effective_limits(s)["max_members"]
        # 一次性：查库不看座位（含已退出 / 已移出的人），第 1 人走了也算这条链接已经用掉了
        if cap == 1 and self.claimed_by_others(share_id, device_id):
            raise Denied(429, ONE_SHOT_TAKEN)
        if cap is not None and self.seated(share_id) >= cap:
            raise Denied(429, f"这个分享的人数已满（最多 {cap} 人）")
        if old:
            with self.db.write() as c:
                c.execute("UPDATE share_members SET left_at=NULL, name=CASE WHEN ?='' THEN name ELSE ? END WHERE member_id=?", (name, name, old["member_id"]))
            return old["member_id"], "back"
        mid = new_id("mem")
        with self.db.write() as c:
            c.execute("INSERT INTO share_members(member_id,share_id,device_id,joined_at,name) VALUES(?,?,?,?,?)", (mid, share_id, device_id, now(), name))
        return mid, "new"

    def claimed_by_others(self, share_id: str, device_id: str) -> bool:
        """这份分享里除这台设备以外有没有兑换过的人（退出过、被移出的都算）：一次性分享据此只认第一台设备。"""
        return self.db.one("SELECT COUNT(*) AS n FROM share_members WHERE share_id=? AND device_id!=?", (share_id, device_id))["n"] > 0

    def seated(self, share_id: str) -> int:
        """占着名额的人数：没被移出、没自己退出的（人数按设备算：同一个人两台设备算两个）。"""
        return self.db.one("SELECT COUNT(*) AS n FROM share_members WHERE share_id=? AND kicked_at IS NULL AND left_at IS NULL", (share_id,))["n"]

    def undo_redeem(self, member_id: str, how: str) -> None:
        """中继等分享方回话超时、朋友那边已经报错：撤掉这次兑换。新建的删掉（还没用过才删），退出后回来的恢复成已退出。
        一次性分享上这也等于「这次兑换没发生」：这一行删掉后链接才又给得出人（排队等回话超时不该把链接永久作废）。"""
        with self.db.write() as c:
            if how == "new":
                c.execute("DELETE FROM share_members WHERE member_id=? AND NOT EXISTS (SELECT 1 FROM share_usage WHERE member_id=?)", (member_id, member_id))
            elif how == "back":
                c.execute("UPDATE share_members SET left_at=? WHERE member_id=? AND left_at IS NULL", (now(), member_id))

    def leave(self, share_id: str, member_id: str) -> bool:
        """朋友删掉了共享来源（中继转告）：标已退出、放出名额。返回这次是否真的改了（重复转告不再发事件）。"""
        with self.db.write() as c:
            n = c.execute("UPDATE share_members SET left_at=? WHERE member_id=? AND share_id=? AND left_at IS NULL AND kicked_at IS NULL",
                          (now(), member_id, share_id)).rowcount
        return n > 0

    def used(self, share_id: str) -> tuple[int, int]:
        """(今天, 累计) 已用 token，整个分享合计。"""
        q = ("SELECT COALESCE(SUM(u.prompt_tokens+u.completion_tokens),0) AS n FROM share_usage u JOIN share_members m USING(member_id) "
             "WHERE m.share_id=?")
        return (self.db.one(q + " AND u.day=?", (share_id, day()))["n"], self.db.one(q, (share_id,))["n"])

    def room(self, share: dict) -> int | None:
        """还能用多少 token（None = 不限；席位、无限方式不计量）。用完了抛 429。"""
        if share["mode"] != "quota":
            return None
        lim, (today, total) = share["limits"], self.used(share["share_id"])
        if lim["total_tokens"] is not None and total >= lim["total_tokens"]:
            raise Denied(429, f"这个分享的总额度已用完（{lim['total_tokens']} 额度）", "total_limit")
        if lim["daily_tokens"] is not None and today >= lim["daily_tokens"]:
            raise Denied(429, f"今天的额度已用完（每天 {lim['daily_tokens']} 额度），明天 0 点（北京时间）恢复", "daily_limit")
        left = [x for x in (lim["total_tokens"] and lim["total_tokens"] - total, lim["daily_tokens"] and lim["daily_tokens"] - today) if x]
        return min(left) if left else None

    def check(self, share_id: str, member_id: str) -> dict:
        try:
            s = self._alive(share_id)
        except KeyError:  # 分享方重置了数据或换了电脑没搬分享：立即回原因，不让朋友干等到超时
            raise Denied(401, "分享方那边已经没有这个分享了（对方可能重置了 Familiar 或换了电脑），请对方重新分享") from None
        try:
            m = self.member(share_id, member_id)
        except KeyError:
            raise Denied(401, "没有这个兑换人，请重新兑换算力链接") from None
        if m["kicked_at"]:
            raise Denied(403, "你已被分享方移出这个分享")  # 403：中继记成 kicked，朋友看到「已被移出」而不是「已停止」
        if m["left_at"]:
            raise Denied(401, "你已退出这个分享，要再用请重新输入算力链接")
        return s

    def add_usage(self, member_id: str, prompt: int, completion: int, cached: int = 0, *, status: str = "ok", estimated: bool = False,
                  model: str | None = None) -> None:
        """prompt 含命中缓存的 cached（OpenAI usage 口径），三类都按 1:1 计进额度。
        同一个事务里在 usage 表记一行 source=share_out（朋友代跑，统一记账 ledger.py）：数和 share_usage 是同一份，所以对账（usage.reconcile）两边对得上；
        status：ok / cancelled（开始算了被取消）/ failed（出了字才出错）；estimated：没有上游用量、按文字估的。"""
        with self.db.write() as c:
            row = c.execute("SELECT share_id FROM share_members WHERE member_id=?", (member_id,)).fetchone()
            ledger.insert(self.db, role="share", model=model, prompt=prompt, completion=completion, session_id="", source="share_out",
                          source_id=row[0] if row else None, origin="share_serve", status=status, estimated=estimated, bg=True, peer=member_id, kind="share.forward")
            c.execute("INSERT INTO share_usage(member_id,day,prompt_tokens,completion_tokens,cached_tokens,requests,last_at) VALUES(?,?,?,?,?,1,?) "
                      "ON CONFLICT(member_id,day) DO UPDATE SET prompt_tokens=prompt_tokens+excluded.prompt_tokens, "
                      "completion_tokens=completion_tokens+excluded.completion_tokens, cached_tokens=cached_tokens+excluded.cached_tokens, "
                      "requests=requests+1, last_at=excluded.last_at",
                      (member_id, day(), int(prompt), int(completion), min(int(cached), int(prompt)), now()))

    def usage_snapshot(self, share_id: str) -> dict:
        """分享方这边这份分享的额度用量（权威账）：整份分享 + 每个兑换人（含已移出 / 已退出的），今天和累计，prompt+completion 合计。
        sync / usage 帧带给中继，中继按它校正自己的计数（relay/share/worker.js rebase）；day = 北京时间自然日，和 share_usage.day 同一个。"""
        today, total = self.used(share_id)
        members = {m["member_id"]: {"today": m["today_tokens"], "total": m["total_tokens"]} for m in self.usage(share_id)}
        return {"share_id": share_id, "day": day(), "today": today, "total": total, "members": members}

    def split(self, share_id: str) -> dict:
        """整个分享累计用量分三类：新算的输入 / 命中缓存的输入 / 输出（界面分开显示）。"""
        r = self.db.one("SELECT COALESCE(SUM(u.prompt_tokens),0) AS p, COALESCE(SUM(u.cached_tokens),0) AS c, COALESCE(SUM(u.completion_tokens),0) AS d "
                        "FROM share_usage u JOIN share_members m USING(member_id) WHERE m.share_id=?", (share_id,))
        return {"prefill": r["p"] - r["c"], "cached": r["c"], "decode": r["d"]}

    def usage(self, share_id: str) -> list[dict]:
        rows = self.db.all(
            "SELECT m.member_id, m.device_id, m.joined_at, m.kicked_at, m.left_at, m.name, COALESCE(SUM(u.prompt_tokens),0) AS prompt_tokens, "
            "COALESCE(SUM(u.completion_tokens),0) AS completion_tokens, COALESCE(SUM(u.cached_tokens),0) AS cached_tokens, "
            "COALESCE(SUM(u.requests),0) AS requests, MAX(u.last_at) AS last_at, "
            "COALESCE(SUM(CASE WHEN u.day=? THEN u.prompt_tokens+u.completion_tokens END),0) AS today_tokens "
            "FROM share_members m LEFT JOIN share_usage u USING(member_id) WHERE m.share_id=? GROUP BY m.member_id ORDER BY m.kicked_at IS NOT NULL OR m.left_at IS NOT NULL, m.joined_at",
            (day(), share_id))
        for r in rows:
            r["total_tokens"] = r["prompt_tokens"] + r["completion_tokens"]
            r["_device_id"] = r["device_id"]
            r["device"] = r.pop("device_id")[-6:]  # 只露设备 id 尾巴
        return rows
