# 请求体积日志（llm.request_size_line）：413 时记下多大、几条消息、几条带图；debug 级别每次请求都记。
import logging

import httpx
import pytest

from pam.conf.config import Config, Provider
from pam.model.llm import LLMClient, LLMError, request_size_line

IMG = {"role": "user", "content": [{"type": "text", "text": "看图"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * 1000}}]}


def test_request_size_line_counts_images():
    line = request_size_line({"model": "m", "messages": [{"role": "user", "content": "hi"}, IMG]})
    assert line.startswith("chat request: ") and "2 messages, 1 with images" in line
    assert int(line.split()[2]) > 1000


async def test_413_logs_request_size(tmp_path, caplog):
    c = Config(data_dir=tmp_path, max_retries=0, probe_ttl_s=0, providers=[Provider(name="r", base_url="http://127.0.0.1:9/v1", models=["m"])])
    llm = LLMClient(c, transport=httpx.MockTransport(lambda req: httpx.Response(413, text="Request Entity Too Large")))
    caplog.set_level(logging.DEBUG, logger="pam.llm")
    try:
        with pytest.raises(LLMError):
            await llm.chat([IMG], model="m", fallback=False)
    finally:
        await llm.aclose()
    msgs = [r.getMessage() for r in caplog.records if r.name == "pam.llm"]
    assert any(m.startswith("HTTP 413 from 127.0.0.1") and "1 with images" in m for m in msgs)
    assert any(m.startswith("chat request: ") for m in msgs)
