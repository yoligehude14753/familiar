from types import SimpleNamespace as NS

from pam.model import compute_kind as ck, model_sources


class Cfg:
    def __init__(self, provs):
        self.provs = provs

    def providers_for(self, model):
        return self.provs.get(model, [])


def test_background_order_own_share_paid(monkeypatch):
    monkeypatch.setattr(model_sources, "is_paid", lambda url: "cloud" in url)
    own = NS(sign="", user=False, base_url="http://127.0.0.1:1/v1")
    lan = NS(sign="", user=True, base_url="http://192.168.1.2:1/v1")
    share = NS(sign="sig", user=False, base_url="https://relay/v1")
    paid = NS(sign="", user=True, base_url="https://cloud/v1")
    cfg = Cfg({"own": [own], "lan": [lan], "friend": [share], "key": [paid], "both": [paid, own]})
    assert [ck.kind_of(cfg, m) for m in ("own", "lan", "friend", "key", "both", "nobody")] == ["own", "own", "share", "paid", "own", None]
    # 有朋友分享：付费的不进后台链（朋友额度用完就停，不自动换付费）
    assert ck.background_chain(cfg, ["key", "friend", "own"]) == ["own", "friend"]
    # 只有自己的 + 付费：付费排最后，由 D9 的「付费兜底要同意」把关
    assert ck.background_chain(cfg, ["key", "lan"]) == ["lan", "key"]
    # 只有付费：照旧用
    assert ck.background_chain(cfg, ["key"]) == ["key"]
