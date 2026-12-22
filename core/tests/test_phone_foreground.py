# 手机前台核对的 Core 侧（Android hands/ForegroundGuard.kt 在手机上做核对，这里只管下发）：
#   - phone.task 的 foreground_guard 来自 policy [phone_foreground]，越界值不下发；
#   - target_packages = App 使用知识里目标 App 的包名；知识没认出目标为空（手机只按 app_hint 核对）。
# 跑：uv run pytest tests/test_phone_foreground.py
from pam.phone.phone_knowledge import NO_CONSTRAINTS

from pam.base import design
from pam.phone import phone_knowledge, phone_use


def test_policy_ships_allowlist_and_pulls():
    g = phone_use.foreground_policy()
    assert g["max_pulls"] == 1
    assert "com.android.permissioncontroller" in g["system_allow"]


def test_policy_drops_out_of_range(monkeypatch):
    real = design.policy

    class P:
        def __init__(self, inner): self.inner = inner
        def get(self, k, d=None):
            return {"phone_foreground.system_allow": ["", 3], "phone_foreground.max_pulls": 99}.get(k, d)

    monkeypatch.setattr(design, "policy", lambda name: P(real(name)))
    assert phone_use.foreground_policy() == {}


def test_target_packages_from_knowledge():
    assert phone_knowledge.target_packages(None) == []
    assert phone_knowledge.target_packages(phone_knowledge.Use(target="bilibili", constraints=list(NO_CONSTRAINTS))) == ["tv.danmaku.bili"]
    assert phone_knowledge.target_packages(phone_knowledge.Use(target=None, constraints=list(NO_CONSTRAINTS))) == []
    assert phone_knowledge.target_packages(phone_knowledge.Use(target="不存在的app", constraints=list(NO_CONSTRAINTS))) == []
