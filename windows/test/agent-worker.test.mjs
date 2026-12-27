// Agent Worker + project mappings + local model facts tests.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { EventEmitter } from 'node:events'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { AgentWorkerProcess, NodeService, ProjectMappings, resolveLocalModelFacts, workerRuntimeEnv } from '../dist/node/index.js'

const wait = (ms) => new Promise((r) => setTimeout(r, ms))
async function until(fn, timeout = 1000) {
  const end = Date.now() + timeout
  for (;;) {
    const v = fn()
    if (v) return v
    if (Date.now() > end) throw new Error('timeout')
    await wait(2)
  }
}

function makeProject(root, id, name = '测试项目') {
  mkdirSync(join(root, '.familiar'), { recursive: true })
  writeFileSync(join(root, '.familiar', 'project.json'), JSON.stringify({ project_id: id, name }), 'utf8')
  return root
}

class FakeChild extends EventEmitter {
  constructor(cmd, args, opts) {
    super()
    this.cmd = cmd
    this.args = args
    this.opts = opts
    this.pid = 4242
    this.exitCode = null
    this.stdout = new EventEmitter()
    this.stderr = new EventEmitter()
    this.stdinWrites = []
    this.killed = false
    const self = this
    this.stdin = {
      destroyed: false,
      write(data) {
        const text = String(data)
        self.stdinWrites.push(text)
        if (text.includes('"type":"stop"')) {
          setImmediate(() => { self.exitCode = 0; self.emit('exit', 0, null) })
        }
        return true
      },
      end() { this.destroyed = true },
    }
  }
  kill() { this.killed = true; this.exitCode = 9; this.emit('exit', 9, null) }
  line(obj) { this.stdout.emit('data', Buffer.from(JSON.stringify(obj) + '\n')) }
}

class SlowChild extends FakeChild {
  constructor(cmd, args, opts) {
    super(cmd, args, opts)
    this.killDelayed = true
    this.stdin = {
      destroyed: false,
      write: (data) => { this.stdinWrites.push(String(data)); return true },
      end: () => { this.stdin.destroyed = true },
    }
  }
  kill() {
    this.killed = true
    setTimeout(() => { this.exitCode = 9; this.emit('exit', 9, null) }, 20)
  }
}

test('ProjectMappings persists per-userData mappings, validates .familiar/project.json and supports Unicode paths', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-mappings-'))
  try {
    const userData = join(dir, 'userdata')
    const root = makeProject(join(dir, '项目 空间'), 'prj_unicode', '中文项目')
    const mappings = new ProjectMappings({ userData })
    assert.deepEqual(mappings.list(), [])
    const added = await mappings.add(root)
    assert.equal(added.project_id, 'prj_unicode')
    assert.equal(added.name, '中文项目')
    assert.equal(added.path, root)
    assert.deepEqual(mappings.roots(), { prj_unicode: added.path })
    assert.equal(mappings.verify('prj_unicode', root), true)
    assert.equal(mappings.verify('prj_other', root), false)
    // persisted across reload
    const reloaded = new ProjectMappings({ userData })
    assert.equal(reloaded.list().length, 1)
    assert.equal(reloaded.list()[0].project_id, 'prj_unicode')
    // duplicate add is idempotent
    assert.equal((await mappings.add(root)).project_id, 'prj_unicode')
    assert.equal(mappings.list().length, 1)
    // invalid directory / missing or malformed metadata rejected
    const empty = join(dir, 'empty')
    mkdirSync(empty)
    await assert.rejects(mappings.add(empty), /invalid_project/)
    const bad = join(dir, 'bad')
    makeProject(bad, 'not_a_project_id')
    await assert.rejects(mappings.add(bad), /invalid_project/)
    await assert.rejects(mappings.add('relative/path'), /invalid_project/)
    // chooseDirectory callback when path omitted; null means cancelled
    const chosen = await new ProjectMappings({ userData, chooseDirectory: () => root }).add()
    assert.equal(chosen.project_id, 'prj_unicode')
    assert.equal(await new ProjectMappings({ userData, chooseDirectory: () => null }).add(), null)
    assert.equal(mappings.remove('prj_unicode'), true)
    assert.equal(mappings.remove('prj_unicode'), false)
    assert.deepEqual(new ProjectMappings({ userData }).list(), [])
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test('AgentWorkerProcess emits start frame, proxies stdio rpc to transport.rpc and maps structured errors', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-worker-'))
  try {
    const spawns = []
    const rpcCalls = []
    const transport = {
      async rpc(id, method, params, timeoutMs) {
        rpcCalls.push({ id, method, params, timeoutMs })
        if (method === 'agent_worker.claim') throw Object.assign(new Error('busy'), { code: 'too_many' })
        return { ok: true, method, params }
      },
    }
    const worker = new AgentWorkerProcess({
      transport,
      workerId: 'linux-node',
      workspace: dir,
      projectRoots: { prj_a: join(dir, 'proj') },
      dshCommand: ['dsh', '--profile'],
      maxConcurrency: 2,
      python: '/usr/bin/python3',
      env: { PAM_HOME: join(dir, 'home'), PYTHONPATH: join(dir, 'src') },
      platform: 'linux',
      spawn: (cmd, args, opts) => {
        const child = new FakeChild(cmd, args, opts)
        spawns.push(child)
        return child
      },
    })
    await worker.start()
    assert.equal(spawns.length, 1)
    const child = spawns[0]
    assert.equal(child.cmd, '/usr/bin/python3')
    assert.deepEqual(child.args, ['-m', 'pam.tools.subagent.agent_worker_client'])
    assert.equal(child.opts.cwd, dir)
    assert.equal(child.opts.env.PAM_HOME, join(dir, 'home'))
    const startFrame = JSON.parse(child.stdinWrites[0].trim())
    assert.equal(startFrame.type, 'start')
    assert.equal(startFrame.worker_id, 'linux-node')
    assert.deepEqual(startFrame.dsh_command, ['dsh', '--profile'])
    assert.deepEqual(startFrame.project_roots, { prj_a: join(dir, 'proj') })
    assert.equal(startFrame.max_concurrency, 2)

    child.line({ type: 'rpc', id: 1, method: 'agent_worker.register', params: { capabilities: ['agent.computer.dsh'] } })
    await until(() => child.stdinWrites.length >= 2)
    const reply = JSON.parse(child.stdinWrites[1].trim())
    assert.equal(reply.type, 'reply')
    assert.equal(reply.id, 1)
    assert.equal(reply.ok, true)
    assert.equal(rpcCalls[0].method, 'agent_worker.register')
    assert.deepEqual(rpcCalls[0].params, { capabilities: ['agent.computer.dsh'] })

    child.line({ type: 'rpc', id: 2, method: 'agent_worker.claim', params: {} })
    await until(() => child.stdinWrites.length >= 3)
    const fail = JSON.parse(child.stdinWrites[2].trim())
    assert.equal(fail.type, 'reply')
    assert.equal(fail.id, 2)
    assert.equal(fail.ok, false)
    assert.equal(fail.error.code, 'too_many')

    await worker.stop(50)
    assert.ok(child.stdinWrites.some((w) => w.includes('"type":"stop"')))
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test('NodeService addProject/list/removeProject and startAgentWorker wiring with local env/project roots', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-node-projects-'))
  try {
    const home = join(dir, 'home')
    const project = makeProject(join(dir, 'repo'), 'prj_work', '工作')
    const spawns = []
    const rpcCalls = []
    const transport = {
      async rpc(id, method, params) { rpcCalls.push({ id, method, params }); return {} },
      setInvokeHandlers() {},
    }
    const workerTransport = { async rpc(id, method, params) { return { method, params } } }
    const localCore = {
      layout: { home, runtime: join(dir, 'runtime'), platform: 'linux' },
      url: 'http://127.0.0.1:18820',
      bundled: true,
      installed: true,
      runtimeEnv: () => ({ PAM_HOME: home, PYTHONPATH: join(dir, 'runtime', 'core', 'src') + ':' + join(dir, 'runtime', 'diary', 'src') }),
      pythonExecutable: () => '/opt/familiar/python',
    }
    const svc = new NodeService({
      transport,
      platform: 'linux',
      nodeId: 'linux-node',
      displayName: 'Linux Box',
      userData: join(dir, 'userdata'),
      localCore,
      env: {},
      probe: { env: {}, which: () => undefined },
      workerTransport,
      workerDshCommand: ['dsh'],
      workerSpawn: (cmd, args, opts) => { const c = new FakeChild(cmd, args, opts); spawns.push(c); return c },
    })
    const added = await svc.addProject(project)
    assert.equal(added.project_id, 'prj_work')
    assert.equal(added.name, '工作')
    assert.deepEqual(await svc.projects(), [added])
    assert.deepEqual(await svc.addProject(undefined), null)
    await assert.rejects(svc.addProject(join(dir, 'missing')), /invalid_project/)

    await svc.startAgentWorker()
    assert.equal(spawns.length, 1)
    const child = spawns[0]
    assert.equal(child.cmd, '/opt/familiar/python')
    const startFrame = JSON.parse(child.stdinWrites[0].trim())
    assert.equal(startFrame.worker_id, 'linux-node')
    assert.deepEqual(startFrame.project_roots, { prj_work: added.path })
    assert.equal(child.opts.env.PAM_HOME, home)
    assert.equal(child.opts.env.PAM_LOCAL_CORE_URL, 'http://127.0.0.1:18820')
    assert.equal(child.opts.env.PYTHONPATH.includes(join(dir, 'runtime', 'core', 'src')), true)
    const facts = svc.localModel()
    assert.equal(facts.platform, 'linux')
    assert.equal(facts.home, home)
    assert.equal(facts.coreUrl, 'http://127.0.0.1:18820')

    await svc.stopAgentWorker()
    await svc.startAgentWorker()
    assert.equal(spawns.length, 2)
    await svc.stopAgentWorker()
    assert.equal(svc.agentWorkerState().running, false)

    assert.equal(await svc.removeProject('prj_work'), true)
    assert.equal(await svc.removeProject('prj_work'), false)
    assert.deepEqual(await svc.projects(), [])
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test('runtime project mapping changes propagate to a running worker via restart', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-node-projects-restart-'))
  try {
    const projectA = makeProject(join(dir, 'repo-a'), 'prj_a', 'A')
    const projectB = makeProject(join(dir, 'repo-b'), 'prj_b', 'B')
    const spawns = []
    const transport = { async rpc() { return {} }, setInvokeHandlers() {} }
    const workerTransport = { async rpc() { return {} } }
    const svc = new NodeService({
      transport, platform: 'linux', nodeId: 'linux-node', displayName: 'Linux Box',
      userData: join(dir, 'userdata'),
      localCore: { layout: { home: join(dir, 'home'), runtime: join(dir, 'runtime'), platform: 'linux' }, url: 'http://127.0.0.1:18820' },
      env: {}, probe: { env: {}, which: () => undefined },
      workerTransport,
      workerPython: '/usr/bin/python3',
      workerSpawn: (cmd, args, opts) => { const c = new FakeChild(cmd, args, opts); spawns.push(c); return c },
    })
    await svc.addProject(projectA)
    await svc.startAgentWorker()
    assert.equal(spawns.length, 1)
    assert.deepEqual(JSON.parse(spawns[0].stdinWrites[0].trim()).project_roots, { prj_a: projectA })
    await svc.addProject(projectB)
    assert.equal(spawns.length, 2)
    assert.deepEqual(JSON.parse(spawns[1].stdinWrites[0].trim()).project_roots, { prj_a: projectA, prj_b: projectB })
    assert.equal(await svc.removeProject('prj_a'), true)
    assert.equal(spawns.length, 3)
    assert.deepEqual(JSON.parse(spawns[2].stdinWrites[0].trim()).project_roots, { prj_b: projectB })
    await svc.stopAgentWorker()
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test('worker Python fallback chooses python.exe for platform "windows"', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-worker-win-python-'))
  try {
    const spawns = []
    const worker = new AgentWorkerProcess({
      transport: { async rpc() { return {} } },
      workerId: 'win-node', workspace: dir,
      platform: 'windows', env: {},
      spawn: (cmd, args, opts) => { const c = new FakeChild(cmd, args, opts); spawns.push(c); return c },
    })
    await worker.start()
    assert.equal(spawns[0].cmd, 'python.exe')
    await worker.stop(50)
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test('NodeService.stop signals a delayed worker without blocking the caller', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-worker-slow-stop-'))
  try {
    const spawns = []
    const transport = { async rpc() { return {} }, setInvokeHandlers() {} }
    const svc = new NodeService({
      transport, platform: 'linux', nodeId: 'linux-node', displayName: 'Linux Box',
      userData: join(dir, 'userdata'),
      localCore: { layout: { home: join(dir, 'home'), runtime: join(dir, 'runtime'), platform: 'linux' }, url: 'http://127.0.0.1:18820' },
      env: {}, probe: { env: {}, which: () => undefined },
      workerTransport: { async rpc() { return {} } }, workerPython: '/usr/bin/python3',
      workerSpawn: (cmd, args, opts) => { const c = new SlowChild(cmd, args, opts); spawns.push(c); return c },
    })
    await svc.startAgentWorker()
    const started = Date.now()
    await svc.stop()
    const elapsed = Date.now() - started
    assert.ok(elapsed < 300, `stop() took ${elapsed}ms`)
    assert.equal(svc.agentWorkerState().running, false)
    await wait(600)
    assert.equal(spawns[0].killed, true)
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test('resolveLocalModelFacts resolves local Core layout/env/engine hints without network', () => {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-localmodel-'))
  try {
    const home = join(dir, 'home')
    const runtime = join(dir, 'runtime')
    mkdirSync(home, { recursive: true })
    writeFileSync(join(home, 'config.toml'), '[engines]\nmodel = "qwen-q2"\nfamily = "qwen"\nservice = "systemd"\n', 'utf8')
    writeFileSync(join(home, 'familiar.env'), 'PAM_LOCAL_MODEL_URL=http://127.0.0.1:18099/v1\n', 'utf8')
    mkdirSync(join(runtime, 'core'), { recursive: true })
    writeFileSync(join(runtime, 'core', 'uv.lock'), 'lock', 'utf8')
    const localCore = {
      layout: { home, runtime, platform: 'linux' },
      url: 'http://127.0.0.1:18820',
      port: 18820,
      bundled: true,
      installed: true,
      runtimeEnv: () => ({ PAM_HOME: home, PYTHONPATH: join(runtime, 'core', 'src') }),
      pythonExecutable: () => '/opt/familiar/python',
    }
    const facts = resolveLocalModelFacts({ platform: 'linux', localCore, nodeId: 'linux-node' })
    assert.equal(facts.platform, 'linux')
    assert.equal(facts.home, home)
    assert.equal(facts.runtime, runtime)
    assert.equal(facts.bundled, true)
    assert.equal(facts.installed, true)
    assert.equal(facts.python, '/opt/familiar/python')
    assert.equal(facts.engine.model, 'qwen-q2')
    assert.equal(facts.engine.family, 'qwen')
    assert.equal(facts.engine.baseUrl, 'http://127.0.0.1:18099/v1')
    assert.equal(facts.env.PAM_HOME, home)
    const env = workerRuntimeEnv({ platform: 'linux', localCore, nodeId: 'linux-node' })
    assert.equal(env.PAM_LOCAL_CORE_URL, 'http://127.0.0.1:18820')
    assert.equal(env.PAM_LOCAL_CORE_HOME, home)
    assert.equal(env.PAM_WORKER_NODE_ID, 'linux-node')
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})
