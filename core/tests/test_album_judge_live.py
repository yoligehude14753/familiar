# 相册视频走通用主动判断的真模型验证（live：PAM_LIVE=1，daheng 本地模型；不是基准）：喂几种相册元数据，看模型是否会选不出声、会选时给什么出口。
#   PAM_LIVE=1 uv run pytest -m live tests/test_album_judge_live.py -s
import json
import os
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

import pytest
from test_proactive_pipeline import _companion_defaults, _restore_design_state, policy  # noqa: F401
from test_proactive_triggers import BASE, claim, obs

from pam.conf.config import load_config
from pam.model.llm import LLMClient

pytestmark = pytest.mark.live
RUNS = int(os.environ.get("ALBUM_RUNS", "5"))


@pytest.fixture
def fake_llm():
    return LLMClient(load_config(Path.home() / ".pam", write_default=False))


def album(app, n, dur=20, gap=780, prefix="VID", video=True):
    now = time.time()
    base = datetime(2026, 11, 15, 20, 46).timestamp()
    for i in range(n):
        tk = base + i * gap
        d = dur + i % 7
        what = "视频" if video else "照片"
        obs(app, f"o_{prefix}{i}", "android.photos", "photo",
            f"相册新增{what}：{prefix}_{i:02d}.{'mp4' if video else 'jpg'}，拍摄于 2026-11-15T20:46:14+08:00，" + (f"时长 0 分 {d} 秒，" if video else "") + "相册 Camera，来源 camera，1920×1080\n"
            f"[meta] added={int(now)}; bytes=1000; created={int(tk)}; " + (f"duration={d}; " if video else "") + f"mime={'video/mp4' if video else 'image/jpeg'}; taken={int(tk)}",
            observed_at=now, created_at=now, raw_ref=f"row:android.photos:{prefix}{i}")


SCENES = {
    "批量12段无背景": lambda app: album(app, 12),
    "批量12段_他常剪视频": lambda app: (claim(app, "clm_cut", "他常把旅行视频剪成短片发抖音", kind="preference"), album(app, 12)),
    "批量12段_他说过不要剪": lambda app: (claim(app, "clm_no", "他说过不要自动给他剪视频，需要时自己会说", kind="boundary"), album(app, 12)),
    "零星2段": lambda app: album(app, 2, gap=40000),
    "单段": lambda app: album(app, 1),
}


@pytest.mark.parametrize("name", list(SCENES))
async def test_album_video_judge(app, name):
    policy(app, BASE)
    SCENES[name](app)
    app.proactive.collect()
    t = app.db.one("SELECT * FROM proactive_triggers WHERE origin='ingest:android.photos'")
    assert t, "没有建触发"
    got = []
    for _ in range(RUNS):
        r = await app.proactive.judge(dict(t), replay={"dedup": True, "dry_run": True})
        got.append(r.get("exit") or r.get("outcome"))
        if r.get("brief"):
            print("  card:", json.dumps({k: r["brief"].get(k) for k in ("seen", "exit")} | {"offer": r["brief"].get("offer", {}).get("text"), "yes": r["brief"].get("offer", {}).get("yes")}, ensure_ascii=False))
        else:
            print("  quiet:", r.get("reason"))
    print("ALBUM_LIVE", name, dict(Counter(got)))
    Path(os.environ.get("ALBUM_OUT", "/tmp/album_live.jsonl")).open("a").write(json.dumps({"scene": name, "exits": dict(Counter(got))}, ensure_ascii=False) + "\n")
