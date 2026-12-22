# 卡片登记表（pam/chat/cards.py，docs/design/cards.md）：代码里建的每一种卡都登记了、登记的建卡位置和代码一致；
# web 和 Android 都有对应组件；动作类卡（审批、付款、手机、浏览器、工作流、权限、登录）只由程序在登记的位置出，
# 模型的卡片工具建不出、也改不了它们的状态。
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN

import re
from pathlib import Path

import pytest

from pam.chat import cards, presentations
from pam.base.tool_api import ToolContext

ROOT = Path(__file__).resolve().parents[2]
PAM = ROOT / "core/src/pam"
WEB = ROOT / "web/src"
ANDROID = ROOT / "android/app/src/main/java/dev/yoli/pam"
MACOS = ROOT / "macos"
MODEL_TOOL_MODULES = tuple(sorted(str(p.relative_to(PAM)) for p in (PAM / "tools").rglob("*.py")))  # 模型的工具全在 tools/ 下（X35）
STORE_MARK = {"approvals": "INSERT INTO approvals", "units": "INSERT INTO units"}


def sources():
    return {str(p.relative_to(PAM)): p.read_text(encoding="utf-8") for p in PAM.rglob("*.py") if p.name != "chat/cards.py"}


def created_sites() -> dict[str, set[str]]:
    """kind -> 建它的文件。字面量 kind、模块级 KIND 常量、直接 INSERT INTO presentations 都算。"""
    out: dict[str, set[str]] = {}
    for rel, src in sources().items():
        if rel == "store/db.py":
            continue
        const = dict(re.findall(r'^(KIND)\s*=\s*"([\w.]+)"', src, re.M))
        for arg in re.findall(r'presentations\.create\(\s*("[\w.]+"|\w+)', src):
            kind = arg.strip('"') if arg.startswith('"') else const.get(arg)
            assert kind, f"{rel}: presentations.create({arg}…) 的 kind 认不出来，写成字面量或模块级 KIND 常量"
            out.setdefault(kind, set()).add(rel)
        for m in re.finditer(r"INSERT INTO presentations", src):
            if rel == "chat/presentations.py":
                continue
            kind = re.search(r'\(\w+,\s*"([\w.]+)"', src[m.end():m.end() + 300])
            assert kind, f"{rel}: 直接写 presentations 表的地方要用字面量 kind"
            out.setdefault(kind.group(1), set()).add(rel)
        for store, mark in STORE_MARK.items():
            if mark in src:
                for c in cards.REGISTRY:
                    if c.store == store:
                        out.setdefault(c.kind, set()).add(rel)
    return out


def test_registry_rows_are_well_formed():
    assert len(cards.BY_KIND) == len(cards.REGISTRY), "kind 重复登记"
    for c in cards.REGISTRY:
        assert c.category in cards.CATEGORIES and c.trigger in cards.TRIGGERS, c.kind
        assert c.surfaces and set(c.surfaces) <= set(cards.SURFACES), c.kind
        assert c.fields and c.actions and c.web and c.android and c.owner, c.kind
        assert c.created_in or "legacy" in c.tags, f"{c.kind}: 没登记谁建它"
        for f in c.created_in:
            assert (PAM / f).is_file(), f"{c.kind}: {f} 不存在"
        if c.category == "action":
            assert c.trigger == "program", f"{c.kind}: 动作类只由程序出"


def test_presentation_kinds_come_from_registry():
    assert presentations.KINDS == cards.PRESENTATION_KINDS
    assert {"browser_task", "workflow_run", "approval", "pay", "phone"} <= set(cards.ACTION_KINDS)  # login（6 位确认卡）随口令一起删了


def test_every_card_built_in_code_is_registered_where_it_is_built():
    sites = created_sites()
    missing = sorted(set(sites) - set(cards.BY_KIND))
    assert not missing, f"代码里建了没登记的卡：{missing}（在 pam/chat/cards.py 里登记）"
    for kind, files in sites.items():
        assert files <= set(cards.BY_KIND[kind].created_in), f"{kind} 在没登记的位置建：{sorted(files - set(cards.BY_KIND[kind].created_in))}"
    for c in cards.REGISTRY:
        if c.store in ("presentations", *STORE_MARK):
            assert set(c.created_in) <= sites.get(c.kind, set()), f"{c.kind} 登记的建卡位置里找不到建卡代码：{sorted(set(c.created_in) - sites.get(c.kind, set()))}"


def _component_file(base: Path, path: str) -> list[Path]:
    return [p for p in base.rglob(Path(path).name) if p.as_posix().endswith(path)]


def test_every_card_has_a_component_on_web_and_android():
    for c in cards.REGISTRY:
        for base, comp in ((WEB, c.web), (ANDROID, c.android)):
            path, sym = comp.split(":", 1)
            files = _component_file(base, path)
            assert files, f"{c.kind}: 找不到 {comp}"
            assert any(sym in f.read_text(encoding="utf-8") for f in files), f"{c.kind}: {path} 里没有 {sym}"


def test_client_dispatch_covers_every_chat_presentation():
    chat = {c.kind for c in cards.REGISTRY if c.store == "presentations" and "chat" in c.surfaces}
    web = set(re.findall(r"case '([\w.]+)'", (WEB / "components/Cards.tsx").read_text(encoding="utf-8")))
    web_inline = {c.kind for c in cards.REGISTRY if c.web.startswith("Chat.tsx:")}
    assert chat - web_inline <= web, f"web Cards.tsx 缺分支：{sorted(chat - web_inline - web)}"
    # 端上报给 Core 的渲染能力（client.register_capabilities.supported_presentations）必须和登记表逐项相等：
    # 少一项 = Core 以为 web 画不了这类卡（module_switch 就这样漏过一版，15/16），多一项 = 上报了画不出来的能力。
    declared = set(re.findall(r"'([\w.]+)'", re.search(r"SUPPORTED_PRESENTATIONS = \[([^\]]*)\]",
                                                       (WEB / "lib/chat.ts").read_text(encoding="utf-8")).group(1)))
    assert declared == set(cards.PRESENTATION_KINDS), f"web SUPPORTED_PRESENTATIONS 和登记表不一致：{sorted(declared ^ set(cards.PRESENTATION_KINDS))}"
    kt = (ANDROID / "ui/ChatCards.kt").read_text(encoding="utf-8")
    supported = set(re.findall(r'"([\w.]+)"', re.search(r"val SUPPORTED_PRESENTATIONS = listOf\(([^)]*)\)", kt).group(1)))
    assert supported == set(cards.PRESENTATION_KINDS), f"Android SUPPORTED_PRESENTATIONS 和登记表不一致：{sorted(supported ^ set(cards.PRESENTATION_KINDS))}"


def test_action_cards_are_never_built_by_model_card_tools():
    for kind in cards.ACTION_KINDS:
        assert not set(cards.BY_KIND[kind].created_in) & set(MODEL_TOOL_MODULES), f"{kind} 登记成可由模型卡片工具建"
    src = {m: (PAM / m).read_text(encoding="utf-8") for m in MODEL_TOOL_MODULES}
    for m, s in src.items():
        for kind in cards.ACTION_KINDS:
            assert f'presentations.create("{kind}"' not in s, f"{m} 建了动作卡 {kind}"
        for store, mark in STORE_MARK.items():
            assert mark not in s or store != "approvals", f"{m} 直接写审批表"


async def test_model_widget_tool_cannot_touch_action_cards(app):
    app.session_store.main_session_id()
    for kind in ("browser_task", "workflow_run"):
        p = app.presentations.create(kind, {"title": "x"}, "main")
        out = await app.tool_executor.exec_tool("c", "widget.state", {"presentation_id": p["presentation_id"], "state": {"status": "done"}},
                                        ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), "m")
        text = str(out)
        assert "不能改" in text, f"模型改动了 {kind} 的状态：{text}"
        assert app.presentations.get(p["presentation_id"])["state"] == {}
    p = app.presentations.create("generic_list", {"title": "x", "items": [{"title": "a"}]}, "main")
    out = await app.tool_executor.exec_tool("c", "widget.state", {"presentation_id": p["presentation_id"], "state": {"n": 1}},
                                    ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    assert app.presentations.get(p["presentation_id"])["state"] == {"n": 1}, out


@pytest.mark.parametrize("kind", ["not_a_card", "approval"])
def test_unregistered_or_non_presentation_kind_cannot_be_created(app, kind):
    with pytest.raises(ValueError):
        app.presentations.create(kind, {}, "main")


# 卡的「⋯」菜单：Core 的 card_menu.IDS / CALLS 和端上两份白名单（web lib/cardMenu.ts、Android ui/CardMenuLogic.kt）是同一份词表，
# 谁也不许单方面加一项（Core 加了端上不画、端上加了 Core 不给）。端上各写一份是为了断线时也能判，相等由这里守。
MENU_TABLES = {
    "web": (WEB / "lib/cardMenu.ts", r"MENU_IDS: readonly string\[\] = \[([^\]]*)\]", r"MENU_CALLS: readonly string\[\] = \[([^\]]*)\]"),
    "android": (ANDROID / "ui/CardMenuLogic.kt", r"val IDS = setOf\(([^)]*)\)", r"val CALLS = setOf\(([^)]*)\)"),
}


def test_card_menu_tables_match_clients():
    from pam.chat import card_menu

    for where, (path, ids_re, calls_re) in MENU_TABLES.items():
        src = path.read_text(encoding="utf-8")
        ids = set(re.findall(r"'([\w.]+)'|\"([\w.]+)\"", re.search(ids_re, src).group(1)))
        calls = set(re.findall(r"'([\w.]+)'|\"([\w.]+)\"", re.search(calls_re, src).group(1)))
        ids = {a or b for a, b in ids}
        calls = {a or b for a, b in calls}
        assert ids == set(card_menu.IDS), f"{where} 的菜单项词表和 Core card_menu.IDS 不一致：{sorted(ids ^ set(card_menu.IDS))}"
        assert calls == set(card_menu.CALLS), f"{where} 的 call 白名单和 Core card_menu.CALLS 不一致：{sorted(calls ^ set(card_menu.CALLS))}"


# 登记表 fields 里每个键至少有一端在读（option 的 data.free_input 由 Core 写、三端都不读，就这样漏过一版）。
# 端上换了名字的键在这里显式登记：写的是库 / data 里的键，下发时折成另一个名字，端上读的是折完的那个。
FIELD_RENAMED_ON_CLIENT = {
    ("feed_unit", "body_md"): "端上读 body：feeds/feed_stream.py 下发时把 body_md 折成 body（layer=body 那层）",
    ("feed_unit", "kicker"): "端上读 tags：feeds/feed_card.py 下发时把 kicker 折成 tags",
}


def _client_corpus() -> str:
    parts = []
    for base, exts in ((WEB, (".ts", ".tsx")), (ANDROID, (".kt",)), (MACOS, (".swift",))):
        for p in base.rglob("*"):
            if p.suffix in exts and p.is_file():
                parts.append(p.read_text(encoding="utf-8", errors="ignore"))
    return "\n".join(parts)


def test_card_data_fields_are_read_by_a_client():
    corpus = _client_corpus()
    missing = []
    for c in cards.REGISTRY:
        for f in c.fields:
            if (c.kind, f) in FIELD_RENAMED_ON_CLIENT:
                continue
            camel = f.split("_")[0] + "".join(x.title() for x in f.split("_")[1:])
            if not (re.search(r"\b" + re.escape(f) + r"\b", corpus) or re.search(r"\b" + re.escape(camel) + r"\b", corpus)):
                missing.append(f"{c.kind}.{f}")
    assert not missing, (f"这些 data 键 Core 写了、web / Android / macOS 一次都读不到：{missing}"
                         "（端上换了名字就登记到 FIELD_RENAMED_ON_CLIENT，纯 Core 内部用的键从 fields 里去掉）")
