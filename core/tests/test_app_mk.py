# App._mk：按被构造类 __init__ 的参数名注入 app/db/cfg/ws/bus（X09）
import pytest

from conftest import mk


class OnlyApp:
    def __init__(self, app):
        self.app = app


class DbBus:
    def __init__(self, db, bus):
        self.db, self.bus = db, bus


class Unknown:
    def __init__(self, db, mystery):
        pass


class WithDefault:
    def __init__(self, app, flag=7, *args, **kwargs):
        self.app, self.flag = app, flag


class CfgOnly:
    def __init__(self, cfg):
        self.cfg = cfg


def test_only_app(app):
    assert mk(app, OnlyApp).app is app


def test_db_bus(app):
    o = mk(app, DbBus)
    assert o.db is app.db and o.bus is app.bus


def test_unknown_required_raises(app):
    with pytest.raises(TypeError) as e:
        mk(app, Unknown)
    assert "Unknown" in str(e.value) and "mystery" in str(e.value)


def test_default_not_passed(app):
    assert mk(app, WithDefault).flag == 7


def test_extra_overrides(app):
    other = object()
    assert mk(app, CfgOnly, cfg=other).cfg is other
    assert mk(app, CfgOnly).cfg is app.cfg


def test_smoke_all_services_set(app):
    # salvaged / agent_salvaged：库没坏时就是 None（有值才表示抢救过）；cold_init_done：装配结束时 ColdInit.done() 的返回值，
    # 成功提交那一笔没有返回值（None）。三者都不是「没装配上的服务」。
    missing = [k for k, v in vars(app).items() if v is None and k not in {"salvaged", "agent_salvaged", "cold_init_done"}]
    assert not missing or all(k.startswith("_") for k in missing), missing
    # 精确断言冷初始化这一笔真的收口了：done() 返回 None 且事务层数归零，而不是「随便一个 None 都算通过」。
    assert app.cold_init_done is None
    assert app.db._cold is None and app.db._cold_depth == 0
