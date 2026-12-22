

def test_packaged_published_evidence_trusted_without_local_run():
    """制作机上跑出的 run_id 在用户机库里不存在：随包的 published 条目仍应可见。"""
    from types import SimpleNamespace
    from pam.feeds.inspiration import Inspiration

    calls = []
    fake = SimpleNamespace(db=SimpleNamespace(one=lambda *a: calls.append(a) or None))
    assert Inspiration._verify_run(fake, "x", "insrun_from_authoring_box", "8/8 通过") is True
    assert calls, "仍应先查本机库"
    # 本机库有这条 run 但没成功：不能放过
    bad = SimpleNamespace(db=SimpleNamespace(one=lambda *a: {"status": "failed", "acceptance_result": "8/8 通过", "session_id": "s", "created_at": 0, "updated_at": 1}))
    assert Inspiration._verify_run(bad, "x", "insrun_local", "8/8 通过") is False
    # 没有 run_id / 验收结果：不能放过
    assert Inspiration._verify_run(fake, "x", None, "ok") is False
