# 评测沙箱闸（W5）：`PAM_TEST_MODE=1` + `PAM_TEST_NO_WEB=1` 时
#   ① `GET /` 不挂 web/dist（503 + 说清原因，不回 index.html、不回「还没构建」的占位页冒充正常页面）；
#   ② UI / 出网类工具（browser.* / web_search / web_fetch* / computer_use …）回结构化 unsupported_in_sandbox（retryable=False）；
#   ③ 非测试模式（生产 / 桌面 / 单测）**零行为变化**：静态页照旧、工具照旧（本模块每个入口直接回 False / None）。
# 跑：core/.venv/bin/python -m pytest core/tests/test_sandbox_no_web.py -q
from __future__ import annotations

from pathlib import Path

import pytest
from aiohttp import web

from pam.entry import test_sandbox as TS
from pam.entry.gateway_edge import EdgeMixin

class _Req:
    """只够 h_static 用的请求替身：它只读 match_info['tail']。"""

    def __init__(self, tail: str = "") -> None:
        self.match_info = {"tail": tail}


class _Gw(EdgeMixin):
    """只挂 h_static 需要的两个东西：web_dir 与 err()。"""

    def __init__(self, web_dir: Path | None) -> None:
        self.web_dir = web_dir

    def err(self, status: int, code: str, message: str) -> web.Response:
        return web.json_response({"code": code, "message": message}, status=status)


@pytest.fixture()
def web_dir(tmp_path: Path) -> Path:
    root = tmp_path / "web"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text("<html>real build</html>", encoding="utf-8")
    (root / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    return root


@pytest.mark.parametrize("lang,html_lang,action", [("zh", "zh-CN", "刷新页面"), ("en", "en", "Refresh this page")])
async def test_missing_web_build_has_localized_recovery_without_paths(app, tmp_path, lang, html_lang, action):
    app.cfg.language = lang
    root = tmp_path / "missing-web-root"
    gateway = _Gw(root)
    gateway.app = app
    for tail in ("", "chat"):
        response = await gateway.h_static(_Req(tail))
        assert f'lang="{html_lang}"' in response.text and "<title>Familiar</title>" in response.text
        assert action in response.text and str(root) not in response.text and "/v1/ws" not in response.text
        root.mkdir(exist_ok=True)


# ── ③ 非测试模式：行为一字不变 ───────────────────────────────────────────
async def test_non_test_mode_serves_index_like_before(web_dir: Path, monkeypatch) -> None:
    monkeypatch.delenv("PAM_TEST_MODE", raising=False)
    monkeypatch.delenv("PAM_TEST_NO_WEB", raising=False)
    assert TS.no_web() is False
    resp = await _Gw(web_dir).h_static(_Req(""))
    assert isinstance(resp, web.FileResponse) and resp.status == 200
    assert str(getattr(resp, "_path", "")).endswith("index.html")


async def test_non_test_mode_static_miss_still_404s(web_dir: Path, monkeypatch) -> None:
    """静态资源后缀缺文件照旧 404（不因为新开关改口径）。"""
    monkeypatch.delenv("PAM_TEST_MODE", raising=False)
    monkeypatch.delenv("PAM_TEST_NO_WEB", raising=False)
    resp = await _Gw(web_dir).h_static(_Req("assets/gone.js"))
    assert resp.status == 404


async def test_test_mode_without_switch_is_unchanged(web_dir: Path, monkeypatch) -> None:
    """只有 PAM_TEST_MODE=1（评测核的默认形态，没给新开关）→ 页面照旧出：老批次行为不变。"""
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.delenv("PAM_TEST_NO_WEB", raising=False)
    assert TS.no_web() is False
    resp = await _Gw(web_dir).h_static(_Req(""))
    assert isinstance(resp, web.FileResponse) and resp.status == 200
    assert TS.unsupported_tool_result(None, "browser.browse", {}) is None


# ── ① 沙箱模式：站点不挂，失败说清原因 ───────────────────────────────────
async def test_sandbox_does_not_serve_web(web_dir: Path, monkeypatch) -> None:
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NO_WEB", "1")
    gw = _Gw(web_dir)
    for tail in ("", "index.html", "assets/app.js", "settings/theme"):
        resp = await gw.h_static(_Req(tail))
        assert resp.status == 503, tail
        body = resp.text or ""
        assert "PAM_TEST_NO_WEB" in body and "评测沙箱" in body
        # 不许拿占位页（「web 前端还没构建」）冒充正常页面：那会让人以为只是没构建
        assert "前端还没构建" not in body
        assert "<html" not in body.lower()        # 不是页面：别让浏览器当成一个还活着的 SPA 壳


async def test_sandbox_api_paths_unchanged(web_dir: Path, monkeypatch) -> None:
    """沙箱开关只管静态站点：/v1/* 的 404 口径不动（接口不存在还是接口不存在）。"""
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NO_WEB", "1")
    resp = await _Gw(web_dir).h_static(_Req("v1/nope"))
    assert resp.status == 404


# ── ② 工具链路：结构化 unsupported_in_sandbox，明说不可重试 ───────────────
@pytest.mark.parametrize("name", ["browser", "browser.browse", "browser.open", "browser.search",
                                  "web_search", "web_fetch", "web_fetch.open", "web_fetch.find",
                                  "computer_use", "mobile_use"])
def test_ui_tools_are_blocked_in_sandbox(name: str, monkeypatch) -> None:
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NO_WEB", "1")
    got = TS.unsupported_tool_result(None, name, {"url": "http://127.0.0.1:20471/"})
    assert got is not None, name
    assert got["code"] == TS.SANDBOX_CODE == "unsupported_in_sandbox"
    assert got["retryable"] is False and got["unsupported_in_sandbox"] is True
    assert got["fail"] == {**got["fail"], "retryable": False, "user_action": "tell_user"}
    assert "PAM_TEST_NO_WEB" in got["reason"]
    assert got["hint"]                       # 给模型一句「别重试、别换工具顶替」


@pytest.mark.parametrize("name", ["file.read", "exec.run", "phone.use", "memory.search", "message.send", "cron.add"])
def test_other_tools_untouched_in_sandbox(name: str, monkeypatch) -> None:
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NO_WEB", "1")
    assert TS.unsupported_tool_result(None, name, {}) is None
