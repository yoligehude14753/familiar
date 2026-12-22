# 拍板：一句话建目标 60 秒去重
import asyncio
import time
from pathlib import Path

import pytest

import pam.ingest.uploads as up
from pam.base import disk
from pam.conf import familiar_env
from pam.entry import goals_rpc
from pam.entry.rpc import Rpc
from pam.runtime import vars as v
from test_gateway import client, login  # noqa: F401  （client 是夹具）


def rpc(app):
    return Rpc(app, background=lambda c: asyncio.ensure_future(c))


def put(app, **kv):
    familiar_env.update(Path(app.cfg.data_dir), {k: str(x) for k, x in kv.items()})
    v.reset()


# ---------- 组 3：一句话建目标去重 ----------
@pytest.fixture
def slow_title(monkeypatch):
    calls = []

    async def mk(app, prompt):
        calls.append(prompt)
        await asyncio.sleep(0.1)
        return "短标题"

    monkeypatch.setattr(goals_rpc, "make_goal_title", mk)
    return calls


async def test_retry_with_same_prompt_returns_same_goal(app, slow_title):
    r = rpc(app)
    a = await r.call("goal_prompt", {"prompt": "把日语五十音背熟"})
    b = await r.call("goal_prompt", {"prompt": " 把日语五十音背熟 "})
    assert a["goals"][0]["goal_id"] == b["goals"][0]["goal_id"] and len(slow_title) == 1  # 第二次连模型都不用问
    assert len(app.db.all("SELECT 1 FROM goals WHERE description='把日语五十音背熟'")) == 1


async def test_retry_while_first_still_titling_shares_one_goal(app, slow_title):
    r = rpc(app)
    a, b = await asyncio.gather(r.call("goal_prompt", {"prompt": "并发的一句话"}), r.call("goal_prompt", {"prompt": "并发的一句话"}))
    assert a["goals"][0]["goal_id"] == b["goals"][0]["goal_id"] and len(slow_title) == 1


async def test_different_parent_or_prompt_or_old_not_merged(app, slow_title):
    r = rpc(app)
    base = (await r.call("goal_prompt", {"prompt": "同一句"}))["goals"][0]["goal_id"]
    other_prompt = (await r.call("goal_prompt", {"prompt": "另一句"}))["goals"][0]["goal_id"]
    child = (await r.call("goal_prompt", {"prompt": "同一句", "parent_goal_id": base}))["goals"][0]["goal_id"]  # 父目标不同
    assert len({base, other_prompt, child}) == 3
    with app.db.write() as c:
        c.execute("UPDATE goals SET created_at=created_at-120")  # 都过了 60 秒
    again = (await r.call("goal_prompt", {"prompt": "同一句"}))["goals"][0]["goal_id"]
    assert again not in {base, other_prompt, child}


async def test_dedup_window_zero_disables(app, slow_title):
    put(app, PAM_GOAL_PROMPT_DEDUP_S=0)
    r = rpc(app)
    a = (await r.call("goal_prompt", {"prompt": "x一句"}))["goals"][0]["goal_id"]
    b = (await r.call("goal_prompt", {"prompt": "x一句"}))["goals"][0]["goal_id"]
    assert a != b


