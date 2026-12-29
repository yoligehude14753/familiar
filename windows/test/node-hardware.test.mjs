// v0.6.4.2 D3: Electron node hardware collection (RAM/disk/CPU/GPU + VRAM) and node.register reporting.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { ClipboardModule, NodeService, collectHardware, parseNvidiaSmiOutput, probeGpus } from '../dist/node/index.js'

test('collectHardware collects real os/statfs values and omits GPU when unavailable', async () => {
  const hw = await collectHardware({
    platform: 'linux',
    env: {},
    which: () => undefined,
    path: '/tmp',
    totalmem: () => 32 * 1024 ** 3,
    freemem: () => 18.4 * 1024 ** 3,
    cpus: () => Array.from({ length: 8 }, () => ({ model: 'AMD Ryzen 9 7950X 16-Core Processor' })),
    // 994 GiB total / 412.5 GiB available blocks at 4096 bytes
    statfs: () => ({ bsize: 4096, blocks: 994 * 262144, bavail: 412.5 * 262144 }),
  })
  assert.equal(hw.ram_total_gb, 32)
  assert.equal(hw.ram_avail_gb, 18.4)
  assert.equal(hw.cpu_cores, 8)
  assert.equal(hw.chip, 'AMD Ryzen 9 7950X 16-Core Processor')
  assert.equal(hw.disk_total_gb, 994)
  assert.equal(hw.disk_free_gb, 412.5)
  assert.equal(hw.unified_memory, false)
  assert.equal('gpus' in hw, false)
})

test('collectHardware falls back without fake disk/gpu numbers when sources are unavailable', async () => {
  const hw = await collectHardware({
    platform: 'linux',
    env: {},
    which: () => undefined,
    path: '/tmp',
    totalmem: () => 0,
    freemem: () => { throw new Error('boom') },
    cpus: () => [],
    statfs: () => { throw new Error('no statfs') },
  })
  assert.deepEqual(hw, { unified_memory: false })
})

test('nvidia-smi missing or invalid usage stays absent, measured zero stays zero', () => {
  for (const suffix of ['', ',', ',   ', ', N/A', ', -1', ', NaN', ', Infinity']) {
    const [gpu] = parseNvidiaSmiOutput('RTX, 8192' + suffix)
    assert.deepEqual(gpu, { name: 'RTX', vram_total_gb: 8 }, suffix)
    assert.equal('vram_used_gb' in gpu, false, suffix)
  }
  assert.deepEqual(parseNvidiaSmiOutput('RTX, 8192, 0'), [{ name: 'RTX', vram_total_gb: 8, vram_used_gb: 0 }])
})

test('probeGpus parses nvidia-smi CSV and distinguishes timeouts from command failures', async (t) => {
  const warn = t.mock.method(console, 'warn', () => {})
  let seen
  const gpus = await probeGpus({
    platform: 'linux',
    env: {},
    which: (name) => (name === 'nvidia-smi' ? '/usr/bin/nvidia-smi' : undefined),
    run: async (cmd, args, opts) => {
      seen = { cmd, args, opts }
      return { code: 0, stdout: 'NVIDIA RTX 5090 D, 32768, 1229\n' }
    },
  })
  assert.deepEqual(gpus, [{ name: 'NVIDIA RTX 5090 D', vram_total_gb: 32, vram_used_gb: 1.2 }])
  assert.equal(seen.cmd, '/usr/bin/nvidia-smi')
  assert.equal(seen.opts.timeoutMs, 2000)
  assert.ok(seen.args.includes('--query-gpu=name,memory.total,memory.used'))
  assert.ok(seen.args.includes('--format=csv,noheader,nounits'))

  const started = Date.now()
  const timedOut = await probeGpus({
    platform: 'linux',
    env: {},
    which: () => '/bin/nvidia-smi',
    gpuTimeoutMs: 30,
    run: () => new Promise(() => {}),
  })
  assert.deepEqual(timedOut, [])
  assert.ok(Date.now() - started < 1000)
  assert.match(warn.mock.calls[0].arguments.join(' '), /nvidia-smi timeout.*30 ms/)

  const failed = await probeGpus({
    platform: 'linux',
    env: {},
    which: () => '/bin/nvidia-smi',
    run: async () => ({ code: 1, stdout: '' }),
  })
  assert.deepEqual(failed, [])
  assert.match(warn.mock.calls[1].arguments.join(' '), /nvidia-smi failed.*exit 1/)
  assert.equal(warn.mock.callCount(), 2)
})

test('Windows logs both a timed-out process and broken fallback output', async (t) => {
  const warn = t.mock.method(console, 'warn', () => {})
  const gpus = await probeGpus({
    platform: 'windows', which: (name) => name,
    run: async (cmd) => cmd === 'nvidia-smi' ? { code: 124, stdout: '' } : { code: 0, stdout: 'broken JSON' },
  })
  assert.deepEqual(gpus, [])
  assert.match(warn.mock.calls[0].arguments.join(' '), /nvidia-smi timeout/)
  assert.match(warn.mock.calls[1].arguments.join(' '), /PowerShell failed/)
})

test('probeGpus uses lightweight Windows query fallback when nvidia-smi is absent', async () => {
  const calls = []
  const gpus = await probeGpus({
    platform: 'windows',
    env: { SystemRoot: 'C:\\Windows', ProgramFiles: 'C:\\Program Files' },
    which: (name) => (name === 'powershell.exe' ? 'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe' : undefined),
    run: async (cmd, args) => {
      calls.push({ cmd, args })
      return { code: 0, stdout: '[{"Name":"NVIDIA GeForce RTX 4070","AdapterRAM":8589934592}]' }
    },
  })
  assert.deepEqual(gpus, [{ name: 'NVIDIA GeForce RTX 4070', vram_total_gb: 8 }])
  assert.equal(calls.length, 1)
  assert.match(calls[0].cmd, /powershell\.exe$/)
  assert.ok(calls[0].args.at(-1).includes('Win32_VideoController'))
})

test('NodeService.register includes collected hardware and does not block startup', async () => {
  const calls = []
  const transport = {
    async rpc(id, method, params) { calls.push({ id, method, params }); return {} },
    setInvokeHandlers() {},
  }
  const svc = new NodeService({
    transport,
    platform: 'linux',
    nodeId: 'linux-hw',
    displayName: 'Box',
    userData: '/tmp/familiar-node-test-hw',
    localCore: {
      layout: { home: '/tmp/familiar-node-test-hw-home', runtime: '/tmp/rt', platform: 'linux' },
      url: 'http://127.0.0.1:18820', bundled: false, installed: false,
    },
    env: {},
    probe: { env: {}, which: () => undefined },
    modules: [new ClipboardModule({ readText: () => '', writeText: () => {} })],
  })
  const started = Date.now()
  await svc.start()
  assert.ok(Date.now() - started < 1500, 'startup waited on GPU probe')
  const reg = calls.find((c) => c.method === 'node.register')
  assert.ok(reg && reg.params.hardware && typeof reg.params.hardware === 'object')
  assert.ok(reg.params.hardware.ram_total_gb > 0)
  assert.ok(reg.params.hardware.cpu_cores >= 1)
  assert.ok(reg.params.hardware.disk_total_gb > 0)
  assert.equal(typeof reg.params.hardware.ram_avail_gb, 'number')
  await svc.stop()
})
