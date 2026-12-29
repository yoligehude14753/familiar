// 干什么：root-remediation Web 切片的定向回归（模块缺失判定 / 加载状态 / 登出清理 / 上下文文案 / OwnMachine Android 字段）。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { stateOf, type ModuleTable } from '../src/lib/modules'
import { queryStatus } from '../src/lib/core'
import { clearWebSessionStorageForLogout } from '../src/lib/bridge'
import { validSessionClearAck } from '../src/lib/transport/contract'
import { inspectSummary, storageVersionsLine, type ContextInspectResult } from '../src/lib/contextInspect'
import { normalizeSshStatus, emptySshStatus } from '../src/lib/ownMachineSsh'
import { OwnMachineSshView } from '../src/components/OwnMachineSsh'

const g = globalThis as any
const m = (enabled: boolean) => ({ enabled, core: false, name: '', summary: '', requires: [], default: false })

test('已知模块表里缺的模块（如个人核不下发 team）判为关；空表旧 Core 才全开', () => {
  const t: ModuleTable = { workflows: m(true), onboarding: m(true) }
  assert.equal(stateOf(t, true, 'team'), 'off')
  assert.equal(stateOf({}, true, 'team'), 'on')
})

test('queryStatus 不在「无数据 / 无错误 / 未在取」时假装 loading', () => {
  assert.equal(queryStatus(null, false, null), 'error')
  assert.equal(queryStatus(null, true, null), 'loading')
  assert.equal(queryStatus(null, false, '坏了'), 'error')
})

test('session.clear ack 必须确认 boot_cache 真的清掉', () => {
  const base = { transport: true, session: true, device_secret: true, tunnel: true }
  assert.equal(validSessionClearAck({ ok: true, cleared: { ...base, boot_cache: true }, generation: 1 } as any), true)
  assert.equal(validSessionClearAck({ ok: true, cleared: { ...base, boot_cache: false }, generation: 1 } as any), false)
})

test('登出清掉身份 / 上次连接 / 待兑换 / pam.carry.* 与 pam-carry 库，保留 participant', () => {
  const lmem = new Map<string, string>()
  const lkeys = () => Array.from(lmem.keys())
  g.localStorage = {
    getItem: (k: string) => lmem.get(k) ?? null,
    setItem: (k: string, v: string) => { lmem.set(k, v) },
    removeItem: (k: string) => { lmem.delete(k) },
    key: (i: number) => lkeys()[i] ?? null,
    get length() { return lmem.size },
  }
  for (const k of ['pam.identity', 'pam.lastcore', 'pam.pending_share_code', 'pam.carry.run', 'pam.carry.staged', 'pam.participant.v1']) g.localStorage.setItem(k, 'x')
  g.sessionStorage.setItem('pam.carry.run', 'x')
  g.sessionStorage.setItem('pam.participant.v1', 'x')
  const deleted: string[] = []
  g.indexedDB = { deleteDatabase: (name: string) => { deleted.push(name); const req: any = {}; setTimeout(() => req.onsuccess?.(), 0); return req } }
  clearWebSessionStorageForLogout()
  for (const k of ['pam.identity', 'pam.lastcore', 'pam.pending_share_code', 'pam.carry.run', 'pam.carry.staged']) {
    assert.equal(g.localStorage.getItem(k), null, k)
  }
  assert.equal(g.localStorage.getItem('pam.participant.v1'), 'x')
  assert.equal(g.sessionStorage.getItem('pam.carry.run'), null)
  assert.equal(g.sessionStorage.getItem('pam.participant.v1'), 'x')
  assert.deepEqual(deleted, ['pam-carry'])
})

test('上下文汇总与版本行不暴露布局名 / token / 指纹 / 内部库名', () => {
  const r = {
    session_id: 's', message_id: 'm', layout: 'user_chat', manifest_sha256: 'abcdef0123456789',
    manifest: { schema: 'x' },
    blocks: [
      { name: 'a', scope: 'system', source: 'x', included: true, skip_reason: null, chars: 10, tokens: 5, sha256: 'deadbeef', truncated: false },
    ],
  } as ContextInspectResult
  const sum = inspectSummary(r)
  assert.equal(sum, '已载入 1 项 · 10 字')
  assert.match(sum, /10 字/)
  assert.doesNotMatch(sum, /user_chat|布局|token|指纹|sha|deadbeef/)
  assert.equal(storageVersionsLine({ main: 3, agent: 1 }), '数据版本 3 · 会话版本 1')
  assert.doesNotMatch(storageVersionsLine({ main: 3, agent: 1 })!, /主库|Agent 会话库/)
})

test('OwnMachine Android 顶层 error 字符串 + code 保留错误码；就绪页无模型也给配置入口', () => {
  const st = normalizeSshStatus({
    phase: 'failed', step: 1, total: 6, state: 'error', error: '登录失败', code: 'authFailed',
    progress: { step: 1, state: 'error', error: '登录失败', code: 'authFailed' },
  })
  assert.equal(st.error?.code, 'auth_failed')
  const readyUnknown = { ...emptySshStatus(), phase: 'ready' as const, modelReady: null }
  const htmlUnknown = renderToStaticMarkup(h(OwnMachineSshView, {
    status: readyUnknown, form: {} as any, onFormChange: () => {}, onSubmit: () => {}, onPasswordSubmit: () => {},
    busy: null, actionError: null, modelTestResult: null, onOpenModelSettings: () => {},
  } as any))
  assert.ok(!htmlUnknown.includes('还没有可用的模型'), '模型状态为 null 时不误报还没有可用模型')
  const readyNoModel = { ...emptySshStatus(), phase: 'ready' as const, modelReady: false }
  const htmlNoModel = renderToStaticMarkup(h(OwnMachineSshView, {
    status: readyNoModel, form: {} as any, onFormChange: () => {}, onSubmit: () => {}, onPasswordSubmit: () => {},
    busy: null, actionError: null, modelTestResult: null, onOpenModelSettings: () => {},
  } as any))
  assert.ok(htmlNoModel.includes('填 API key'), '确认无可用模型时给模型配置入口')
})
