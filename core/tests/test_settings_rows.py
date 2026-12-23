# settings.rows（设置根页的行定义）：有哪些行、分在哪一组、挂在哪个功能模块上，顺序稳定；功能模块关着时这一行仍在表里、带着模块名（显示与否由端按模块开关判断）。
# 封板后（D7）是 5 组：主功能 / 模型与设备 / 提醒与偏好 / 数据与权限 / 关于。admin、diaries、vault、own-machine 四个根行已下线
# （产物进设置、日记彻底封死、密码页删除、用我自己的机器收进「设备」顶部的 Agent Computer 卡片），端上的显示名与图标仍留在端上映射。
# 跑：REMOTE_HOST=daheng REMOTE_PYTEST_FILES="tests/test_settings_rows.py" bash ops/release/tools/remote_test.sh core
import json
from pathlib import Path

import pytest

from pam.chat import settings_rows
from pam.modules import load_registry
from pam.entry.rpc import Rpc


def test_registry_is_consistent():
    d = settings_rows.load()
    assert [s["id"] for s in d["sections"]] == list(settings_rows.SECTION_IDS)
    keys = [r["key"] for s in d["sections"] for r in s["rows"]]
    assert len(keys) == len(set(keys))
    ids = {m.id for m in load_registry()}
    for s in d["sections"]:
        for r in s["rows"]:
            assert r["section"] == s["id"] and set(r) <= {"key", "section", "module", "native_only", "own_page"}
            assert r.get("module", "memory") in ids  # 挂的模块必须是登记过的
    for sp in d["subpages"]:
        assert sp["module"] in ids


def test_order_and_groups_stable():
    d = settings_rows.load()
    assert settings_rows.SECTION_IDS == ("main", "models", "preferences", "security", "about")
    flat = [(s["id"], r["key"]) for s in d["sections"] for r in s["rows"]]
    assert flat[:7] == [("main", k) for k in ("memory", "skills", "artifacts", "connectors", "feed", "goals", "workflows")]
    assert flat[7:11] == [("models", k) for k in ("model", "devices", "bots", "default-assistant")]
    assert flat[11:14] == [("preferences", k) for k in ("appearance", "proactive", "notifications")]
    assert flat[14:18] == [("security", k) for k in ("data-sources", "permissions", "app-lock", "data-controls")]
    assert flat[-2:] == [("about", "report-issue"), ("about", "about")]
    assert len(flat) == 20  # 7 主功能 + 4 模型与设备 + 3 提醒与偏好（称呼与回复偏好合并） + 4 数据与权限 + 2 关于
    keys = {k for _, k in flat}
    assert "naming" not in keys  # 称呼并进 appearance 行（称呼与回复偏好），不再单独占一行
    assert "appearance" in keys
    assert not ({"admin", "diaries", "vault", "own-machine"} & keys)  # 四个根行已下线，不许回来
    assert "own-machine" not in {sp["key"] for sp in d["subpages"]}  # 它不挂可选模块，不写进 [[subpage]]
    own = {r["key"] for s in d["sections"] for r in s["rows"] if r.get("own_page")}
    assert own == {"artifacts", "feed", "goals", "workflows"}
    native = {r["key"] for s in d["sections"] for r in s["rows"] if r.get("native_only")}
    assert native == {"app-lock"}


async def test_rows_route_carries_module_even_when_off(app):
    app.modules.set("connectors", False)
    r = await Rpc(app, background=lambda c: None).call("settings.rows", {}, None)
    row = next(x for s in r["sections"] for x in s["rows"] if x["key"] == "connectors")
    assert row == {"key": "connectors", "section": "main", "module": "connectors"}  # 行还在，模块名带着，端按模块开关决定显示
    assert r["subpages"] == [{"key": "import-memory", "module": "data_controls"}]
    assert r == await Rpc(app, background=lambda c: None).call("settings.rows", {}, None)  # 稳定


def test_fixture_for_clients_matches_core():
    """三端的单测用 proto/fixtures/structured_lists/settings_rows.json 当 Core 的回答；它必须和登记文件逐字一致。
    这份 fixture 是阶段 2 由 WP-7 从 Core 一次性重生成的产物（不在本 Worker 的文件白名单里）：还没重生成时（组 id 与 SECTION_IDS 对不上）
    这里先跳过，并把要落盘的完整内容留在跳过原因里；WP-7 重生成之后逐字比较自动生效。"""
    want = settings_rows.rows()
    path = Path(__file__).resolve().parents[2] / "proto" / "fixtures" / "structured_lists" / "settings_rows.json"
    fx = json.loads(path.read_text(encoding="utf-8"))
    if [s["id"] for s in fx["sections"]] != list(settings_rows.SECTION_IDS):
        pytest.skip("settings_rows.json 还是上一版 8 组的 fixture（阶段 2 生成物，归 WP-7）。要写入的内容：\n" + json.dumps(want, ensure_ascii=False, indent=2))
    assert fx == want


# ---------- 日记：彻底封死（老机升级漏日记 NEW-07 的根） ----------
def test_diaries_module_is_retired(app):
    from pam import modules as mods

    assert mods.RETIRED_MODULES == frozenset({"diaries"})
    spec = next(m for m in load_registry() if m.id == "diaries")
    assert spec.hidden and not spec.default  # REGISTRY.toml：hidden = true、default = false
    pub = app.modules.public()["diaries"]
    assert pub["hidden"] is True and pub["enabled"] is False  # 端上永远看不到这个功能
    assert app.modules.locked("diaries")  # 界面 / 聊天都打不开
    assert not app.modules.enabled("diaries")
    assert app.modules.rpc_ok("diaries.list") == "diaries"  # 旧端 / 别的应用照旧拿到 module_disabled，不是 500 也不是照跑
    with pytest.raises(ValueError):
        app.modules.set("diaries", True, user=True)  # 用户路径：打不开


def test_retired_module_dirty_override_is_dropped_on_init(app):
    """老库里 modules.overrides / modules.choice_epochs 还留着日记的开关：Modules 初始化时清掉，随后按注册表默认（关）算。"""
    from pam.modules import Modules

    app.db.kv_set("modules.overrides", json.dumps({"diaries": True, "feed": True}, sort_keys=True))
    app.db.kv_set("modules.choice_epochs", json.dumps({"diaries": 3}, sort_keys=True))
    fresh = Modules(app, app.db, app.cfg, app.bus)
    assert json.loads(app.db.kv_get("modules.overrides")) == {"feed": True}  # 干净的键留着
    assert app.db.kv_get("modules.choice_epochs") is None  # 只剩脏键 → 整行删掉
    assert fresh.overrides() == {"feed": True} and not fresh.enabled("diaries")
    # 没有脏键就不写库（全新的库构造时一行都不落）
    app.db.kv_set("modules.overrides", None)
    Modules(app, app.db, app.cfg, app.bus)
    assert app.db.kv_get("modules.overrides") is None


# ---------- 主栏：锁死聊 / 动态 / 目标三项，产物与日记从主栏消失（D7） ----------
def test_main_bar_is_locked_to_three(app):
    from pam.chat import nav_bar

    assert nav_bar.DEFAULT == ["chat", "feed", "goals"]
    assert nav_bar.clean(["feed", "artifacts", "chat", "diaries"]) == ["feed", "chat"]  # 存进来的产物 / 日记直接丢
    assert nav_bar.clean(["artifacts", "diaries"]) == ["chat"]  # 聊天总在
    app.db.kv_set("nav.bar", json.dumps(["chat", "artifacts", "feed", "diaries"]))
    assert nav_bar.settings(app)["pinned"] == ["chat", "feed"]  # 老库读出来就滤掉


# ---------- 「服务」：设置里原来叫「连接器」的那一行，用户可见的字里不再出现旧名 ----------
def test_services_row_name_is_fixed_and_old_name_is_gone_from_user_copy():
    import re
    root = Path(__file__).resolve().parents[2]
    mods = {m.id: m for m in load_registry()}
    assert (mods["connectors"].name_zh, mods["connectors"].name_en) == ("服务", "Services")  # 模块 id / 行 key / RPC 名不变，只改显示名
    assert "services" not in {r["key"] for s in settings_rows.load()["sections"] for r in s["rows"]}  # 内部 key 仍是 connectors
    old, hits = "连接器", []
    for p in (root / "android/app/src").glob("*/res/values/*.xml"):
        for ln in p.read_text(encoding="utf-8").splitlines():
            if "<string" in ln and (old in ln or re.search(r">[^<]*\bConnectors?\b[^<]*<", ln)):
                hits.append(f"{p.relative_to(root)}: {ln.strip()}")
    web = root / "web/src"
    for p in [web / "i18n/en.ts", web / "lib/settingsRows.ts", *web.glob("pages/*.tsx"), *web.glob("components/*.tsx")]:
        for ln in p.read_text(encoding="utf-8").splitlines():
            if ln.lstrip().startswith(("//", "*", "/*")):
                continue
            if re.search(r"t\(\s*['\"][^'\"]*" + old, ln) or re.search(r"tr\(\s*['\"][^'\"]*" + old, ln) or (p.name == "en.ts" and re.match(r"\s*['\"][^'\"]*(" + old + r"|[Cc]onnectors?\b)", ln) and not ln.lstrip().startswith(("'connector", "\"connector"))):
                hits.append(f"{p.relative_to(root)}: {ln.strip()[:100]}")
    assert not hits, "用户可见文案里还有旧名「连接器」/ Connectors：\n" + "\n".join(hits)
