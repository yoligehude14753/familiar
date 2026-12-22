# 干什么：夹在临时 Core 和模型服务之间的记录代理：原样转发，每个请求记一行——max_tokens、消息数、system / tools 的摘要、
#         模型服务回的 cached_tokens（流式请求补上 stream_options.include_usage 才拿得到）、耗时。用来核对预热请求和真实首轮的前缀是否一致、缓存是否命中。
# 怎么跑（在测试机上）：python3 llm_tap.py <监听端口> [上游，默认 http://127.0.0.1:18099] >> tap.log（设 TAP_DUMP=<目录> 另存每个请求的 system 原文）；临时 Core 用 FR_LLM=http://127.0.0.1:<端口>/v1 起。
import hashlib, http.server, json, os, sys, time, urllib.request

PORT = int(sys.argv[1]); UP = sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:18099"
h = lambda x: hashlib.sha1(json.dumps(x, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:10]


class Tap(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_GET(self):
        with urllib.request.urlopen(UP + self.path, timeout=30) as r:
            body = r.read(); self.send_response(r.status); self.send_header("Content-Type", r.headers.get("Content-Type", "application/json"))
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)); t0 = time.time()
        try: req = json.loads(raw)
        except Exception: req = None
        if isinstance(req, dict) and req.get("stream"): req["stream_options"] = {"include_usage": True}; raw = json.dumps(req).encode()
        up = urllib.request.Request(UP + self.path, raw, {"Content-Type": "application/json", "Accept": self.headers.get("Accept", "*/*")})
        cached = first = None
        with urllib.request.urlopen(up, timeout=600) as r:
            self.send_response(r.status)
            for k in ("Content-Type",): self.send_header(k, r.headers.get(k, "application/json"))
            self.send_header("Connection", "close"); self.end_headers()
            buf = b""
            while chunk := r.read1(65536):
                first = first or time.time() - t0
                self.wfile.write(chunk); self.wfile.flush(); buf = (buf + chunk)[-8192:]
            for line in buf.decode("utf-8", "replace").splitlines()[::-1] + [buf.decode("utf-8", "replace")]:
                line = line.removeprefix("data: ").strip()
                try: u = json.loads(line).get("usage")
                except Exception: continue
                if u: cached = (u.get("prompt_tokens"), (u.get("prompt_tokens_details") or {}).get("cached_tokens")); break
        if isinstance(req, dict):
            msgs = req.get("messages") or []
            if os.environ.get("TAP_DUMP") and msgs:
                with open(os.path.join(os.environ["TAP_DUMP"], f"{time.time():.3f}-{req.get('max_tokens')}.txt"), "w", encoding="utf-8") as f: f.write(str(msgs[0].get("content")))
            print(json.dumps({"t": time.strftime("%H:%M:%S"), "max_tokens": req.get("max_tokens"), "stream": bool(req.get("stream")), "n_msgs": len(msgs),
                              "system": h(msgs[0] if msgs else None), "tools": h(req.get("tools")), "prompt_cached": cached,
                              "first_byte_s": round(first or 0, 2), "total_s": round(time.time() - t0, 2)}, ensure_ascii=False), flush=True)


http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Tap).serve_forever()
