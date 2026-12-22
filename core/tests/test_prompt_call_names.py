import re

from pam import prompts
from pam.base.design import PROMPTS_DIR

SEEDS = PROMPTS_DIR.parent / "seeds"
KNOWLEDGE = PROMPTS_DIR.parent / "knowledge"
CALL_AFTER = re.compile(r"[{(（]|\s+action\s*=")
TOKEN = re.compile(r"(?<![\w./])([a-z_]+)\.([a-z_]+)(?![\w])")


def action_pairs(app) -> set[str]:
    return {f"{t.name}.{n}" for t in app.tools.all() if t.actions for n in t.actions}


def legacy_names(app) -> set[str]:
    return {t.name for t in app.tools.all() if "." in t.name}


def model_files():
    for root in (PROMPTS_DIR, SEEDS, KNOWLEDGE):
        for f in sorted(root.rglob("*.md")):
            if f.name != "THIRD_PARTY_NOTICES.md":
                yield f


def uses(text: str, pairs: set[str]):
    for i, line in enumerate(text.splitlines(), 1):
        for m in TOKEN.finditer(line):
            if m.group(0) in pairs:
                yield i, m.group(0), line[m.end():]


def test_call_syntax_never_uses_shorthand(app):
    pairs = action_pairs(app)
    bad = [f"{f.relative_to(PROMPTS_DIR.parent)}:{i} {name}" for f in model_files() for i, name, after in uses(f.read_text(encoding="utf-8"), pairs) if CALL_AFTER.match(after)]
    assert not bad, "动作工具的调用写 工具{action: \"动作\", …}，不写 工具.动作{…} / 工具.动作（…）：\n" + "\n".join(bad)


def tool_texts(app):
    for t in app.tools.all():
        yield t.name, (t.desc_fn() if t.desc_fn else t.description) or ""
        for n, a in (t.actions or {}).items():
            yield f"{t.name}.{n}", (a.desc_fn() if a.desc_fn else a.description) or ""
            for k, v in ((a.params_fn() if a.params_fn else {"properties": a.params}).get("properties") or {}).items():
                yield f"{t.name}.{n}.{k}", (v or {}).get("description", "") if isinstance(v, dict) else ""


def test_tool_descriptions_never_use_shorthand_as_call(app):
    pairs = action_pairs(app)
    bad = [f"{where} {name}" for where, text in tool_texts(app) for _, name, after in uses(text, pairs) if CALL_AFTER.match(after)]
    assert not bad, "\n".join(bad)


def test_dotted_tool_names_never_used_as_call(app):
    legacy = legacy_names(app)
    bad = [f"{f.relative_to(PROMPTS_DIR.parent)}:{i} {name}" for f in model_files() for i, name, after in uses(f.read_text(encoding="utf-8"), legacy) if CALL_AFTER.match(after)]
    bad += [f"{where} {name}" for where, text in tool_texts(app) for _, name, after in uses(text, legacy) if CALL_AFTER.match(after)]
    assert not bad, "名字带点的工具（phone.use）线上名是 phone__use，调用写 phone__use{action: \"run\", …}：\n" + "\n".join(bad)


def test_convention_states_wire_name_of_dotted_tools(app):
    text = (PROMPTS_DIR / "blocks/shared/tools.md").read_text(encoding="utf-8")
    legacy = legacy_names(app)
    assert "phone.use" in legacy and "phone.use" in text and "phone__use" in text


def test_layouts_with_shorthand_carry_the_convention(app):
    pairs = action_pairs(app)
    matched = []
    for name, blocks in prompts.LAYOUTS.items():
        text = "\n".join((PROMPTS_DIR / "blocks" / f"{b}.md").read_text(encoding="utf-8") for b in blocks if (PROMPTS_DIR / "blocks" / f"{b}.md").exists())
        if any(True for _ in uses(text, pairs)):
            matched.append(name)
            assert "shared/tools" in blocks, f"{name}：提示里用了 file.read 这类简称，但没带 shared/tools（简称怎么调用写在那里）"
    assert matched, "没有布局使用工具简称，约定检查未覆盖任何布局"


def test_convention_names_a_real_pair(app):
    pairs = action_pairs(app)
    text = (PROMPTS_DIR / "blocks/shared/tools.md").read_text(encoding="utf-8")
    shown = set(re.findall(r"([a-z_]+)\.([a-z_]+)", text.split("简称", 1)[0].split("下文的", 1)[-1]))
    assert shown and all(f"{a}.{b}" in pairs and f'{a}{{action: "{b}"}}' in text for a, b in shown)
