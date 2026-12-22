# 模型配置统一入口（pam.model.model_config，docs/design/model-config.md）：门面取到的值和各处权威实现一致，预设表搬家后内容不变。
from __future__ import annotations

import pytest

from pam.conf.config import PLATFORM, SRC_PREFIX
from pam.model import model_config, model_gate, model_profile, model_sources, thinking, vision_route
from test_model_sources import KEY_A, _rpc, add, mapp, server  # noqa: F401  （夹具）

# 搬家前 model_sources.PRESETS 的原样（基线 f2828ec6d 第 52-59 行）
ORIGINAL_PRESETS = [
    {"id": "openai", "name": "OpenAI", "base_url": "https://api.openai.com/v1", "model": "gpt-5.5", "key_url": "https://platform.openai.com/api-keys"},
    {"id": "anthropic", "name": "Anthropic", "base_url": "https://api.anthropic.com/v1", "model": "claude-sonnet-5-5", "key_url": "https://console.anthropic.com/settings/keys"},
    {"id": "bailian", "name": "百炼", "name_en": "Alibaba Model Studio", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen-plus",
     "key_url": "https://bailian.console.aliyun.com/?apiKey=1"},
    {"id": "deepseek", "name": "DeepSeek", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat", "key_url": "https://platform.deepseek.com/api_keys"},
    {"id": "kimi", "name": "Kimi", "base_url": "https://api.moonshot.cn/v1", "model": "kimi-k2-0905-preview", "key_url": "https://platform.moonshot.cn/console/api-keys"},
    {"id": "openrouter", "name": "OpenRouter", "base_url": "https://openrouter.ai/api/v1", "model": "openai/gpt-5.5", "key_url": "https://openrouter.ai/keys"},
    {"id": "custom", "name": "自定义", "name_en": "Custom", "base_url": "", "model": "", "key_url": ""},
]
EXPECTED_REGION = {"openai": "global", "anthropic": "global", "bailian": "cn", "deepseek": "cn", "kimi": "cn", "openrouter": "global", "custom": ""}


@pytest.fixture(autouse=True)
def _clean_vision():
    vision_route._LEARNED.clear()
    vision_route._CAPS.clear()
    yield
    vision_route._LEARNED.clear()


def test_preset_catalogue_keeps_original_fields_and_adds_new_ones():
    catalogue = model_config.preset_catalogue()
    assert [preset["id"] for preset in catalogue] == [preset["id"] for preset in ORIGINAL_PRESETS]
    for original, current in zip(ORIGINAL_PRESETS, catalogue):
        for key, value in original.items():
            assert current[key] == value, (original["id"], key)
        assert current["name_en"] == original.get("name_en", original["name"])
        assert current["capability"] == model_config.CHAT
        assert current["region"] == EXPECTED_REGION[original["id"]]
    assert model_sources.PRESETS == catalogue
    assert model_sources.PRESET_IDS == {preset["id"] for preset in ORIGINAL_PRESETS}


def test_preset_catalogue_returns_independent_copies():
    first = model_config.preset_catalogue()
    first[0]["model"] = "被改了"
    assert model_config.preset_catalogue()[0]["model"] == "gpt-5.5"


def test_presets_file_ships_inside_package():
    assert model_config.PRESETS_FILE.is_file()
    assert model_config.PRESETS_FILE.parent.name == "model"


async def test_spec_for_platform_model(mapp):
    cfg = mapp.cfg
    model = cfg.base_model_for("chat")
    spec = model_config.spec_for(mapp, model)
    providers = cfg.providers_for(model)
    assert spec.alias == model and spec.upstream == cfg.upstream_of(model)
    assert (spec.source_id, spec.source_kind, spec.paid) == (PLATFORM, "platform", False)
    assert spec.providers == tuple(p.name for p in providers)
    assert spec.capability == "chat"
    assert spec.model_options == (cfg.model_options.get(model) or {})
    assert spec.structured_mode == cfg.structured_mode(model)
    assert spec.effort_by_role == cfg.effort
    assert spec.concurrency == {p.name: model_gate.capacity_of(p) for p in providers}
    assert spec.rpm == {p.name: p.rpm for p in providers} and spec.tpm == {p.name: p.tpm for p in providers}
    assert spec.thinking_available == thinking.view(cfg, model)["available"]
    assert spec.context == model_profile.describe(cfg, model, model_config.learned_ctx(mapp, model))
    assert spec.vision == mapp.llm.sources.images.auto(model)


async def test_spec_for_user_source(mapp, server):
    result = await add(mapp, server, "t", KEY_A)
    alias = SRC_PREFIX + result["id"]
    cfg = mapp.cfg
    spec = model_config.spec_for(mapp, alias)
    assert spec.alias == alias and spec.upstream == "m-t"
    assert (spec.source_id, spec.source_kind) == (result["id"], "user")
    assert spec.paid is False  # 本机地址的来源不算付费
    providers = cfg.providers_for(alias)
    assert providers and spec.providers == tuple(p.name for p in providers)
    assert spec.concurrency == {p.name: model_gate.capacity_of(p) for p in providers}
    assert spec.structured_mode == cfg.structured_mode(alias)
    assert spec.model_options == (cfg.model_options.get(alias) or {})
    assert spec.vision is True  # 假服务「看图」一项通过
    assert spec.thinking_available == thinking.view(cfg, alias)["available"]
    cfg.vision_pref[alias] = False
    assert model_config.spec_for(mapp, alias).vision is False  # 手动关掉识图盖过测试结果


async def test_learned_ctx_uses_client_method_when_present(mapp):
    model = mapp.cfg.base_model_for("chat")
    assert model_config.learned_ctx(mapp, model) == (mapp.llm.learned_ctx(model) if callable(getattr(mapp.llm, "learned_ctx", None)) else None)


async def test_chain_for_matches_config(mapp, server):
    await add(mapp, server, "t", KEY_A)
    for role in ("chat", "subagent", "tasks", "flush", "ideas_judge"):
        assert model_config.chain_for(mapp, role) == mapp.cfg.chain_for(role)
        assert model_config.model_for(mapp, role) == mapp.cfg.model_for(role)
        assert model_config.base_model_for(mapp, role) == mapp.cfg.base_model_for(role)
