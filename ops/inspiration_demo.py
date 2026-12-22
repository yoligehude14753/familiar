#!/usr/bin/env python3
# Drive one real inspiration demo run against a running Familiar Core: prepare -> run -> wait -> fetch outputs.
# Run: python3 ops/inspiration_demo.py [--url http://127.0.0.1:18877 | --ssh HOST --port 18877] run <catalog_id> [--out DIR]
#      python3 ops/inspiration_demo.py verify <run_id> --accepted true|false --result TEXT
# Requires: aiohttp (core venv) and a Core with auto_login or PAM_DEMO_PASSPHRASE set. Prints no tokens.
#   Logs in as internal, which Core only accepts from its own loopback: run on the Core machine, or pass --ssh (ops/core_tunnel.py).
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
import uuid
from pathlib import Path

import aiohttp

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from core_tunnel import core_url  # noqa: E402

TERMINAL = {"needs_user", "succeeded", "failed", "cancelled"}


class Rpc:
    def __init__(self, http: aiohttp.ClientSession, url: str):
        self.http, self.url, self.token, self.n = http, url.rstrip("/"), "", 0

    async def connect(self) -> None:
        r = await self.http.post(self.url + "/v1/auth/login", json={
            "passphrase": os.environ.get("PAM_DEMO_PASSPHRASE", ""), "node_id": "inspiration-demo-driver",
            "platform": "web", "display_name": "inspiration demo driver", "internal": True})
        body = await r.json()
        if r.status != 200:
            raise SystemExit(f"login failed: HTTP {r.status} {body.get('error')}")
        self.token = body["access_token"]
        self.ws = await self.http.ws_connect(self.url.replace("http", "ws", 1) + "/v1/ws", heartbeat=20)
        await self.ws.send_json({"type": "hello", "access_token": self.token, "node_id": "inspiration-demo-driver",
                                 "platform": "web", "connection_role": "control", "last_seq": 0})
        while True:
            frame = await self.ws.receive_json()
            if frame.get("type") in ("hello_ok", "error"):
                if frame["type"] == "error":
                    raise SystemExit(f"hello failed: {frame['error']}")
                return

    async def call(self, method: str, params: dict, timeout: float = 120) -> dict:
        self.n += 1
        rid = f"r{self.n}"
        await self.ws.send_json({"type": "req", "id": rid, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            frame = await asyncio.wait_for(self.ws.receive_json(), deadline - time.monotonic())
            if frame.get("type") == "res" and frame.get("id") == rid:
                if not frame.get("ok"):
                    raise RuntimeError(f"{method}: {frame.get('error')}")
                return frame["result"]
        raise TimeoutError(method)

    async def download(self, artifact_id: str, dest: Path) -> int:
        r = await self.http.get(f"{self.url}/v1/artifacts/{artifact_id}/file",
                                headers={"Authorization": f"Bearer {self.token}"})
        if r.status != 200:
            raise RuntimeError(f"download {artifact_id}: HTTP {r.status}")
        data = await r.read()
        dest.write_bytes(data)
        return len(data)


async def run_demo(args) -> int:
    out = Path(args.out).resolve() if args.out else None
    async with aiohttp.ClientSession() as http:
        rpc = Rpc(http, args.url)
        await rpc.connect()
        prepared = await rpc.call("inspiration.demo.prepare", {"catalog_id": args.catalog_id})
        if not prepared["readiness"]["ready"]:
            print(json.dumps({"catalog_id": args.catalog_id, "ready": False,
                              "blockers": prepared["readiness"]["blockers"]}, ensure_ascii=False, indent=2))
            return 2
        request_id = args.request_id or f"{args.catalog_id}-{uuid.uuid4().hex[:12]}"
        started = await rpc.call("inspiration.demo.run", {"catalog_id": args.catalog_id,
                                                          "request_id": request_id, "confirmed": True})
        run = started["run"]
        deadline = time.monotonic() + args.timeout
        while run["status"] not in TERMINAL and time.monotonic() < deadline:
            await asyncio.sleep(5)
            run = (await rpc.call("inspiration.demo.get", {"run_id": run["run_id"]}))["run"]
        files = []
        if out:
            out.mkdir(parents=True, exist_ok=True)
            for item in run.get("outputs", []):
                name = (item.get("file") or {}).get("name") or item["artifact_id"]
                dest = out / f"{item['artifact_id']}-{Path(name).name}"
                files.append({"artifact_id": item["artifact_id"], "path": str(dest),
                              "bytes": await rpc.download(item["artifact_id"], dest)})
        summary = {"catalog_id": args.catalog_id, "request_id": request_id, "run_id": run["run_id"],
                   "session_id": run.get("session_id"), "status": run["status"], "error": run.get("error"),
                   "outputs": [o["artifact_id"] for o in run.get("outputs", [])], "downloaded": files}
        if out:
            (out / "run.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if run["status"] == "needs_user" else 1


async def generalize(args) -> int:
    """Use the added skill on different user inputs through a normal side chat, then collect real artifacts."""
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    async with aiohttp.ClientSession() as http:
        rpc = Rpc(http, args.url)
        await rpc.connect()
        adopted = await rpc.call("inspiration.add", {"catalog_id": args.catalog_id})
        if not adopted.get("enabled"):
            await rpc.call("inspiration.set_enabled", {"catalog_id": args.catalog_id, "enabled": True})
        form = aiohttp.FormData()
        for path in args.files:
            form.add_field("file", Path(path).read_bytes(), filename=Path(path).name)
        r = await http.post(rpc.url + "/v1/files", data=form, headers={"Authorization": f"Bearer {rpc.token}"})
        uploaded = (await r.json())["files"]
        items = [{"type": "text", "text": Path(args.prompt_file).read_text(encoding="utf-8")}]
        items += [{"type": "file", "file_id": f["file_id"]} for f in uploaded]
        sent = await rpc.call("chat.stream", {"items": items, "side": True, "inspiration_ids": [args.catalog_id]})
        sid, started = sent["session_id"], time.time()
        deadline = time.monotonic() + args.timeout
        while time.monotonic() < deadline:
            await asyncio.sleep(5)
            row = await rpc.call("sessions.get", {"session_id": sid})
            if row.get("status") == "idle":
                break
        arts = [a for a in (await rpc.call("artifacts.list", {}))["artifacts"]
                if a.get("created_at", 0) >= int(started * 1000) - 1000]
        files = []
        for a in arts:
            detail = await rpc.call("artifacts.get", {"artifact_id": a["artifact_id"]})
            if detail.get("session_id", sid) != sid:
                continue
            dest = out / f"{a['artifact_id']}-{Path(a.get('name') or a['artifact_id']).name}"
            files.append({"artifact_id": a["artifact_id"], "path": str(dest),
                          "bytes": await rpc.download(a["artifact_id"], dest)})
        history = await rpc.call("chat.history", {"session_id": sid, "limit": 20})
        reply = [m["text"] for m in history["messages"] if m["role"] == "assistant"]
        summary = {"catalog_id": args.catalog_id, "session_id": sid, "inputs": [Path(p).name for p in args.files],
                   "downloaded": files, "final_reply": reply[-1] if reply else ""}
        (out / "generalize.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if files else 1


async def verify(args) -> int:
    async with aiohttp.ClientSession() as http:
        rpc = Rpc(http, args.url)
        await rpc.connect()
        run = (await rpc.call("inspiration.demo.verify", {"run_id": args.run_id, "accepted": args.accepted == "true",
                                                          "acceptance_result": args.result}))["run"]
        print(json.dumps({"run_id": run["run_id"], "status": run["status"],
                          "acceptance_result": run.get("acceptance_result")}, ensure_ascii=False, indent=2))
        return 0 if run["status"] == "succeeded" else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=os.environ.get("PAM_DEMO_URL", "http://127.0.0.1:18877"), help="Core on this machine (loopback only)")
    parser.add_argument("--ssh", default=os.environ.get("PAM_DEMO_SSH", ""), help="Core on another machine: tunnel to its loopback")
    parser.add_argument("--port", type=int, default=18877, help="Core port on the --ssh host")
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("catalog_id")
    r.add_argument("--out")
    r.add_argument("--request-id")
    r.add_argument("--timeout", type=float, default=900)
    v = sub.add_parser("verify")
    v.add_argument("run_id")
    v.add_argument("--accepted", choices=("true", "false"), required=True)
    v.add_argument("--result", required=True)
    g = sub.add_parser("generalize")
    g.add_argument("catalog_id")
    g.add_argument("--prompt-file", required=True)
    g.add_argument("--out", required=True)
    g.add_argument("--timeout", type=float, default=900)
    g.add_argument("files", nargs="+")
    args = parser.parse_args()
    handler = {"run": run_demo, "verify": verify, "generalize": generalize}[args.cmd]
    with core_url(args.url, ssh=args.ssh, port=args.port) as args.url:
        return asyncio.run(handler(args))


if __name__ == "__main__":
    sys.exit(main())
