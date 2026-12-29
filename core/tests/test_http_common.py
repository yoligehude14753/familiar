# 分段下载在发头、发正文、结束时断连，均不应把刷新页面记成服务端错误。
# 运行：cd core && uv run pytest tests/test_http_common.py
# 依赖 aiohttp 的真实 StreamResponse 和测试用请求写入器。
from io import BytesIO
import logging
from unittest.mock import Mock

import pytest
from aiohttp.client_exceptions import ClientConnectionResetError
from aiohttp.test_utils import make_mocked_request

from pam.entry.http_common import send_ranged


@pytest.mark.parametrize(("stage", "error"), [
    ("send_headers", ClientConnectionResetError("Cannot write to closing transport")),
    ("write", ConnectionResetError()),
    ("write_eof", BrokenPipeError()),
])
async def test_ranged_disconnect_stops_sending_and_closes_source(stage, error, caplog):
    req = make_mocked_request("GET", "/versions/1/file", headers={"Range": "bytes=1-3"})
    writer = req.writer
    getattr(writer, stage).side_effect = error
    src = BytesIO(b"bcd")
    open_at = Mock(return_value=src)
    with caplog.at_level(logging.DEBUG, logger="pam.entry.http_common"):
        response = await send_ranged(req, {}, 5, open_at)
    assert response.status == 206 and not response.keep_alive
    if stage == "send_headers":
        open_at.assert_not_called()
    else:
        open_at.assert_called_once_with(1)
        assert src.closed
    assert writer.write_eof.call_count == int(stage == "write_eof")
    records = [r for r in caplog.records if r.name == "pam.entry.http_common"]
    assert len(records) <= 1 and all(r.levelno <= logging.INFO and not r.exc_info for r in records)


@pytest.mark.parametrize("stage", ["open", "read", "close", "send_headers"])
async def test_ranged_internal_errors_propagate(stage):
    req = make_mocked_request("GET", "/versions/1/file")
    src = Mock(read=Mock(return_value=b"abc"))
    open_at = Mock(return_value=src)
    if stage == "send_headers":
        req.writer.send_headers.side_effect = RuntimeError("internal error")
        expected = RuntimeError
    else:
        target = open_at if stage == "open" else getattr(src, stage)
        target.side_effect = ConnectionResetError("internal error")
        expected = ConnectionResetError
    with pytest.raises(expected, match="internal error"):
        await send_ranged(req, {}, 3, open_at)
    if stage in ("read", "close"):
        src.close.assert_called_once_with()
