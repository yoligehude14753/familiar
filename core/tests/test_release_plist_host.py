# C12-07：ios-control.plist 用请求 Host 拼包地址。公网来的请求不过 Host 白名单，Host 头可被任意改写（缓存投毒 / 钓鱼包地址）：
# 现在只认配置里的入口主机名、本机名和局域网地址，其余回 400。
import plistlib

import trust_table_cases as T
from pam.entry.release_http import ReleaseHttp


def make(app, host, remote="203.0.113.9", extra=None):
    h = ReleaseHttp(app)
    h._ios_control_entry = lambda: {"sha256": "a" * 64, "file": "x.ipa", "version": "1"}
    req = T.make_req(remote, T.hdrs({"X-Forwarded-For": remote, **(extra or {})}, host), 8000, "/v1/app/ios-control.plist")
    return h, req


async def test_unknown_public_host_is_refused(app):
    h, req = make(app, "evil.example.net")
    r = await h.h_ios_control_plist(req)
    assert r.status == 400


async def test_configured_entry_host_is_used(app):
    app.cfg.public_url = "https://familiar.example.org"
    h, req = make(app, "familiar.example.org")
    r = await h.h_ios_control_plist(req)
    assert r.status == 200
    url = plistlib.loads(r.body)["items"][0]["assets"][0]["url"]
    assert url.split("://", 1)[1].startswith("familiar.example.org/v1/app/i/")
