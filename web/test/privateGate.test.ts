// 干什么：公网入口的进门判断（lib/privateGate.ts）和设备页「确认」那一行（lib/loginApproval.ts）。
//   needsInvite：公网 / 中继上没凭据的访问者要不要先放中性占位、登录失败后整屏给「要一条加入链接」；
//   holdBoot：还没问完 /v1/health、或这个入口是公网中继时先别画聊天壳（线上冒烟 B6）；
//   backTarget：从加入页点「换个地址」进分流页后，返回键回哪一页（P0-1：没有回头的路）；
//   approvedText / routeLabel：设备页「由谁在什么时候允许（经哪条路）」。
//   6 位跨设备确认（NeedApproval 弹窗、选数字、login_requests.decide）已物理删除，对应的用例一并删掉。
// 怎么跑（web/ 下）：bash test/run_all.sh privateGate
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { backTarget, holdBoot, needsInvite } from '../src/lib/privateGate'
import { approvedText, routeLabel } from '../src/lib/loginApproval'

test('needsInvite — Core 的 /v1/health 说 new_device=invite 就先按要加入链接处理，不看主机名', () => {
  assert.equal(needsInvite('http://192.168.1.5:8765', { new_device: 'invite' }, false), true)
  assert.equal(needsInvite('https://anything.example', { new_device: 'invite' }, false), true)
})

test('needsInvite — 老 Core 没有提示时按地址类型兜底：公网 / 中继要加入链接，局域网 / 本机 / Tailscale 照旧', () => {
  assert.equal(needsInvite('https://familiar.example.com', {}, false), true)
  assert.equal(needsInvite('https://relay.example.com/h/abc', null, false), true)
  assert.equal(needsInvite('http://192.168.199.118:8765', null, false), false)
  assert.equal(needsInvite('http://127.0.0.1:8765', undefined, false), false)
  assert.equal(needsInvite('http://100.80.1.2:8765', {}, false), false)
})

test('needsInvite — 壳内（Android / Mac）不拦：本机免登录直接进', () => {
  assert.equal(needsInvite('https://familiar.example.com', { new_device: 'invite' }, true), false)
})

test('holdBoot — 还在判登录态（noCore=null）先放中性占位，别先闪聊天首屏', () => {
  const base = { client: false, reconnect: false, failed: false, native: false, noCore: null as boolean | null, base: 'http://127.0.0.1:8765', health: null }
  assert.equal(holdBoot(base), true)
  assert.equal(holdBoot({ ...base, noCore: false }), false, '判完是 Core、局域网：照常连，不挡')
  assert.equal(holdBoot({ ...base, noCore: false, base: 'https://familiar.example.com' }), true, '公网入口没凭据：先挡，等登录结果')
})

test('holdBoot — 已经有会话 / 已经进了加入页 / 失败过要出「连不上」/ 壳内都不挡', () => {
  const base = { client: false, reconnect: false, failed: false, native: false, noCore: null as boolean | null, base: 'https://familiar.example.com', health: null }
  assert.equal(holdBoot({ ...base, client: true }), false)
  assert.equal(holdBoot({ ...base, reconnect: true }), false)
  assert.equal(holdBoot({ ...base, failed: true }), false)
  assert.equal(holdBoot({ ...base, native: true }), false)
})

test('backTarget — 从加入页进分流页，返回键回加入页；其余回连接页', () => {
  assert.equal(backTarget({ reconnect: true }), 'reconnect')
  assert.equal(backTarget({ reconnect: false }), 'connect')
})

test('设备页确认记录 — 由谁在什么时候允许、经哪条路；没有记录不显示', () => {
  const when = (ms: number) => `T${ms}`
  assert.equal(approvedText({ by_node_id: 'mac1', by_name: '我的 Mac', at: 5, route: 'public' }, when), '由 我的 Mac 在 T5 允许（经公网）')
  assert.equal(approvedText({ by_node_id: 'mac1', by_name: null, at: 5, route: '' }, when), '由 一台已登录设备 在 T5 允许')
  assert.equal(approvedText(null, when), null)
})

test('来源说法：公网 / 远程连接 / 局域网 / 本机，认不出说「不确定」', () => {
  assert.equal(routeLabel({ route: 'public' }), '公网')
  assert.equal(routeLabel({ route: 'relay' }), '远程连接')
  assert.equal(routeLabel({ route: 'lan' }), '局域网')
  assert.equal(routeLabel({ route: 'local' }), '本机')
  assert.equal(routeLabel({}), '不确定')
  assert.equal(routeLabel({ route: '' }), '不确定')
})
