import base64
import json
import logging
import os
from types import SimpleNamespace

import httpx
import pytest
from aiohttp.test_utils import TestClient, TestServer

from pam.conf.config import Provider, load_config
from pam.entry.gateway import Gateway
from pam.entry.gateway_edge import ErrorAccessLogger
from pam.ingest import images, recognition
from pam.model.llm import LLMClient, LLMError
from pam.store import retention
from test_ingest_images import JPEG, PIC, SHOT, put, see  # noqa: F401


@pytest.mark.parametrize("choice", ["deny", "ask", "allow"])
async def test_image_workflow_enforces_consent_on_actual_provider(app, see, choice):
    app.cfg.sources = []
    app.cfg.providers = [Provider("owned", "http://127.0.0.1:9999/v1"),
                         Provider("cloud", "https://cloud.example/v1", user=True),
                         Provider("shared", "https://friends.example/v1", sign=lambda *args: {})]
    app.cfg.probe_ttl_s = 0
    app.cfg.max_retries = 0
    app.cfg.images_cloud_default = "ask"
    if choice != "ask":
        images.set_cloud_choice(app, choice)
    sent = []
    phase = {"name": "recognize"}

    def upstream(request):
        payload = request.content.decode()
        includes_image = "data:image/jpeg;base64," in payload
        if includes_image or "Synthetic OCR text long enough" in payload:
            sent.append((phase["name"], request.url.host, includes_image))
        if request.url.host == "127.0.0.1" and includes_image:
            return httpx.Response(415, text="Unsupported image")
        output = json.dumps({"type": "note", "sensitive": "none", "rows": [], "text": "", "caption": ""})
        return httpx.Response(200, json={"choices": [{"message": {"content": output}, "finish_reason": "stop"}]})

    llm = LLMClient(app.cfg, transport=httpx.MockTransport(upstream))
    app.llm = llm
    try:
        put(app, "b30-image", "Synthetic OCR text long enough for a text retry")
        for _ in range(10):
            if not (await recognition.run(app))["left"]:
                break
        phase["name"] = "summarize"
        app.ingest_summarizer.kicked = True
        assert (await app.ingest.observations_to_items())["pending"] == 0
    finally:
        await llm.aclose()
    image_hosts = {host for step, host, includes_image in sent if step == "recognize" and includes_image}
    # Consent is enforced at recognition: the image reaches the cloud provider only after an explicit allow.
    assert image_hosts == ({"127.0.0.1", "cloud.example"} if choice == "allow" else {"127.0.0.1"})
    assert "friends.example" not in {host for _, host, _ in sent}  # shared compute never receives an image
    summarize = [(host, includes_image) for step, host, includes_image in sent if step == "summarize"]
    assert summarize and all(not includes_image for _, includes_image in summarize)  # summary sees text only
    assert {host for host, _ in summarize} == {"127.0.0.1"}


async def test_revoked_permission_is_rechecked_after_image_preparation(tmp_path, monkeypatch):
    from pam.base import image_fit

    config = load_config(tmp_path)
    config.providers = [Provider("cloud", "https://cloud.example/v1", user=True)]
    config.max_retries = 0
    config.fallback = []
    permission = {"allowed": True}
    original = tmp_path / "fixture.jpg"
    original.write_bytes(JPEG)

    def prepare(messages, limits):
        permission["allowed"] = False
        return messages

    monkeypatch.setattr(image_fit, "fit_messages", prepare)
    llm = LLMClient(config, transport=httpx.MockTransport(lambda request: pytest.fail("No request may carry the image after revocation")))
    try:
        with pytest.raises(LLMError, match="Cloud image permission is off"):
            await llm.chat([{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(original.read_bytes()).decode()}}]}], no_share=True,
                           allow_cloud_images=lambda: permission["allowed"])
    finally:
        await llm.aclose()


@pytest.mark.parametrize("mode", ["http", "json", "stream", "transport"])
async def test_model_boundary_scrubs_synthetic_echoes(tmp_path, caplog, mode):
    secret = "fixture-model-bearer-50928117"
    config = load_config(tmp_path)
    token_file = tmp_path / "fixture.token"
    token_file.write_text(secret)
    config.providers = [Provider("synthetic", "http://127.0.0.1:9999/v1", token_file)]
    config.max_retries = 0
    config.fallback = []
    caplog.set_level(logging.INFO)

    def upstream(request):
        assert request.headers["Authorization"] == f"Bearer {secret}"
        error = {"error": {"message": f"invalid api key {secret}"}}
        if mode == "transport":
            raise httpx.ConnectError(f"fixture transport echoed {secret}", request=request)
        if mode == "stream":
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=f"data: {json.dumps(error)}\n\n")
        if mode == "http":
            return httpx.Response(401, text="invalid api key " + "X" * 480 + secret)
        return httpx.Response(200, json=error)

    llm = LLMClient(config, transport=httpx.MockTransport(upstream))
    try:
        with pytest.raises(LLMError) as error:
            await llm.chat([{"role": "user", "content": "synthetic request"}])
    finally:
        await llm.aclose()
    assert error.value.kind == ("connect" if mode == "transport" else "auth")
    assert secret not in f"{error.value}\n{caplog.text}"
    assert "fixture-model" not in f"{error.value}\n{caplog.text}"


async def test_gateway_error_logger_does_not_log_capability_or_query(app, caplog):
    logger = logging.getLogger("pam.http.b30")
    caplog.set_level(logging.INFO, logger=logger.name)
    server = TestServer(Gateway(app).make_app())
    await server.start_server(access_log=logger, access_log_class=ErrorAccessLogger)
    async with TestClient(server) as client:
        response = await client.get("/v1/shared/fixture-share-capability?access_token=fixture-query-bearer")
        assert response.status == 404
        missing = await client.get("/v1/missing/fixture-unknown-capability")
        assert missing.status == 404 and "fixture-unknown-capability" not in await missing.text()
    assert "/v1/shared/{token}" in caplog.text
    assert not any(secret in caplog.text for secret in ("fixture-share-capability", "fixture-query-bearer", "fixture-unknown-capability"))


def test_original_scope_blocks_foreign_refs_and_retention(app):
    app.ingest.register_source(PIC, platform="android", origin_kind="image")
    foreign = images.save(app.ingest, PIC, "b30-foreign", JPEG)
    original = app.ingest.raw_root() / PIC / "b30-foreign.jpg"
    observation = put(app, "b30-observation", "Synthetic note", with_image=False)
    assert images.intake(app.ingest, SHOT, {"kind": "image", "text": "verification code 123456", "raw_ref": foreign})["raw_ref"] is None
    with app.db.write() as connection:
        connection.execute("UPDATE observations SET raw_ref=?, summarized_at=1, ttl_until=2 WHERE id=?", (foreign, observation))
    assert images.path_of(app.ingest, observation) is None
    assert not images.view(app, [observation])[0]["available"]
    assert app.ingest.purge_expired(at=3)["raw_files"] == 0
    assert original.read_bytes() == JPEG


def test_cap_keeps_original_still_referenced_by_unread_observation(app):
    observation = put(app, "shared-fixture", "Synthetic already-read observation")
    original = images.path_of(app.ingest, observation)
    assert original is not None
    app.ingest.put_observations(SHOT, [{"kind": "image", "text": "Synthetic unread observation", "raw_ref": f"raw:{SHOT}/{original.name}"}])
    with app.db.write() as connection:
        connection.execute("UPDATE observations SET entities=? WHERE id=?", (json.dumps([{"type": images.TYPE, "value": "note"}]), observation))

    assert images.prune(app.ingest, cap=1) == 0
    assert original.read_bytes() == JPEG + b"shared-fixture"  # put() 存的是 JPEG + 名字（识别按内容去重，每张图内容不同）


def test_daily_retention_does_not_follow_symlinked_roots(app, tmp_path):
    workspace = tmp_path / "workspace-fixture"
    outside = tmp_path / "outside-fixture"
    (outside / "shots").mkdir(parents=True)
    workspace.mkdir()
    payload = outside / "shots" / "old.png"
    payload.write_bytes(b"synthetic screenshot")
    os.utime(payload, (1, 1))
    (workspace / "computer").symlink_to(outside, target_is_directory=True)
    (workspace / "tmp").symlink_to(outside / "shots", target_is_directory=True)
    fixture = SimpleNamespace(ws=SimpleNamespace(root=workspace), auth=app.auth)

    result = retention.daily(fixture, app.db, 1_800_000_000)

    assert result["tmp"]["files"] == result["shots"]["files"] == 0
    assert payload.read_bytes() == b"synthetic screenshot"
