# 产出偏好（policies/output.toml，docs/design/output-format.md）：卡片和网页 / 文档。用户的选择存在 kv（output.pref），
# 拼提示时变成 output_cards / output_documents 两个变量，决定拼 shared/output_cards 还是 shared/output_documents。
from __future__ import annotations

from typing import TYPE_CHECKING

from ..base import design
from ..base.rpc_base import Route

if TYPE_CHECKING:
    from ..app import App

KV = "output.pref"
UPDATED = "output.prefs.updated"


def _choices() -> list[str]:
    return [str(x) for x in design.policy("output").get("choices", ["cards", "documents"])]


def default() -> str:
    d = str(design.policy("output").get("default", "cards"))
    return d if d in _choices() else _choices()[0]


def pref(app: "App") -> str:
    v = app.db.kv_get(KV)
    return v if v in _choices() else default()


def settings(app: "App") -> dict:
    from ..feeds import feed_output

    return {"pref": pref(app), "default": default(), "choices": _choices(), "feed_sync": feed_output.enabled(app)}


def update(app: "App", value: str | None = None, feed_sync: bool | None = None) -> dict:
    """value：cards / documents；feed_sync：「做好的结果同步到动态」开关（pam.feed_output）。两个都可省，给了哪个改哪个。"""
    from ..feeds import feed_output

    if value is not None:
        if value not in _choices():
            raise ValueError(("没有这一项：" if getattr(app.cfg, "language", "zh") != "en" else "Unknown option: ") + str(value))
        app.db.kv_set(KV, value)
    if feed_sync is not None:
        feed_output.set_enabled(app, feed_sync)
    out = settings(app)
    app.bus.emit(UPDATED, out)
    return out


def prompt_vars(app: "App") -> dict:
    p = pref(app)
    return {"output_cards": "1" if p == "cards" else "", "output_documents": "1" if p == "documents" else ""}


def routes(app) -> "list[Route]":

    async def get(p, conn):
        return settings(app)

    async def upd(p, conn):
        p = p or {}
        if "feed_sync" in p and not isinstance(p["feed_sync"], bool):
            raise ValueError("feed_sync 要是 true / false")
        return update(app, str(p["pref"]) if p.get("pref") is not None else None, p.get("feed_sync"))

    return [
        Route("output.prefs.get", get, owner="U01-util", kind="read"),
        Route("output.prefs.set", upd, owner="U01-util", kind="write")]
