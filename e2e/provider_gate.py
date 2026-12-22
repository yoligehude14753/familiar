#!/usr/bin/env python3
"""e2e 起跑闸：端到端跑之前先证明「这个 Core 真的有一个能用的模型来源」（E-02）。

背景：R21 的 11 条端到端在不加 `PAM_DEV_PROVIDERS=1` 时全挂（「还没有可用的模型」），
任何人照文档跑都拿 0 分。根因不是少一个 env，是**跑批不验 provider 就开跑**，
于是「环境没配」被记成「11 条产品缺陷」。这个闸在建目录、起服务之前把三种来源探一遍：

  1) 已有数据目录里的 config.toml（[[providers]]）—— E2E_DIR=… 时读它；
  2) PAM_DEV_PROVIDERS=1 会写进新数据目录的开发机隧道（18792 heyi / 18790 model-relay）；
  3) 外部 Core（E2E_URL=…）：登录后调 models.list，看 usable。

一个都探不到 → 打印可执行的中文指引，退出码 2（不是 0 分的批）。
探到了 → 把结论写成 JSON（run.sh 传进结果 json 的 provenance），退出码 0。

用法（run.sh 调；也可手动排查）：
  E2E_DIR=/tmp/pam-e2e-xxx uv run --project e2e python e2e/provider_gate.py --out /tmp/prov.json
  E2E_URL=http://127.0.0.1:18840 E2E_PASS_FILE=/tmp/pw uv run --project e2e python e2e/provider_gate.py --external
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ops"))
from core_tunnel import core_url  # noqa: E402  internal 登录只走本机回环 / ssh 隧道（ops/core_tunnel.py 的规矩）

# 开发机隧道的两条路（与 core/src/pam/conf/config.py 的 DEV_PROVIDERS_TOML 一致；这里只探活，不注入）
DEV_PROVIDERS = [
    {"name": "heyi-qwen-tunnel", "base_url": "http://127.0.0.1:18792/v1", "token_file": ""},
    {"name": "model-relay", "base_url": "http://127.0.0.1:18790/v1",
     "token_file": os.path.expanduser("~/.yoli/model-relay.token")},
]

GUIDE = """\
e2e 起跑闸：这个 Core 没有可用的模型 provider —— 照现在这样跑，11 条端到端会全部 0 分（不是产品缺陷）。
三选一（都不改产品代码）：
  1) 开发机隧道（最快）：PAM_DEV_PROVIDERS=1 e2e/run.sh
     前提：127.0.0.1:18792（heyi Qwen 隧道）或 127.0.0.1:18790（model-relay，token 在 ~/.yoli/model-relay.token）在跑。
     只存在 relay token 文件不够：新数据目录的 config.toml 仍是 providers = []，没有 [[providers]] 就没有模型来源。
  2) 复用已有数据目录：E2E_DIR=/path/to/home e2e/run.sh（读该目录 config.toml 的 [[providers]]）
  3) 自己写 provider：在数据目录 config.toml 里加 [[providers]]（name / base_url / token_file / models），再用 E2E_DIR=… 跑。
探测结论会写进本次结果 json 的 provenance 字段（E2E_RESULTS）。"""


def http_json(url: str, timeout: float = 6.0, token: str = "") -> dict:
    req = urllib.request.Request(url, headers={"accept": "application/json",
                                               **({"authorization": "Bearer " + token} if token else {})})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    t0 = time.monotonic()
    try:
        with opener.open(req, timeout=timeout) as r:
            data = json.loads(r.read(4_000_000).decode("utf-8", "replace"))
            return {"ok": 200 <= getattr(r, "status", 200) < 400, "data": data, "error": None,
                    "ms": int((time.monotonic() - t0) * 1000)}
    except urllib.error.HTTPError as e:
        return {"ok": False, "data": None, "error": f"HTTP {e.code}", "ms": int((time.monotonic() - t0) * 1000)}
    except Exception as e:  # noqa: BLE001 — 连不上就是连不上
        return {"ok": False, "data": None, "error": f"{type(e).__name__}: {e}"[:160],
                "ms": int((time.monotonic() - t0) * 1000)}


def read_providers(config_toml: Path) -> list[dict]:
    if not config_toml.is_file():
        return []
    try:
        import tomllib
        raw = tomllib.loads(config_toml.read_text(encoding="utf-8"))
    except (OSError, ModuleNotFoundError):
        return []
    except Exception:  # noqa: BLE001 — TOML 坏了等同于「没有可读的 provider」
        return []
    return [dict(p) for p in (raw.get("providers") or []) if isinstance(p, dict)]


def probe_providers(providers: list[dict]) -> list[dict]:
    out = []
    for p in providers:
        base = str(p.get("base_url") or "").rstrip("/")
        tok = ""
        tf = str(p.get("token_file") or "").strip()
        if tf:
            try:
                tok = Path(tf).expanduser().read_text(encoding="utf-8").strip()
            except OSError:
                tok = ""
        got = http_json(base + "/models", token=tok) if base else {"ok": False, "error": "没有 base_url", "data": None}
        rows = (got.get("data") or {}).get("data") if isinstance(got.get("data"), dict) else None
        models = [str(m.get("id") or m.get("name") or "") for m in (rows or []) if isinstance(m, dict)]
        out.append({"name": p.get("name"), "base_url": base, "ok": bool(got["ok"]), "models": models[:12],
                    "error": got.get("error"), "ms": got.get("ms")})
    return out


def probe_external(url: str, pass_file: str, ssh: str = "") -> dict:
    """外部 Core：登录 + models.list。只看 Core 自己报的 usable，不猜。
    internal 登录只经 ops/core_tunnel.py：ssh 给了就走隧道，没给就是 Core 机器上的本机回环（局域网地址免口令会被 401 拒）。"""
    with core_url(url, ssh=ssh, port=urlsplit(url).port or 18810) as base:
        return asyncio.run(_probe_external(base, pass_file))


async def _probe_external(url: str, pass_file: str) -> dict:
    import aiohttp

    node = f"e2e-gate-{os.getpid()}"
    pw = ""
    if pass_file and Path(pass_file).is_file():
        pw = Path(pass_file).read_text(encoding="utf-8").strip()
    async with aiohttp.ClientSession(trust_env=False) as http:
        try:
            r = await http.post(url + "/v1/auth/login",
                                json={"passphrase": pw, "node_id": node, "platform": "web", "internal": True})
            body = await r.json()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"/v1/auth/login 失败：{type(e).__name__}: {e}"[:200]}
        if r.status != 200:
            return {"ok": False, "error": f"/v1/auth/login HTTP {r.status}：{str(body.get('error'))[:120]}"}
        token = body["access_token"]
        ws = await http.ws_connect(url.replace("http", "ws", 1) + "/v1/ws", heartbeat=None)
        try:
            await ws.send_json({"type": "hello", "stream_modes": ["v2"], "access_token": token,
                                "node_id": node, "platform": "web", "last_seq": 0})
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                msg = await ws.receive(timeout=15)
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                f = json.loads(msg.data)
                if f.get("type") == "hello_ok":
                    break
                if f.get("type") == "error":
                    return {"ok": False, "error": f"hello 被拒：{f.get('payload') or f}"}
            await ws.send_json({"type": "req", "id": "gate-models", "method": "models.list", "params": {}})
            while time.monotonic() < deadline:
                msg = await ws.receive(timeout=15)
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                f = json.loads(msg.data)
                if f.get("type") == "res" and f.get("id") == "gate-models":
                    if not f.get("ok"):
                        return {"ok": False, "error": f"models.list 失败：{f.get('error')}"}
                    res = f.get("result") or {}
                    rows = [r for r in (res.get("sources") or []) if isinstance(r, dict)]
                    return {"ok": bool(res.get("usable")), "usable": bool(res.get("usable")),
                            "models": [str(r.get("model") or r.get("name") or "") for r in rows][:12],
                            "in_use": res.get("in_use"),
                            "error": None if res.get("usable") else "models.list 报 usable=false（没有可用模型来源）"}
            return {"ok": False, "error": "15s 内没等到 models.list 回执"}
        finally:
            await ws.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="", help="把探测结论写成 JSON（run.sh 拿去塞进结果 json 的 provenance）")
    ap.add_argument("--external", action="store_true", help="E2E_URL 模式：连外部 Core 探 models.list")
    ap.add_argument("--url", default=os.environ.get("E2E_URL", ""))
    ap.add_argument("--pass-file", default=os.environ.get("E2E_PASS_FILE", ""))
    ap.add_argument("--ssh", default=os.environ.get("E2E_SSH", ""), help="外部 Core 不在本机时走 ssh 隧道（Core 只认本机回环的 internal 免口令登录）")
    ap.add_argument("--home", default=os.environ.get("E2E_DIR", ""))
    a = ap.parse_args()

    prov: dict = {"probed_at": int(time.time()), "mode": "external" if (a.external or a.url) else "local",
                  "source": "", "providers": [], "ok": False}
    if a.external or a.url:
        got = probe_external(a.url.rstrip("/"), a.pass_file, a.ssh)
        prov.update({"source": f"外部 Core {a.url}（models.list）", **got})
    else:
        home = a.home or ""
        cfg = Path(home) / "config.toml" if home else None
        providers: list[dict] = []
        if cfg and cfg.is_file():
            providers = read_providers(cfg)
            prov["source"] = f"数据目录 config.toml（{cfg}）"
            if not providers:
                prov["source"] += "：providers = []（空）"
        elif os.environ.get("PAM_DEV_PROVIDERS") == "1":
            providers = [dict(p) for p in DEV_PROVIDERS]
            prov["source"] = "PAM_DEV_PROVIDERS=1（开发机隧道：18792 heyi / 18790 model-relay）"
        else:
            prov["source"] = "没有数据目录 config.toml，也没设 PAM_DEV_PROVIDERS=1"
        if providers:
            got = probe_providers(providers)
            prov["providers"] = got
            prov["ok"] = any(p["ok"] for p in got)
        prov["env"] = {"PAM_DEV_PROVIDERS": os.environ.get("PAM_DEV_PROVIDERS"),
                       "E2E_DIR": home, "relay_token": Path(DEV_PROVIDERS[1]["token_file"]).is_file()}

    if prov["ok"]:
        for p in prov.get("providers") or []:
            print(f"e2e 起跑闸：provider {p.get('name')} {p.get('base_url')} → "
                  f"{'通' if p['ok'] else '不通：' + str(p.get('error'))}"
                  + (f"（{len(p.get('models') or [])} 个模型）" if p.get("models") else ""))
        if prov["mode"] == "external":
            print(f"e2e 起跑闸：外部 Core {a.url} usable=true in_use={prov.get('in_use')}")
        print(f"e2e 起跑闸：来源 {prov['source']}（结论写进结果 json 的 provenance）")
    else:
        for p in prov.get("providers") or []:
            print(f"e2e 起跑闸：provider {p.get('name')} {p.get('base_url')} → 不通：{p.get('error')}",
                  file=sys.stderr)
        print(f"e2e 起跑闸：来源 {prov['source']}；{prov.get('error') or ''}".rstrip("；"), file=sys.stderr)
        print(GUIDE, file=sys.stderr)

    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(prov, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if prov["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
