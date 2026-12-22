# T-048：手机 / Mac 上报的观察入库前过密钥规则；健康来源、账目类内容在摘要里只记「有这件事」。
# 跑：uv run pytest tests/test_observation_secrets.py
import json
from datetime import timezone

from conftest import mk
import pytest

from pam.ingest.summarize import SENSITIVE_HINT, Summarizer
from test_ingest_android import FRAMES, obs, publish

KEY = "sk-proj-AbCdEfGhIjKlMnOpQrStUv123456"


@pytest.fixture
def on(app):
    app.modules.set("phone", True)
    return app


async def test_phone_sms_with_key_is_masked_in_observations_and_events(on):
    sms = {**FRAMES["sms"], "message_id": "sms:9", "body": f"你的 key 是 {KEY}，别外传"}
    assert await publish(on, "sms", [sms]) == {"accepted": 1}
    rows = obs(on, "sms")
    assert rows and all(KEY not in (r["text"] or "") + (r["entities"] or "") + (r["raw_ref"] or "") for r in rows)
    assert "别外传" in rows[0]["text"]
    for r in on.db.all("SELECT payload FROM events WHERE type='device.data'"):
        assert KEY not in r["payload"]


def test_mac_observation_with_key_is_masked(app):
    app.ingest.register_source("mac.notes", platform="macos", origin_kind="app")
    n = app.ingest.put_observations("mac.notes", [{"kind": "note", "text": f"部署：OPENAI_API_KEY={KEY}", "observed_at": 1.0,
                                                   "raw_ref": f"note://x?token={KEY}", "dedup_key": "n1"}])
    assert n == 1
    row = app.db.one("SELECT text, raw_ref, entities FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE source='mac.notes'")
    assert KEY not in json.dumps(dict(row), ensure_ascii=False) and "部署" in row["text"]


def _g(source: str) -> dict:
    return {"mode": "digest", "kind": "health", "obs": [{"source": source, "kind": "health", "text": "步数 8200", "observed_at": 1.0}]}


def test_health_source_summarized_as_only_the_fact(app):
    s = mk(app, Summarizer)
    assert SENSITIVE_HINT in s.task(_g("android.health"), timezone.utc)
    assert SENSITIVE_HINT not in s.task(_g("android.calendar"), timezone.utc)
