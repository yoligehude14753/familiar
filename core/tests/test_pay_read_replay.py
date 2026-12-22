# 付款读屏回放：把历史失败的真实屏幕输入（节点文字 + 最后一张截图）送进现在的付款读屏链路（phone_pay.judge → read_page → pay_facts），
# 读页模型走本机模型服务（PAM_REPLAY_MODEL_URL），看每一件读到的金额对不对、有没有误取。只在 PAM_REPLAY_SPEC 指到回放清单时才跑，平时跳过。
# 清单（JSON 数组）每项：name、screens（节点文字文件，screens.json 的 screens[idx].text，没有写 null）、idx、image（截图文件）、package、app_name、
# label（点的按钮）、goal、expect_minor（应读到的金额，分）、wrong_minor（不该取的金额，分，列表）、detail（手机随审批报的整页文字文件，没有写 null）、
# page_text（截图引擎这一步随请求报的整页文字；历史记录里没有原文，只能是照截图转写的假设输入，清单里要标明）、repeat。
# 结果 PAM_REPLAY_OUT（JSON）只写数字和判定，不写屏幕原文。跑：PAM_REPLAY_SPEC=... PAM_REPLAY_OUT=... uv run pytest tests/test_pay_read_replay.py -s
from __future__ import annotations

import asyncio
import base64
import json
import os
import urllib.request
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from pam.phone import phone_pay, phone_use, phone_vision

from test_phone_pay import Driver, Phone  # 复用回放用的假手机和 Driver

SPEC = os.environ.get("PAM_REPLAY_SPEC")
OUT = os.environ.get("PAM_REPLAY_OUT")  # conftest 会清掉 PAM_ 开头的环境变量：要在导入时读
pytestmark = pytest.mark.skipif(not SPEC, reason="设 PAM_REPLAY_SPEC 才跑回放")
URL = os.environ.get("PAM_REPLAY_MODEL_URL", "http://127.0.0.1:18099/v1/chat/completions")
MODEL = os.environ.get("PAM_REPLAY_MODEL", "qwen3.8-flash-next-gyro-gyro-s")


def _chat(messages: list[dict]) -> str:
    # 本机模型服务有按前缀复用的缓存，别的会话刚看过的截图会串进来（实测同一张图读出别家酒店的金额）：每次请求开头放一个不会重复的编号，前缀对不上就不复用
    messages = [{**messages[0], "content": f"请求编号 {uuid.uuid4().hex}\n{messages[0]['content']}"}, *messages[1:]]
    body = {"model": MODEL, "messages": messages, "temperature": 0.1, "max_tokens": 900, "chat_template_kwargs": {"enable_thinking": False}}
    req = urllib.request.Request(URL, json.dumps(body).encode(), {"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # conftest 把代理指到死端口，本机模型服务不走代理
    return json.load(opener.open(req, timeout=180))["choices"][0]["message"]["content"] or ""


RAW: list[dict] = []  # 读页模型这一次回的 kind / total / 主按钮（只记这三项，不记屏幕原文）


@pytest.fixture
def local_model(monkeypatch):
    async def status(app):
        return {"available": True, "models": ["local"], "reason": ""}

    async def kind_models(app, kcfg, models, image=False):
        return ["local"]

    async def kind_chat(app, kcfg, messages, model=None, think=None, **kw):
        text = await asyncio.get_running_loop().run_in_executor(None, _chat, messages)
        from pam.model import llm_json

        o = llm_json.extract(text or "", want="object")
        RAW.append({"kind": o.get("kind"), "total": o.get("total"), "button": (o.get("primary_action") or {}).get("label") if isinstance(o.get("primary_action"), dict) else None} if isinstance(o, dict) else {"unparsed": True})
        return SimpleNamespace(text=text, model="local", usage=None, tool_calls=None, provider="local")

    monkeypatch.setattr(phone_vision, "status", status)
    monkeypatch.setattr(phone_vision, "kind_models", kind_models)
    monkeypatch.setattr(phone_vision, "kind_chat", kind_chat)


@pytest.fixture
def replay(app, monkeypatch, local_model):
    app.modules.set("phone", True)
    from pam.phone import llm_proxy

    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()
    monkeypatch.setattr(app, "nodes", Phone())
    monkeypatch.setattr(phone_use, "_wait_s", lambda a: 0.01)
    monkeypatch.setattr(phone_use, "detached", lambda app, sid: False)
    return app


def _read(p: str | None, idx: int = -1) -> str:
    if not p:
        return ""
    raw = Path(p).read_text(encoding="utf-8")
    if p.endswith(".json"):
        d = json.loads(raw)
        return d["screens"][idx]["text"] if isinstance(d, dict) else d[idx]
    return raw


async def one(app, c: dict) -> dict:
    phone_pay._STATE.clear()
    phone_pay._READS.clear()
    phone_pay._READ_WITH_DETAIL.clear()
    d = await Driver(app).start(c.get("goal") or "在 App 里办这一单")
    run = phone_use._by_id(d.run_id)
    nodes = _read(c.get("screens"), c.get("idx", -1))
    run.kn.screens[:] = [nodes] if nodes else []
    run.kn.package = c.get("package")
    if c.get("image"):
        phone_pay.state(run).image = base64.b64encode(Path(c["image"]).read_bytes()).decode()
    RAW.clear()
    detail = _read(c.get("detail")) or None
    if c.get("page_text"):
        phone_pay.note_page(run, c["page_text"])
    p = {"label": c["label"], "app": c.get("package", ""), "app_name": c.get("app_name", ""), "detail": detail}
    v = await phone_pay.judge(app, run, p)
    page = v.page or {}
    return {"verdict": v.kind, "decision": (phone_pay.state(run).decisions or [{}])[-1].get("decision"), "total_minor": page.get("total_minor"),
            "kind": page.get("kind"), "issues": list(page.get("fact_issues") or []), "unsure_n": len(page.get("unsure") or []), "read_by": page.get("read_by"),
            "text_chars": len(nodes), "detail_chars": len(detail or "") or len(c.get("page_text") or ""), "has_image": bool(c.get("image")), "model": list(RAW)}


async def test_replay(replay):
    cases = json.loads(Path(SPEC).read_text(encoding="utf-8"))
    out = []
    for c in cases:
        rows = []
        for _ in range(int(c.get("repeat", 3))):
            rows.append(await one(replay, c))
        got = [r["total_minor"] for r in rows]
        wrong = set(c.get("wrong_minor") or [])
        out.append({"name": c["name"], "expect_minor": c.get("expect_minor"), "got": got, "right": sum(1 for g in got if g == c.get("expect_minor")),
                    "none": sum(1 for g in got if g is None), "wrong_picked": sum(1 for g in got if g in wrong), "n": len(rows),
                    "verdicts": sorted({r["verdict"] + "/" + str(r["decision"]) for r in rows}), "issues": sorted({i for r in rows for i in r["issues"]}),
                    "model": [r["model"] for r in rows], "text_chars": rows[0]["text_chars"], "detail_chars": rows[0]["detail_chars"], "has_image": rows[0]["has_image"]})
        print(json.dumps(out[-1], ensure_ascii=False))
    if OUT:
        Path(OUT).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
