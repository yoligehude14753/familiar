// 干什么：OwnMachine SSH React 向导（lib/ownMachineSsh.ts + components/OwnMachineSsh.tsx）契约与交互回归：
//   - 表单目标解析 / 字段校验 / 提交 ownmachine.ssh.start（绝不再发废弃的 ownmachine.open）；
//   - 状态快照与 onOwnMachine 推送归一（Mac 完整快照 + Android 部分进度），步骤 / 引擎 / 断线重连实时更新；
//   - need_password 密码挑战优先 ownmachine.ssh.password，旧 / 当前原生没有这条消息时回落 ownmachine.ssh.start；
//   - cancel → ownmachine.ssh.cancel，回表单 / 清待续装 → ownmachine.ssh.forget_pending；
//   - engine_plan / engine_install / engine_start / engine_skip / model_test；
//   - 模型接入优先 ownmachine.ssh.model_link，当前原生没有时回落 model_test / 刷新状态；
//   - 错误文案友好且不泄露原始密码 / PAM_CLAIM / token；SSR 渲染各阶段关键控件。
// 怎么跑（web/ 下）：bash test/run_all.sh ownMachineSsh
// 需要：web/node_modules；假 native 壳，不连 Core / 中继。
import './env-stub'
import './dom-stub'
import { test, beforeEach, afterEach } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import {
  buildStartPayload, emptySshForm, emptySshStatus, engineModelLabel, enginePlanButtonText, engineStateText,
  formFromPending, formReady, friendlySshError, mergeSshEvent, normalizeSshErrorCode, normalizeSshStatus,
  parseSshTarget, pendingServerText, redactSecrets, resolveSshTarget, SSH_MESSAGE_TYPES, SSH_STEP_COUNT,
  sshCancel, sshContinueWithoutModel, sshEngineCancel, sshEngineInstall, sshEnginePlan, sshEngineSkip, sshEngineStart, sshFinish,
  sshForgetPending, sshModelLink, sshModelTest, sshRetry, sshStart, sshStatus, sshSubmitPassword, sshTrustHostKey,
  subscribeOwnMachineSsh, type SshCandidate, type SshForm, type SshStatus,
} from '../src/lib/ownMachineSsh'
import { OwnMachineSshView } from '../src/components/OwnMachineSsh'

const g = globalThis as any

let posted: any[] = []
let handler: (m: any) => unknown = () => ({ ok: true })

function installFake(platform = 'macos', capabilities = ['own_machine_ssh', 'native_transport', 'files']) {
  posted = []
  handler = () => ({ ok: true })
  g.webkit = {
    messageHandlers: {
      pam: { postMessage: (m: any) => { posted.push(m); return Promise.resolve(handler(m)) } },
    },
  }
  g.__PAM_NATIVE__ = {
    platform, node_id: 'node-1', session: null, capabilities,
    transport: { protocol: 1, mode: 'native', auth: ['login', 'device', 'refresh', 'join'], relay_tunnel: true, ws_tunnel: true },
  }
}

function clearFake() {
  delete g.webkit
  delete g.__PAM_NATIVE__
}

const installingSnapshot = (over: Record<string, unknown> = {}) => ({
  phase: 'installing', step: 0, total: SSH_STEP_COUNT, label: '连接服务器', state: 'running',
  engine_states: {}, model_link: { state: 'idle' }, engine_install: { state: 'idle' },
  ...over,
})

const enginesSnapshot = (over: Record<string, unknown> = {}) => ({
  phase: 'engines', step: 5, total: SSH_STEP_COUNT, label: '检测模型引擎', state: 'done',
  engine_states: { 'http://127.0.0.1:11434/v1': 'running' },
  detect: {
    os: 'Ubuntu 24.04', cpu_cores: 4, mem_gb: 8, disk_free_gb: 40, has_gpu: true, gpu_info: 'RTX 4090',
    engines: [{ kind: 'ollama', base_url: 'http://127.0.0.1:11434/v1', models: ['qwen3'], state: 'running' }],
  },
  model_link: { state: 'linking', name: 'Ollama · qwen3' },
  engine_install: { state: 'idle' },
  ...over,
})

const readySnapshot = (over: Record<string, unknown> = {}) => ({
  phase: 'ready', step: 5, total: SSH_STEP_COUNT, label: '检测模型引擎', state: 'done',
  engine_states: { 'http://127.0.0.1:11434/v1': 'running' },
  model_link: { state: 'idle' }, engine_install: { state: 'idle' },
  model_ready: true, browser: { status: 'ok', reason: '' }, share_available: true, can_auto_setup: true,
  ...over,
})

const viewProps = (status: SshStatus, extra: Record<string, unknown> = {}) => ({
  status,
  form: extra.form as SshForm ?? emptySshForm('key'),
  onFormChange: () => {},
  onSubmit: () => {},
  onPasswordSubmit: () => {},
  busy: null,
  actionError: null,
  modelTestResult: null,
  ...extra,
})

beforeEach(() => { installFake() })
afterEach(() => { clearFake() })

// ---- 表单解析 / 提交 payload ----

test('服务器地址解析：ssh 命令 / user@host:port / IPv6 / 非法输入', () => {
  assert.deepEqual(parseSshTarget('ssh ubuntu@10.0.0.5 -p 2222'), { host: '10.0.0.5', port: 2222, user: 'ubuntu' })
  assert.deepEqual(parseSshTarget('ssh -p 2222 ubuntu@10.0.0.5'), { host: '10.0.0.5', port: 2222, user: 'ubuntu' })
  assert.deepEqual(parseSshTarget('user@host:2222'), { host: 'host', port: 2222, user: 'user' })
  assert.deepEqual(parseSshTarget('[2001:db8::1]:2222'), { host: '2001:db8::1', port: 2222 })
  assert.deepEqual(parseSshTarget('mybox'), { host: 'mybox' })
  assert.equal(parseSshTarget(''), null)
  assert.equal(parseSshTarget('host:99999'), null)
  assert.equal(parseSshTarget('user@'), null)
  assert.equal(parseSshTarget('a@b@c'), null)
  assert.equal(parseSshTarget('-o ProxyCommand=x'), null)

  const f: SshForm = { host: 'ssh ubuntu@10.0.0.5 -p 2222', user: '', port: '', auth: 'key', password: '' }
  assert.deepEqual(resolveSshTarget(f), { host: '10.0.0.5', port: 2222, user: 'ubuntu' })
  assert.equal(formReady(f), true)
  assert.deepEqual(buildStartPayload(f), { host: '10.0.0.5', port: 2222, user: 'ubuntu', password: '' })
  // 显式填的端口 / 用户名优先；密码模式必须有密码且不能带换行
  const p: SshForm = { host: '10.0.0.5', user: 'root', port: '2200', auth: 'password', password: 's3cret' }
  assert.deepEqual(buildStartPayload(p), { host: '10.0.0.5', port: 2200, user: 'root', password: 's3cret' })
  assert.equal(formReady({ ...p, password: '' }), false)
  assert.equal(formReady({ ...p, password: 'a\nb' }), false)
  assert.equal(formReady({ ...p, port: '70000' }), false)
})

test('提交表单 → ownmachine.ssh.start（host / port / user / password），不再发废弃的 ownmachine.open', async () => {
  handler = (m) => m.type === 'ownmachine.ssh.start'
    ? { ok: true, phase: 'installing', status: installingSnapshot() }
    : { ok: true }
  const r = await sshStart({ host: 'root@203.0.113.10', user: '', port: '2222', auth: 'password', password: 'pw' })
  assert.equal(r.ok, true)
  assert.equal(posted.length, 1)
  assert.equal(posted[0].type, 'ownmachine.ssh.start')
  assert.equal(posted[0].host, '203.0.113.10')
  assert.equal(posted[0].port, 2222)
  assert.equal(posted[0].user, 'root')
  assert.equal(posted[0].password, 'pw')
  assert.ok(!posted.some((m) => m.type === 'ownmachine.open'), '不再调用废弃的 ownmachine.open')
  if (r.ok) {
    assert.equal(r.status.phase, 'installing')
    assert.equal(r.status.step, 0)
  }
  // 密钥登录：password 传空串（原生按密钥登录；失败会回 need_password）
  posted = []
  const k = await sshStart({ host: '10.0.0.5', user: '', port: '', auth: 'key', password: 'ignored' })
  assert.equal(k.ok, true)
  assert.equal(posted[0].type, 'ownmachine.ssh.start')
  assert.equal(posted[0].password, '')
  assert.equal('port' in posted[0], false)
})

test('表单错误：需要密码 / 地址不对返回归一错误码与友好文案', async () => {
  handler = () => ({ ok: false, error: { code: 'needPassword', message: '这台 Mac 没有能登录它的密钥，请填密码' } })
  const r = await sshStart({ host: '10.0.0.5', user: '', port: '', auth: 'key', password: '' })
  assert.equal(r.ok, false)
  if (!r.ok) {
    assert.equal(r.error.code, 'need_password')
    assert.equal(friendlySshError(r.error).line, '这台设备不能免密登录这台服务器，请输入密码。')
  }
  const bad = await sshStart({ host: 'bad host name', user: '', port: '', auth: 'key', password: '' })
  assert.equal(bad.ok, false)
  if (!bad.ok) assert.equal(bad.error.code, 'bad_input')
})

// ---- 状态 / 推送归一 ----

test('状态归一：Mac 完整快照（camelCase 错误码 / detect / engine_states / model_link）+ Android 扁平进度', () => {
  const mac = normalizeSshStatus({
    ok: true, phase: 'form', step: 0, total: 6, label: '连接服务器', state: 'running', step_state: 'running',
    error: { code: 'needPassword', message: 'PAM_CLAIM=abcdef0123456789abcdef0123456789abcdef01234 需要密码' },
    engine_states: {}, model_link: { state: 'idle' }, engine_install: { state: 'idle' },
    pending: { host: '10.0.0.5', port: 2222, user: 'ubuntu', step: 3, server_text: 'ubuntu@10.0.0.5:2222' },
  })
  assert.equal(mac.phase, 'form')
  assert.equal(mac.error?.code, 'need_password')
  assert.match(mac.error?.message ?? '', /PAM_CLAIM=\*\*\*/)
  assert.equal(mac.pending?.step, 3)
  assert.equal(pendingServerText(mac.pending!), 'ubuntu@10.0.0.5:2222')
  assert.deepEqual(formFromPending(mac.pending!, 'key'), { host: '10.0.0.5', user: 'ubuntu', port: '2222', auth: 'key', password: '' })

  const android = normalizeSshStatus({
    ok: true, phase: 'running', host_key_changed: false, host_id: 'host-1',
    progress: {
      step: 2, state: 'running', reconnecting: true,
      detect: JSON.stringify({ os: 'Linux', cpu_cores: 2, mem_gb: 4, disk_free_gb: 8, has_gpu: true, engines: [] }),
    },
    pending: { host: '1.2.3.4', port: 22, user: 'root', step: 1 },
  })
  assert.equal(android.phase, 'installing')
  assert.equal(android.step, 2)
  assert.equal(android.reconnecting, true)
  assert.equal(android.detect?.os, 'Linux')
  assert.equal(android.detect?.has_gpu, true)
  assert.equal(android.pending?.host, '1.2.3.4')

  const failed = normalizeSshStatus({
    ok: true, phase: 'failed', host_key_changed: true,
    progress: { step: 4, state: 'error', code: 'hostFingerprintMismatch', error: '服务器身份变了' },
  })
  assert.equal(failed.phase, 'installing')
  assert.equal(failed.error?.code, 'host_fingerprint_mismatch')
  assert.equal(failed.stepState, 'error')
  assert.equal(failed.hostKeyChanged, true)
  assert.equal(engineStateText('failed:boom').kind, 'failed')
  assert.equal(engineStateText('starting_auto').text, '正在自动启动')
  assert.equal(engineStateText('skipped').text, '未启动')
})

test('onOwnMachine 推送：完整快照替换、Android 部分进度合并、清掉过期错误；订阅可退订', async () => {
  const base = normalizeSshStatus(installingSnapshot({ step: 1 }))
  // Android 部分进度：phase/step/state/detect/reconnecting（没有 engine_states 等完整字段）
  const merged = mergeSshEvent(base, {
    event: 'ownmachine.ssh.event', phase: 'running', step: 3, total: 6, state: 'running', reconnecting: true,
    detect: { os: 'Linux', cpu_cores: 4, mem_gb: 8, disk_free_gb: 20, has_gpu: true, engines: [] },
  })
  assert.equal(merged.phase, 'installing')
  assert.equal(merged.step, 3)
  assert.equal(merged.reconnecting, true)
  assert.equal(merged.detect?.cpu_cores, 4)

  // 先带错误，下一条 running 事件把它清掉
  const errored = mergeSshEvent(merged, {
    event: 'ownmachine.ssh.event', phase: 'failed', step: 3, total: 6, state: 'error', code: 'commandFailed', error: '脚本失败',
  })
  assert.equal(errored.stepState, 'error')
  assert.equal(errored.error?.code, 'command_failed')
  const recovered = mergeSshEvent(errored, { event: 'ownmachine.ssh.event', phase: 'running', step: 4, total: 6, state: 'running' })
  assert.equal(recovered.error, null)
  assert.equal(recovered.step, 4)
  assert.equal(recovered.stepState, 'running')

  // Mac 完整快照：带 engine_states / model_link → 整份替换（已清的 error 不会留着）
  const full = mergeSshEvent(errored, {
    event: 'ownmachine.ssh.event', ...enginesSnapshot({ step: 5 }),
  })
  assert.equal(full.phase, 'engines')
  assert.equal(full.error, null)
  assert.equal(full.engineStates['http://127.0.0.1:11434/v1'], 'running')
  assert.equal(full.modelLink.state, 'linking')
  assert.equal(full.detect?.engines[0]?.kind, 'ollama')

  // 订阅 onOwnMachine 推送（bridge.ts pamNative.onOwnMachine → subscribeNativeTransportPush）
  const seen: unknown[] = []
  const off = subscribeOwnMachineSsh((e) => seen.push(e))
  g.pamNative.onOwnMachine({ event: 'ownmachine.ssh.event', phase: 'ready', step: 5, total: 6, state: 'done' })
  assert.equal(seen.length, 1)
  off()
  g.pamNative.onOwnMachine({ event: 'ownmachine.ssh.event', phase: 'ready', step: 5, total: 6, state: 'done' })
  assert.equal(seen.length, 1, '退订后不再收到')
})

// ---- 密码挑战 ----

test('need_password 密码挑战：优先 ownmachine.ssh.password；当前原生没实现时回落 ownmachine.ssh.start', async () => {
  const form: SshForm = { host: '10.0.0.5', user: 'ubuntu', port: '2222', auth: 'key', password: '' }
  // 1) 新壳实现了 ownmachine.ssh.password：只发密码消息
  handler = (m) => m.type === 'ownmachine.ssh.password'
    ? { ok: true, status: installingSnapshot({ step: 1, state: 'done' }) }
    : { ok: false, error: { code: 'unsupported' } }
  const a = await sshSubmitPassword(form, 'pw1')
  assert.equal(a.ok, true)
  assert.deepEqual(posted.map((m) => m.type), ['ownmachine.ssh.password'])
  assert.equal(posted[0].password, 'pw1')
  if (a.ok) assert.equal(a.status.step, 1)

  // 2) 当前 Mac / Android 没有这条消息（返回 unsupported）：回落 start，带原表单 + 密码
  posted = []
  handler = (m) => {
    if (m.type === 'ownmachine.ssh.password') return { ok: false, error: { code: 'unsupported', message: 'unknown ownmachine message' } }
    if (m.type === 'ownmachine.ssh.start') return { ok: true, status: installingSnapshot({ step: 0 }) }
    return { ok: true }
  }
  const b = await sshSubmitPassword(form, 'pw2')
  assert.equal(b.ok, true)
  assert.deepEqual(posted.map((m) => m.type), ['ownmachine.ssh.password', 'ownmachine.ssh.start'])
  assert.equal(posted[1].host, '10.0.0.5')
  assert.equal(posted[1].port, 2222)
  assert.equal(posted[1].user, 'ubuntu')
  assert.equal(posted[1].password, 'pw2')

  // 空密码 / 换行直接拒绝，不发桥消息
  posted = []
  const c = await sshSubmitPassword(form, '')
  assert.equal(c.ok, false)
  assert.equal(posted.length, 0)
})

// ---- 取消 / 回表单 / 遗忘待续装 ----

test('取消 → ownmachine.ssh.cancel（scope=install）；回表单 / 清除待续装 → ownmachine.ssh.forget_pending', async () => {
  handler = (m) => m.type === 'ownmachine.ssh.cancel'
    ? { ok: true, status: installingSnapshot({ phase: 'form', error: { code: 'cancelled', message: '已取消' }, state: 'error' }) }
    : m.type === 'ownmachine.ssh.forget_pending'
      ? { ok: true, status: { ...installingSnapshot({ phase: 'form' }), pending: null } }
      : { ok: true }
  const c = await sshCancel('install')
  assert.equal(c.ok, true)
  assert.deepEqual(posted[0], { type: 'ownmachine.ssh.cancel', scope: 'install' })
  if (c.ok) {
    assert.equal(c.status?.phase, 'form')
    assert.equal(c.status?.error?.code, 'cancelled')
  }
  posted = []
  const f = await sshForgetPending()
  assert.equal(f.ok, true)
  assert.equal(posted[0].type, 'ownmachine.ssh.forget_pending')
  if (f.ok) assert.equal(f.status?.pending, null)

  // 安装取消带 scope=install，引擎取消有专用 ownmachine.ssh.engine_cancel（也支持 cancel scope=engine）
  posted = []
  handler = () => ({ ok: true })
  const scoped = await sshCancel('engine')
  assert.equal(scoped.ok, true)
  assert.deepEqual(posted[0], { type: 'ownmachine.ssh.cancel', scope: 'engine' })
  posted = []
  const ec = await sshEngineCancel()
  assert.equal(ec.ok, true)
  assert.equal(posted[0].type, 'ownmachine.ssh.engine_cancel')
})

// ---- 引擎 / 模型 ----

test('引擎安装 / 计划 / 启动 / 跳过 / 测试模型 / 完成走对应的 ownmachine.ssh.* 消息', async () => {
  handler = (m) => {
    if (m.type === 'ownmachine.ssh.engine_plan') {
      return { ok: true, plan: { ok: true, model: 'qwen3', label: 'Qwen3 8B', download_gb: 12, minutes: 7, gpu: 'RTX 4090', vram_gb: 24, reason: '', text: '', next: '', button_title: '', unavailable_text: '' }, status: enginesSnapshot() }
    }
    if (m.type === 'ownmachine.ssh.engine_install') return { ok: true, status: enginesSnapshot({ engine_install: { state: 'running', last: '已下载 1 / 12 GB' }, model_link: { state: 'idle' } }) }
    if (m.type === 'ownmachine.ssh.engine_start') return { ok: true, status: enginesSnapshot({ engine_states: { 'http://127.0.0.1:11434/v1': 'starting' } }) }
    if (m.type === 'ownmachine.ssh.engine_skip') return { ok: true, status: enginesSnapshot({ engine_states: { 'http://127.0.0.1:11434/v1': 'skipped' } }) }
    if (m.type === 'ownmachine.ssh.model_test') {
      return { ok: true, passed: true, result: { ok: true, checks: [{ name: 'reply', ok: true, ms: 12 }] }, status: readySnapshot() }
    }
    if (m.type === 'ownmachine.ssh.retry') return { ok: true, status: installingSnapshot({ step: 1 }) }
    if (m.type === 'ownmachine.ssh.trust_host_key') return { ok: true, status: installingSnapshot({ step: 0 }) }
    if (m.type === 'ownmachine.ssh.finish') return { ok: true }
    return { ok: true }
  }

  const plan = await sshEnginePlan()
  assert.equal(plan.ok, true)
  if (plan.ok) {
    assert.equal(plan.plan?.download_gb, 12)
    assert.equal(enginePlanButtonText(plan.plan!), '安装推理引擎（约 7 分钟、占 12 GB）')
  }
  const inst = await sshEngineInstall()
  assert.equal(inst.ok, true)
  if (inst.ok) assert.equal(inst.status?.engineInstall.state, 'running')

  posted = []
  await sshEngineStart('http://127.0.0.1:11434/v1')
  await sshEngineSkip('http://127.0.0.1:11434/v1')
  assert.deepEqual(posted.map((m) => [m.type, m.key]), [
    ['ownmachine.ssh.engine_start', 'http://127.0.0.1:11434/v1'],
    ['ownmachine.ssh.engine_skip', 'http://127.0.0.1:11434/v1'],
  ])

  posted = []
  const test = await sshModelTest('http://127.0.0.1:11434/v1', 'qwen3')
  assert.equal(test.ok, true)
  if (test.ok) {
    assert.equal(test.result.ok, true)
    assert.equal(test.result.checks[0]?.name, 'reply')
    assert.equal(test.status?.phase, 'ready')
  }
  assert.deepEqual(posted[0], { type: 'ownmachine.ssh.model_test', key: 'http://127.0.0.1:11434/v1', url: 'http://127.0.0.1:11434/v1', base_url: 'http://127.0.0.1:11434/v1', model: 'qwen3' })

  posted = []
  const retried = await sshRetry()
  assert.equal(retried.ok, true)
  const trusted = await sshTrustHostKey()
  assert.equal(trusted.ok, true)
  const fin = await sshFinish()
  assert.equal(fin.ok, true)
  assert.deepEqual(posted.map((m) => m.type), ['ownmachine.ssh.retry', 'ownmachine.ssh.trust_host_key', 'ownmachine.ssh.finish'])
})

test('模型接入：优先 ownmachine.ssh.model_link；没有时指定候选回落 model_test，自动找回落状态刷新', async () => {
  const cand: SshCandidate = { name: 'Ollama', host: '192.168.1.9:11434', base_url: 'http://192.168.1.9:11434/v1', model: 'qwen3' }
  // 1) 新壳实现 model_link
  handler = (m) => m.type === 'ownmachine.ssh.model_link'
    ? { ok: true, status: readySnapshot() }
    : { ok: false, error: { code: 'unsupported' } }
  const a = await sshModelLink(cand, cand)
  assert.equal(a.ok, true)
  assert.deepEqual(posted.map((m) => m.type), ['ownmachine.ssh.model_link'])
  assert.equal(posted[0].base_url, cand.base_url)
  assert.equal(posted[0].model, 'qwen3')
  if (a.ok) assert.equal(a.status?.phase, 'ready')

  // 2) 旧壳没有 model_link：候选回落 model_test（Mac 的 testModel 会 models.test → models.set）
  posted = []
  handler = (m) => {
    if (m.type === 'ownmachine.ssh.model_link') return { ok: false, error: { code: 'unsupported' } }
    if (m.type === 'ownmachine.ssh.model_test') {
      return { ok: true, passed: true, result: { ok: true, checks: [{ name: 'reply', ok: true }] }, status: readySnapshot() }
    }
    return { ok: true }
  }
  const b = await sshModelLink(cand, cand)
  assert.equal(b.ok, true)
  assert.deepEqual(posted.map((m) => m.type), ['ownmachine.ssh.model_link', 'ownmachine.ssh.model_test'])
  assert.equal(posted[1].key, cand.base_url)
  assert.equal(posted[1].model, 'qwen3')
  if (b.ok) {
    assert.equal(b.fallback, true)
    assert.equal(b.result?.ok, true)
    assert.equal(b.status?.phase, 'ready')
  }

  // 3) 没有候选（自动找）：model_link 不支持时刷新一次 ownmachine.ssh.status
  posted = []
  handler = (m) => {
    if (m.type === 'ownmachine.ssh.model_link') return { ok: false, error: { code: 'unsupported' } }
    if (m.type === 'ownmachine.ssh.status') return { ok: true, ...readySnapshot({ model_ready: false }) }
    return { ok: true }
  }
  const c = await sshModelLink()
  assert.equal(c.ok, true)
  assert.deepEqual(posted.map((m) => m.type), ['ownmachine.ssh.model_link', 'ownmachine.ssh.status'])
  if (c.ok) {
    assert.equal(c.fallback, true)
    assert.equal(c.status?.phase, 'ready')
    assert.equal(c.status?.modelReady, false)
    assert.equal(c.status?.modelLink.state, 'failed')
    const html = renderToStaticMarkup(createElement(OwnMachineSshView, viewProps(c.status!)))
    assert.match(html, /role="alert".*请到 设置 › 模型 里添加模型来源/)
    assert.doesNotMatch(html, /已就绪/)
  }
})

test('Mac 跳过引擎安装仍留在向导，候选接入失败推送到页面后可重新查找', async () => {
  const candidate: SshCandidate = { name: 'Ollama', host: '192.168.1.9', base_url: 'http://192.168.1.9:11434/v1', model: 'qwen3' }
  const reason = '请换用支持工具调用的模型。'
  handler = (m) => {
    if (m.type !== 'ownmachine.ssh.model_link') return { ok: false, error: { code: 'unsupported' } }
    if (m.skip) return { ok: true, status: readySnapshot({ model_ready: null, can_auto_setup: false }) }
    return { ok: true, status: readySnapshot({ model_ready: false, model_link: { state: 'linking' } }) }
  }
  const skip = await sshContinueWithoutModel()
  assert.ok(skip?.ok)
  assert.equal(skip.status.modelReady, null)
  assert.deepEqual(posted, [{ type: 'ownmachine.ssh.model_link', skip: true }])
  let status = skip.status
  const render = () => renderToStaticMarkup(createElement(OwnMachineSshView, viewProps(status)))
  const off = subscribeOwnMachineSsh((event) => { status = mergeSshEvent(status, event) })
  const push = (over: Record<string, unknown>) => g.pamNative.onOwnMachine({
    event: 'ownmachine.ssh.event', ...readySnapshot({ model_ready: false, ...over }),
  })
  try {
    push({ model_ready: null, can_auto_setup: false, model_link: { state: 'failed', reason: '请重新登录 Familiar。' } })
    assert.match(render(), /未验证.*请重新登录 Familiar。.*再试一次/)
    assert.doesNotMatch(render(), /还没有可用的模型/)
    push({})
    assert.match(render(), /让 Familiar 帮我配/)
    await sshModelLink()
    push({ model_link: { state: 'choose', candidates: [candidate] } })
    assert.match(render(), /Ollama.*qwen3.*接上/)
    const attach = await sshModelLink(status.modelLink.candidates?.[0])
    assert.ok(attach.ok)
    assert.equal(attach.status?.modelLink.state, 'linking')
    assert.deepEqual(posted[2], { type: 'ownmachine.ssh.model_link', ...candidate })
    push({ model_link: { state: 'failed', reason } })
    assert.match(render(), /role="alert".*请换用支持工具调用的模型。.*再试一次/)
    assert.doesNotMatch(render(), /安装失败，请重试|已就绪/)
    await sshModelLink()
    assert.deepEqual(posted[3], { type: 'ownmachine.ssh.model_link' })
    assert.ok(posted.every((m) => m.type === 'ownmachine.ssh.model_link'))
  } finally { off() }
})

test('旧 Mac 候选接入只回 checks，缺失或空的总错误不能盖过必过检查', async () => {
  const candidate: SshCandidate = { name: 'Ollama', host: '192.168.1.9', base_url: 'http://192.168.1.9:11434/v1', model: 'qwen3' }
  const reason = 'Choose a model that supports tool calls.'
  const checks = [
    { name: '图片识别', ok: false, detail: '不支持图片' },
    { name: '普通回复', required: true, state: 'skipped', ok: false, detail: '已跳过' },
    { name: '工具调用', ok: false, detail: reason },
  ]
  for (const summary of [{}, { error: '' }]) {
    posted = []
    handler = (m) => {
      if (m.type === 'ownmachine.ssh.model_link') throw new Error('未知消息')
      return { ...enginesSnapshot({ model_link: { state: 'idle' } }), ok: true, passed: false, ...summary,
        checks, result: { ok: false, checks, ...summary } }
    }
    const r = await sshModelLink(candidate)
    assert.equal(r.ok, false)
    assert.deepEqual(posted.map((m) => m.type), ['ownmachine.ssh.model_link', 'ownmachine.ssh.model_test'])
    assert.equal(r.error.message, reason)
    assert.equal(r.result?.checks.length, 3)
    assert.equal(r.result?.checks[0].required, false)
    const actionError = friendlySshError(r.error)
    assert.equal(actionError.line, reason)
    const html = renderToStaticMarkup(createElement(OwnMachineSshView, viewProps(r.status!, { actionError })))
    assert.ok(html.includes(reason))
    assert.match(html, /role="alert".*再试一次/)
    assert.doesNotMatch(html, /安装失败，请重试|不支持图片|已跳过/)
  }
})

test('模型失败合并两层检查，拒绝内部路径，区分真实失败与不支持消息', async () => {
  const reason = '回复正文为空，请检查模型的思考模式。'
  const optional = { id: 'vision', ok: false, required: false, detail: '看图失败' }
  const reply = { id: 'reply', ok: false, required: true, error: 'HTTP 503 /internal', detail: reason }
  handler = () => ({ ok: true, passed: false, error: '看图失败', checks: [optional],
    result: { ok: false, checks: [], test: { checks: [reply] } }, status: enginesSnapshot() })
  const manual = await sshModelTest('http://127.0.0.1:11434/v1', 'qwen3')
  assert.ok(manual.ok)
  assert.equal(manual.result.error, reason)
  assert.equal(manual.result.checks.length, 2)
  const html = renderToStaticMarkup(createElement(OwnMachineSshView, viewProps(manual.status!, { modelTestResult: manual.result })))
  assert.equal(html.split(reason).length, 2, '总错误和检查明细只显示一次')
  assert.doesNotMatch(html, /HTTP 503|\/internal/)

  posted = []
  handler = () => ({ ok: false, error: { code: 'bad_request', message: '看图失败' }, checks: [optional], test: { checks: [reply] } })
  const attach = await sshModelLink({ name: 'Ollama', host: 'lan', base_url: 'http://lan:11434/v1', model: 'qwen3' })
  assert.equal(attach.ok, false)
  assert.equal(attach.error.message, reason)
  assert.deepEqual(posted.map((m) => m.type), ['ownmachine.ssh.model_link'])
  const failed = normalizeSshStatus(readySnapshot({ model_ready: false, model_link: { state: 'failed', reason: 'HTTP 503 /internal' } }))
  const failure = renderToStaticMarkup(createElement(OwnMachineSshView, viewProps(failed)))
  assert.match(failure, /模型还没接上.*再试一次/)
  assert.doesNotMatch(failure, /HTTP 503|\/internal|安装失败，请重试/)
})

// ---- 错误文案 / 脱敏 ----

test('错误文案友好且不暴露原始密码 / claim / token；指纹变了给继续选项', () => {
  const cases: [string, string][] = [
    ['hostUnreachable', '连不上服务器，检查地址和端口'],
    ['authFailed', '用户名或密码不对'],
    ['needPassword', '这台设备不能免密登录这台服务器，请输入密码。'],
    ['need_password', '这台设备不能免密登录这台服务器，请输入密码。'],
    ['hostFingerprintMismatch', '服务器身份已变化，已停止连接。请先核对服务器身份。'],
    ['permissionDenied', '这个用户没有 sudo 权限，或 sudo 密码不对'],
    ['pairingExpired', '加入码过期了，点重试重新开始'],
    ['claimFailed', '首次登录没通过，点重试重新开始'],
    ['badInput', '服务器地址、端口或用户名不对'],
    ['busy', '已经在进行了，等这次完成再试'],
    ['no_plan', 'Agent Computer 暂时无法安装推理引擎。'],
  ]
  for (const [code, line] of cases) {
    const f = friendlySshError({ code, message: 'PAM_CLAIM=super-secret-claim password=hunter2 token=abc1234567890abcdef' })
    assert.equal(f.line, line, code)
    assert.equal(f.detail, null, `${code} 不展示原始详情`)
    assert.ok(!f.line.includes('super-secret-claim') && !f.line.includes('hunter2'), '不泄露凭据')
  }
  assert.equal(normalizeSshErrorCode('hostFingerprintMismatch'), 'host_fingerprint_mismatch')
  assert.equal(normalizeSshErrorCode('needPassword'), 'need_password')

  const raw = 'bash: PAM_CLAIM=AbCdEf0123456789_-AbCdEf0123456789_- password=sudo-pass token=0123456789abcdef0123456789abcdef'
  const clean = redactSecrets(raw)
  assert.equal(redactSecrets('pam_claim = test-value'), 'PAM_CLAIM=***')
  assert.ok(!clean.includes('AbCdEf0123456789_-'))
  assert.ok(!clean.includes('sudo-pass'))
  assert.ok(!clean.includes('0123456789abcdef0123456789abcdef'))
  assert.match(clean, /PAM_CLAIM=\*\*\*/)
  const unknown = friendlySshError({ code: 'commandFailed', message: 'english script failed: ' + raw })
  assert.equal(unknown.line, '安装失败，请重试')
  assert.ok(unknown.detail && !unknown.detail.includes('AbCdEf0123456789_-') && !unknown.detail.includes('sudo-pass'))
  const chinese = friendlySshError({ code: 'commandFailed', message: '脚本失败：PAM_CLAIM=AbCdEf0123456789_-' })
  assert.match(chinese.line, /脚本失败/)
  assert.ok(!chinese.line.includes('AbCdEf0123456789_-'))
})

// ---- SSR 渲染 ----

test('SSR：表单字段 / 进度 / 密码挑战 / 引擎 / 就绪 / 错误都渲染出关键控件和友好文案', () => {
  // 表单
  const htmlForm = renderToStaticMarkup(createElement(OwnMachineSshView, viewProps(emptySshStatus(), {
    form: emptySshForm('password'), keyAuth: true,
  }) as any))
  assert.ok(htmlForm.includes('服务器地址') && htmlForm.includes('用户名（可不填）') && htmlForm.includes('端口（可不填）'))
  assert.ok(htmlForm.includes('登录方式') && htmlForm.includes('SSH 密钥') && htmlForm.includes('密码登录'))
  assert.ok(htmlForm.includes('开始配置'))

  // 表单错误
  const htmlErr = renderToStaticMarkup(createElement(OwnMachineSshView, viewProps(emptySshStatus(), {
    form: emptySshForm('key'), formError: friendlySshError({ code: 'hostUnreachable', message: 'raw ssh stderr secret' }),
  }) as any))
  assert.ok(htmlErr.includes('连不上服务器，检查地址和端口'))
  assert.ok(!htmlErr.includes('raw ssh stderr secret'))

  // 安装进度 + 断线重连
  const progressStatus = normalizeSshStatus(installingSnapshot({ step: 2, label: '下载 Familiar', reconnecting: true }))
  const htmlProg = renderToStaticMarkup(createElement(OwnMachineSshView, viewProps(progressStatus, {
    busy: null, onCancel: () => {}, onClose: () => {},
  }) as any))
  assert.ok(htmlProg.includes('正在安装 Familiar'))
  assert.ok(htmlProg.includes('下载 Familiar') && htmlProg.includes('进行中'))
  assert.ok(htmlProg.includes('和服务器的连接断了'))

  // 密码挑战（need_password）
  const needStatus = normalizeSshStatus(installingSnapshot({ step: 1, error: { code: 'needPassword', message: '填密码' } }))
  const htmlNeed = renderToStaticMarkup(createElement(OwnMachineSshView, viewProps(needStatus, {
    passwordError: friendlySshError('need_password'),
  }) as any))
  assert.ok(htmlNeed.includes('这台设备不能免密登录这台服务器，请输入密码。'))
  assert.ok(htmlNeed.includes('用这个密码继续'))
  assert.ok(htmlNeed.includes('type="password"'))
  for (const html of [htmlNeed, htmlForm]) {
    assert.match(html, /placeholder="登录密码"/)
    assert.equal(html.split('密码只用于这次安装，不会被保存。').length - 1, 1)
  }

  // 指纹变了：解释 + 继续 / 回去改
  const fpStatus = normalizeSshStatus(installingSnapshot({ step: 0, error: { code: 'hostFingerprintMismatch', message: '指纹变了' } }))
  const htmlFp = renderToStaticMarkup(createElement(OwnMachineSshView, viewProps(fpStatus) as any))
  assert.ok(htmlFp.includes('这是我重装的，继续') && htmlFp.includes('不是，回去改'))
  assert.ok(htmlFp.includes('如果没有重装系统，请先向服务商核对服务器身份。'))
  assert.ok(!htmlFp.includes('指纹'))

  // 引擎页：机器信息 / 引擎运行中 / 安装计划 / 候选接入
  const engSnap = enginesSnapshot({
    engine_plan: { ok: true, model: 'qwen3', label: 'Qwen3 8B', download_gb: 12, minutes: 7, gpu: 'RTX 4090', vram_gb: 24, reason: '', text: '', next: '', button_title: '', unavailable_text: '' },
    model_link: { state: 'choose', candidates: [{ name: 'Ollama', host: '192.168.1.9:11434', base_url: 'http://192.168.1.9:11434/v1', model: 'qwen3' }] },
  })
  const engStatus = normalizeSshStatus(engSnap)
  const htmlEng = renderToStaticMarkup(createElement(OwnMachineSshView, viewProps(engStatus) as any))
  assert.ok(htmlEng.includes('RTX 4090') && htmlEng.includes('Ollama') && htmlEng.includes('运行中'))
  assert.ok(htmlEng.includes('安装推理引擎（约 7 分钟、占 12 GB）'))
  assert.ok(htmlEng.includes('局域网里找到这些引擎'))

  // 就绪页：模型未就绪给 API key / 让 Familiar 帮我配
  const rd = normalizeSshStatus(readySnapshot({ model_ready: false, share_available: true, can_auto_setup: true }))
  const htmlReady = renderToStaticMarkup(createElement(OwnMachineSshView, viewProps(rd) as any))
  assert.ok(htmlReady.includes('已连接') && htmlReady.includes('让 Familiar 帮我配'))
  assert.doesNotMatch(htmlReady, /已就绪/)
  assert.ok(htmlReady.includes('填 API key 或输入共享算力链接'))
  const configured = normalizeSshStatus(readySnapshot())
  assert.match(renderToStaticMarkup(createElement(OwnMachineSshView, viewProps(configured))), /已就绪/)

  // 指纹错误在表单阶段：显示 need_password 友好提示
  const formNeed = normalizeSshStatus({
    phase: 'form', step: 0, total: 6, label: '连接服务器', state: 'running',
    error: { code: 'needPassword', message: 'secret detail' }, engine_states: {}, model_link: { state: 'idle' }, engine_install: { state: 'idle' },
  })
  const htmlFormNeed = renderToStaticMarkup(createElement(OwnMachineSshView, viewProps(formNeed, {
    form: emptySshForm('password'), formError: friendlySshError('need_password'),
  }) as any))
  assert.ok(htmlFormNeed.includes('这台设备不能免密登录这台服务器，请输入密码。'))
  assert.ok(htmlFormNeed.includes('用这个密码继续'))
})

test('状态 / 引擎显示辅助纯函数', () => {
  assert.equal(engineModelLabel({ kind: 'ollama', key: 'k', base_url: '', models: [], state: 'stopped', model_hint: 'hint' }), 'hint')
  assert.equal(engineModelLabel({ kind: 'ollama', key: 'k', base_url: '', models: [], state: 'stopped' }), '未命名模型')
  assert.equal(engineStateText('running').kind, 'running')
  assert.equal(engineStateText('starting').text, '正在启动')
})

// ---- WindowsShell-like 能力门控 + 源码级断言 ----

test('旧壳 / 未声明能力不认新消息：shellAccepts(ownmachine.ssh.start)=false', async () => {
  installFake('ios', [])
  const r = await sshStatus()
  assert.equal(r.ok, false)
  assert.equal(posted.length, 0, '壳不收就不发')
  installFake('macos', []) // Mac 旧壳没声明 ownmachine.ssh.start
  const r2 = await sshStatus()
  assert.equal(r2.ok, false)
  assert.equal(posted.length, 0)
})

test('源码级接线：OwnMachine 用 shellAccepts 门控并内嵌 React 向导；ownMachineSsh 覆盖完整契约且无空 catch', () => {
  const page = readFileSync('src/pages/OwnMachine.tsx', 'utf8')
  assert.ok(page.includes("if (shellAccepts('ownmachine.ssh.start')) { setSshOpen"))
  assert.ok(page.indexOf("shellAccepts('ownmachine.ssh.start')") < page.indexOf("nativePost({ type: 'ownmachine.open' })"), 'ownmachine.open 只在旧壳回落分支')
  assert.ok(page.includes('<OwnMachineSsh onClose={() => setSshOpen(false)} />'))
  assert.ok(!page.includes('onClick={() => nativePost({ type: \'ownmachine.open\' })}'), '不再无条件调 ownmachine.open')

  const lib = readFileSync('src/lib/ownMachineSsh.ts', 'utf8')
  for (const type of [
    SSH_MESSAGE_TYPES.status, SSH_MESSAGE_TYPES.start, SSH_MESSAGE_TYPES.cancel, SSH_MESSAGE_TYPES.password,
    SSH_MESSAGE_TYPES.forgetPending, SSH_MESSAGE_TYPES.engineInstall, SSH_MESSAGE_TYPES.modelLink,
    SSH_MESSAGE_TYPES.retry, SSH_MESSAGE_TYPES.trustHostKey, SSH_MESSAGE_TYPES.enginePlan,
    SSH_MESSAGE_TYPES.engineCancel, SSH_MESSAGE_TYPES.engineStart, SSH_MESSAGE_TYPES.engineSkip,
    SSH_MESSAGE_TYPES.modelTest, SSH_MESSAGE_TYPES.finish,
  ]) assert.ok(lib.includes(type), `缺少契约消息 ${type}`)
  assert.ok(lib.includes("subscribeNativeTransportPush({ ownMachine"), '订阅 onOwnMachine 推送')
  assert.ok(!/\.catch\s*\(\s*\([^)]*\)\s*=>\s*\{\s*\}\s*\)/.test(lib), '不新增空 catch')
  assert.ok(!/\bcatch\s*\(\s*[^)]*\s*\)\s*\{\s*\}/.test(lib), '不新增空 catch')

  const comp = readFileSync('src/components/OwnMachineSsh.tsx', 'utf8')
  assert.ok(comp.includes('OwnMachineSshView') && comp.includes('sshSubmitPassword') && comp.includes('sshEngineInstall'))
  assert.ok(comp.includes('onModelLink') && comp.includes('sshForgetPending'))
  assert.ok(!comp.includes("type: 'ownmachine.open'"), 'React 向导不再走废弃消息')
})
