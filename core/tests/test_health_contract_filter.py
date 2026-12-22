# /v1/health 公开口的**契约**测试（P0：HEALTH_PUBLIC_KEYS 以前只是测试引用的一份名单，运行期不生效）。
# 这里不依赖真 App：只验「合并 → 过滤」这一条闸门的结构性质——
#   ① 名单外的键在匿名视图里一律消失（哪怕某一段忘了自己判）；
#   ② 新登记一段 / 一个新键默认不公开（要公开必须显式写进 HEALTH_PUBLIC_KEYS）；
#   ③ 带令牌 / 本机回环不经过滤（运行细节照给）。
# 端到端（匿名远端拿到的正好是这份名单）仍由 tests/test_health_public.py 守着。
from __future__ import annotations

from types import SimpleNamespace

from pam.entry.entry_parts import HEALTH_OWN, HEALTH_PUBLIC_KEYS, Parts, public_view


def test_public_view_keeps_only_listed_keys():
    payload = {"ok": True, "core_id": "local", "roster": [{"url": "http://x"}], "brand_new_field": 1}
    assert public_view(payload) == {"ok": True, "core_id": "local"}


def test_new_part_key_is_not_public_until_listed():
    parts = Parts("health", HEALTH_OWN)
    parts.part("probe", keys=("probe_key",))(lambda app, who: {"probe_key": "secret-ish"})
    parts.part("listed", keys=("features",))(lambda app, who: {"features": {"group": False}})
    merged = parts.merge(None, SimpleNamespace(authed=False, local=False), {})  # type: ignore[arg-type]
    out = public_view(merged)
    assert out == {"features": {"group": False}}
    assert "probe_key" not in out


def test_every_registered_health_key_is_either_public_or_deliberately_private():
    """结构断言：HEALTH 的每个段都登记了键（动态键的 runtime 段除外），且这些键要么在公开名单里，
    要么是明确「带令牌 / 本机才给」的那几段（runtime / roster_disk_deps / hotcfg）——这三段的 return {} 分支就是它的口径。"""
    from pam.entry.entry_parts import HEALTH

    private_parts = {"runtime", "roster_disk_deps", "hotcfg"}
    for name, _fn, keys in HEALTH._parts:  # noqa: SLF001 — 契约测试就是要看登记表本身
        if name in private_parts:
            assert keys is None or not (set(keys) & HEALTH_PUBLIC_KEYS), f"{name} 是私有段，不该登记公开键"
            continue
        assert keys is not None, f"{name} 用动态键时必须自己写判据，否则请登记 keys"
        leaked = set(keys) - HEALTH_PUBLIC_KEYS
        assert not leaked, f"{name} 登记的键 {sorted(leaked)} 不在 HEALTH_PUBLIC_KEYS 里：匿名请求也会看到，要么补名单要么加判据"
