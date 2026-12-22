# M34 下线旧主动管线后留在线上库里的键：打开库时删掉（commitments 是从聊天原文提炼的台账，不能一直留着）。
from pam.store.db import DB, DEAD_KV_KEYS


def test_old_pipeline_kv_removed_on_open(tmp_path):
    p = tmp_path / "pam.db"
    d = DB(p)
    old = ("proactive.commitments", "proactive.commitment_scan_at", "proactive.sweep_at", "proactive.sweep_day")
    assert set(old) <= set(DEAD_KV_KEYS)
    for k in old:
        d.kv_set(k, "关于耳机的承诺")
    d.kv_set("proactive.other_live_key", "留着")
    d.close()
    d = DB(p)
    assert all(d.kv_get(k) is None for k in old)
    assert d.kv_get("proactive.other_live_key") == "留着"
    d.close()

