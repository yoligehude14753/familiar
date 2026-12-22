#!/usr/bin/env python3
# Android界面联调：临时目录、假模型与明确标注的目录/播放器测试样例，不是上架内容或技能效果证据。
# 运行：PYTHONPATH=<Core工作树>/core/src:<Core工作树>/diary/src python android/scripts/inspiration_demo_core.py --data /tmp/<全新目录> --port 18866。
# 依赖现有Core虚拟环境；只监听127.0.0.1，不读取生产数据、不调用上游模型。
from __future__ import annotations

import argparse
import asyncio
import copy
import json
from pathlib import Path

from pam.app import App
from pam.conf.config import load_config
from pam.entry.gateway import serve
from pam.feeds.inspiration_catalog import Catalog
from pam.model.llm import LLMResult
from pam.base import yamlish


class UiCatalog(Catalog):
    def __init__(self, root, documents):
        super().__init__(root)
        self.documents = documents

    def get(self, catalog_id):
        print(f"UI fixture catalog.get id={catalog_id!r} ids={sorted(self.documents)}", flush=True)
        if catalog_id not in self.documents:
            raise KeyError(catalog_id)
        return copy.deepcopy(self.documents[catalog_id])

    def entries(self, query="", market_category=""):
        return [copy.deepcopy(d["entry"]) for d in self.documents.values()
                if (not market_category or d["entry"]["market_category"] == market_category)
                and query in d["entry"]["name"]]

    def version(self):
        return "android-ui-fixture-v1"


class UiLLM:
    app = None

    async def chat(self, messages, *, role="chat", tools=None, on_text=None, **kwargs):
        text = "界面联调假模型：仅用于验证导航、状态和成果入口，不是技能验收。"
        if role in ("chat", "subagent") and self.app:
            row = self.app.db.one("SELECT session_id FROM inspiration_runs WHERE status='running' ORDER BY created_at DESC LIMIT 1")
            if row:
                self.app.artifacts.create("界面联调测试报告", text, session_id=row["session_id"])
            if on_text:
                result = on_text(text)
                if hasattr(result, "__await__"):
                    await result
        return LLMResult(text=text if role in ("chat", "subagent") else "", model="android-ui-fake", usage={"prompt_tokens": 0, "completion_tokens": 0})

    async def chat_json(self, messages, *, role, model=None):
        return {}


def seed(root):
    documents = {}
    for cid, title, blocked in [("ui-report", "报告助手 · 界面联调样例", False), ("ui-blocked", "设备助手 · 界面联调样例", True)]:
        package = root / cid
        package.mkdir(parents=True)
        (package / "fixtures").mkdir()
        (package / "media").mkdir()
        (package / "skill.yaml").write_text(yamlish.dumps({"name": cid.replace("-", "_"), "title": title,
            "description": "仅测试Android界面，不属于一期发布内容", "category": "Work and knowledge"}), encoding="utf-8")
        (package / "SKILL.md").write_text("# 界面联调样例\n\n## Read source\n读取测试材料。\n\n## Report\n输出测试报告。\n\n## Available connectors\n无。\n\n## Alternatives for better results\n此为界面测试，不可用于真实工作。\n", encoding="utf-8")
        (package / "fixtures/input.txt").write_text("界面联调测试材料，不含用户数据。", encoding="utf-8")
        prereqs = [{"id": "source", "type": "material", "required": True, "description": "源材料", "accepts": [".txt"], "setup": "上传文本"}]
        if blocked:
            prereqs += [{"id": "runtime", "type": "runtime", "required": True, "description": "界面测试缺失运行器", "command": "pam-ui-test-missing-runtime", "setup": "本样例用于验证缺项拦截"}]
        documents[cid] = {"schema_version": 1, "entry": {"id": cid, "version": "ui-test-1", "name": title,
            "summary": "界面联调专用：验证添加、材料、确认、运行失败和成果入口，不计入96项。", "market_category": "生产力" if not blocked else "生活健康",
            "tags": ["界面测试"], "icon": "file", "skill_ref": cid.replace("-", "_"), "source": [{"url": "Android UI fixture", "license": "test-only"}], "publish_state": "package_ready"},
            "prerequisites": prereqs,
            "fixture": {"id": "ui-fixture", "version": "1", "prompt": "读取界面联调材料并输出测试报告。", "files": [{"path": "fixtures/input.txt", "prerequisite_id": "source", "source": "Android UI fixture", "license": "test-only", "public": True}],
                "expected": ["界面联调测试报告"], "acceptance": "仅验证UI状态及入口", "restrictions": ["假模型，无真实技能效果", "不可作为发布证据"], "estimated_seconds": 2, "cost_note": "假模型，无上游费用"},
                "media": None,
            "evidence": {"run_id": "ui-test-only", "verified": False, "license_verified": False, "acceptance_result": "UI测试，不是发布证据"}}
        (package / "catalog.json").write_text(json.dumps(documents[cid], ensure_ascii=False), encoding="utf-8")
    return documents


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", required=True)
    parser.add_argument("--port", type=int, default=18866)
    args = parser.parse_args()
    data = Path(args.data).resolve()
    if not str(data).startswith("/private/tmp/") and not str(data).startswith("/tmp/"):
        raise SystemExit("数据必须是全新/tmp子目录")
    if data.exists():
        raise SystemExit("拒绝复用已有数据目录")
    data.mkdir()
    cfg = load_config(str(data))
    cfg.include_machine_status = False
    model = UiLLM()
    app = App(cfg, llm=model)
    app.init()
    model.app = app
    root = data / "ui-catalog"
    docs = seed(root)
    app.inspiration.catalog = UiCatalog(root, docs)
    app.modules.set("inspiration", True)
    for catalog_id in docs:
        print(f"UI fixture readiness {catalog_id}: {await app.inspiration.refresh_readiness(catalog_id)}", flush=True)
        print(f"UI fixture prepare {catalog_id}: {app.inspiration.prepare(catalog_id)}", flush=True)
    print("Android UI fixture Core; fake model; not publication evidence", flush=True)
    empty_web = data / "empty-web"
    empty_web.mkdir()
    await serve(app, ["127.0.0.1"], args.port, empty_web, scheduler=False)


if __name__ == "__main__":
    asyncio.run(main())
