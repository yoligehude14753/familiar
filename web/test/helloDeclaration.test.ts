// 干什么：首登握手（扫码加入 join.ts、claim 首登 ownMachine.ts）发出的 hello 必须声明连接身份——只调 RPC 的连接带 connection_role:'control'，
//   否则 Core 以 client_too_old / 4426 拒绝（core/src/pam/store/stream_v2.py；proto/CONTRACT.md「临时消息流 v2」）。client.ts 的读者声明已在 client.test.ts 覆盖。
// 怎么跑（web/ 下）：npx rolldown test/helloDeclaration.test.ts --file /tmp/helloDeclaration.test.mjs --platform node && node --test /tmp/helloDeclaration.test.mjs
// 需要：web/node_modules；不连中继和 Core，Noise 用假 socket。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { joinWithLink, type JoinSocketFactory } from '../src/lib/join'
import { claimLogin, type ClaimSocket, type OnlineInfo } from '../src/lib/ownMachine'

const PUB = 'AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8'
const HOST = 'mmg42klgyqzwneis'
const RELAY_ENTRY = `https://relay.example/h/${HOST}`

/** 只记下发出的帧，收到 hello 就回 Core 的 client_too_old（和旧版端在真 Core 上看到的一样），让调用方尽快结束 */
function recordingSocket() {
  const sentFrames: any[] = []
  const factory = (_url: string, _pin: Uint8Array): ClaimSocket => {
    const socket: ClaimSocket = {
      onopen: null, onmessage: null, onclose: null,
      send(text) {
        sentFrames.push(JSON.parse(text))
        setTimeout(() => {
          socket.onmessage?.({ data: JSON.stringify({ type: 'error', error: { code: 'client_too_old', message: 'too old' } }) })
          socket.onclose?.({ code: 4426 })
        }, 1)
      },
      close() { setTimeout(() => socket.onclose?.({ code: 1000 }), 0) },
    }
    setTimeout(() => socket.onopen?.(), 1)
    return socket
  }
  return { sentFrames, factory }
}

function assertDeclaresControl(hello: any) {
  assert.equal(hello?.type, 'hello')
  const declaresV2Reader = Array.isArray(hello.stream_modes) && hello.stream_modes.includes('v2')
  assert.ok(hello.connection_role === 'control' || declaresV2Reader,
    `首登 hello 没有声明连接身份（connection_role:'control' 或 stream_modes 含 'v2'）：${JSON.stringify(hello)}`)
  assert.equal(hello.connection_role, 'control', '首登只换令牌、不读正文，应按 control 连接握手')
}

test('扫码加入（join.ts joinWithLink）：带 pairing_token 的 hello 声明 connection_role:control', async () => {
  const { sentFrames, factory } = recordingSocket()
  const payload = { v: 1, t: 'ppt_test', r: [{ url: RELAY_ENTRY, kind: 'relay' }], k: PUB, h: HOST }
  const link = 'familiar://join#' + Buffer.from(JSON.stringify(payload)).toString('base64url')
  await joinWithLink(link, factory as JoinSocketFactory).catch(() => undefined)
  assert.ok(sentFrames.length >= 1, '没发出 hello')
  assert.equal(sentFrames[0].pairing_token, 'ppt_test')
  assertDeclaresControl(sentFrames[0])
})

test('claim 首登（ownMachine.ts claimLogin）：带 claim 的 hello 声明 connection_role:control', async () => {
  const { sentFrames, factory } = recordingSocket()
  const online: OnlineInfo = { host_id: HOST, core_pub: PUB, relay_url: 'https://relay.example/', claim: 'claim-secret-0123456789' }
  await claimLogin(online, { socket: factory }).catch(() => undefined)
  assert.equal(sentFrames.length, 1)
  assert.equal(sentFrames[0].claim, 'claim-secret-0123456789')
  assertDeclaresControl(sentFrames[0])
})
