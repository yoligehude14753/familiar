#!/bin/bash
# 干什么：在一台服务器上实测组内备用模型地址（ops/model_peer_tunnels.sh 建的 https://…/v1），可再给一条对照地址（如旧的 ssh 转发）。
#         同 Core 一样复用一条 httpx 连接，各测 N 次 /v1/models 耗时和短对话（流式）首个内容 token 耗时，给出中位数/P90/失败数；另测无 token、错 token 应 401。
# 怎么跑：HOST=<ssh别名> URL=https://model-<node>.<域名>/v1 [CMP=http://127.0.0.1:18098/v1] bash ops/model_peer_probe.sh [次数，默认 15]
# 需要：那台上有 TOKEN（默认 ~/.pam/secrets/model-peer.token，deploy_core.sh 放的）和 python3+httpx。
set -euo pipefail
N="${1:-15}"; HOST="${HOST:?设 HOST=<ssh别名>}"; URL="${URL:?设 URL=https://…/v1}"; CMP="${CMP:-}"; TOKEN="${TOKEN:-~/.pam/secrets/model-peer.token}"
ssh "$HOST" "python3 - $N '$URL' '$CMP' '$TOKEN'" <<'EOF'
import json, os, statistics, sys, time, httpx
n = int(sys.argv[1]); tok = open(os.path.expanduser(sys.argv[4])).read().strip()
NEW, OLD = sys.argv[2].rstrip("/"), sys.argv[3].rstrip("/")
def code(**kw):
    try:
        return httpx.get(NEW + "/models", timeout=15, **kw).status_code
    except httpx.HTTPError as e:
        return type(e).__name__
print("无 token:", code(), " 错 token:", code(headers={"Authorization": "Bearer x"}))
def run(base):
    h = {"Authorization": "Bearer " + tok}; ms, fs, bad = [], [], 0
    with httpx.Client(headers=h, timeout=httpx.Timeout(30, connect=10)) as c:
        model = None
        while model is None:
            try: model = c.get(base + "/models").json()["data"][0]["id"]
            except httpx.HTTPError: time.sleep(1)
        body = {"model": model, "stream": True, "max_tokens": 16, "messages": [{"role": "user", "content": "用一句话打个招呼"}],
                "chat_template_kwargs": {"enable_thinking": False}}
        for _ in range(n):
            try:
                t0 = time.monotonic(); c.get(base + "/models").raise_for_status(); ms.append(time.monotonic() - t0)
                t0 = time.monotonic()
                with c.stream("POST", base + "/chat/completions", json=body) as r:
                    for line in r.iter_lines():
                        if line.startswith("data: {") and json.loads(line[6:])["choices"][0]["delta"].get("content"):
                            fs.append(time.monotonic() - t0); break
            except Exception:
                bad += 1
            time.sleep(1)
    q = lambda xs: f"中位 {statistics.median(xs):.2f}s P90 {sorted(xs)[int(len(xs) * .9) - 1 if len(xs) > 1 else 0]:.2f}s 最大 {max(xs):.2f}s" if xs else "无"
    print(f"{base}\n  /v1/models  {q(ms)}  <2s 占 {sum(x < 2 for x in ms)}/{len(ms)}\n  首 token    {q(fs)}  <5s 占 {sum(x < 5 for x in fs)}/{len(fs)}  失败 {bad}/{n}")
for b in (NEW, OLD):
    if b:
        run(b)
EOF
