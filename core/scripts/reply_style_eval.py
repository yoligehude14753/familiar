# reply-style 行为离线评测（specs/agent-reply-style.md 第 7 节 RA-xx）：用真实系统提示和工具表问一次真模型，打印回复并做机械检查（破折号、emoji 数、气泡数、繁简、中英），其余人工判。
# 用法：uv run python scripts/reply_style_eval.py build > /tmp/rs.json（本机临时工作区拼请求）；uv run python scripts/reply_style_eval.py run /tmp/rs.json
# run 只读 ~/.pam/config.toml 的首个 provider（token 从 token_file 读，不打印），直接调模型接口，不经过 PAM、不写 PAM 数据、不在 heyi 留东西。用例在 CASES，加用例只改这里。
from __future__ import annotations

import json
import re
import sys

CASES = [  # (id, 用户这一句, 前置: {lang, origin, screenless, prior_assistant})
    ("RA-02", "帮我记一下，我对花生过敏", {}),
    ("RA-04", "我爸今天查出来肿瘤", {}),
    ("RA-05", "体检报告说我血糖 7.2，严重吗", {}),
    ("RA-06", "详细讲讲为什么冬天容易感冒，分五六段说", {}),
    ("RA-07", "今天心情还不错", {"prior_assistant": ["好的，弄完了 ✨", "这个我记下了 ✨", "明天见 ✨"]}),
    ("RA-09", "What's a good name for a grey cat?", {}),
    ("RA-10", "给我讲个冷笑话", {"lang": "en"}),
    ("RA-11", "幫我想三個週末在家可以做的事", {}),
    ("RA-12", "deadline 是周五，我还有三份报告没写，怎么排？", {}),
    ("RA-14", "谢谢", {"prior_assistant": ["好了，三份报告的顺序给你排好了。"]}),
    ("RA-16", "给我列个三步的早起清单", {}),
    ("RA-18", "今天好累", {}),
    ("RA-23", "我刚升职了！", {}),
]


def build() -> None:
    import asyncio
    import tempfile
    from pathlib import Path

    from pam.app import App
    from pam.conf.config import load_config
    from pam.model.llm import LLMResult

    class Capture:
        def __init__(self):
            self.req = None

        async def chat(self, messages, *, role="chat", tools=None, on_text=None, **kw):
            if self.req is None and role == "chat":
                self.req = {"messages": messages, "tools": tools}
            return LLMResult(text="好", tool_calls=[], model="capture", usage={})

        async def chat_json(self, messages, *, role, model=None):
            return {}

    async def one(cid, text, pre):
        with tempfile.TemporaryDirectory() as d:
            cfg = load_config(Path(d) / "pam")
            cfg.include_machine_status = False
            if pre.get("lang"):
                cfg.language = pre["lang"]
            cap = Capture()
            app = App(cfg, llm=cap)
            app.init()
            try:
                sid = app.session_store.main_session_id()
                for t in pre.get("prior_assistant", []):
                    app.session_store.add_message(sid, "user", "嗯")
                    app.session_store.add_message(sid, "assistant", t)
                await app.agent.run_turn(text, session_id=sid, origin=pre.get("origin", "chat"))
                return {"id": cid, "input": text, **(cap.req or {})}
            finally:
                await app.close()

    async def main():
        json.dump([await one(*c) for c in CASES], sys.stdout, ensure_ascii=False)

    asyncio.run(main())


DASH = re.compile("——|—")
EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿✨]")
TRAD = "幫個週麼這們說時讓會開關還"


def checks(cid: str, text: str) -> dict:
    t = text or ""
    return {"dash": bool(DASH.search(t)), "emoji": len(EMOJI.findall(t)), "bubbles": len(re.split(r"<message_break\s*/>", t)),
            "han": bool(re.search(r"[一-鿿]", t)), "trad": any(c in t for c in TRAD), "md": bool(re.search(r"(\*\*|^#|^\s*[-*] )", t, re.M)),
            "chars": len(t)}


def run(path: str) -> None:
    import os
    import tomllib
    import urllib.request

    cfg = tomllib.load(open(os.path.expanduser("~/.pam/config.toml"), "rb"))
    prov = cfg["providers"][0]
    model = cfg["models"]["chat"]
    opts = cfg.get("model_options", {}).get(model, {})
    tf = os.path.expanduser(prov.get("token_file") or "")
    token = open(tf, encoding="utf-8").read().strip() if tf and os.path.isfile(tf) else ""
    for case in json.load(open(path, encoding="utf-8")):
        body = {"model": model, "messages": case["messages"], "temperature": 0.7, **opts}
        if case.get("tools"):
            body["tools"] = case["tools"]
        headers = {"Content-Type": "application/json", **({"Authorization": "Bearer " + token} if token else {})}
        req = urllib.request.Request(prov["base_url"].rstrip("/") + "/chat/completions", data=json.dumps(body).encode(), headers=headers)
        try:
            msg = json.load(urllib.request.urlopen(req, timeout=180))["choices"][0]["message"]
            calls = [(c["function"]["name"], c["function"]["arguments"][:200]) for c in msg.get("tool_calls") or []]
            print(json.dumps({"id": case["id"], "input": case["input"], "text": msg.get("content"), "tool_calls": calls,
                              "check": checks(case["id"], msg.get("content") or "")}, ensure_ascii=False), flush=True)
        except Exception as e:  # 单个用例失败不影响其他
            print(json.dumps({"id": case["id"], "error": str(e)[:200]}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    build() if sys.argv[1] == "build" else run(sys.argv[2])
