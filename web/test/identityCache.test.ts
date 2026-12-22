// 干什么：助理身份缓存（lib/core.tsx 的 useIdentity + readIdentityCache / writeIdentityCache）的归属校验单测：
//   (a) 上一代安装 / 别的站点写下的身份缓存被丢弃并删除；(b) Core 报了名字时一律以 Core 为准（缓存不覆盖、不优先）；
//   (c) 离线且没有同站同核缓存时回落 'mili'。另外守住不倒退：同站同核的缓存仍要能在离线时当兜底（A:shell SH-05），
//   同站点但换了 Core（重装后连到另一个 / 重建过的 Core）的缓存不算自己的。
//   真机依据（2026-12-09 01:42）：顶栏胶囊的旧名来自 localStorage 'pam.identity' = {"name":"<上一代品牌名>","emoji":"✨"}
//   —— 没有 site 也没有 core，是本仓库之前那套 useIdentity 写下的；'pam.boot.v1' 只存 {owner,main,sessions}（没有名字），
//   client.ts 的 assistantName 只是模块变量（默认 'mili'，不落盘）。
// 怎么跑（web/ 下）：npx rolldown test/identityCache.test.ts --file /tmp/identityCache.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/identityCache.test.mjs
// 需要：web/node_modules；服务端渲染（渲染不跑 effect，所以假 RPC 的答复按 useQuery 成功后的样子放进 queryCache）；不连 Core。
import './env-stub'
import './dom-stub'
import { beforeEach, test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { CoreCtx, IDENTITY_CACHE_KEY, readIdentityCache, useIdentity, writeIdentityCache } from '../src/lib/core'
import { SITE_URL } from '../src/lib/endpoints'
import { cacheKey, queryCache } from '../src/lib/jobs'

const IDENTITY_KEY = cacheKey('identity.get', '{}')
const raw = () => localStorage.getItem(IDENTITY_CACHE_KEY)
const stored = () => JSON.parse(raw() || 'null')

/** 顶栏胶囊要显示的那一行（components/TopBar.tsx 读的是 id.name） */
const Capsule = () => h('b', { className: 't-card-title' }, useIdentity().name)

/** 假 RPC：identity.get 回 Core 的身份，其它方法回空对象 */
function fakeCore(identity: unknown) {
  const calls: string[] = []
  return {
    calls,
    info: { state: 'connected' },
    session: { owner_id: 'own_test' },
    on: () => () => {},
    onState: () => () => {},
    request: async (m: string) => { calls.push(m); return m === 'identity.get' ? identity : {} },
  }
}

/** 服务端渲染里 effect 不跑，RPC 不会真的发出：按 useQuery 成功后的样子把假 RPC 的答复放进 queryCache */
async function coreAnswered(identity: unknown) {
  const c = fakeCore(identity)
  queryCache.set(IDENTITY_KEY, await c.request('identity.get', {}))
  return c
}

/** 胶囊里那行字（去掉标签） */
const renderName = (core: any) => renderToStaticMarkup(h(CoreCtx.Provider, { value: core }, h(Capsule))).replace(/<[^>]+>/g, '')

beforeEach(() => {
  localStorage.removeItem(IDENTITY_CACHE_KEY)
  localStorage.removeItem('pam.lastcore')
  queryCache.delete(IDENTITY_KEY)
})

test('(a) 别的站点标记的缓存被丢弃并删除', () => {
  localStorage.setItem('pam.lastcore', 'core_a')
  localStorage.setItem(IDENTITY_CACHE_KEY, JSON.stringify({ name: 'Legacy', emoji: '✨', site: 'https://legacy.example' }))
  assert.equal(readIdentityCache(), null)
  assert.equal(renderName(fakeCore(null)), 'mili')
  assert.equal(raw(), null) // 删掉了，不留在本机等下次读到
})

test('(a2) 上一代安装原样写下的缓存（没有 site / core 归属）被丢弃并删除', () => {
  localStorage.setItem('pam.lastcore', 'core_a')
  localStorage.setItem(IDENTITY_CACHE_KEY, JSON.stringify({ name: 'Legacy', emoji: '✨' }))
  assert.equal(renderName(fakeCore(null)), 'mili')
  assert.equal(raw(), null)
})

test('(a3) 同站点但别的 Core 写的缓存不算自己的（重装后连到另一个 / 重建过的 Core）', () => {
  localStorage.setItem('pam.lastcore', 'core_b')
  localStorage.setItem(IDENTITY_CACHE_KEY, JSON.stringify({ name: 'Legacy', emoji: '✨', site: SITE_URL, core: 'core_a' }))
  assert.equal(renderName(fakeCore(null)), 'mili')
  assert.equal(raw(), null)
})

test('(b) Core 返回名字时以 Core 为准：缓存里的旧名字不显示，缓存被刷成 Core 的名字', async () => {
  localStorage.setItem('pam.lastcore', 'core_a')
  localStorage.setItem(IDENTITY_CACHE_KEY, JSON.stringify({ name: 'Legacy', emoji: '✨', site: SITE_URL, core: 'core_a' }))
  const c = await coreAnswered({ name: 'mili', emoji: '🌙' })
  assert.equal(renderName(c), 'mili')
  assert.deepEqual(stored(), { name: 'mili', emoji: '🌙', site: SITE_URL, core: 'core_a' })
})

test('(b2) Core 返回名字时缓存不进显示：缓存删掉后照样显示 Core 的名字', async () => {
  localStorage.setItem('pam.lastcore', 'core_a')
  const c = await coreAnswered({ name: 'mili', emoji: null })
  assert.equal(renderName(c), 'mili')
  assert.deepEqual(stored(), { name: 'mili', emoji: null, site: SITE_URL, core: 'core_a' })
})

test('(b3) Core 答复了但没有名字：不拿缓存顶', async () => {
  localStorage.setItem('pam.lastcore', 'core_a')
  writeIdentityCache({ name: '小灯', emoji: '✨' })
  const c = await coreAnswered({ name: '', emoji: null })
  assert.equal(renderName(c), 'mili')
})

test('(c) 离线且没有缓存：回落 mili', () => {
  assert.equal(renderName(fakeCore(null)), 'mili')
  assert.equal(raw(), null)
})

test('(d) 离线且是同站同核缓存：仍当兜底用（SH-05 不倒退）', () => {
  localStorage.setItem('pam.lastcore', 'core_a')
  writeIdentityCache({ name: '小灯', emoji: '✨' })
  assert.equal(renderName(fakeCore(null)), '小灯')
  assert.deepEqual(stored(), { name: '小灯', emoji: '✨', site: SITE_URL, core: 'core_a' })
})

test('(e) 写缓存：Core 没给名字就不写，也不覆盖已有的同站同核缓存', () => {
  localStorage.setItem('pam.lastcore', 'core_a')
  writeIdentityCache({ name: '  ', emoji: '✨' })
  assert.equal(raw(), null)
  writeIdentityCache({ name: '小灯', emoji: '✨' })
  writeIdentityCache({ name: '', emoji: null })
  assert.equal(stored().name, '小灯')
})

test('旧版默认名不回流，用户在新版本自定义为同名时照常保留', () => {
  localStorage.setItem('pam.lastcore', 'core_a')
  localStorage.setItem(IDENTITY_CACHE_KEY, JSON.stringify({ name: 'Familiar', site: SITE_URL, core: 'core_a' }))
  assert.equal(readIdentityCache(), null)
  writeIdentityCache({ name: 'Familiar' })
  assert.equal(readIdentityCache()?.name, 'Familiar')
})
