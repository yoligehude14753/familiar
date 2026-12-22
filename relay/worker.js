// Familiar 中继（proto/CONTRACT.md「中继」）：Cloudflare Worker + Durable Object，每台 Core（host_id）一个 DO。
// 只转发 Noise 密文：客户端 WS 的每条二进制消息原样包一层交给 Core 的那条长连接，反过来同理；中继看不到明文、也不验令牌。
// 传输连接（X41）：客户端 GET /h/<host_id>/v1/noise?kind=bulk 声明这是第二条加密连接（只走大文件的隧道流）。中继只用它分开计数（聊天 64 / 传输 16），
//       不用它放行或改写任何内容；不带 kind 的一律算聊天连接，所以没更新的客户端和 Core 行为不变。
// 端点：POST /unclaim {host_id, token}（卸载时解除认领）；GET /h/<host_id>/v1/noise（客户端，升级 WS）；GET /h/<host_id>/v1/health（Core 在线 200，否则 503，
//       带 Access-Control-Allow-Origin: *，Web 跨源能读到状态码；/v1/noise 不开 CORS）；
//       GET /h/<host_id>（历史 /h/<id>#join= 链接与手改地址的兜底页：回一页双语引导，不转发、不解析加入码；正常扫码走 familiar:// 深链，
//       不经过这里 —— 二维码和加入链接是 <scheme>://join#<b64u>，devices.pairing.create 的 web_link 严格排除中继；HTML 只在 joinLandingHtml）；
//       GET /host/<host_id>?token=<v2.hex|hex>（Core 主动连出；令牌见 relayToken / tokenOk：v2. 前缀 + 域分隔，兼容旧的无前缀格式）。
// 配对端点：POST /join（App 申请接入码；按 CF-Connecting-IP 分桶限速）；POST /register?code=…（Core 持码注册；body 可带 ts/sig[/sig_pub] 做 Ed25519 验签）；
//       GET /wait?code=…（App 长轮询等 Core 就绪；一次性码，ready 交出去就消费掉）；POST /report-error；POST /unclaim。
// 中继 ↔ Core 帧：1 字节类型 + 16 字节 conn_id + 负载；类型 1 OPEN（负载 JSON {ip}，传输连接多一个 kind:"bulk"，老 Core 忽略它）、2 DATA、3 CLOSE（负载 2 字节关闭码）。
// 部署：cd relay && npx wrangler deploy；RELAY_SECRET 用 `npx wrangler secret put RELAY_SECRET` 设（ops/relay_token.sh 生成）。
//       PLATFORM_TOKEN 用 `npx wrangler secret put PLATFORM_TOKEN` 设（ops/deploy_relay.sh 只在没设过且显式给了值时才写，已有的不覆盖）：/join 的鉴权值。
//       ALLOW_DEFAULT_JOIN_TOKEN=1（wrangler --var，ops/deploy_relay.sh 默认带）：除了 PLATFORM_TOKEN，也一直接受历史兼容口令 familiar-join-v1（旧版客户端一直带它）；
//       没设 PLATFORM_TOKEN 时就只认兼容口令，官方中继不会变 503。没设 PLATFORM_TOKEN 也没开这个开关（自建默认）：/join 一律 503。
//       rc6 新增（都可选，不设就是"加固默认值"）：ALLOWED_ORIGINS（配对端点 CORS 白名单，逗号分隔；不设 = 只认 app://familiar 与回环调试页）、
//       REGISTER_REQUIRE_SIG=1（/register 一律要 Ed25519 签名；不设 = 有 sig 必验、无 sig 放行，给老客户端过渡）、
//       RELAY_SECRET_NEXT（轮换期的下一把 secret，只用于验签）、RELAY_SIGN_WITH_NEXT=1（开始用 NEXT 签发 v2 令牌）、
//       JOIN_MAX_PER_MIN / JOIN_GLOBAL_PER_MIN（/join 的阈值覆盖，只给测试与 e2e 用）。
const OPEN = 1, DATA = 2, CLOSE = 3
const MAX_CLIENTS = 64          // 每台 Core 同时最多 64 条聊天连接
const MAX_BULK = 16             // 每台 Core 同时最多 16 条传输连接（X41：客户端地址带 ?kind=bulk；和聊天连接分开计数，互不占名额）
const MAX_MSG = 70 * 1024       // Noise 单条消息 ≤ 65535，留余量
const NEW_PER_MIN_PER_IP = 30   // 同一 IP 每分钟最多新开 30 条（聊天连接和传输连接各自计）
const HOST_ID = /^[a-z2-7]{16}$/
// /join 的限速从「全站一个分钟桶 20 个」拆成两层（relay-hardening.md §1）：单 IP 漏桶 + 很宽的整站兜底。
// 原来的全局桶挂在单例 DO __join__ 上，任何人 20 次/分钟就能让全世界配对 429；现在按 CF-Connecting-IP 分桶，整站只兜底。
const JOIN_MAX_PER_MIN = 10     // 同一个客户端 IP 每分钟最多 10 个码（一个人正常点「添加手机」用不到）
const JOIN_GLOBAL_PER_MIN = 200 // 整站每分钟最多 200 个码（防分布式刷、别把 DO 存储写爆；正常业务量远低于此）
const JOIN_TTL = 1800           // 接入码有效期 30 分钟（env JOIN_TTL 可覆盖，仅测试用，如 .dev.vars 里 JOIN_TTL=6）
const JOIN_SWEEP = 3600         // 过期码定时清理间隔 1 小时（env JOIN_SWEEP_SEC 可覆盖，仅测试用）
const JOIN_MAX_AGE = 24 * 3600  // 超过 24 小时的配对记录无论状态都删
// /h/<host_id> 兜底页的深链协议与下载页地址。定位先说清：正常扫码走 `<scheme>://join#<b64u>` 深链，web_link 严格排除中继，
// 中继正常流量不会到 /h/<id>；这一页只接历史 /h/<id>#join= 链接和手打的地址（见 joinLandingHtml 的说明）。
// 两者都不写死官方地址（core/tests/test_endpoint_guard.py 拦 relay/worker.js 里的官方域名）：部署时用 wrangler 变量给，
// JOIN_SCHEME 默认 familiar（治理版 familiar-gov，ops/deploy_relay.sh 从配置表 PAM_URL_SCHEME 传给同一个 Worker）；
// SITE_URL 只认 http(s)，为空或配错就不显示下载按钮（只留「下载地址在 Familiar 里」的提示）。
const JOIN_SCHEME = 'familiar'   // 深链协议，<scheme>://join#<b64u>

// /h/<host_id>/v1/health 的 CORS：Web 侧探活（web/src/lib/net.ts probeHealth）要跨源读状态码，这条留着 ACAO: *（只读探活，没有副作用）。
const HEALTH_CORS = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
  'Access-Control-Allow-Headers': 'X-Platform-Token, Content-Type',
}
const withHealthCORS = (res) => {
  const newRes = new Response(res.body, res)
  for (const [k, v] of Object.entries(HEALTH_CORS)) newRes.headers.set(k, v)
  return newRes
}

// 配对端点（/join /register /wait /report-error /unclaim）的 CORS：丢掉了 ACAO: *（relay-hardening.md §4）。
// 原来任意网页都能 `fetch('https://relay/join', {headers:{'X-Platform-Token': '<公开兼容口令>'}})` 拿接入码，
// 再 /wait 长轮询 + /h/<id>/v1/health 探活，把中继当免费公共接口用。现在只回白名单里的源，别家页面浏览器直接挡住。
// 不写死官方域名（core/tests/test_endpoint_guard.py 拦 relay/worker.js 里的官方地址）：部署时用 ALLOWED_ORIGINS 给（逗号分隔），
// 没配就只认 App 壳内页与回环调试页。原生 App / Core / 命令行不受 CORS 影响（那是浏览器策略），所以收紧不破坏客户端。
const CORS_METHODS = 'GET, POST, OPTIONS'
const CORS_HEADERS = 'X-Platform-Token, Content-Type'
const DEFAULT_ALLOWED_ORIGINS = ['app://familiar']   // 壳内页的统一入口（app://familiar/index.html）发的 Origin
const LOOPBACK_ORIGIN = /^http:\/\/(?:localhost|127\.0\.0\.1|\[::1\])(?::\d{1,5})?$/
function allowedOrigin(env, origin) {
  const o = String(origin || '').trim()
  if (!o || o === 'null') return ''   // 不透明源（沙箱 iframe / file:// / 跨源重定向链）不算自家页面
  const raw = env && env.ALLOWED_ORIGINS
  const list = (raw ? String(raw).split(',') : DEFAULT_ALLOWED_ORIGINS).map((s) => s.trim()).filter(Boolean)
  if (list.includes(o)) return o
  return LOOPBACK_ORIGIN.test(o) ? o : ''   // 本机调试页（wrangler dev / Web dev server）
}
const withCORS = (res, origin) => {
  const newRes = new Response(res.body, res)
  if (origin) {   // 不在白名单：一个 ACAO 都不回，浏览器按跨源读不到处理
    newRes.headers.set('Access-Control-Allow-Origin', origin)
    newRes.headers.set('Vary', 'Origin')
    newRes.headers.set('Access-Control-Allow-Methods', CORS_METHODS)
    newRes.headers.set('Access-Control-Allow-Headers', CORS_HEADERS)
    newRes.headers.set('Access-Control-Max-Age', '600')
  }
  return newRes
}
// 每个配对处理器都要的那份 Origin（白名单里才非空）
const originOf = (req, env) => allowedOrigin(env, req.headers.get('Origin'))

export default {
  async fetch(req, env) {
    const u = new URL(req.url)
    let m
    // /v1/health 必须带 CORS 头：Web 侧探活（web/src/lib/net.ts probeHealth）跨源直接 fetch 这条，
    // 没有 Access-Control-Allow-Origin 就只能退回 no-cors → opaque 响应 → 拿不到状态码，503 host_offline
    // 也被当成「有回应 = 可用」。只开 health；/v1/noise 是 WS 升级（101），不加也不能加（101 响应不能塞 body/重包）。
    // GET 是简单请求本来不触发预检，OPTIONS 分支留着无害：真被预检也不会打到 DO。
    if ((m = u.pathname.match(/^\/h\/([a-z2-7]{16})\/v1\/health$/))) {
      if (req.method === 'OPTIONS') return new Response(null, { headers: HEALTH_CORS })
      return withHealthCORS(await env.ROOM.get(env.ROOM.idFromName(m[1])).fetch(req))
    }
    if ((m = u.pathname.match(/^\/h\/([a-z2-7]{16})\/v1\/noise$/))) {
      return env.ROOM.get(env.ROOM.idFromName(m[1])).fetch(req)
    }
    // 历史 /h/<id>#join= 链接与手改地址的兜底页：手机相机、微信打开老二维码 / 老链接时落到这条普通 GET（# 之后不发到服务器）。
    // 正常扫码不走 HTTP：二维码和加入链接都是 <scheme>://join#<b64u>（web_link 严格排除中继），所以这里不是主链路。
    // 以前这里直接 404 not found，现在回一页双语引导（打开 Familiar 扫码，或复制 / 粘贴加入链接）。
    // 只拦「非 WS 的 GET」：WS 升级到 /h/<host_id> 跟以前一样落到最后的 404；/v1/noise、/v1/health 在上面就分走了，行为不变。
    if ((m = u.pathname.match(/^\/h\/([a-z2-7]{16})\/?$/)) && req.method === 'GET' && !isWebSocket(req)) {
      return joinLanding(m[1], env)
    }
    if ((m = u.pathname.match(/^\/host\/([a-z2-7]{16})$/))) {
      if (!(await tokenOk(env, m[1], u.searchParams.get('token') || ''))) return new Response('forbidden', { status: 403 })
      return env.ROOM.get(env.ROOM.idFromName(m[1])).fetch(req)
    }
    if (u.pathname === '/join' && req.method === 'POST') return handleJoin(req, env)
    // 测试钩子：只有 env JOIN_TEST_HOOKS=1（e2e_pairing.sh 的 wrangler dev）才开，线上不设即 404
    if (u.pathname === '/__test__/sweep' && req.method === 'POST' && env.JOIN_TEST_HOOKS === '1') {
      return env.ROOM.get(env.ROOM.idFromName('__join__')).fetch(new Request('https://relay/__join__/test-sweep', { method: 'POST' }))
    }
    if (u.pathname === '/register' && req.method === 'POST') return handleRegister(req, env)
    if (u.pathname === '/wait' && req.method === 'GET') return handleWait(req, env)
    if (u.pathname === '/report-error' && req.method === 'POST') return handleReportError(req, env)
    if (u.pathname === '/unclaim' && req.method === 'POST') return handleUnclaim(req, env)
    if (u.pathname === '/join' || u.pathname === '/register' || u.pathname === '/wait' || u.pathname === '/report-error' || u.pathname === '/unclaim') {
      // CORS 预检：白名单外直接 403、不给任何 ACAO（"别家网页"从此借不到这套端点）
      if (req.method === 'OPTIONS') {
        const o = originOf(req, env)
        if (!o) return new Response(null, { status: 403 })
        return withCORS(new Response(null, { status: 204 }), o)
      }
      return withCORS(new Response('method not allowed', { status: 405 }), originOf(req, env))
    }
    if (u.pathname === '/') return new Response('familiar relay\n')
    return new Response('not found', { status: 404 })
  },
}

// ─── /h/<host_id>：历史链接与手改地址的兜底页 ──────────────────────────────────
// 为什么要有：web_link 现在严格排除中继，二维码和加入链接都是 `<scheme>://join#<b64u>`，正常扫码不会打开 HTTP 页面；
// 只有历史 /h/<id>#join= 链接、或者用户自己手打 / 手改地址时才会到这一条。以前这里只剩裸 404 not found，用户以为链接坏了。
// 这一页不碰中继逻辑：不转发、不解析加入码、不发任何请求，只在浏览器里从 location.hash 拼出深链并把 hash 擦掉。
const isWebSocket = (req) => (req.headers.get('Upgrade') || '').toLowerCase() === 'websocket'
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]))

function joinLanding(hostId, env) {
  const scheme = String(env.JOIN_SCHEME || JOIN_SCHEME).replace(/[^A-Za-z0-9+.-]/g, '') || JOIN_SCHEME
  // SITE_URL 只认 http(s)：配错（javascript:、data:、裸主机名之类）一律当没配，宁可不出下载按钮，也不把 href 交给别的协议
  const raw = String(env.SITE_URL || '').trim().replace(/\/+$/, '')
  const site = /^https?:\/\//i.test(raw) ? raw : ''  // 没配（或配错）就不出下载按钮（见文件头）
  return new Response(joinLandingHtml(hostId, scheme, site), {
    status: 200,
    headers: {
      'Content-Type': 'text/html; charset=utf-8',
      'Cache-Control': 'no-store',            // 引导页跟着部署变，不让 CDN / 浏览器留旧版
      'Referrer-Policy': 'no-referrer',       // 地址里带 #join=<b64u>，别顺着外链漏出去
      'X-Content-Type-Options': 'nosniff',
    },
  })
}

function joinLandingHtml(hostId, scheme, site) {
  return `<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="light dark">
<meta name="robots" content="noindex,nofollow">
<title>Familiar · 加入这台设备 / Join this device</title>
<style>
:root{--fg:#16181d;--sub:#5b6270;--bg:#f6f7f9;--card:#fff;--line:#e3e6ec;--accent:#2b6cf6;--accent-fg:#fff;--warn:#fff6e5;--warn-line:#f0d3a0}
@media (prefers-color-scheme:dark){:root{--fg:#eceef3;--sub:#a2a9b8;--bg:#111318;--card:#181b22;--line:#2a2f3a;--accent:#5b8cff;--warn:#2b2418;--warn-line:#4a3b21}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;-webkit-text-size-adjust:100%}
main{max-width:560px;margin:0 auto;padding:32px 20px calc(40px + env(safe-area-inset-bottom))}
.brand{display:inline-flex;align-items:center;gap:8px;font-weight:650;letter-spacing:.02em;color:var(--sub);font-size:14px}
.dot{width:9px;height:9px;border-radius:50%;background:var(--accent)}
h1{font-size:26px;line-height:1.3;margin:18px 0 6px;letter-spacing:-.01em}
h1 small{display:block;font-size:15px;font-weight:400;color:var(--sub);margin-top:6px;letter-spacing:0}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:18px 18px 6px;margin:22px 0}
h2{font-size:15px;margin:0 0 8px}
ol{margin:0 0 14px;padding-left:20px;font-size:15px}
ol li{margin:6px 0}
.en{border-top:1px dashed var(--line);padding-top:14px}
.en h2,.en ol{color:var(--sub)}
.wx{background:var(--warn);border:1px solid var(--warn-line);border-radius:12px;padding:12px 14px;font-size:14px;margin:16px 0}
.btns{display:grid;gap:10px}
.btn{display:block;text-align:center;text-decoration:none;border-radius:12px;padding:14px 16px;font-size:16px;font-weight:600;border:1px solid var(--line);background:var(--card);color:var(--fg);cursor:pointer;width:100%;font-family:inherit}
.btn.primary{background:var(--accent);border-color:var(--accent);color:var(--accent-fg)}
.btn.off{opacity:.45;pointer-events:none}
.btn[disabled]{opacity:.45;cursor:default}
.btn.ghost{font-weight:500;color:var(--sub)}
input.link{width:100%;margin:12px 0 0;padding:12px;border-radius:10px;border:1px solid var(--line);background:var(--bg);color:var(--fg);font:13px/1.4 ui-monospace,SFMono-Regular,Menlo,monospace}
.hint{color:var(--sub);font-size:14px;margin:14px 0 0}
.dl{margin:0;text-align:center;color:var(--sub);font-size:13px}
footer{margin-top:26px;color:var(--sub);font-size:12px;text-align:center}
code{font:12px ui-monospace,SFMono-Regular,Menlo,monospace}
</style>
</head>
<body data-scheme="${esc(scheme)}" data-host="${esc(hostId)}">
<main>
  <div class="brand"><span class="dot"></span>Familiar</div>
  <h1>用 Familiar App 加入这台设备<small>Join this device with the Familiar app</small></h1>

  <div class="wx" id="wx" hidden>
    微信里打开点不动深链：点右上角「···」→「在浏览器打开」，或者回到 Familiar App，点首页的「扫码」扫电脑上的二维码。<br>
    In WeChat: tap “···” at the top right → “Open in Browser”, or go back to Familiar and tap “Scan”.
  </div>

  <div class="card">
    <h2>这是 Familiar 的设备加入链接</h2>
    <ol>
      <li>打开 Familiar App，点「扫码」，扫电脑上显示的那个二维码。</li>
      <li>或者点下面的「复制加入链接」，回到 Familiar 的入口框里粘贴进去。</li>
      <li>加入链接 24 小时内有效（1 天），只能用一次；过期了就在电脑上重新点一次「添加手机」。</li>
    </ol>
    <div class="en">
      <h2>This is a Familiar device join link</h2>
      <ol>
        <li>Open the Familiar app, tap “Scan”, and scan the QR code on your computer.</li>
        <li>Or tap “Copy join link” below and paste it into the join field in Familiar.</li>
        <li>The link works once and expires in 24 hours (1 day); if it expired, tap “Add phone” again on your computer.</li>
      </ol>
    </div>
  </div>

  <div class="btns">
    <a class="btn primary off" id="open">在 Familiar 中打开 / Open in Familiar</a>
    <button class="btn" id="copy" disabled>复制加入链接 / Copy join link</button>
    ${site
      ? `<a class="btn ghost" href="${esc(site)}/download">下载 Familiar / Download Familiar</a>`
      : `<p class="dl">还没装 Familiar？下载地址在电脑上 Familiar 的「设置 › 关于」里。<br>No Familiar yet? Get the download link from Familiar on your computer (Settings › About).</p>`}
  </div>
  <input class="link" id="link" readonly hidden aria-label="join link">
  <p class="hint" id="hint">
    这一页没带加入码，按钮用不上：请在电脑上打开 Familiar › 设备 ›「添加手机」，用 Familiar 扫那个二维码，或复制那边显示的完整加入链接。<br>
    No join code in this address: on your computer open Familiar › Devices › “Add phone”, scan that QR code, or copy the full join link from there.
  </p>

  <footer>Familiar · <code id="host">${esc(hostId)}</code></footer>
</main>
<script>
(function () {
  // 加入码只在本地读：从 location.hash 里取出 <b64u>，拼成深链，拼完立刻把 hash 从地址栏擦掉
  // （带 hash 的地址本来也不会发给服务器；擦掉是为了别留在历史记录、也别被顺手复制到别处）。页面不向服务器发任何请求、也不打点。
  var SCHEME = ${JSON.stringify(scheme)};
  var $ = function (id) { return document.getElementById(id); };
  if (/MicroMessenger|wxwork/i.test(navigator.userAgent || '')) $('wx').hidden = false;
  // 历史链接里的加入码可能带 base64 padding（=）或后面还跟着别的片段：只取合法字符，再去掉尾部的 =
  var m = /^#join=([A-Za-z0-9_-]+)/.exec(location.hash || '');
  var code = m ? m[1].replace(/=+$/, '') : '';
  var deep = code ? SCHEME + '://join#' + code : '';
  if (deep) {
    var open = $('open');
    open.href = deep;
    open.className = 'btn primary';
    $('hint').hidden = true;
    var link = $('link');
    link.value = deep;
    link.hidden = false;
    $('copy').disabled = false;
    try { history.replaceState(null, '', location.pathname + location.search); } catch (e) {}
  }
  $('copy').addEventListener('click', function () {
    var btn = $('copy'), link = $('link'), ok = false;
    try { link.hidden = false; link.select(); link.setSelectionRange(0, 999); ok = document.execCommand('copy'); } catch (e) {}
    var flash = function (good) {
      btn.textContent = good ? '已复制 / Copied' : '长按上面的链接手动复制 / Copy the link above';
      setTimeout(function () { btn.textContent = '复制加入链接 / Copy join link'; }, 2400);
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(deep).then(function () { flash(true); }, function () { flash(ok); });
    } else { flash(ok); }
  });
})();
</script>
</body>
</html>`
}

// ─── 配对：/join ──────────────────────────────────────────────────────────────
const LEGACY_JOIN_TOKEN = 'familiar-join-v1'  // 兼容口令：只在 ALLOW_DEFAULT_JOIN_TOKEN=1 时认
const sameToken = (a, b) => { // 等长逐位比较，不因不同位置提前返回
  const x = new TextEncoder().encode(String(a)), y = new TextEncoder().encode(String(b))
  let d = x.length ^ y.length
  for (let i = 0; i < Math.max(x.length, y.length); i++) d |= (x[i] ?? 0) ^ (y[i] ?? 0)
  return d === 0
}
async function handleJoin(req, env) {
  const origin = originOf(req, env)
  const accepted = [env.PLATFORM_TOKEN || '', env.ALLOW_DEFAULT_JOIN_TOKEN === '1' ? LEGACY_JOIN_TOKEN : ''].filter(Boolean)
  if (!accepted.length) return withCORS(new Response('relay not configured: set PLATFORM_TOKEN', { status: 503 }), origin)
  const got = req.headers.get('X-Platform-Token') || ''
  if (!accepted.map((w) => sameToken(got, w)).some(Boolean)) {
    return withCORS(new Response('forbidden', { status: 403 }), origin)
  }
  const id = env.ROOM.idFromName('__join__')
  const stub = env.ROOM.get(id)
  // 只在 Worker → DO 的内部请求头里带 IP：DO 侧拿不到 CF-Connecting-IP（边缘会覆盖这个头，客户端伪造不了），
  // 不带进去就只剩一个 'unknown' 桶，等于回到"全站共用一个计数器"。wrangler dev 本地没有这个头，也落到 'unknown'。
  const r = new Request('https://relay/__join__/join', {
    method: 'POST',
    headers: { 'X-Client-IP': req.headers.get('CF-Connecting-IP') || 'unknown' },
  })
  return withCORS(await stub.fetch(r), origin)
}

// ─── 配对：/register ──────────────────────────────────────────────────────────
async function handleRegister(req, env) {
  const origin = originOf(req, env)
  if (!env.RELAY_SECRET) return withCORS(new Response('relay secret not configured', { status: 500 }), origin)
  const code = new URL(req.url).searchParams.get('code') || ''
  if (!/^J-[0-9a-f]{8}$/.test(code)) return withCORS(new Response('bad code format', { status: 400 }), origin)
  let body
  try { body = await req.json() } catch { return withCORS(new Response('invalid json', { status: 400 }), origin) }
  const { host_id, pubkey, prev_token, sig_pub } = body || {}
  if (!HOST_ID.test(host_id || '')) return withCORS(new Response('bad host_id', { status: 400 }), origin)
  if (!pubkey) return withCORS(new Response('missing pubkey', { status: 400 }), origin)
  // 校验 host_id 与 pubkey 匹配（自洽性，保留：host_id = base32(sha256(pubkey)[:10])）
  if (!(await verifyHostId(host_id, pubkey))) return withCORS(new Response('host_id mismatch', { status: 400 }), origin)
  // 再校验「你真的持有签名私钥」：Ed25519 over `${code}|${host_id}|${ts}`，时钟漂移 ±300s（relay-hardening.md §2）。
  // 过渡期：REGISTER_REQUIRE_SIG 不设 → 带了 sig 就必验、没带的老 Core 放行；设成 '1' → 一律要验（老客户端会被 400）。
  if (env.REGISTER_REQUIRE_SIG === '1' || body.sig) {
    if (!(await verifyRegisterSignature({ code, host_id, pubkey, sig_pub, ts: body.ts, sig: body.sig }))) {
      return withCORS(new Response('bad signature', { status: 400 }), origin)
    }
  }
  const relay_token = await relayToken(env, host_id)
  // 已登记过的同一台机器（重装 App、换设备后再装一次）：带着原来发给它的令牌就允许换码重新登记；拿不出令牌的照旧 409
  const reclaim = typeof prev_token === 'string' && (await tokenOk(env, host_id, prev_token))
  const id = env.ROOM.idFromName('__join__')
  const stub = env.ROOM.get(id)
  const r = new Request('https://relay/__join__/register?code=' + encodeURIComponent(code), {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-Reserved-Hosts': env.RESERVED_HOSTS || '',
      'X-Relay-Origin': new URL(req.url).origin  // 回给 Core 的 relay_url 用这个（自己的域名），不写死
    },
    body: JSON.stringify({ host_id, pubkey, relay_token, reclaim }),
  })
  return withCORS(await stub.fetch(r), origin)
}

// ─── 配对：/wait ──────────────────────────────────────────────────────────────
async function handleWait(req, env) {
  const origin = originOf(req, env)
  const code = new URL(req.url).searchParams.get('code') || ''
  if (!/^J-[0-9a-f]{8}$/.test(code)) return withCORS(new Response('bad code format', { status: 400 }), origin)
  const id = env.ROOM.idFromName('__join__')
  const stub = env.ROOM.get(id)
  const r = new Request('https://relay/__join__/wait?code=' + encodeURIComponent(code))
  return withCORS(await stub.fetch(r), origin)
}

// ─── 配对：/report-error ────────────────────────────────────────────────────
// 安装脚本失败时上报中文错误原因，供 /wait 轮询返回给 App 展示。
async function handleReportError(req, env) {
  const origin = originOf(req, env)
  const code = new URL(req.url).searchParams.get('code') || ''
  if (!/^J-[0-9a-f]{8}$/.test(code)) return withCORS(new Response('bad code format', { status: 400 }), origin)
  let reason = ''
  try { reason = (await req.json()).reason || '' } catch { return withCORS(new Response('invalid json', { status: 400 }), origin) }
  const id = env.ROOM.idFromName('__join__')
  const stub = env.ROOM.get(id)
  const r = new Request('https://relay/__join__/report-error?code=' + encodeURIComponent(code) + '&reason=' + encodeURIComponent(reason.slice(0, 200)), { method: 'POST' })
  return withCORS(await stub.fetch(r), origin)
}

// ─── 解除认领：/unclaim ─────────────────────────────────────────────────────────
// 「从服务器上卸载 Familiar」（DEC-100）：Core 带着自己的 relay_token 请中继忘掉这个 host_id，之后同一身份能被新的安装重新登记。令牌不对 403。
async function handleUnclaim(req, env) {
  const origin = originOf(req, env)
  let body
  try { body = await req.json() } catch { return withCORS(new Response('invalid json', { status: 400 }), origin) }
  const { host_id, token } = body || {}
  if (!HOST_ID.test(host_id || '')) return withCORS(new Response('bad host_id', { status: 400 }), origin)
  if (!(await tokenOk(env, host_id, String(token || '')))) return withCORS(new Response('forbidden', { status: 403 }), origin)
  const stub = env.ROOM.get(env.ROOM.idFromName('__join__'))
  return withCORS(await stub.fetch(new Request('https://relay/__join__/unclaim?host_id=' + encodeURIComponent(host_id), { method: 'POST' })), origin)
}

// ─── HMAC（复用现有逻辑）──────────────────────────────────────────────────────
const HMAC = async (secret, data) => {
  const key = await crypto.subtle.importKey('raw', new TextEncoder().encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign'])
  const sig = await crypto.subtle.sign('HMAC', key, new TextEncoder().encode(data))
  return Array.from(new Uint8Array(sig)).map((b) => b.toString(16).padStart(2, '0')).join('')
}

// ─── 校验 host_id = base32(sha256(pubkey)[:10]).toLowerCase() ─────────────────
const BASE32 = 'abcdefghijklmnopqrstuvwxyz234567'
async function deriveHostId(pubkeyB64url) {
  // pubkey 是 base64url 编码的公钥字节
  const pubBytes = Uint8Array.from(atob(pubkeyB64url.replace(/-/g, '+').replace(/_/g, '/')), (c) => c.charCodeAt(0))
  const hash = await crypto.subtle.digest('SHA-256', pubBytes)
  const prefix = new Uint8Array(hash).subarray(0, 10) // 前 10 字节
  let bits = 0, val = 0, out = ''
  for (const b of prefix) {
    val = (val << 8) | b
    bits += 8
    while (bits >= 5) {
      out += BASE32[(val >> (bits - 5)) & 31]
      bits -= 5
    }
  }
  if (bits > 0) out += BASE32[(val << (5 - bits)) & 31]
  return out.toLowerCase()
}

async function verifyHostId(host_id, pubkey) {
  try {
    const derived = await deriveHostId(pubkey)
    return derived === host_id
  } catch {
    return false
  }
}

// ─── 真验签：Ed25519(sig) over `${code}|${host_id}|${ts}` ────────────────────────
// 为什么要：verifyHostId 只证明「host_id 与 pubkey 自洽」——随便取 32 字节当 pubkey 就能算出配套 host_id，
// 私钥都不用，配上 RELAY_SECRET 后谁都能铸一个码 + 自造一对数登记一台"自己的" Core 去占任意 host_id。
// 这里再要求「你手里有这把签名私钥」，并且签名绑死一次性 code（重放到别的码无效）+ ts（±300s 内才认）。
// 签名键单独一个字段 sig_pub：pubkey 仍是 Core 的 X25519 Noise 身份键（host_id 由它派生、客户端钉它做握手），
// 两把密钥用途不同不能混；sig_pub 缺省时回落 pubkey（给将来把身份键换成 Ed25519 的客户端留路）。
const b64uDecode = (s) => {
  const t = String(s).replace(/-/g, '+').replace(/_/g, '/')
  const pad = t.length % 4 === 0 ? t : t + '='.repeat(4 - (t.length % 4))
  return Uint8Array.from(atob(pad), (c) => c.charCodeAt(0))
}
const REGISTER_SKEW_S = 300   // 时钟漂移上限：±5 分钟

async function verifyRegisterSignature({ code, host_id, pubkey, sig_pub, ts, sig }) {
  if (!code || !host_id || !sig || !ts) return false
  const drift = Math.abs(Date.now() / 1000 - Number(ts))
  if (!Number.isFinite(drift) || drift > REGISTER_SKEW_S) return false   // 拒绝无限期重放
  try {
    const raw = b64uDecode(sig_pub || pubkey)
    if (raw.length !== 32) return false
    const key = await crypto.subtle.importKey('raw', raw, { name: 'Ed25519' }, false, ['verify'])
    const msg = new TextEncoder().encode(`${code}|${host_id}|${ts}`)
    return await crypto.subtle.verify('Ed25519', key, b64uDecode(sig), msg)
  } catch {
    return false
  }
}

// ─── relay_token：v2. 版本前缀 + 域分隔，可无停机轮换（relay-hardening.md §3）─────────────
// 旧格式 hex(HMAC(RELAY_SECRET, host_id)) 的三个毛病：无域分隔（同一把 secret 在别处复用即可互相推导）、
// 无版本（换算法没法灰度）、不可轮换（换 RELAY_SECRET = 所有在跑的 Core 同时 403，只能停机窗口）。
// v2 把用途写进消息（'relay-token|v2|' + host_id），并把版本放进令牌前缀，老令牌继续认（兼容）：
//   · 轮换第 1 步 `wrangler secret put RELAY_SECRET_NEXT`：NEXT 只用于验，签发仍用当前 secret；
//   · 第 2 步 var RELAY_SIGN_WITH_NEXT=1：同一版代码开始签发用 NEXT 签的 v2 令牌（新旧两把同时能验）；
//   · 第 3 步观察一周；第 4 步把 NEXT 的值写到 RELAY_SECRET、删掉 NEXT（老 Hex 令牌这时自然失效，Core 会重新登记）。
const TOKEN_V2_PREFIX = 'v2.'
const TOKEN_HEX = /^[0-9a-f]{64}$/
const TOKEN_DOMAIN_V2 = 'relay-token|v2|'
async function relayToken(env, hostId) {
  const secret = env.RELAY_SIGN_WITH_NEXT === '1' && env.RELAY_SECRET_NEXT ? env.RELAY_SECRET_NEXT : env.RELAY_SECRET
  return TOKEN_V2_PREFIX + await HMAC(secret, TOKEN_DOMAIN_V2 + hostId)
}
async function tokenOk(env, hostId, token) {
  if (!env.RELAY_SECRET || !HOST_ID.test(hostId)) return false
  const t = String(token || '')
  const isV2 = t.startsWith(TOKEN_V2_PREFIX)
  const hexPart = isV2 ? t.slice(TOKEN_V2_PREFIX.length) : t
  if (!TOKEN_HEX.test(hexPart)) return false
  // 校验候选：v2 认当前 secret 与轮换期的下一把；旧格式只跟当前 secret 比（老令牌不因 NEXT 的存在而变宽）
  const secrets = isV2 ? [env.RELAY_SECRET, env.RELAY_SECRET_NEXT].filter(Boolean) : [env.RELAY_SECRET]
  const msg = new TextEncoder().encode(isV2 ? TOKEN_DOMAIN_V2 + hostId : hostId)
  const sig = new Uint8Array(hexPart.match(/../g).map((h) => parseInt(h, 16)))
  for (const s of secrets) {
    const k = await crypto.subtle.importKey('raw', new TextEncoder().encode(s), { name: 'HMAC', hash: 'SHA-256' }, false, ['verify'])
    if (await crypto.subtle.verify('HMAC', k, sig, msg)) return true
  }
  return false
}
// 连接槽位的令牌指纹：只用来判「这一间房现在连着的 Core 是不是同一把令牌」，不落明文令牌
const tokenDigest = async (token) => hex(new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(String(token)))))

const hex = (b) => [...b].map((x) => x.toString(16).padStart(2, '0')).join('')
function frame(type, cid, payload) {
  const p = payload ? new Uint8Array(payload) : new Uint8Array(0)
  const out = new Uint8Array(17 + p.length)
  out[0] = type; out.set(cid, 1); out.set(p, 17)
  return out
}

// ─── Durable Object ──────────────────────────────────────────────────────────
export class Room {
  constructor(state, env) {
    this.state = state
    this.env = env || {}   // /host 的纵深防御验签要用 RELAY_SECRET / RELAY_SECRET_NEXT（Worker 已经验过一次）
    this.ttl = parseInt(env?.JOIN_TTL ?? String(JOIN_TTL), 10) || JOIN_TTL // 非数字时回落默认值
    this.sweep = Number(env && env.JOIN_SWEEP_SEC) || JOIN_SWEEP
    // /join 限速（env 可覆盖，只有测试 / e2e 用）：单 IP 桶 + 整站兜底
    this.joinLimit = Number(env && env.JOIN_MAX_PER_MIN) || JOIN_MAX_PER_MIN
    this.joinGlobal = Number(env && env.JOIN_GLOBAL_PER_MIN) || JOIN_GLOBAL_PER_MIN
    this.recent = new Map() // ip → [时间戳]；DO 休眠后清空，只防短时间刷连接
    this.joinMinute = { ts: 0, byIp: new Map(), total: 0 } // /join 防刷（DO __join__ 内用）：同一分钟、按 IP、加总
    this.reservedInit = false // 预置 host_id 是否已初始化
    // Core 的应用层保活：发文本 "ping"，运行时直接回 "pong"，不唤醒 DO、不计请求（WS 协议层 ping 在 DO 休眠时不保证有回应）
    state.setWebSocketAutoResponse(new WebSocketRequestResponsePair('ping', 'pong'))
  }

  // 预置已有 host_id 到认领表（只在 __join__ DO 内调用）
  async _ensureReservedHosts(reservedHostsStr) {
    if (this.reservedInit) return
    this.reservedInit = true
    const reserved = reservedHostsStr.split(',').map((s) => s.trim()).filter(Boolean)
    for (const host_id of reserved) {
      if (!HOST_ID.test(host_id)) continue
      const exists = await this.state.storage.get('host:' + host_id)
      if (!exists) {
        await this.state.storage.put('host:' + host_id, JSON.stringify({ claimed_at: 0, reserved: true }))
      }
    }
  }

  host() { return this.state.getWebSockets('host')[0] }
  clients() { return this.state.getWebSockets('client') }
  bulks() { return this.state.getWebSockets('bulk') }  // 传输连接（kind=bulk）；聊天连接数 = clients() 减去它们

  async fetch(req) {
    const u = new URL(req.url)

    // ── 配对 DO 路由（host_id = __join__）──────────────────────────────────
    if (u.pathname === '/__join__/join') return this._joinCreate(req)
    if (u.pathname === '/__join__/register') {
      const reservedHosts = req.headers.get('X-Reserved-Hosts') || ''
      await this._ensureReservedHosts(reservedHosts)
      return this._joinRegister(req, u)
    }
    if (u.pathname === '/__join__/wait') return this._joinWait(u)
    if (u.pathname === '/__join__/report-error') return this._joinReportError(u)
    if (u.pathname === '/__join__/unclaim') {
      await this.state.storage.delete('host:' + (u.searchParams.get('host_id') || ''))
      return Response.json({ ok: true })
    }
    if (u.pathname === '/__join__/test-sweep') { // 测试用：手动跑一次 alarm，回报清理前后的记录数和下一次 alarm
      const before = (await this.state.storage.list({ prefix: 'join:' })).size
      const alarmBefore = await this.state.storage.getAlarm()
      await this.alarm()
      const after = (await this.state.storage.list({ prefix: 'join:' })).size
      return Response.json({ before, after, alarm_was_set: alarmBefore !== null, next_alarm: await this.state.storage.getAlarm() })
    }

    // ── 普通 Room 路由 ─────────────────────────────────────────────────────
    if (u.pathname.endsWith('/v1/health')) {
      return this.host() ? Response.json({ ok: true, relay: true }) : Response.json({ ok: false, error: { code: 'host_offline' } }, { status: 503 })
    }
    if (req.headers.get('Upgrade') !== 'websocket') return new Response('expected websocket', { status: 426 })
    if (u.pathname.startsWith('/host/')) {
      // ── /host：单房槽位 + 防顶号（D7）────────────────────────────────────
      // Worker 已经验过一次 relay_token 才把请求转进来；这里再自己验一遍（纵深防御：DO 也可能被别的 Worker / 测试直挂）。
      // 顶号：这一间房已经有另一把有效令牌的 Core 连着时不让新的把它踹下来——换 secret 轮换期两把令牌同时有效，
      // 老令牌的持有者能靠「新连接踢掉旧连接」抢房；现在同令牌才允许替换（正常断线重连），不同令牌要等槽位空出来。
      const mh = /^\/host\/([a-z2-7]{16})$/.exec(u.pathname)
      if (!mh) return new Response('not found', { status: 404 })
      const tok = u.searchParams.get('token') || ''
      if (!(await tokenOk(this.env, mh[1], tok))) return new Response('forbidden', { status: 403 })
      if (this.host()) {
        const want = await tokenDigest(tok), had = await this.state.storage.get('hosttok')
        if (had && had !== want) return new Response('host slot taken', { status: 409 })
      }
      const pair = Object.values(new WebSocketPair())
      for (const old of this.state.getWebSockets('host')) { try { old.close(1012, 'replaced') } catch {} }
      for (const c of this.clients()) { try { c.close(1012, 'host reconnected') } catch {} } // 旧连接上的 Noise 会话已失效
      await this.state.storage.put('hosttok', await tokenDigest(tok))  // 休眠后内存没了，靠它记住"这一间房上次是哪把令牌"
      this.state.acceptWebSocket(pair[1], ['host'])
      return new Response(null, { status: 101, webSocket: pair[0] })
    }
    const [a, b] = Object.values(new WebSocketPair())
    const ip = req.headers.get('CF-Connecting-IP') || ''
    const bulk = u.searchParams.get('kind') === 'bulk'  // 只用来分开计数
    const now = Date.now(), rkey = bulk ? ip + '|bulk' : ip, list = (this.recent.get(rkey) || []).filter((t) => now - t < 60_000)
    if (!this.host()) return new Response('host offline', { status: 503 })
    const nBulk = this.bulks().length
    if (list.length >= NEW_PER_MIN_PER_IP || (bulk ? nBulk >= MAX_BULK : this.clients().length - nBulk >= MAX_CLIENTS)) return new Response('too many', { status: 429 })
    list.push(now); this.recent.set(rkey, list)
    const cid = crypto.getRandomValues(new Uint8Array(16))
    this.state.acceptWebSocket(b, bulk ? ['client', 'bulk', 'c:' + hex(cid)] : ['client', 'c:' + hex(cid)])
    b.serializeAttachment({ cid: hex(cid) })
    this.host().send(frame(OPEN, cid, new TextEncoder().encode(JSON.stringify(bulk ? { ip, kind: 'bulk' } : { ip }))))
    return new Response(null, { status: 101, webSocket: a })
  }

  // ── /join 码生成（按 IP 分桶；整站只做很宽的兜底）───────────────────────────
  async _joinCreate(req) {
    const now = Date.now()
    const minTs = Math.floor(now / 60_000)
    const ip = (req && req.headers.get('X-Client-IP')) || 'unknown'   // Worker 递进来的 CF-Connecting-IP
    if (!this.joinMinute || this.joinMinute.ts !== minTs) {
      this.joinMinute = { ts: minTs, byIp: new Map(), total: 0 }
    }
    const cur = this.joinMinute.byIp.get(ip) || 0
    if (cur >= this.joinLimit || this.joinMinute.total >= this.joinGlobal) {
      // Retry-After：离这一分钟结束还有几秒（Relay 的 429 以前一个头都不给，客户端只能瞎猜）
      return new Response('rate limit', {
        status: 429,
        headers: {
          'Retry-After': String(60 - (Math.floor(now / 1000) % 60)),
          'X-RateLimit-Limit': String(this.joinLimit),
          'X-RateLimit-Remaining': '0',
        },
      })
    }
    this.joinMinute.byIp.set(ip, cur + 1)
    this.joinMinute.total++
    // 桶不会无限长：整站每分钟最多 joinGlobal 次，byIp.size ≤ joinGlobal（200）；跨分钟整个 Map 换新，也不落 storage。
    const raw = crypto.getRandomValues(new Uint8Array(4))
    const code = 'J-' + Array.from(raw).map((b) => b.toString(16).padStart(2, '0')).join('')
    // ip 只写不用（排查用）；relay_token 从一开始就不进码记录：令牌只从 /register 直接回给 Core，别在 DO 存储里多留一份
    await this.state.storage.put('join:' + code, JSON.stringify({ created: now, host_id: null, ip }))
    if ((await this.state.storage.getAlarm()) === null) await this.state.storage.setAlarm(now + this.sweep * 1000)
    return Response.json({ code, expires_in: this.ttl })
  }

  // ── 定时清理：删过期或超过 24 小时的 join:* / used:* 记录；还有剩余记录才排下一次 ──
  async alarm() {
    const now = Date.now(), dead = [], all = await this.state.storage.list({ prefix: 'join:' })
    for (const [k, v] of all) {
      let created = 0
      try { created = JSON.parse(v).created || 0 } catch {}
      if (now - created > this.ttl * 1000 || now - created > JOIN_MAX_AGE * 1000) dead.push(k)
    }
    // used:<code> 是「这个码已经被 /wait 交出去过」的墓碑（一次性码消费后 join: 记录就被删了），留着只为把
    // 「刚被用掉」和「根本没这个码」分开；过期时间同 ttl，过期就一起清掉，不留长期可枚举的历史。
    const used = await this.state.storage.list({ prefix: 'used:' })
    for (const [k, v] of used) {
      let at = 0
      try { at = JSON.parse(v).at || 0 } catch {}
      if (now - at > this.ttl * 1000) dead.push(k)
    }
    for (let i = 0; i < dead.length; i += 128) await this.state.storage.delete(dead.slice(i, i + 128)) // delete 一次最多 128 个 key
    if (all.size + used.size > dead.length) await this.state.storage.setAlarm(now + this.sweep * 1000)
    else await this.state.storage.deleteAlarm()
  }

  // ── /register 持码注册 ────────────────────────────────────────────────────
  async _joinRegister(req, u) {
    const code = u.searchParams.get('code') || ''
    let body
    try { body = await req.json() } catch { return new Response('invalid json', { status: 400 }) }
    const { host_id, pubkey, relay_token, reclaim } = body || {}
    const rec = await this.state.storage.get('join:' + code)
    if (!rec) return new Response('code not found', { status: 404 })
    const entry = JSON.parse(rec)
    if (Date.now() - entry.created > this.ttl * 1000) {
      await this.state.storage.delete('join:' + code)
      return new Response('code expired', { status: 410 })
    }
    if (entry.host_id) return new Response('code already used', { status: 409 })
    // 检查 host_id 是否已被认领
    const claimed = await this.state.storage.get('host:' + host_id)
    if (claimed && reclaim !== true) return new Response('host_id already claimed', { status: 409 })
    // 认领 host_id
    await this.state.storage.put('host:' + host_id, JSON.stringify({ claimed_at: Date.now(), code }))
    entry.host_id = host_id
    entry.pubkey = pubkey || null
    entry.registered_at = Date.now()
    // 不把 relay_token 写进码记录（/wait 只回 host_id + core_pub，用不到它）：不然一个令牌会在 DO 存储里留两份，
    // 谁翻到 join: 记录就等于拿到能连 /host 的凭证。
    await this.state.storage.put('join:' + code, JSON.stringify(entry))
    return Response.json({ relay_token, relay_url: req.headers.get('X-Relay-Origin') || '' })
  }

  // ── /wait 长轮询（一次性码：ready 交出去就消费掉）────────────────────────────
  async _joinWait(u) {
    const code = u.searchParams.get('code') || ''
    if (!/^J-[0-9a-f]{8}$/.test(code)) return new Response('bad code format', { status: 400 })  // 严格：不拿任意串去翻存储
    const deadline = Date.now() + 25_000
    while (Date.now() < deadline) {
      const rec = await this.state.storage.get('join:' + code)
      if (!rec) {
        // 消费过：码记录已经删了，靠 used: 墓碑区分「刚被用掉」和「根本没这个码」（过期删除走的是 410 expired）
        return (await this.state.storage.get('used:' + code))
          ? Response.json({ status: 'consumed' }, { status: 410 })
          : Response.json({ status: 'not_found' }, { status: 404 })
      }
      const entry = JSON.parse(rec)
      if (Date.now() - entry.created > this.ttl * 1000) {
        await this.state.storage.delete('join:' + code)
        return Response.json({ status: 'expired' }, { status: 410 })
      }
      if (entry.host_id) {
        // 一次性：先删码记录（连 pubkey 一起带走），再留一个只有 host_id 的墓碑；第二次 /wait 拿不到 ready（410 consumed）。
        // App 侧拿到 ready 就返回、不再轮询，所以单次语义不会打断正常配对。
        await this.state.storage.delete('join:' + code)
        await this.state.storage.put('used:' + code, JSON.stringify({ at: Date.now(), host_id: entry.host_id }))
        if ((await this.state.storage.getAlarm()) === null) await this.state.storage.setAlarm(Date.now() + this.sweep * 1000)
        return Response.json({ status: 'ready', host_id: entry.host_id, core_pub: entry.pubkey || null })
      }
      // 安装脚本失败上报了错误
      if (entry.error_reason) return Response.json({ status: 'error', reason: entry.error_reason })
      // 等 2 秒再检查
      await new Promise((r) => setTimeout(r, 2000))
    }
    return Response.json({ status: 'pending' })
  }

  // 安装脚本失败时上报错误原因，写回 join 记录
  async _joinReportError(u) {
    const code = u.searchParams.get('code') || ''
    const reason = u.searchParams.get('reason') || ''
    if (!/^J-[0-9a-f]{8}$/.test(code)) return new Response('bad code format', { status: 400 })
    const rec = await this.state.storage.get('join:' + code)
    if (!rec) return Response.json({ ok: false, error: 'code not found' }, { status: 404 })
    const entry = JSON.parse(rec)
    // 已注册成功的码不再覆盖
    if (entry.host_id) return Response.json({ ok: false, error: 'code already used' }, { status: 409 })
    entry.error_reason = reason
    await this.state.storage.put('join:' + code, JSON.stringify(entry))
    return Response.json({ ok: true })
  }

  async webSocketMessage(ws, msg) {
    if (typeof msg === 'string') { // 明文不转发：客户端发文本直接断；Core 发文本只当保活
      if (!this.state.getTags(ws).includes('host')) { ws.close(1003, 'binary only'); return }
      // Core 每 10 s 发一次文本 "ping"，25 s（新版 45 s）收不到任何帧就判死重连。
      // 构造函数里的 setWebSocketAutoResponse('ping','pong') 只在 DO 休眠时生效；DO 醒着时消息
      // 会走到这里，早先这里直接 return 不回帧，于是宿主连接每隔一个判死周期就被砍一次
      // （11-26 实测：45 s 超时仍在发生；中继返回 503 host_offline，手机连不上）。
      // 醒着时补回 pong，两种状态行为一致。
      if (msg === 'ping') { try { ws.send('pong') } catch {} }
      return
    }
    const buf = new Uint8Array(msg)
    if (this.state.getTags(ws).includes('host')) {
      if (buf.length < 17) return
      const cid = hex(buf.subarray(1, 17)), c = this.state.getWebSockets('c:' + cid)[0]
      if (!c) { if (buf[0] !== CLOSE) ws.send(frame(CLOSE, buf.subarray(1, 17), new Uint8Array([0x03, 0xe8]))); return }
      if (buf[0] === DATA) c.send(buf.subarray(17))
      else if (buf[0] === CLOSE) { const code = buf.length >= 19 ? (buf[17] << 8) | buf[18] : 1000; try { c.close(okCode(code), '') } catch {} }
      return
    }
    if (buf.length > MAX_MSG) { ws.close(1009, 'too big'); return }
    const h = this.host(), { cid } = ws.deserializeAttachment() || {}
    if (!h || !cid) { ws.close(1012, 'host offline'); return }
    h.send(frame(DATA, hexBytes(cid), buf))
  }

  async webSocketClose(ws, code) { this.gone(ws, code) }
  async webSocketError(ws) { this.gone(ws, 1011) }

  gone(ws, code) {
    if (this.state.getTags(ws).includes('host')) {
      for (const c of this.clients()) { try { c.close(1012, 'host offline') } catch {} }
      return
    }
    const { cid } = ws.deserializeAttachment() || {}
    const h = this.host()
    if (h && cid) h.send(frame(CLOSE, hexBytes(cid), new Uint8Array([(code >> 8) & 0xff, code & 0xff])))
  }
}

const hexBytes = (s) => new Uint8Array(s.match(/../g).map((h) => parseInt(h, 16)))
// close() 只接受 1000 或 3000–4999
const okCode = (c) => (c === 1000 || (c >= 3000 && c <= 4999) ? c : 1000)
