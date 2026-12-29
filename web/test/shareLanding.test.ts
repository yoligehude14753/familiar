// 干什么：线上网页冒烟（2026-11-15）的几处断点：
//   ① 「朋友分享了算力给你」落地页（lib/shareLanding.ts）：网页里算力链接没法在装之前核对，页面必须明说「还没核对」并给下一步（B3 / P0-2）；
//      算力分享语境一律叫「算力链接」（原「口令」，随口令登录一起改名）；
//   ② 点了「返回」的算力链接记下来，剪贴板里留着它也不再把人拉回落地页，自己重新粘贴又能进（lib/shareCode.ts declineCode）；
//   ③ 判登录态前的中性占位（privateGate.holdBoot，B6）和「返回」回哪一页（backTarget，P0-1）——
//      6 位确认码页和「私人的 Familiar」口令页已并成唯一的加入门（ReconnectGate），所以这里只剩「加入门 / 连接页」两页；
//   ④ 首屏占位（web/index.html，D1）、算力链接页 s.html 中文里没有内部词 token（B4）、没读到下载清单前按钮不写「即将开放」（B5）。
// 怎么跑（仓库根）：web/node_modules/.bin/rolldown web/test/shareLanding.test.ts --file /tmp/shareLanding.test.mjs --platform node --module-types .css=empty && node --test /tmp/shareLanding.test.mjs
// 需要：web/node_modules；读 web/index.html、site/public/*.html，所以从仓库根跑；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { resolve } from 'node:path'
import { landing } from '../src/lib/shareLanding'
import { declineCode, isDeclined, undeclineCode } from '../src/lib/shareCode'
import { backTarget, holdBoot } from '../src/lib/privateGate'
import { localCoreOffer } from '../src/lib/noServer'

const CODE = 'FAMILIAR-QAQA-QAQA-QAQA-QAQA'
const MAC = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Safari/605.1.15'
const PHONE = 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 Chrome/130.0 Mobile Safari/537.36'
const LINUX = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/130.0 Safari/537.36'
const offer = (ua: string) => localCoreOffer({ native: false, localCore: false, ua })
const phoneOf = (ua: string) => /Android|iPhone|iPad/i.test(ua)
const INTERNAL = /token|Core|中继|同步|数据空间|relay/i

test('网页电脑浏览器：写出算力链接缩写，明说还没核对，下一步是下载安装', () => {
  const l = landing({ code: CODE, check: 'none', offer: offer(MAC), phone: false })
  assert.equal(l.codeLine, '算力链接 FAMILIAR-QAQA-…-QAQA')
  assert.equal(l.status, '装好 Familiar 后会核对这条算力链接。')
  assert.doesNotMatch(l.status, /到时会告诉你/)
  assert.match(l.next, /^下一步：下载并安装电脑版 Familiar/)
  for (const s of [l.codeLine, l.status, l.next]) assert.doesNotMatch(s, INTERNAL)
})

test('手机浏览器：下一步是先去电脑上配置', () => {
  const l = landing({ code: CODE, check: 'none', offer: offer(PHONE), phone: phoneOf(PHONE) })
  assert.match(l.next, /请先在电脑上打开 Familiar 完成配置/)
  assert.equal(l.status, '装好 Familiar 后会核对这条算力链接。')
})

test('Linux 电脑：没有客户端，说清去别的电脑或用自己的服务器', () => {
  const l = landing({ code: CODE, check: 'none', offer: offer(LINUX), phone: false })
  assert.match(l.next, /没有 Familiar 客户端/)
  assert.match(l.next, /我有自己的服务器/)
})

test('壳里已核对 / 正在核对 / 本机服务装得了：不再写「还没核对」，下一步由安装步骤自己说', () => {
  const run = { k: 'run-here' } as const
  assert.equal(landing({ code: CODE, check: 'ok', offer: run, phone: false }).status, '')
  assert.equal(landing({ code: CODE, check: 'none', offer: run, phone: false }).status, '', '壳里没预检能力也装得了本机服务，装完的确认框会验')
  assert.equal(landing({ code: CODE, check: 'ok', offer: run, phone: false }).next, '')
  assert.equal(landing({ code: CODE, check: 'checking', offer: offer(MAC), phone: false }).status, '')
  assert.equal(landing({ code: CODE, check: 'bad', offer: offer(MAC), phone: false }).status, '', '算力链接不能用时整页另有说明')
})

test('没有暂存的算力链接：不写那一行', () => {
  assert.equal(landing({ code: null, check: 'none', offer: offer(MAC), phone: false }).codeLine, '')
})

test('点了「返回」的算力链接：记住，不再自动拉回；自己重新粘贴就解除；只记最近 20 个', () => {
  assert.equal(isDeclined(CODE), false)
  declineCode(CODE)
  assert.equal(isDeclined(CODE), true)
  assert.equal(isDeclined('FAMILIAR-AAAA-AAAA-AAAA-AAAA'), false, '别的算力链接不受影响')
  assert.equal(isDeclined(null), false)
  undeclineCode(CODE)
  assert.equal(isDeclined(CODE), false)
  const hex = (i: number) => `FAMILIAR-${String(i).padStart(4, '0')}-0000-0000-0000`
  for (let i = 0; i < 25; i++) declineCode(hex(i))
  assert.equal(isDeclined(hex(24)), true)
  assert.equal(isDeclined(hex(0)), false, '最早的被挤出去')
})

test('holdBoot — 浏览器里判登录态前不渲染聊天壳：没问完 health、或公网 / 中继入口没保存会话时放占位', () => {
  const base = { client: false, reconnect: false, failed: false, native: false, noCore: null as boolean | null, base: 'https://familiar.example.com', health: { new_device: 'invite' } }
  assert.equal(holdBoot(base), true, '还在问 /v1/health')
  assert.equal(holdBoot({ ...base, noCore: false }), true, '公网入口、没会话：马上要出加入门')
  assert.equal(holdBoot({ ...base, noCore: false, base: 'https://relay.example.com/h/abc', health: null }), true, '中继入口')
  assert.equal(holdBoot({ ...base, noCore: false, base: 'http://192.168.1.5:8765', health: {} }), false, '局域网照旧走连接中那一页')
  assert.equal(holdBoot({ ...base, noCore: false, base: 'http://127.0.0.1:8765', health: null }), false, '本机照旧')
  assert.equal(holdBoot({ ...base, noCore: true }), false, '分流页显示时不占位')
  assert.equal(holdBoot({ ...base, client: true, noCore: false }), false, '已有会话')
  assert.equal(holdBoot({ ...base, reconnect: true, noCore: false }), false, '加入门已经出来')
  assert.equal(holdBoot({ ...base, failed: true, noCore: false }), false, '连接失败过：让「连不上」的页面出来')
  assert.equal(holdBoot({ ...base, native: true, noCore: null }), false, 'App 壳里不挡')
})

test('backTarget — 分流页的「返回」回到点「换个地址」之前那一页（加入门 / 连接页两页）', () => {
  assert.equal(backTarget({ reconnect: true }), 'reconnect')
  assert.equal(backTarget({ reconnect: false }), 'connect')
})

test('首屏占位：web/index.html 的 #root 里先有字标和跳动的点，样式内联（JS / CSS 没到也看得见）', () => {
  const html = fs.readFileSync(resolve('web/index.html'), 'utf8')
  const root = /<div id="root">([\s\S]*?)<\/div>\s*<script/.exec(html)?.[1] ?? ''
  assert.match(root, /class="boot-hold"/)
  assert.match(root, /Familiar/)
  assert.match(html, /<style>[\s\S]*\.boot-hold[\s\S]*<\/style>/)
  assert.match(html, /prefers-reduced-motion/, '减少动效时不跳')
})

test('算力链接页 s.html：中文标题和大标题不出现 token；读到下载清单前按钮不写「即将开放」', () => {
  for (const f of ['site/public/s.html', 'site/public/download.html']) {
    const html = fs.readFileSync(resolve(f), 'utf8')
    const zh = /zh: \{([\s\S]*?)\n  \},\n  en:/.exec(html)?.[1] ?? ''
    assert.ok(zh.length > 200, `${f} 读到了中文文案`)
    assert.doesNotMatch(zh, /token/i, `${f} 中文文案没有 token`)
    // 按钮初始文字：不是「即将开放」（读到清单后 fillButtons 才决定写下载还是即将开放）
    const btns = [...html.matchAll(/<a class="btn dl-btn"[^>]*>/g)].map((m) => m[0])
    assert.ok(btns.length >= 3)
    for (const b of btns) assert.doesNotMatch(b, /data-t="dl_soon"/, `${f} 的下载按钮初始不写即将开放：${b}`)
  }
  const s = fs.readFileSync(resolve('site/public/s.html'), 'utf8')
  assert.match(s, /<title data-t="title">Hi，你的朋友送了你 Familiar 的算力<\/title>/)
  const meta = (s.match(/<title[^>]*>.*?<\/title>|<meta[^>]*(?:description|og:title)[^>]*>/g) ?? []).join('\n')
  assert.ok(meta.length > 100)
  assert.doesNotMatch(meta, /token/i, '标题、描述、分享卡标题里没有 token')
})
