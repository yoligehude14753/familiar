# 测试里「在卡上点确认」：和新端一样带上刚看到的 card_revision 和这次点击的 request_id（旧端不带的执行路径已删除）
from __future__ import annotations

from pam.store.db import new_id


async def click(exits, item_id: str, action: str = "confirm", **identity) -> dict:
    """identity 可给 card_revision / request_id / retry_of；没给的 card_revision 取卡上现在这一版，request_id 新生成。"""
    if "card_revision" not in identity:
        identity["card_revision"] = exits.get(item_id)["card_revision"]
    identity.setdefault("request_id", new_id("req"))
    return await exits.act(item_id, action, **identity)


async def retry_click(exits, item_id: str, action: str = "confirm") -> dict:
    """没办成后再点一次：以当前失败的 attempt 为父显式重试。"""
    item = exits.get(item_id)
    return await click(exits, item_id, action, retry_of=item["active_attempt_id"])
