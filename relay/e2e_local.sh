#!/bin/bash
# 干什么：本机端到端验中继：wrangler dev 跑 relay/worker.js（:8799），临时 Core（助手挑的空闲口）主动连上去，客户端经中继做 Noise 握手、发 RPC；跑完全部停掉。
# 怎么跑：bash relay/e2e_local.sh（在仓库根目录）；RELAY=<你的中继地址，如官方 https://relay.yoliyoli.uk> 时跳过 wrangler dev，直接验线上中继（需要线上已设同一个 RELAY_SECRET）
# 需要：node/npx（wrangler）、uv（core）
# 临时 Core 的数据目录 / 端口 / 假地址 familiar.env / 删前记 host_id / 只清自己登记的：core/tests/support/temp_core.py（运行环境管理步 8）；
# 中继在本机（wrangler dev，回环）时 Core 只带回环地址；RELAY 指向线上中继时才加 --real-relay（那时测试 host_id 会登记到线上中继，删目录前助手会把它记进 ~/.pam-test/hosts.jsonl 供事后清理）。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
RELAY="${RELAY:-http://127.0.0.1:8799}"
TC=(python3 "$ROOT/core/tests/support/temp_core.py")
NEW=("${TC[@]}" new --prefix pam-relay-e2e- --shell --owner-pid $$)
[[ "$RELAY" == http://127.0.0.1:* ]] || NEW+=(--real-relay)
eval "$("${NEW[@]}")"   # TC_HOME = Core 数据目录（同时放日志与令牌），TC_PORT = Core 口
TMP="$TC_HOME"; CORE_PORT="$TC_PORT"; PIDS=()
trap 'kill "${PIDS[@]}" 2>/dev/null || true; lsof -tiTCP:8799 -sTCP:LISTEN 2>/dev/null | xargs kill 2>/dev/null || true; if [ -n "${KEEP:-}" ]; then echo "日志在 $TMP"; "${TC[@]}" down "$TMP" --keep; else "${TC[@]}" down "$TMP" || echo "没删：$TMP"; fi' EXIT
SECRET="${RELAY_SECRET:-$(openssl rand -hex 32)}"
if [[ "$RELAY" == http://127.0.0.1:* ]]; then
  lsof -tiTCP:8799 -sTCP:LISTEN 2>/dev/null | xargs kill 2>/dev/null || true  # 上次没退干净的 wrangler dev 拿着旧密钥占着端口
  printf 'RELAY_SECRET=%s\n' "$SECRET" > "$ROOT/relay/.dev.vars"
  (cd "$ROOT/relay" && npx --yes wrangler@4 dev --port 8799 --ip 127.0.0.1 > "$TMP/wrangler.log" 2>&1) & PIDS+=($!)
  for i in $(seq 60); do curl -s -m 2 "$RELAY/" >/dev/null 2>&1 && break; sleep 1; done
fi
cd "$ROOT/core"
export PAM_HOME="$TMP"
uv run pam --help >/dev/null
HOST_ID="$(uv run python -c 'import os;from pam.conf.config import load_config;from pam.identity.keys import Keys;print(Keys(load_config(os.environ["PAM_HOME"]).data_dir).host_id)')"
printf %s "$HOST_ID" | openssl dgst -sha256 -hmac "$SECRET" -hex | awk '{print $NF}' > "$TMP/token"
python3 - "$PAM_HOME/config.toml" "$RELAY" "$TMP/token" <<'PY'
import sys, pathlib
p = pathlib.Path(sys.argv[1]); s = p.read_text()
s = s.replace('relay_url = ""', f'relay_url = "{sys.argv[2]}"', 1).replace('relay_token_file = ""', f'relay_token_file = "{sys.argv[3]}"', 1)
p.write_text(s)
PY
"${TC[@]}" check "$TMP"   # 带真地址的不许起（--real-relay 的目录除外）
uv run pam serve --host 127.0.0.1 --port "$CORE_PORT" > "$TMP/core.log" 2>&1 & PIDS+=($!)
"${TC[@]}" proc "$TMP" "${PIDS[-1]}"
for i in $(seq 40); do grep -q "中继已连上" "$TMP/core.log" 2>/dev/null && break; sleep 0.5; done
grep "中继" "$TMP/core.log" | tail -2
uv run python - "$RELAY" "$HOST_ID" "$CORE_PORT" <<'PY'
import asyncio, base64, json, sys, time
import aiohttp
from pam.identity.noise import Handshake, NoiseChannel
relay, host, core_port = sys.argv[1], sys.argv[2], sys.argv[3]
async def main():
    async with aiohttp.ClientSession() as s:
        tok = await (await s.post(f"http://127.0.0.1:{core_port}/v1/auth/login", json={"node_id": "relay-e2e", "platform": "web"})).json()
        pin = base64.urlsafe_b64decode(tok["core_pub"] + "==")
        print("名册：", [r["url"] for r in tok["roster"]])
        h = await s.get(f"{relay}/h/{host}/v1/health"); print("中继 health", h.status, await h.text())
        t0 = time.time()
        ws = await s.ws_connect(f"{relay.replace('http', 'ws', 1)}/h/{host}/v1/noise")
        class T:
            async def recv(self):
                m = await ws.receive(); return m.data if m.type == aiohttp.WSMsgType.BINARY else None
            async def send(self, b): await ws.send_bytes(b)
            async def close(self, code=1000): await ws.close(code=code)
        t = T(); hs = Handshake(True, bytes(32 * [7]))
        await t.send(hs.write()); info = json.loads(hs.read(await t.recv()))
        assert hs.rs == pin, "公钥不对"
        await t.send(hs.write(json.dumps({"type": "hello", "access_token": tok["access_token"], "node_id": "relay-e2e", "platform": "web", "last_seq": 0}).encode()))
        tx, rx = hs.split(); ch = NoiseChannel(t, tx, rx, hs.rs)
        assert json.loads((await ch.recv())[1])["type"] == "hello_ok"
        print(f"经中继 Noise 握手 + hello_ok {(time.time() - t0) * 1000:.0f} ms，host_id={info['host_id']}")
        for i in range(3):
            t1 = time.time()
            await ch.send_text(json.dumps({"type": "req", "id": f"r{i}", "method": "core.status", "params": {}}))
            while (f := json.loads((await ch.recv())[1])).get("id") != f"r{i}":
                pass
            print(f"core.status 往返 {(time.time() - t1) * 1000:.0f} ms ok={f['ok']}")
        big = "汉" * 200000  # 600 KB：Noise 分块经中继
        await ch.send_text(json.dumps({"type": "req", "id": "big", "method": "core.status", "params": {"pad": big}}))
        while (f := json.loads((await ch.recv())[1])).get("id") != "big":
            pass
        print("600 KB 帧经中继 ok", f["ok"])
        # 传输连接（X41）：聊天连接上取票 → 另开 ?kind=bulk 的第二条 → hello.mode=bulk → hello_ok；收到 req 被拒；
        # 传输连接占满 16 条后第 17 条 429，而聊天连接照样能开（分开计数）
        await ch.send_text(json.dumps({"type": "req", "id": "tk", "method": "bulk.ticket", "params": {}}))
        while (f := json.loads((await ch.recv())[1])).get("id") != "tk":
            pass
        assert f["ok"], f
        ws2 = await s.ws_connect(f"{relay.replace('http', 'ws', 1)}/h/{host}/v1/noise?kind=bulk")
        class T2(T):
            async def recv(self):
                m = await ws2.receive(); return m.data if m.type == aiohttp.WSMsgType.BINARY else None
            async def send(self, b): await ws2.send_bytes(b)
            async def close(self, code=1000): await ws2.close(code=code)
        t2 = T2(); hs2 = Handshake(True, bytes(32 * [9]))
        await t2.send(hs2.write()); hs2.read(await t2.recv()); assert hs2.rs == pin
        await t2.send(hs2.write(json.dumps({"type": "hello", "mode": "bulk", "ticket": f["result"]["ticket"], "node_id": "relay-e2e", "proto": 1}).encode()))
        tx2, rx2 = hs2.split(); ch2 = NoiseChannel(t2, tx2, rx2, hs2.rs)
        ok2 = json.loads((await ch2.recv())[1]); assert ok2["type"] == "hello_ok" and ok2["mode"] == "bulk", ok2
        print("传输连接经中继 hello_ok", ok2)
        await ch2.send_text(json.dumps({"type": "req", "id": "x", "method": "core.status", "params": {}}))
        print("传输连接发 req 被拒：", json.loads((await ch2.recv())[1])["error"]["code"])
        extra = [await s.ws_connect(f"{relay.replace('http', 'ws', 1)}/h/{host}/v1/noise?kind=bulk") for _ in range(15)]  # 连同上面那条共 16
        try:
            await s.ws_connect(f"{relay.replace('http', 'ws', 1)}/h/{host}/v1/noise?kind=bulk"); raise SystemExit("第 17 条传输连接没被拒")
        except aiohttp.WSServerHandshakeError as e:
            assert e.status == 429, e.status; print("第 17 条传输连接 429")
        chat = await s.ws_connect(f"{relay.replace('http', 'ws', 1)}/h/{host}/v1/noise"); print("传输连接占满后聊天连接照样能开"); await chat.close()
        for w in extra: await w.close()
asyncio.run(main())
PY
echo "E2E OK"
