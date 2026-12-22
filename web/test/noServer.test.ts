// 干什么：首次分流页「我没有服务器」的本机核一格（T-326）：壳里能装本机核才给「在这台电脑上运行」、不摆禁用的 Mac 按钮；浏览器按系统给对应下载；Linux 说清只能用服务器。
// 怎么跑（web/ 下）：npx rolldown test/noServer.test.ts --file /tmp/noServer.test.mjs --platform node && node --test /tmp/noServer.test.mjs
// 需要：web/node_modules。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { localCoreOffer } from '../src/lib/noServer'

const UA = {
  mac: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Safari/605.1.15',
  win: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36',
  linux: 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131 Safari/537.36',
  android: 'Mozilla/5.0 (Linux; Android 15; 23090RA98C) AppleWebKit/537.36 Chrome/131 Mobile Safari/537.36',
  iphone: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148',
}

test('壳里：有本机核给「在这台电脑上运行」，没有就什么都不摆（Windows 壳不再出禁用的 Mac 按钮）', () => {
  assert.deepEqual(localCoreOffer({ native: true, localCore: true, ua: UA.win }), { k: 'run-here' })
  assert.deepEqual(localCoreOffer({ native: true, localCore: false, ua: UA.mac }), { k: 'none' })
})

test('浏览器：按系统给下载，Linux 说清只能用服务器，手机给电脑版下载', () => {
  assert.deepEqual(localCoreOffer({ native: false, localCore: false, ua: UA.mac }), { k: 'download', os: 'mac' })
  assert.deepEqual(localCoreOffer({ native: false, localCore: false, ua: UA.win }), { k: 'download', os: 'windows' })
  assert.deepEqual(localCoreOffer({ native: false, localCore: false, ua: UA.linux }), { k: 'linux' })
  assert.deepEqual(localCoreOffer({ native: false, localCore: false, ua: UA.android }), { k: 'download', os: 'any' })
  assert.deepEqual(localCoreOffer({ native: false, localCore: false, ua: UA.iphone }), { k: 'download', os: 'any' })
})
