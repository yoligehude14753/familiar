# 干什么：不经 codex，直接调远端 figma MCP（HTTP）执行一段 use_figma code；返回 JSON 写 out/<名>-result.json，原文写 out/<名>-raw.txt；可选按帧名截图，图存 $SHOT_DIR/<名>/（默认 /tmp/pam-figma-shots，不进仓库），名字与路径写 out/<名>-shots.txt
# 怎么跑：python3 figma-direct.py <名> <code 文件> [截图帧名关键词，用 | 分隔]；SHOTS_ONLY=1 只按上次结果截图不重写；各 *-run.sh 默认走这里（FIGMA_RUNNER=codex 才走旧的 codex exec）
# 需要：python3、curl；figma MCP 的 URL 与 Authorization：读环境变量 FIGMA_MCP_URL / FIGMA_MCP_AUTH，没有就读 ~/.claude.json 的 mcpServers.figma（不打印、不写盘）
import base64, http.client, json, os, re, subprocess, sys, time, urllib.request

FILE_KEY = os.environ.get("FILE_KEY", "UmuhRkGShhFgNfXJaKD1ag")
RETRY = int(os.environ.get("RETRY", "3"))
RETRY_WAIT = int(os.environ.get("RETRY_WAIT", "30"))
TIMEOUT = int(os.environ.get("MCP_TIMEOUT", "600"))
SHOT_DIR = os.environ.get("SHOT_DIR", "/tmp/pam-figma-shots")
SHOT_LANG = os.environ.get("SHOT_LANG", "")  # 空=中英都截；如 "中文" 只截中文帧

DIR = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(DIR, "out")


def mcp_cfg():
    url, auth = os.environ.get("FIGMA_MCP_URL"), os.environ.get("FIGMA_MCP_AUTH")
    if url and auth:
        return url, {"Authorization": auth}
    cfg = json.load(open(os.path.expanduser("~/.claude.json")))["mcpServers"]["figma"]
    return cfg["url"], dict(cfg.get("headers", {}))


URL, HEAD = mcp_cfg()
HEAD.update({"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
SID = None


def post(body):
    global SID
    h = dict(HEAD)
    if SID:
        h["mcp-session-id"] = SID
    r = urllib.request.urlopen(urllib.request.Request(URL, json.dumps(body).encode(), h), timeout=TIMEOUT)
    t = r.read().decode()
    SID = r.headers.get("mcp-session-id") or SID
    if "data:" in t:
        t = [l[5:] for l in t.splitlines() if l.startswith("data:")][-1]
    return json.loads(t) if t.strip() else None


def connect():
    global SID
    SID = None
    post({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "pam-figma-direct", "version": "1"}}})
    post({"jsonrpc": "2.0", "method": "notifications/initialized"})


def call(name, args, i=2):
    r = post({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": args}})
    if "error" in r:
        return True, json.dumps(r["error"], ensure_ascii=False), []
    res = r["result"]
    return res.get("isError", False), "\n".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text"), res.get("content", [])


def session(desc):
    e, t, _ = call("create_session", {"fileKey": FILE_KEY, "description": desc})
    m = re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", t)
    if e or not m:
        raise RuntimeError("create_session: " + t[:800])
    return m.group(0)


def run(n, code):
    for i in range(1, RETRY + 1):
        try:
            connect()
            ss = session(f"{n} 原型重跑")
            e, t, _ = call("use_figma", {"fileKey": FILE_KEY, "sessionId": ss, "description": f"{n} 原型重跑", "skillNames": "figma-use", "code": code}, 3)
            open(os.path.join(OUT, f"{n}-raw.txt"), "w", encoding="utf-8").write(t)
            if e:
                print(f"[figma-direct] {n} use_figma 报错：{t[:1500]}", file=sys.stderr)
                sys.exit(1)  # 脚本本身的错，重试没用
            a, b = t.find("{"), t.rfind("}")
            d = json.loads(t[a:b + 1])
            json.dump(d, open(os.path.join(OUT, f"{n}-result.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            return ss, d
        except (OSError, ValueError, RuntimeError, http.client.HTTPException) as x:  # 网络 / 传输错，或返回里没 JSON
            print(f"[figma-direct] {n} 第 {i} 次失败：{str(x)[:600]}", file=sys.stderr)
            if i < RETRY:
                time.sleep(RETRY_WAIT)
    sys.exit(1)


def shots(n, ss, frames, keys):
    d = os.path.join(SHOT_DIR, n)
    os.makedirs(d, exist_ok=True)
    lines = []
    for f in frames:
        if not any(k in f["name"] for k in keys) or (SHOT_LANG and SHOT_LANG not in f["name"]):
            continue
        e, t, content = True, "", []
        for i in range(3):  # 传输偶发断开（IncompleteRead 等）：重连同一 session 再截
            try:
                e, t, content = call("get_screenshot", {"fileKey": FILE_KEY, "sessionId": ss, "nodeId": f["id"]}, 4)
                break
            except (OSError, ValueError, http.client.HTTPException) as x:
                t = str(x)
                time.sleep(5)
                connect()
        img = next((c for c in content if c.get("type") == "image"), None)
        u = re.search(r'"image_url"\s*:\s*"([^"]+)"', t)  # 新版返回托管图片链接，旧版内联 base64
        if e or not (img or u):
            lines.append(f"{f['name']}\t失败：{t[:200]}")
            continue
        p = os.path.join(d, re.sub(r"[^\w一-鿿·-]+", "_", f["name"].split("/", 1)[-1])[:120] + ".png")
        if img:
            open(p, "wb").write(base64.b64decode(img["data"]))
        elif subprocess.run(["curl", "-sfL", "--retry", "3", "-o", p, u.group(1)]).returncode:  # 托管链接对 urllib 回 202 空页，按返回说明用 curl
            lines.append(f"{f['name']}\t下载失败")
            continue
        lines.append(f"{f['name']}\t{p}")
    open(os.path.join(OUT, f"{n}-shots.txt"), "w", encoding="utf-8").write("\n".join(lines) + "\n")
    print(f"shots {len(lines)} -> out/{n}-shots.txt")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit("用法：python3 figma-direct.py <名> <code 文件> [截图关键词|...]")
    n, src = sys.argv[1], sys.argv[2]
    code = open(src, encoding="utf-8").read()
    os.makedirs(OUT, exist_ok=True)
    if os.environ.get("SHOTS_ONLY"):  # 不重写 Figma，按上次 out/<名>-result.json 的帧只截图
        connect()
        ss, d = session(f"{n} 截图核对"), json.load(open(os.path.join(OUT, f"{n}-result.json"), encoding="utf-8"))
    else:
        ss, d = run(n, code)
    print("OK", n, json.dumps({k: (len(v) if isinstance(v, list) else v) for k, v in d.items()}, ensure_ascii=False)[:400])
    if len(sys.argv) > 3 and sys.argv[3]:
        shots(n, ss, d.get("frames") or [], sys.argv[3].split("|"))
