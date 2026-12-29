// 干什么：验证年报分享：固定文案 + 完整链接拼成整段、卡上自带链接优先、没有 share_url 时既不出链接按钮也不假成功、
//         平台入口只开 App、navigator.share 不可用时只复制 + 手动粘贴。
// 怎么跑（web/ 下）：npx rolldown test/annualReportShare.test.ts --file /tmp/annualReportShare.test.mjs --platform node && node --test --force-exit /tmp/annualReportShare.test.mjs
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { en } from '../src/i18n/en'
import {
  ANNUAL_REPORT_SHARE_MANUAL_HINT, ANNUAL_REPORT_SHARE_NO_LINK, ANNUAL_REPORT_SHARE_NO_LINK_HINT,
  ANNUAL_REPORT_SHARE_OWNER_LINE, ANNUAL_REPORT_SHARE_PLATFORM_HINT, ANNUAL_REPORT_SHARE_READY_HINT,
  ANNUAL_REPORT_SHARE_SYSTEM_HINT, ANNUAL_REPORT_SHARE_TARGETS, ANNUAL_REPORT_SHARE_TEXT,
  annualReportShareVisible, canSystemShare, shareLinkState, sharePanelView, shareUrlOf, annualReportShareContent,
  annualReportShareCopy, copyValidatedUrl, copyValidatedShareContent, platformShareAvailable, sharedLinkUnavailableNote, sharedLinkUrlOf,
} from '../src/lib/annualReportShare'
import { forwardNote } from '../src/lib/artifactShare'

const URL_FULL = 'https://familiar.example/annual-report-viewer.html'
  + '#relay=https%3A%2F%2Frelay.example&host_id=h-1&core_pub=pubKey&token=tok_annual'

test('复制全文 = 固定文案 + 换行 + 完整 URL：链接不许截断、不许换短链', () => {
  assert.equal(ANNUAL_REPORT_SHARE_TEXT, '这是我和 AI 一起度过的一年。用 Familiar 也给自己做一份年报吧。')
  const full = annualReportShareContent(URL_FULL)
  assert.equal(full, `${ANNUAL_REPORT_SHARE_TEXT}\n${URL_FULL}`)
  assert.ok(full.startsWith(ANNUAL_REPORT_SHARE_TEXT))
  assert.ok(full.includes(URL_FULL))
  assert.deepEqual(full.split('\n'), [ANNUAL_REPORT_SHARE_TEXT, URL_FULL]) // 链接整条在一行里
})

test('中英文分享文案使用自然表达，不绑定特定年份', () => {
  assert.equal(ANNUAL_REPORT_SHARE_TEXT, '这是我和 AI 一起度过的一年。用 Familiar 也给自己做一份年报吧。')
  assert.equal(
    en['这是我和 AI 一起度过的一年。用 Familiar 也给自己做一份年报吧。'],
    "Here's my year with AI. Create your own year in review with Familiar.",
  )
})

test('只认 Core 给的真地址：应用内链接、相对路径、空对象都不算有链接', () => {
  const ready = shareLinkState({ share_url: 'https://familiar.example/v1/shared/tok', share_path: '/v1/shared/tok', shared: true })
  assert.deepEqual(ready, { kind: 'ready', url: 'https://familiar.example/v1/shared/tok' })
  // url / path 是「打开要能进 Familiar」的应用内地址（artifacts.py share() 的 url+path），不是只读分享链接
  assert.equal(shareLinkState({ url: 'https://familiar.example/#/artifacts?a=a1', path: '/#/artifacts?a=a1', shared: false }).kind, 'retry')
  // 裸 /v1/shared/<tok>：拼出去谁都不在同一个地址上，不能当链接用
  assert.equal(shareLinkState({ share_url: '/v1/shared/tok', shared: true }).kind, 'retry')
  assert.equal(shareLinkState({}).kind, 'retry')
  assert.equal(shareLinkState(null).kind, 'retry')
  assert.equal(shareLinkState('share_url').kind, 'retry')
})

test('无 share_url：Core 说 no_public_base 就是「这台设备还没有可分享的链接」，不出链接按钮也不假成功', () => {
  const core = shareLinkState({ ok: false, error: 'no_public_base', message: '这台电脑还没有对外地址，先在 设置 › 连接 里打开通道', artifact_id: 'a1', shared: false })
  assert.deepEqual(core, { kind: 'no-link', note: '' })
  // shares() 里同一件事的写法：unavailable
  assert.equal(shareLinkState({ artifact_id: 'a1', unavailable: 'no_public_base', shared_at: 1 }).kind, 'no-link')

  const v = sharePanelView(core, true)
  assert.equal(v.kind, 'no-link')
  assert.equal(v.showLink, false) // 不出链接输入框，也不出「复制链接」
  assert.equal(v.showFullCopy, false) // 没有链接就没有「复制全文」：不许复制出一段没地址的内容再报成功
  assert.equal(v.showPlatforms, false)
  assert.equal(v.showSystemShare, false)
  assert.equal(v.showText, true) // 固定文案还能单抄
  assert.equal(ANNUAL_REPORT_SHARE_NO_LINK, '这台设备还没有可分享的链接')
  assert.ok(!JSON.stringify(core).includes('http'))
})

test('分享列表区分没有外网地址、失效和未知原因，禁用时即使还带旧地址也不复制', () => {
  assert.equal(sharedLinkUnavailableNote('no_public_base'), '暂时无法复制链接')
  assert.equal(sharedLinkUnavailableNote('stale'), '内容已更新，请重新分享')
  assert.equal(sharedLinkUnavailableNote('other'), '分享链接暂不可用')
  assert.equal(sharedLinkUnavailableNote(), '分享链接暂不可用')
  for (const state of [{ unavailable: 'no_public_base' }, { unavailable: 'stale' }, { copyable: false }, { available: false }]) {
    assert.equal(sharedLinkUrlOf({ ...state, share_url: URL_FULL }), '')
  }
  assert.equal(sharedLinkUrlOf({ visitor_url: URL_FULL }), URL_FULL)
  const enCopy = annualReportShareCopy('en')
  assert.match(enCopy.noPublicBase, /Link unavailable for copying/)
  assert.match(enCopy.staleLink, /share it again/)
  assert.doesNotMatch(enCopy.sharedLinkUnavailable, /stop sharing/i)
})

test('其它 Core 拒绝和错误保留重试状态，不要误报成「没有公网地址」', () => {
  assert.equal(shareLinkState({ ok: false, error: 'offline' }).kind, 'retry')
  assert.equal(shareLinkState({ unavailable: 'relay_down' }).kind, 'retry')
})

test('有链接：链接 + 文案 + 复制全文 + 平台入口；系统分享不可用时只复制 + 手动粘贴', () => {
  const v = sharePanelView({ kind: 'ready', url: URL_FULL }, true)
  assert.deepEqual([v.showLink, v.showText, v.showFullCopy, v.showPlatforms, v.showSystemShare], [true, true, true, true, true])
  assert.equal(v.showManualHint, false)

  const degraded = sharePanelView({ kind: 'ready', url: URL_FULL }, false)
  assert.equal(degraded.showSystemShare, false) // 没有系统分享就不画那个按钮
  assert.equal(degraded.showManualHint, true) // 改成「复制 + 手动粘贴」提示
  assert.equal(degraded.showFullCopy, true) // 复制按钮照旧可用
  assert.match(ANNUAL_REPORT_SHARE_MANUAL_HINT, /复制分享文案/)
  assert.equal(
    en['这个浏览器不能调起系统分享：点「复制分享文案」，自己打开要发的 App 粘贴。'],
    'This browser can\'t open the system share sheet. Tap “Copy share message”, then open the app you want and paste it there.',
  )

  assert.equal(sharePanelView(null, true).kind, 'loading') // 还没回应：只有「正在生成」
  assert.deepEqual(sharePanelView(null, true), sharePanelView(null, false))
  assert.equal(canSystemShare(undefined), false)
  assert.equal(canSystemShare({}), false)
  assert.equal(canSystemShare({ share: 'x' }), false)
  assert.equal(canSystemShare({ share: () => Promise.resolve() }), true)
})

test('只接受绝对 http(s) 的 share_url；相对路径不作为可分享链接', () => {
  assert.equal(shareUrlOf({ share_url: ` ${URL_FULL} ` }), URL_FULL)
  assert.equal(shareUrlOf({ share_url: '/v1/shared/tok' }), '')
  assert.equal(shareUrlOf({ share_url: 'familiar.example/v1/shared/tok' }), '')
  assert.equal(shareUrlOf({}), '')
  assert.equal(shareUrlOf(null), '')
})

test('平台入口只开 App，文案写明「发不发、发到哪由你决定」，任何地方都不宣布已发送', () => {
  assert.deepEqual(ANNUAL_REPORT_SHARE_TARGETS.map((x) => x.label), ['微信', '朋友圈', '小红书', 'QQ', '飞书'])
  assert.ok(ANNUAL_REPORT_SHARE_TARGETS.every((x) => /^[a-z][a-z0-9+.-]*:\/\/$/i.test(x.url)))
  assert.equal(ANNUAL_REPORT_SHARE_OWNER_LINE, '发不发、发到哪由你决定')
  // 会替用户动手的那两个入口，说明里必须带这一句（面板底部还会再单独显示一次）
  for (const s of [ANNUAL_REPORT_SHARE_SYSTEM_HINT, ANNUAL_REPORT_SHARE_PLATFORM_HINT]) assert.match(s, /由你决定/)
  assert.match(ANNUAL_REPORT_SHARE_READY_HINT, /只读链接/)
  assert.equal(ANNUAL_REPORT_SHARE_NO_LINK_HINT,
    '链接要等这台设备有对外地址（或远程通道）之后才会出现；现在只能先复制文案。')
  assert.doesNotMatch(ANNUAL_REPORT_SHARE_NO_LINK_HINT, /Core|中继|relay/)
  const allCopy = [ANNUAL_REPORT_SHARE_TEXT, ANNUAL_REPORT_SHARE_OWNER_LINE, ANNUAL_REPORT_SHARE_NO_LINK,
    ANNUAL_REPORT_SHARE_NO_LINK_HINT, ANNUAL_REPORT_SHARE_READY_HINT, ANNUAL_REPORT_SHARE_SYSTEM_HINT,
    ANNUAL_REPORT_SHARE_PLATFORM_HINT, ANNUAL_REPORT_SHARE_MANUAL_HINT].join('\n')
  assert.doesNotMatch(allCopy, /已发送|已发布|已分享到|发送成功|发布成功/)
})

test('分享区只属于年报卡：annual_report 严格 === true', () => {
  assert.equal(annualReportShareVisible({ annual_report: true, artifact_id: 'a1' }), true)
  assert.equal(annualReportShareVisible({ annual_report: 'true', artifact_id: 'a1' }), false)
  assert.equal(annualReportShareVisible({ annual_report: 1, artifact_id: 'a1' }), false)
  assert.equal(annualReportShareVisible({ artifact_id: 'a1', html: '<p>x</p>' }), false)
  assert.equal(annualReportShareVisible(null), false)
})

test('英文年报 stale 提示有独立英文且无中文；分享提示引用实际按钮名', () => {
  const stale = forwardNote('stale')
  assert.equal(stale?.tone, 'bad')
  assert.equal(stale?.text, '这份年报已经更新，请刷新或打开最新报告后再分享')
  const staleEn = en['这份年报已经更新，请刷新或打开最新报告后再分享']
  assert.equal(staleEn, 'This report has been updated. Refresh or open the latest report before sharing.')
  assert.doesNotMatch(staleEn, /[\u4e00-\u9fff]/)
  assert.match(annualReportShareCopy('zh').platformUnavailableHint, /复制分享文案/)
  assert.match(annualReportShareCopy('en').platformUnavailableHint, /Copy share message/)
  assert.equal(en['复制分享文案'], 'Copy share message')
})

test('W29 旧卡版本冲突：stale/conflict 即使夹带 share_url 也不算成功，提示打开最新报告', () => {
  for (const error of ['stale', 'conflict']) {
    const state = shareLinkState({ ok: false, error, stale: error === 'stale', conflict: true, share_url: URL_FULL, available: true, copyable: true })
    assert.equal(state.kind, 'stale')
    const view = sharePanelView(state, true)
    assert.equal(view.showLink, false)
    assert.equal(view.showFullCopy, false)
    assert.equal(view.showPlatforms, false)
    assert.equal(view.showOpenLatest, true)
  }
  assert.equal(annualReportShareCopy('zh').staleTitle, '这份年报已经更新')
  assert.match(annualReportShareCopy('en').staleHint, /latest report/i)
})

test('W30 平台能力降级：桌面壳无固定白名单调起能力时只保留复制内容与手动粘贴提示', () => {
  assert.equal(platformShareAvailable({ native: false }), true)
  assert.equal(platformShareAvailable({ native: true, platform: 'macos', capabilities: ['share_platforms'] }), true)
  assert.equal(platformShareAvailable({ native: true, platform: 'macos', capabilities: [] }), false)
  assert.equal(platformShareAvailable({ native: true, platform: 'ios', capabilities: [] }), false)
  const view = sharePanelView({ kind: 'ready', url: URL_FULL }, true, false)
  assert.equal(view.showPlatforms, false)
  assert.equal(view.showFullCopy, true)
  assert.equal(view.showPlatformManualHint, true)
  assert.equal(sharePanelView({ kind: 'ready', url: URL_FULL }, true).showPlatforms, true)
})

test('W29 复制出口：无效空值不调用剪贴板且不报成功，有效值才写入', async () => {
  const writes: string[] = []
  let copied = 0
  const sink = { write: async (text: string) => { writes.push(text) }, onCopied: () => { copied++ }, onFailed: () => {} }
  assert.equal(await copyValidatedUrl(undefined, 'share', sink), false)
  assert.equal(await copyValidatedUrl('', 'app', sink), false)
  assert.equal(await copyValidatedShareContent('/v1/shared/raw', sink), false)
  assert.deepEqual(writes, [])
  assert.equal(copied, 0)
  assert.equal(await copyValidatedUrl(URL_FULL, 'share', sink), true)
  assert.equal(await copyValidatedShareContent(URL_FULL, sink), true)
  assert.deepEqual(writes, [URL_FULL, annualReportShareContent(URL_FULL)])
  assert.equal(copied, 2)
})
