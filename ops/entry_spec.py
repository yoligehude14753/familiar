# 干什么：SMOKE_ENTRIES / SMOKE_EXTRA 的唯一解析（ops/smoke_entries.py 与 e2e/test_smoke.py、e2e/run.sh 共用），不依赖第三方包。
#   0.3.6 发版时 smoke_entries.py 按「逗号分隔纯 URL」解析、e2e 按「空格分隔 名=地址」解析，同一个变量两种读法，smoke_entries 把 cf=https://… 整串当 URL 报
#   InvalidUrlClientError 误判部署失败。现在两边都走这里：
#   - 条目之间用空白或逗号分隔；每条是「名=地址」或纯地址（纯地址的名字就是地址本身，保持 smoke_entries 原来的打印）
#   - 「名」只认 [A-Za-z0-9_.-]，带 :// 或 / 的「=」左边视为地址的一部分（如 https://x/?a=b）
#   - 地址里的 {host} 换成 host_id（smoke_entries 用主核的 host_id），去掉末尾的 /；同名后出现的覆盖前面的，顺序按首次出现
# 怎么跑：python3 ops/entry_spec.py --first-url "lan=http://… cf=https://…" 打印第一条的地址（e2e/run.sh 用来定 E2E_URL）；无参数读 SMOKE_ENTRIES 打印全部「名 地址」。
from __future__ import annotations

import re
import sys
from urllib.parse import urlsplit

_NAME = re.compile(r"^([A-Za-z0-9_.-]+)=(.+)$")


def parse_entries(spec: str | None, host_id: str | None = None) -> list[tuple[str, str]]:
    """把 SMOKE_ENTRIES 这类字符串解析成 [(名, 地址)]；空串 / None → []。"""
    out: dict[str, str] = {}
    for item in re.split(r"[\s,]+", (spec or "").strip()):
        if not item:
            continue
        m = _NAME.match(item)
        name, url = (m.group(1), m.group(2)) if m else ("", item)
        if host_id:
            url = url.replace("{host}", host_id)
        url = url.rstrip("/")
        out[name or url] = url
    return list(out.items())


def is_lan_url(url: str) -> bool:
    """http://（非 https）且主机是回环或 RFC1918 私网：Core 的 [auth] auto_login 只对这类来源免口令（core/src/pam/identity/auth.py）。"""
    u = urlsplit(url)
    if u.scheme != "http":
        return False
    host = u.hostname or ""
    return host == "localhost" or bool(re.match(r"^(127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)", host))


if __name__ == "__main__":
    import os

    if len(sys.argv) >= 2 and sys.argv[1] == "--first-url":
        es = parse_entries(sys.argv[2] if len(sys.argv) > 2 else os.environ.get("SMOKE_ENTRIES"))
        print(es[0][1] if es else "")
    else:
        for n, u in parse_entries(sys.argv[1] if len(sys.argv) > 1 else os.environ.get("SMOKE_ENTRIES")):
            print(n, u)
