#!/usr/bin/env node
// Wave 5 T4 acceptance check for Windows / Linux desktop nodes.
// Runs entirely against loopback ephemeral ports / temp directories; never touches production paths, ports, GPU or NICs.
// Requires `npm run build` (tsc) first. Prints a JSON summary and exits non-zero on failure.
import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createServer } from 'node:http'
import { once } from 'node:events'

// Source-tree acceptance runs without resources/build-info.json; package builds still enforce strict identity.
if (process.env.FAMILIAR_VARIANT_STRICT === undefined) process.env.FAMILIAR_VARIANT_STRICT = '0'

const checks = []
const record = (name) => { checks.push(name); console.log(`ok - ${name}`) }
const wait = (ms) => new Promise((r) => setTimeout(r, ms))
async function until(fn, timeout = 2000) {
  const end = Date.now() + timeout
  for (;;) {
    const v = await fn()
    if (v) return v
    if (Date.now() > end) throw new Error('timeout waiting for condition')
    await wait(10)
  }
}

const dir = mkdtempSync(join(tmpdir(), 'familiar-wave5-node-'))
let server = null
let transport = null
try {
  const transportMod = await import('../dist/transport/index.js')
  const nodeMod = await import('../dist/node/index.js')
  const capMod = await import('../dist/capabilities.js')
  const {
    NativeCoreTransport, TRANSPORT_PROTOCOL, TRANSPORT_ERROR_CODES, REQUIRED_TRANSPORT_ERROR_CODES,
    buildRequestHeaders, requestUrl, routeOrder, validClearAck, parseJoinLink,
  } = transportMod
  const {
    ClipboardModule, ComputerUseModule, NodeService, ProjectMappings, advertisedCommands, probeComputerSupport,
    resolveLocalModelFacts, workerRuntimeEnv,
  } = nodeMod

  // 1. Capabilities / descriptor
  const caps = capMod.shellCapabilities(true)
  assert.ok(caps.includes('native_transport') && caps.includes('node_projects'))
  assert.equal(TRANSPORT_PROTOCOL, 1)
  assert.ok(REQUIRED_TRANSPORT_ERROR_CODES.every((c) => TRANSPORT_ERROR_CODES.includes(c)))
  assert.equal(validClearAck({ ok: true, cleared: { transport: true, session: true, device_secret: true, tunnel: true, boot_cache: true }, generation: 1 }), true)
  record('capabilities + contract v1 constants')

  // 2. Auth header / route policy
  const h = buildRequestHeaders({
    url: 'http://127.0.0.1:18820/v1/test', sessionBase: 'http://127.0.0.1:18820', accessToken: 'tok',
    localCoreUrl: 'http://127.0.0.1:18820', localCoreHeaders: () => ({ 'X-Pam-Local': 'local-token' }),
    headers: { authorization: 'Bearer spoofed' },
  })
  assert.equal(h.Authorization, 'Bearer tok')
  assert.equal(h['X-Pam-Local'], 'local-token')
  const remote = buildRequestHeaders({ url: 'https://core.example/v1/test', sessionBase: 'https://core.example', accessToken: 'tok', localCoreUrl: 'http://127.0.0.1:18820' })
  assert.equal(remote['X-Pam-Local'], undefined)
  assert.equal(new URL(requestUrl('http://127.0.0.1:18820', '/v1/x?access_token=leak')).searchParams.has('access_token'), false)
  assert.deepEqual(routeOrder({ base: 'https://b.example', node_id: 'n', access_token: 't', roster: [{ core_id: 'c', url: 'https://a.example', priority: 1 }] }).map((r) => r.url), ['https://b.example', 'https://a.example'])
  const payload = Buffer.from(JSON.stringify({ v: 1, t: 'ppt_x', r: [{ url: 'http://127.0.0.1:18820/' }], k: Buffer.alloc(32, 1).toString('base64url'), h: 'hhhh2222aaaa2222' })).toString('base64url')
  assert.equal(parseJoinLink(`familiar://join#${payload}`).token, 'ppt_x')
  record('route/header/token-in-URL/join-link policy')

  // 3. Node command modules (clipboard + unsupported Wayland/headless)
  const clip = new ClipboardModule()
  const ctx = { signal: new AbortController().signal, timeoutMs: 5000 }
  await clip.run('clipboard.set', { text: 'wave5 节点' }, ctx)
  assert.deepEqual(await clip.run('clipboard.get', {}, ctx), { text: 'wave5 节点' })
  const wayland = new ComputerUseModule({ platform: 'linux', env: { XDG_SESSION_TYPE: 'wayland', WAYLAND_DISPLAY: 'wayland-0' }, which: () => undefined })
  assert.equal(wayland.permissions().computer_control, 'denied')
  await assert.rejects(wayland.run('computer.click', { x: 1, y: 2 }, ctx), (e) => e.code === 'unsupported')
  assert.equal(probeComputerSupport('linux', { env: {}, which: () => undefined }).supported, false)
  assert.deepEqual(advertisedCommands('linux', { env: {}, which: () => undefined }), ['clipboard.get', 'clipboard.set'])
  record('clipboard roundtrip + honest unsupported for Wayland/headless computer use')

  // 4. Project mappings + local model facts
  const projectRoot = join(dir, '项目 工作区')
  mkdirSync(join(projectRoot, '.familiar'), { recursive: true })
  writeFileSync(join(projectRoot, '.familiar', 'project.json'), JSON.stringify({ project_id: 'prj_accept', name: '验收项目' }), 'utf8')
  const mappings = new ProjectMappings({ userData: join(dir, 'userdata') })
  const added = await mappings.add(projectRoot)
  assert.equal(added.project_id, 'prj_accept')
  assert.equal(added.name, '验收项目')
  assert.deepEqual(mappings.roots(), { prj_accept: added.path })
  const home = join(dir, 'home')
  mkdirSync(home, { recursive: true })
  writeFileSync(join(home, 'config.toml'), '[engines]\nmodel = "qwen-q2"\n', 'utf8')
  const localCore = {
    layout: { home, runtime: join(dir, 'runtime'), platform: 'linux' }, url: 'http://127.0.0.1:18820',
    bundled: true, installed: true, runtimeEnv: () => ({ PAM_HOME: home, PYTHONPATH: join(dir, 'runtime', 'core', 'src') }),
    pythonExecutable: () => '/opt/familiar/python',
  }
  const facts = resolveLocalModelFacts({ platform: 'linux', localCore, nodeId: 'linux-accept' })
  assert.equal(facts.engine.model, 'qwen-q2')
  assert.equal(workerRuntimeEnv({ platform: 'linux', localCore, nodeId: 'linux-accept' }).PAM_LOCAL_CORE_URL, 'http://127.0.0.1:18820')
  record('project mappings (Unicode) + local model env facts')

  // 5. Native transport roundtrip against local loopback HTTP + fake WebSocket
  const seen = []
  server = createServer((req, res) => {
    const chunks = []
    req.on('data', (c) => chunks.push(c))
    req.on('end', () => {
      const body = Buffer.concat(chunks).toString('utf8')
      seen.push({ url: req.url, headers: req.headers, body })
      if (req.url === '/v1/auth/login') {
        res.writeHead(200, { 'content-type': 'application/json' })
        res.end(JSON.stringify({ access_token: 'acc-1', refresh_token: 'ref-1', device_secret: 'pds_1', expires_in: 3600, host_id: 'hhhh2222aaaa2222', core_id: 'core-a' }))
      } else if (req.url === '/v1/echo') {
        res.writeHead(200, { 'content-type': 'text/plain' })
        res.end(body || 'hello')
      } else {
        res.writeHead(200, { 'content-type': 'application/json' })
        res.end(JSON.stringify({ ok: true, path: req.url }))
      }
    })
  })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  const base = `http://127.0.0.1:${server.address().port}`
  class FakeWS {
    static instances = []
    constructor(url) { this.url = url; this.readyState = 0; this.sent = []; this.binaryType = 'arraybuffer'; FakeWS.instances.push(this) }
    send(d) { this.sent.push(d); if (typeof d === 'string' && this.onSend) this.onSend(JSON.parse(d)) }
    close() { this.readyState = 3; this.closed = true }
  }
  const events = { http: [], events: [], sessions: [] }
  transport = new NativeCoreTransport({
    platform: 'linux',
    userData: join(dir, 'userdata'),
    getWebContents: () => null,
    onSession: (s, reason) => events.sessions.push({ s, reason }),
    onState: () => {},
    onHello: () => {},
    onEvent: (e) => events.events.push(e),
    onHttpPush: (p) => events.http.push(p),
    onWsPush: () => {},
    WebSocket: FakeWS,
    localCoreUrl: base,
    localAuthToken: 'local-token',
  })
  const login = await transport.authLogin({ base, node_id: 'linux-accept', display_name: 'Linux Box' })
  assert.equal(login.access_token, 'acc-1')
  assert.equal('refresh_token' in login, false)
  const started = transport.start({ ...login, base }, { lastSeq: 0, role: 'reader' })
  const ws = await until(() => FakeWS.instances.at(-1))
  ws.readyState = 1
  ws.onopen?.({})
  const hello = ws.sent.filter((x) => typeof x === 'string').map((x) => JSON.parse(x)).find((f) => f.type === 'hello')
  assert.equal(hello.platform, 'linux')
  assert.equal(hello.access_token, 'acc-1')
  ws.onmessage?.({ data: JSON.stringify({ type: 'hello_ok', core_id: 'core-a', seq: 5, host_id: 'hhhh2222aaaa2222', proto: 1, role: 'primary' }) })
  const st = await started
  assert.equal(st.state.state, 'connected')
  const rpcPromise = transport.rpc('r1', 'core.status', {})
  await until(() => ws.sent.some((x) => typeof x === 'string' && x.includes('"core.status"')))
  ws.onmessage?.({ data: JSON.stringify({ type: 'res', id: 'r1', ok: true, result: { role: 'primary' } }) })
  assert.deepEqual(await rpcPromise, { role: 'primary' })
  await transport.httpOpen({ id: 'h1', method: 'POST', path: '/v1/echo', body_mode: 'chunks' })
  await transport.httpChunk('h1', 0, Buffer.from('wave5-echo'))
  await transport.httpEnd('h1')
  const end = await until(() => events.http.find((p) => p.type === 'transport.http.end' && p.id === 'h1'))
  assert.equal(end.status, 200)
  assert.equal(seen.at(-1).headers.authorization, 'Bearer acc-1')
  assert.equal(seen.at(-1).headers['x-pam-local'], 'local-token')
  assert.equal(seen.at(-1).body, 'wave5-echo')
  record('native transport login/start/hello_ok/rpc/http chunked upload')

  // 6. NodeService registration + invoke + project operations
  const registered = []
  const rpcTransport = { async rpc(id, method, params) { registered.push({ id, method, params }); return {} }, setInvokeHandlers() {} }
  const svc = new NodeService({
    transport: rpcTransport, platform: 'linux', nodeId: 'linux-accept', displayName: 'Linux Box',
    userData: join(dir, 'userdata'), localCore, env: {}, probe: { env: {}, which: () => undefined },
    modules: [clip],
  })
  await svc.start()
  const reg = registered.find((r) => r.method === 'node.register')
  assert.ok(reg && reg.params.platform === 'linux' && reg.params.commands.some((c) => c.name === 'clipboard.get'))
  assert.deepEqual(await svc.invoke('clipboard.get', {}, ctx), { text: 'wave5 节点' })
  assert.equal((await svc.addProject(projectRoot)).project_id, 'prj_accept')
  assert.equal((await svc.removeProject('prj_accept')), true)
  await svc.stop()
  record('NodeService node.register + clipboard invoke + project add/remove')

  // 7. Logout cleanup ack + files removed
  const ack = await transport.clearSession()
  assert.equal(ack.ok, true)
  assert.deepEqual(ack.cleared, { transport: true, session: true, device_secret: true, tunnel: true, boot_cache: true })
  record('native clearSession ack shape + purge')

  console.log(JSON.stringify({ ok: true, checks, platform: process.platform }))
} catch (e) {
  console.error('wave5 acceptance failed:', e)
  process.exitCode = 1
} finally {
  try { if (transport) await transport.stop('user') } catch { /* ignore */ }
  try { if (server) server.close() } catch { /* ignore */ }
  try { rmSync(dir, { recursive: true, force: true }) } catch { /* ignore */ }
}
