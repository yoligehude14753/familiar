# 客户端设计参数（B:soul-avatar）：RPC design.policy.get 把 policies/<领域>.toml（叠加 ~/.pam/design 覆盖）给客户端，
# 覆盖文件变了发 design.updated {domain, rev}，客户端重拉（客户端下发配置 client.toml 变了发 config.updated，见 client_config.py）。只开放 CLIENT_DOMAINS，其他领域回 not_found。
# 跑：`uv run python -m pam.chat.avatar` 打印 avatar 包内默认值的 JSON（web / Android 打包默认值由它生成）。
from __future__ import annotations

import json
import logging
import tomllib
from datetime import UTC, date, timedelta
from typing import TYPE_CHECKING

from ..base import clock, design
from ..base.rpc_base import Field, Route, RpcError, Schema
from ..conf.client_config import rev_of
from ..store.db import write_off_loop
from ..store.events import CONFIG_UPDATED, DESIGN_UPDATED, WARDROBE_UPDATED

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.chat.avatar")

CLIENT_DOMAINS = ("avatar",)  # 只有这些领域的参数会发给客户端
WATCH_S = 2.0  # 覆盖文件检查间隔

# 主助理的穿搭与用户上传的其他 Bot 头像相互独立。主聊空闲时，两端离线首屏也按同一日历选衣。
WARDROBE_KV = "wardrobe.bot_main"
_DAILY = (
    ("happy", "02-dots"), ("thinking", "04-gingham"), ("playful", "03-sprinkles"),
    ("proud", "05-stars"), ("sleepy", "00-white"), ("excited", "07-crayon"),
    ("listening", "06-plaid"), ("surprised", "09-stickers"), ("working", "08-monochrome"),
    ("playful", "10-leopard"),
)
_BY_MOOD = {
    "happy": ("02-dots", "05-stars", "03-sprinkles"),
    "thinking": ("04-gingham", "08-monochrome"),
    "playful": ("03-sprinkles", "10-leopard", "07-crayon"),
    "proud": ("05-stars", "09-stickers"),
    "sleepy": ("00-white", "04-gingham"),
    "excited": ("07-crayon", "05-stars", "10-leopard"),
    "listening": ("06-plaid", "04-gingham"),
    "surprised": ("09-stickers", "03-sprinkles"),
    "working": ("08-monochrome", "06-plaid"),
    "concerned": ("04-gingham", "00-white"),
    "sad": ("00-white", "06-plaid"),
}


def _daily_outfit(day: date, mood: str, yesterday: str | None) -> tuple[str, str]:
    """用 mili 自己的主聊状态选衣。空闲时按当地日历轮换，不取聊天内容或用户画像。"""
    index = (day - date(1970, 1, 1)).days
    if mood in _BY_MOOD:
        options = _BY_MOOD[mood]
        outfit = options[index % len(options)]
    elif (day.month, day.day) in ((12, 24), (12, 25)):
        return "excited", "11-christmas"
    elif (day.month, day.day) == (1, 1):
        return "excited", "12-new-year"
    else:
        mood, outfit = _DAILY[index % len(_DAILY)]
    if outfit == yesterday:
        outfit = next(item for item in _BY_MOOD[mood] if item != yesterday)
    return mood, outfit


def _wardrobe_day(stamp: str) -> tuple[date, date]:
    today = clock.now_local(UTC).date()
    try:
        day = date.fromisoformat(stamp)
    except ValueError:
        raise RpcError("bad_request", "日期格式应为 YYYY-MM-DD", param="date") from None
    # 不同时区的端可能同时处于相邻两天。保留所有合法本地日期，不让迟到的请求清除新一天的穿搭。
    if day.isoformat() != stamp or abs((day - today).days) > 1:
        raise RpcError("bad_request", "请使用设备今天的日期（YYYY-MM-DD）", param="date")
    return today, day


def _wardrobe_records(raw: str | None, today: date, outfits: tuple[str, ...]) -> dict[str, dict]:
    try:
        stored = json.loads(raw or "{}")
    except ValueError:
        stored = {}
    records = {}
    for offset in (-1, 0, 1):
        key = (today + timedelta(days=offset)).isoformat()
        row = stored.get(key) if isinstance(stored, dict) else None
        if (isinstance(row, dict) and row.get("date") == key
                and row.get("outfit") in outfits and isinstance(row.get("mood"), str)
                and row["mood"] in _BY_MOOD and type(row.get("manual")) is bool
                and type(row.get("rev")) is int and 0 < row["rev"] < 2**53):
            records[key] = row
    return records


def _wardrobe_read(app: "App", stamp: str, outfits: tuple[str, ...]) -> dict | None:
    today, _ = _wardrobe_day(stamp)
    previous = _wardrobe_records(app.db.kv_get(WARDROBE_KV), today, outfits).get(stamp)
    if not previous:
        return None
    return {"date": stamp, "outfit": previous["outfit"], "mood": previous["mood"],
            "manual": previous["manual"], "rev": previous["rev"]}


def _wardrobe(app: "App", stamp: str, outfits: tuple[str, ...], wear: str | None = None,
              *, mood_hint: str | None = None) -> dict:
    today, day = _wardrobe_day(stamp)
    mood_now = mood_hint if mood_hint is not None else app.soul.snapshot("main")["states"][0]["mood"]
    with app.db.write() as conn:
        records = _wardrobe_records(app.db.kv_get(WARDROBE_KV), today, outfits)
        previous = records.get(stamp)
        if previous:
            mood, outfit = previous["mood"], previous["outfit"]
        else:
            yesterday = records.get((day - timedelta(days=1)).isoformat(), {})
            mood, outfit = _daily_outfit(day, mood_now, yesterday.get("outfit"))
        manual = wear is not None or bool(previous and previous["manual"])
        changed = not previous or (wear is not None and (not previous["manual"] or wear != outfit))
        rev = (previous["rev"] if previous else 0) + int(changed)
        outfit = wear or outfit
        if changed:
            state = {"date": stamp, "outfit": outfit, "mood": mood, "manual": manual, "rev": rev}
            records[stamp] = state
            app.db.kv_set_tx(conn, WARDROBE_KV, json.dumps(records))
            app.bus.emit(WARDROBE_UPDATED, state)
    return {"date": stamp, "outfit": outfit, "mood": mood, "manual": manual, "rev": rev}


def client_policy(domain: str) -> dict:
    """{domain, values, source: package|override, rev}；领域不对外开放时抛 KeyError。"""
    if domain not in CLIENT_DOMAINS:
        raise KeyError(domain)
    pol = design.policy(domain)
    values = pol.as_dict()
    return {"domain": domain, "values": values, "source": "override" if len(pol.sources) > 1 else "package", "rev": rev_of(values)}


def package_defaults(domain: str = "avatar") -> dict:
    """包内默认值（不叠覆盖），给打包进客户端的 JSON 用。"""
    return tomllib.loads((design.PROMPTS_DIR / f"policies/{domain}.toml").read_text(encoding="utf-8"))


class PolicyWatch:
    """记住每个领域上次的 rev，变了就发 design.updated。check() 由 gateway 定时调。"""

    def __init__(self, app: "App"):
        self.app = app
        self.bus = app.bus
        self.revs: dict[str, str] = {}
        self.client_rev: str | None = None  # 上次的客户端下发配置指纹

    def check(self) -> list[str]:
        changed = []
        for d in CLIENT_DOMAINS:
            rev = client_policy(d)["rev"]
            old = self.revs.get(d)
            self.revs[d] = rev
            if old is not None and old != rev:
                self.bus.emit(DESIGN_UPDATED, {"domain": d, "rev": rev})
                changed.append(d)
        if self._client_config():
            changed.append("client")
        return changed

    def _client_config(self) -> bool:
        """客户端下发配置（policies/client.toml）变了：整份推 config.updated，端上不用再拉。"""
        from ..conf.client_config import snapshot

        snap = snapshot()
        old, self.client_rev = getattr(self, "client_rev", None), snap["rev"]
        if old is not None and old != snap["rev"]:
            self.bus.emit_ephemeral(CONFIG_UPDATED, snap)  # 不进事件表：重连时 hello_ok 带着最新的整份，不用补推旧的
            return True
        return False


def routes(app) -> "list[Route]":
    # 衣着目录必须能在安装包中找到，不能由本机的设计覆盖文件扩充。
    outfits = tuple(package_defaults()["mili"]["outfits"])
    day = Field("str", required=True)

    async def policy_get(p, conn):
        d = str((p or {}).get("domain") or "")
        try:
            return client_policy(d)
        except KeyError:
            raise RpcError("not_found", f"没有对客户端开放的领域：{d}") from None

    async def wardrobe_get(p, conn):
        hit = _wardrobe_read(app, p["date"], outfits)
        if hit is not None:
            return {
                "date": hit["date"],
                "outfit": hit["outfit"],
                "mood": hit["mood"],
                "manual": hit["manual"],
                "rev": hit["rev"],
            }
        app.bus.bind_loop()
        mood_hint = app.soul.snapshot("main")["states"][0]["mood"]
        result = await write_off_loop(_wardrobe, app, p["date"], outfits, mood_hint=mood_hint)
        return {
            "date": result["date"],
            "outfit": result["outfit"],
            "mood": result["mood"],
            "manual": result["manual"],
            "rev": result["rev"],
        }

    async def wardrobe_wear(p, conn):
        _wardrobe_day(p["date"])
        app.bus.bind_loop()
        mood_hint = app.soul.snapshot("main")["states"][0]["mood"]
        result = await write_off_loop(_wardrobe, app, p["date"], outfits, p["outfit"], mood_hint=mood_hint)
        return {
            "date": result["date"],
            "outfit": result["outfit"],
            "mood": result["mood"],
            "manual": result["manual"],
            "rev": result["rev"],
        }

    return [
        Route("design.policy.get", policy_get, owner="U14-session-persona", kind="read"),
        Route("wardrobe.get", wardrobe_get, owner="U14-session-persona", kind="read", auth_policy="owner_device",
              params_schema=Schema({"date": day})),
        Route("wardrobe.wear", wardrobe_wear, owner="U14-session-persona", kind="write", auth_policy="owner_device",
              params_schema=Schema({"date": day, "outfit": Field("str", required=True, enum=outfits)})),
    ]


if __name__ == "__main__":
    print(json.dumps(package_defaults(), ensure_ascii=False, indent=1, sort_keys=True))


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("avatar.policy_watch", "U14-session-persona", "background",
                    lambda app, ctx: ctx.jm.loop("policy_watch", PolicyWatch(app).check, every_s=WATCH_S, stop=ctx.stop), kind="loop", needs_gateway=True)]
