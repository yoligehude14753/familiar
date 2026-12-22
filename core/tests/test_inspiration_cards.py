# 灵感库卡片字段测试：intro / description / media.icon 的取值、语言回落、资产改写与非公开包不外泄。
# 运行：cd core && uv run pytest -q tests/test_inspiration_cards.py
# 使用 conftest.py 的 app 夹具与临时规范包；最后一条核对所有公开卡片的图标和文案。
from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import mk
from pam.base import yamlish
from pam.feeds.inspiration import Inspiration
from pam.feeds.inspiration_catalog import Catalog, PUBLIC_STATES

SKILL_MD = ("# 示例技能\n\n根据材料生成报告，\n逐条保留来源。\n\n- 列表不是介绍\n\n"
            "## Read the source\n读取附件并核对事实。\n\n## Write the result\n生成可打开的报告。\n\n"
            "## Available connectors\n无。\n\n## Alternatives for better results\n请用户核对报告。\n")


def make_package(root: Path, cid: str, state: str = "showcase", descriptor_extra: dict | None = None,
                 markdown: str = SKILL_MD, icon: bool = True) -> Path:
    package = root / cid
    (package / "media").mkdir(parents=True)
    (package / "skill.yaml").write_text(yamlish.dumps({"name": f"insp_{cid.replace('-', '_')}", "title": "示例技能",
        "description": "根据材料生成报告", "category": "Work and knowledge", **(descriptor_extra or {})}), encoding="utf-8")
    (package / "SKILL.md").write_text(markdown, encoding="utf-8")
    for name in ("demo.gif", "poster.png", "demo.mp4", *(("icon.gif",) if icon else ())):
        (package / "media" / name).write_bytes(b"GIF89a test")
    illustrative = state == "showcase"
    media = {"gif": "media/demo.gif", "poster": "media/poster.png", "source_video": "media/demo.mp4",
             "run_id": None if illustrative else "run_x", "recorded_at": "2026-11-01T00:00:00Z",
             "recording_kind": "illustrative" if illustrative else "actual_run", "public": True}
    if icon:
        media["icon"] = "media/icon.gif"
    document = {"schema_version": 1, "entry": {"id": cid, "version": "1.0", "name": "示例报告", "summary": "从材料生成报告",
        "market_category": "生产力", "tags": ["报告"], "icon": "file", "skill_ref": f"insp_{cid.replace('-', '_')}",
        "source": [{"url": "test-fixture", "license": "CC0"}], "publish_state": state},
        "prerequisites": [{"id": "source", "type": "material", "required": True, "description": "源材料", "setup": "上传文本"}],
        "fixture": None, "media": media,
        "evidence": {"run_id": None if illustrative else "run_x", "verified": False, "license_verified": False, "acceptance_result": None}}
    (package / "catalog.json").write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    return package


@pytest.fixture
def service(app, tmp_path):
    svc = mk(app, Inspiration)
    svc.catalog = Catalog(tmp_path / "catalog")
    app.inspiration = svc
    app.modules.set("inspiration", True)
    return svc


def test_list_and_get_return_intro_description_and_rewritten_icon(service, tmp_path):
    root = tmp_path / "catalog"
    make_package(root, "with-ui", descriptor_extra={"ui_summary_zh": "我会把材料整理成报告。", "ui_summary_en": "I turn files into a report."})
    assert Catalog.validate(root / "with-ui") == []
    entry = service.list()["entries"][0]
    assert entry["intro"] == "我会把材料整理成报告。"
    # 首段跳过标题；多行段落合成一行；列表不算介绍
    assert entry["description"] == "根据材料生成报告， 逐条保留来源。"
    assert entry["media"] == {"icon": "/v1/inspiration/assets/with-ui/media/icon.gif",
                              "gif": "/v1/inspiration/assets/with-ui/media/demo.gif",
                              "poster": "/v1/inspiration/assets/with-ui/media/poster.png"}
    detail = service.get("with-ui")
    assert detail["entry"]["intro"] == entry["intro"] and detail["entry"]["description"] == entry["description"]
    assert detail["entry"]["media"]["icon"] == detail["media"]["icon"] == "/v1/inspiration/assets/with-ui/media/icon.gif"
    assert service.catalog.asset("with-ui", "media/icon.gif").name == "icon.gif"


def test_english_locale_uses_ui_summary_en_and_falls_back_to_summary(app, service, tmp_path):
    root = tmp_path / "catalog"
    make_package(root, "both", descriptor_extra={"ui_summary_zh": "中文一句话", "ui_summary_en": "English one-liner"})
    make_package(root, "zh-only", descriptor_extra={"ui_summary_zh": "只有中文"},
                 markdown=SKILL_MD.replace("根据材料生成报告，\n逐条保留来源。\n\n", ""))
    app.cfg.language = "en"
    by_id = {e["id"]: e for e in service.list()["entries"]}
    assert by_id["both"]["intro"] == "English one-liner"
    assert by_id["zh-only"]["intro"] == "从材料生成报告"
    assert by_id["zh-only"]["description"] == "从材料生成报告"
    assert service.get("both")["entry"]["intro"] == "English one-liner"
    app.cfg.language = "zh"
    assert {e["id"]: e for e in service.list()["entries"]}["zh-only"]["intro"] == "只有中文"


def test_icon_is_optional_but_declared_icon_must_exist(service, tmp_path):
    root = tmp_path / "catalog"
    package = make_package(root, "no-icon", icon=False)
    assert Catalog.validate(package) == []
    assert service.list()["entries"][0]["media"]["icon"] is None
    doc = json.loads((package / "catalog.json").read_text(encoding="utf-8"))
    doc["media"]["icon"] = "media/icon.gif"
    (package / "catalog.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    assert "media.icon must be a safe existing package file" in Catalog.validate(package)
    assert service.list()["entries"] == []
    doc["media"]["icon"] = "../escape.gif"
    (package / "catalog.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    assert "media.icon must be a safe existing package file" in Catalog.validate(package)


def test_non_public_packages_do_not_expose_icon(service, tmp_path):
    root = tmp_path / "catalog"
    make_package(root, "blocked-one", state="blocked")
    make_package(root, "private-media")
    doc_path = root / "private-media/catalog.json"
    doc = json.loads(doc_path.read_text(encoding="utf-8"))
    doc["entry"]["publish_state"] = "package_ready"
    doc["media"].update(public=False, recording_kind="actual_run", run_id="run_x")
    doc["evidence"]["run_id"] = "run_x"
    doc_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    assert Catalog.validate(root / "blocked-one") == [] and Catalog.validate(root / "private-media") == []
    assert service.list()["entries"] == []
    for cid in ("blocked-one", "private-media"):
        with pytest.raises(KeyError):
            service.get(cid)
        with pytest.raises(KeyError):
            service.catalog.asset(cid, "media/icon.gif")
    # 非公开 media 在公开文档里整段置空，不留本地相对路径
    assert service._public_document("private-media", doc)["media"] is None


async def test_icon_asset_served_over_http(app, service, tmp_path):
    from aiohttp.test_utils import TestClient, TestServer
    from pam.entry.gateway import Gateway

    make_package(tmp_path / "catalog", "served")
    make_package(tmp_path / "catalog", "hidden", state="blocked")
    client = TestClient(TestServer(Gateway(app).make_app()))
    await client.start_server()
    try:
        ok = await client.get("/v1/inspiration/assets/served/media/icon.gif")
        assert ok.status == 200 and (await ok.read()) == b"GIF89a test"
        assert (await client.get("/v1/inspiration/assets/hidden/media/icon.gif")).status == 404
    finally:
        await client.close()


# 这条读的是灵感包库（core/catalog/inspiration/*）里那些 showcase 原始包的图标与文案；包库不进开源仓
# （安装包用的是 core/src/pam/data/inspiration-seed 生成物），包不在就没有素材可查，只在私有树里跑。
@pytest.mark.skipif(not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir(),
                    reason="灵感包库 core/catalog 不在开源仓")
def test_bundled_showcase_packages_all_have_icon_and_texts(app):
    svc = mk(app, Inspiration)
    entries = svc.list()["entries"]
    # showcase 都要有图标，带 media/icon.gif 的上架包都给出图标 URL。
    showcase = [e for e in entries if e["publish_state"] == "showcase"]
    assert showcase and all((svc.catalog.package_dir(e["id"]) / "media/icon.gif").is_file() for e in showcase)
    with_icon = [e for e in entries if (svc.catalog.package_dir(e["id"]) / "media/icon.gif").is_file()]
    source = {p.parent.name: json.loads(p.read_text(encoding="utf-8"))["entry"]["publish_state"]
              for p in svc.catalog.root.glob("*/catalog.json")}
    assert {e["id"] for e in with_icon} == {cid for cid, state in source.items() if state in PUBLIC_STATES
                                            and (svc.catalog.root / cid / "media/icon.gif").is_file()}
    for e in with_icon:
        assert e["media"]["icon"] == f"/v1/inspiration/assets/{e['id']}/media/icon.gif", e["id"]
        assert svc.catalog.asset(e["id"], "media/icon.gif").read_bytes()[:3] == b"GIF", e["id"]
        assert e["intro"].strip() and e["description"].strip(), e["id"]
        assert not e["description"].startswith(("#", "- ")), e["id"]
    # 禁止展示和已下架的包不进列表，也取不到图标。
    hidden = {cid for cid, state in source.items() if state in ("blocked", "retired")}
    assert hidden and hidden.isdisjoint(e["id"] for e in entries)
    for cid in hidden:
        with pytest.raises(KeyError):
            svc.catalog.asset(cid, "media/icon.gif")
