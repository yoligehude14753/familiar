# 日记生成：LLM 层在 content 为空时会拿推理过程顶上当 text（from_reasoning=True）；宿主的日记生成器不能把它当正文写进用户日记。
import types

from pam.mem.diary import PamDiaryGenerator
from pam.model import kind_call, llm_kinds
from pam.model.llm import LLMResult


async def _complete(monkeypatch, res: LLMResult) -> str:
    async def fake_chat(*a, **kw):
        return res

    monkeypatch.setattr(kind_call, "chat", fake_chat)
    monkeypatch.setattr(llm_kinds, "kind_cfg", lambda app, kind: None)
    gen = object.__new__(PamDiaryGenerator)
    gen.app = types.SimpleNamespace(llm=None)
    return await gen.complete([])


async def test_reasoning_filled_text_is_not_a_diary(monkeypatch):
    assert await _complete(monkeypatch, LLMResult(text="The user wants a diary, let me think...", from_reasoning=True)) == ""


async def test_real_content_passes_through(monkeypatch):
    assert await _complete(monkeypatch, LLMResult(text='{"title":"t","diary":"d"}')) == '{"title":"t","diary":"d"}'
