// 干什么：经 codex app-server 直接调已登录的 figma MCP 工具（不经过模型，不受模型接口 429 影响）；batch 模式在一个会话里依次截多张图
// 怎么跑：node figma-call.mjs <工具名> <参数 JSON 文件或 -> [图片输出前缀]；node figma-call.mjs batch_screenshot <[{"nodeId","out"}] 的 JSON 文件>
//   例：node figma-call.mjs use_figma out/x-args.json；node figma-call.mjs get_screenshot shot.json /tmp/c7
// 需要：codex CLI 已登录 figma MCP（~/.codex/config.toml 的 [mcp_servers.figma]）；node 18+；FILE_KEY 默认 Puse 原型文件。由 figma-proto.py 调用（来源 channel-hub/prototype/figma/figma-call.mjs，加了 batch_screenshot）
import { spawn } from "node:child_process";
import fs from "node:fs";
import readline from "node:readline";

const FILE_KEY = process.env.FILE_KEY || "UmuhRkGShhFgNfXJaKD1ag";
const [tool, argPath, imgPrefix] = process.argv.slice(2);
if (!tool || !argPath) { console.error("用法：node figma-call.mjs <工具> <参数.json|-> [图片前缀]"); process.exit(2); }
let args = JSON.parse(argPath === "-" ? fs.readFileSync(0, "utf8") : fs.readFileSync(argPath, "utf8"));
// use_figma 的 code 可以写成 {"codeFile": "xxx.js"}，这里读进来
if (!Array.isArray(args) && args.codeFile) { args.code = fs.readFileSync(args.codeFile, "utf8"); delete args.codeFile; }

const child = spawn("codex", ["-c", `mcp_servers.figma.startup_timeout_sec=${process.env.MCP_TIMEOUT || 120}`, "app-server", "--stdio"], { stdio: ["pipe", "pipe", "ignore"] });
let nextId = 1;
const pending = new Map();
let ready;
const figmaReady = new Promise((r) => { ready = r; });
const TIMEOUT = Number(process.env.FIGMA_CALL_TIMEOUT || (tool === "batch_screenshot" ? 3600 : 300));
const timer = setTimeout(() => { console.error(`超时 ${TIMEOUT} 秒`); child.kill(); process.exit(1); }, TIMEOUT * 1000);

readline.createInterface({ input: child.stdout }).on("line", (line) => {
  let m; try { m = JSON.parse(line); } catch { return; }
  if (m.id != null && pending.has(m.id) && !m.method) {
    const { resolve, reject } = pending.get(m.id); pending.delete(m.id);
    m.error ? reject(new Error(JSON.stringify(m.error))) : resolve(m.result); return;
  }
  if (m.method === "mcpServer/startupStatus/updated" && m.params?.name === "figma") {
    if (m.params.status === "ready") ready();
    else if (m.params.status === "failed") { console.error("figma MCP 启动失败", JSON.stringify(m.params).slice(0, 300)); process.exit(1); }
  }
  // 服务端发来的请求（如 figma 写入前的确认）：记下类型，figma 的写入确认按用户已授权的编辑接受
  if (m.method && m.id != null) {
    console.error("server request:", m.method);
    const accept = /elicitation/.test(m.method) ? { action: "accept", content: {} } : { decision: "accept" };
    child.stdin.write(JSON.stringify({ id: m.id, result: accept }) + "\n");
  }
});

function rpc(method, params) {
  const id = nextId++;
  child.stdin.write(JSON.stringify({ id, method, params }) + "\n");
  return new Promise((resolve, reject) => pending.set(id, { resolve, reject }));
}

try {
  await rpc("initialize", { clientInfo: { name: "pam-figma-call", version: "1" }, capabilities: { experimentalApi: true } });
  const { thread } = await rpc("thread/start", { cwd: process.cwd(), ephemeral: true, approvalPolicy: "never", sandbox: "read-only" });
  await figmaReady;
  const call = (t, a) => rpc("mcpServer/tool/call", { server: "figma", threadId: thread.id, tool: t, arguments: a });
  let sessionId = Array.isArray(args) ? undefined : args.sessionId;
  if (!sessionId && tool !== "create_session") {
    const s = await call("create_session", { fileKey: FILE_KEY, description: (!Array.isArray(args) && args.description) || "Puse 原型" });
    sessionId = s.structuredContent?.sessionId ?? JSON.parse(s.content?.[0]?.text || "{}").sessionId;
  }
  if (tool === "batch_screenshot") {
    // args 是 [{nodeId, out}]：逐个截图，图片存 out.png，单个失败重试 2 次后记下继续
    const done = [];
    for (const it of args) {
      let ok = false, err = "";
      for (let k = 0; k < 3 && !ok; k++) {
        try {
          const r = await call("get_screenshot", { fileKey: FILE_KEY, nodeId: it.nodeId, ...(sessionId ? { sessionId } : {}) });
          const img = (r?.content || []).find((c) => c.type === "image" && c.data);
          const txt = (r?.content || []).filter((c) => c.type === "text").map((c) => c.text).join("\n");
          const url = (txt.match(/https:\/\/www\.figma\.com\/api\/mcp\/asset\/[^"\s]+/) || [])[0];
          if (img) { fs.writeFileSync(it.out, Buffer.from(img.data, "base64")); ok = true; }
          else if (url) { // 新版 get_screenshot 返回短时有效的图片链接，当场下载
            const resp = await fetch(url);
            if (resp.ok) { fs.writeFileSync(it.out, Buffer.from(await resp.arrayBuffer())); ok = true; } else err = "download " + resp.status;
          } else err = (txt || "no image").slice(0, 200);
        } catch (e) { err = String(e).slice(0, 200); }
      }
      done.push({ nodeId: it.nodeId, out: it.out, ok, ...(ok ? {} : { err }) });
      console.error((ok ? "shot " : "FAIL ") + it.nodeId);
    }
    console.log(JSON.stringify({ isError: done.some((d) => !d.ok), saved: done.filter((d) => d.ok).map((d) => d.out), structured: done }));
    process.exitCode = done.every((d) => d.ok) ? 0 : 1;
  } else {
  const res = await call(tool, { fileKey: FILE_KEY, ...args, ...(sessionId ? { sessionId } : {}) });
  const imgs = (res?.content || []).filter((c) => c.type === "image" && c.data);
  const saved = imgs.map((c, i) => {
    const p = `${imgPrefix || "/tmp/figma-shot"}${imgs.length > 1 ? "-" + (i + 1) : ""}.png`;
    fs.writeFileSync(p, Buffer.from(c.data, "base64")); return p;
  });
  const text = (res?.content || []).filter((c) => c.type === "text").map((c) => c.text).join("\n");
  console.log(JSON.stringify({ isError: !!res?.isError, saved, structured: res?.structuredContent ?? null }));
  console.log(text);
  }
} catch (e) {
  console.error("错误：", String(e).slice(0, 2000)); process.exitCode = 1;
} finally {
  clearTimeout(timer); child.kill("SIGTERM");
}
