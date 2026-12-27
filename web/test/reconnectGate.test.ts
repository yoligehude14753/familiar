// 干什么：加入失败的透传与逐条诊断（components/ReconnectGate.tsx + main.tsx 的 #join=）：
//   地址栏带来的加入链接失败时，JoinError 原样交给整屏门——过期 / 已用、设备标识冲突（给「换一个设备标识重试」）、
//   线路全部不可达（逐条列出每条入口和它卡在哪一步），而不是甩一个没有上下文的重连页。
// 怎么跑（web/ 下）：bash test/run_all.sh reconnectGate
// 需要：web/node_modules；服务端渲染，不连 Core。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { CoreCtx } from '../src/lib/core'
import { JoinDiagnostics, JoinLinkBox, ReconnectGate, reconnectFailText, triedReasonText } from '../src/components/ReconnectGate'
import { JoinError, PROBE_FAILED } from '../src/lib/join'

const core = { info: { state: 'connected' }, on: () => () => {}, onState: () => () => {}, request: async () => ({}) } as any
const render = (el: any) => renderToStaticMarkup(h(CoreCtx.Provider, { value: core }, el))
const textOf = (html: string) => html.replace(/<[^>]*>/g, '')
const LINK = 'familiar://join#AAAA'

test('失败原因分开说：过期 / 已用、设备标识冲突、版本太旧、连到了别的 Familiar、全不通', () => {
  assert.match(reconnectFailText(new JoinError('rejected', 4401, 'unauthorized')), /过期|用掉/)
  assert.match(reconnectFailText(new JoinError('node_taken')), /登录记录/)
  assert.match(reconnectFailText(new JoinError('client_too_old')), /太旧/)
  assert.match(reconnectFailText(new JoinError('wrong_core')), /另一台 Familiar/)
  assert.match(reconnectFailText(new JoinError('device_removed')), /移除了/)
  assert.match(reconnectFailText(new JoinError('unreachable')), /没连上/)
})

test('逐条诊断：每条线路的地址和原因都翻成人话', () => {
  assert.equal(triedReasonText(PROBE_FAILED), '探测不通（这段时间没有任何回应）')
  assert.equal(triedReasonText('unreachable'), '连不上')
  assert.equal(triedReasonText('rejected'), '被拒')
  assert.equal(triedReasonText('node_taken'), '设备标识被占着')
  assert.equal(triedReasonText('not_tried'), '没有轮到它试')
  assert.equal(triedReasonText('some_new_code'), '连接失败，请稍后重试。')
})

test('全部不可达：框里预填那条链接，并把每条线路的失败原因逐条列出来', () => {
  const err = new JoinError('unreachable', undefined, undefined, [
    { url: 'https://relay.example/h/aaaaaaaaaaaaaaaa', kind: 'relay', reason: PROBE_FAILED },
    { url: 'http://192.168.1.2:18810', kind: 'lan', reason: 'unreachable' },
    { url: 'https://user:secret@example.test/share?token=xyz', kind: 'unlisted_kind', reason: 'some_new_code' },
  ])
  const html = render(h(JoinLinkBox, { onDone: () => {}, initial: { link: LINK, error: err } }))
  const text = textOf(html)
  assert.ok(html.includes(`value="${LINK}"`), '那条失败的链接预填在框里，不用用户再粘一次')
  assert.ok(text.includes('没连上'), '先说结论')
  assert.ok(text.includes('远程连接 · relay.example') && text.includes('探测不通'), '中继那条：探测不通')
  assert.ok(text.includes('同一网络直连 · 192.168.1.2:18810') && text.includes('连不上'), '局域网那条：连不上')
  assert.ok(text.includes('example.test') && text.includes('连接失败'))
  assert.doesNotMatch(text, /aaaaaaaaaaaaaaaa|unlisted_kind|some_new_code|secret|token=xyz/)
  assert.ok(text.includes('同一个 Wi-Fi'), '给下一步怎么办')
})

test('设备标识冲突（node_taken）：给「换一个设备标识重试」按钮；过期/已用不给这个按钮', () => {
  const taken = render(h(JoinLinkBox, { onDone: () => {}, initial: { link: LINK, error: new JoinError('node_taken') } }))
  assert.ok(textOf(taken).includes('换一个设备标识重试'), 'node_taken 要能一键换标识重试')
  const expired = render(h(JoinLinkBox, { onDone: () => {}, initial: { link: LINK, error: new JoinError('rejected', 4401, 'unauthorized') } }))
  assert.ok(!textOf(expired).includes('换一个设备标识重试'), '过期 / 已用换标识没用，不摆这个按钮')
  assert.match(textOf(expired), /过期|用掉/)
})

test('设备标识由原生壳管理时，不提示无法使用的换标识操作', () => {
  const w = window as any
  const saved = w.__PAM_NATIVE__
  try {
    w.__PAM_NATIVE__ = { node_id: 'owned-by-shell' }
    const html = render(h(JoinLinkBox, { onDone: () => {}, initial: { link: LINK, error: new JoinError('node_taken') } }))
    assert.doesNotMatch(textOf(html), /换一个设备标识重试/)
    assert.match(textOf(html), /设置 › 设备/)
  } finally { w.__PAM_NATIVE__ = saved }
})

test('没有明细时不画空诊断块（普通粘贴失败只有一句话）', () => {
  assert.equal(render(h(JoinDiagnostics, { error: new JoinError('unreachable') })), '')
  assert.equal(render(h(JoinDiagnostics, { error: new Error('x') })), '')
})

test('整屏门区分普通加入、设备移除和链接失效，移除后仍可粘贴新链接', () => {
  // 只取交给 PageState 的属性，避开需要浏览器状态的头像。
  const onDone = () => {}
  const normal = ReconnectGate({ onDone }).props
  assert.equal(normal.title, '接上这台 Familiar')
  assert.equal(normal.alert, false)
  const removed = ReconnectGate({ onDone, removed: true }).props
  assert.equal(removed.title, '这台设备已被移除')
  assert.equal(removed.alert, true)
  assert.equal(removed.children[0].type, JoinLinkBox)
  assert.equal(removed.children[0].props.onDone, onDone)
  const failed = (error: JoinError) => ReconnectGate({ onDone, failed: { link: LINK, error } }).props
  assert.equal(failed(new JoinError('device_removed')).title, '这台设备已被移除')
  assert.equal(failed(new JoinError('rejected')).title, '未能加入 Familiar')
})

test('整屏门：启动和连接中保留移除原因，加入失败时把链接与原因交给粘贴框', () => {
  const src = readFileSync('src/components/ReconnectGate.tsx', 'utf8')
  assert.match(src, /<JoinLinkBox onDone=\{onDone\} autoFocus initial=\{failed \?\? undefined\} \/>/, '失败上下文交给粘贴框')
  assert.ok(src.includes('failed?: { link: string; error: unknown } | null'), '整屏门收下失败上下文')
  const main = readFileSync('src/main.tsx', 'utf8')
  assert.ok(main.includes("setJoinReason(e instanceof DeviceRemovedError ? 'removed' : 'needs_join')"))
  assert.ok(main.includes("removed={joinReason === 'removed'}"))
  const app = readFileSync('src/App.tsx', 'utf8')
  assert.ok(app.includes("removed={info.error === 'removed'} onDone={(s) => c.adopt(s)}"))
  assert.ok(main.includes('setJoinFail({ link: hashJoin, error })'), '地址栏 #join= 失败时把链接和错误一起存下来')
  assert.ok(/<ReconnectGate failed=\{joinFail\}/.test(main), '透传给整屏门')
  assert.match(main, /<ReconnectGate failed=\{joinFail\}[^>]*onDone=\{completeJoin\}/, '失败后重新填写成功也要结束原生首启')
  assert.match(main, /finishShellFirstOpen\(\(\) => setFinishing\('failed'\)\)/)
  assert.match(main, /if \(finishing\) return <PageState[\s\S]{0,400}completeJoin\(\)[\s\S]{0,150}goOtherEntry\(\)/, '失败页保留重试和换地址')
  assert.match(src, /onClick=\{goOtherEntry\}/, '失败时能返回选择页')
  assert.ok(/hashJoinRun\.then\([\s\S]{0,400}?setJoinFail/.test(main), '失败分支不再是空函数')
})

test('地址栏 #join= 只兑换一次：Promise 在模块层建好，effect 只消费（StrictMode 双跑不吃掉同一条一次性令牌）', () => {
  const main = readFileSync('src/main.tsx', 'utf8')
  assert.ok(main.includes('const hashJoinRun = hashJoin ? joinWithLink(hashJoin, undefined, { stillWanted: () => joinRoundActive(hashJoinRound) }) : null'), 'Promise 提到模块级只建一次（带轮次守卫）')
  assert.ok(/if \(!hashJoin \|\| !hashJoinRun\) return/.test(main), 'effect 里先判 hashJoinRun')
  assert.ok(!/joinWithLink\(hashJoin\)\.then\(/.test(main), 'effect 里不再重新兑换（第二遍必被 Core 判「已用 / 过期」，把成功误报成失败）')
})

test('热启动（窗口已经停在首屏）再点 familiar://join#…：hashchange 擦 hash 并走同一套兑换，进行中 / 已成功不重入', () => {
  // 壳只 loadURL 一个同路径、只换 hash 的地址（windows/src/entry.ts joinLoadUrl），文档不重载 →
  // 模块顶层那次 takeHashJoinLink() 早跑完，以前页面毫无反应、令牌留在地址栏。行为由 hashjoinWatch.test.ts 真跑，
  // 这里管的是 main.tsx 有没有把它接上、有没有过闸。
  const main = readFileSync('src/main.tsx', 'utf8')
  // 断言随「无团队版」变体更新：main.tsx 不再自己读地址栏那条链接（takeHashJoinLink），改由 lib/groupJoin.ts 的
  // takeBootJoin(groupEnabled) 统一判定并擦地址 —— 群组关掉的包不然会先读再兑；hashchange 那条路（watchHashJoin）没变。
  // WP-2：这条 import 后来又多了 parseJoinLink（§3.1 可选 share_code），所以按名字逐个核对，不再钉一整行字面量
  const joinImport = (main.match(/import \{[^}]*\} from '\.\/lib\/join'/) || [''])[0]
  for (const name of ['beginJoin', 'endJoin', 'joinRoundActive', 'joinWithLink', 'resetJoinGate', 'watchHashJoin', 'JoinCancelled']) {
    assert.ok(joinImport.includes(name), `从 lib/join 取 hashchange 消费与兑换闸：${name}`)
  }
  assert.ok(main.includes('const bootJoin = takeBootJoin(groupEnabled)'), '地址栏那条链接的取用与擦拭归 lib/groupJoin（按开关分叉）')
  assert.ok(main.includes('useEffect(() => watchHashJoin(redeemHashJoin), [])'), '每次 hash 变化都走兑换')
  assert.ok(main.includes('const round = beginJoin()') && main.includes('if (round < 0) return'), '每次发起先过闸（进行中 / 已成功就不发起）')
  assert.ok(/endJoin\(true, round\)/.test(main) && /endJoin\(false, round\)/.test(main), '成功 / 失败都带轮次放闸：跨 reset 的旧结果不算数')
  assert.ok(/const hashJoinRound = hashJoin \? beginJoin\(\) : -1/.test(main), '模块加载时那一条也算已发起（hashchange 之后不重复兑）')
  assert.ok(/watchHashJoin\(reconnectFailText|reconnectFailText\(error\)/.test(main), '失败原因复用整屏门那一套说法')
  assert.ok(main.includes("setNoCore(false); setJoinFail({ link, error }); setJoinReason('needs_join')"), '失败落到带逐条诊断的加入页（首屏先让开）')
})

test('热启动 #join 兑换期间先卸载旧加入表单，已登录的窗口不被遮挡', () => {
  const main = readFileSync('src/main.tsx', 'utf8')
  const redeem = main.slice(main.indexOf('const redeemHashJoin ='), main.indexOf('useEffect(() => watchHashJoin'))
  assert.match(redeem, /setJoining\(true\)[\s\S]*?joinWithLink\(/, '热启动在发起兑换前进入等待态')
  assert.match(main, /const hold = \(!client && joining\) \|\| holdBoot\(/, '即使保留了移除原因，也要先等待无会话的兑换')
  const hold = main.indexOf('if (hold) return <BootHold />')
  assert.ok(hold > 0)
  const joining = main.slice(main.indexOf('if (!client && joining) return'), hold)
  assert.match(joining, /action=\{t\('其他连接方式'\)\}/)
  assert.match(joining, /resetJoinGate\(\)[\s\S]*?goOtherEntry\(\)/, '等待加入时可立即作废旧轮次并返回')
  for (const form of ['<FirstOpen ', '<ReconnectGate ', '<PreChat ']) {
    assert.ok(hold < main.indexOf(form), `等待态必须先于 ${form} 渲染`)
  }
  assert.match(redeem, /endJoin\(false, round\)[\s\S]*?setJoining\(false\)[\s\S]*?setJoinFail\(\{ link, error \}\)/, '失败后重新挂载表单，显示本次链接及原因')
})

test('会话被清空 / 回到首屏（FIRSTOPEN_EVENT）时复位兑换闸：换会话之后的新 #join= 还能再兑一次（P2）', () => {
  // agy 终审 P2 的落点：endJoin(true) 把 joinedOnce 永久置 true，生产路径从没复位 → 加入成功后点「换个地址」回首屏、
  // 或热启动再点一条新 #join=，watchHashJoin 先擦 hash 再被 joinBlocked() 静默丢掉。
  // 这里查 main.tsx 清会话那处有没有把闸拨回去（行为由 hashjoinWatch.test.ts 真跑）。
  const main = readFileSync('src/main.tsx', 'utf8')
  const on = /const on = \(\) => \{[\s\S]*?\n    \}/.exec(main)?.[0] ?? ''
  assert.ok(on, 'FIRSTOPEN_EVENT 的处理函数还在')
  assert.ok(/resetJoinGate\(\)/.test(on), '清会话那处调用 resetJoinGate()')
  assert.ok(on.indexOf('resetJoinGate()') < on.indexOf('setSession(null)'), '同一处、先复位再回首屏')
  assert.match(on, /if \(reset\) \{ clearSession\(\); bootClear\(\) \}\s*setSession\(null\); setNoCore\(true\)/, '只有明确重置才能清盘，换地址只回首屏')
  assert.equal(on.match(/clearSession\(\)/g)?.length, 1, '不得在分流前另行清除绑定')
})

test('非重试类连接失败：保留原始错误、重试按钮真重跑（不吞成 setLoginFailed(true) 一句话）', () => {
  const main = readFileSync('src/main.tsx', 'utf8')
  assert.ok(main.includes('setLoginErr(e)'), '原始错误留着（WrongCoreError 之类要能说清是哪一种）')
  assert.ok(main.includes('setRetryTick((n) => n + 1)'), '重试真的让连接 effect 再跑一遍')
  assert.match(main, /ensureSession\(ac\.signal\)[\s\S]*?\}, \[publicPreview, noCore, reconnect, retryTick, pending, session\]\)/, '重试和原生会话变化都会重新判断是否要登录')
  assert.ok(main.includes('const retryConnect = () => { wake?.(); setRetryTick((n) => n + 1) }'), 'wake 为空时也还有 retryTick 这一半')
  assert.ok(main.includes('function connectFailText(') && main.includes('instanceof WrongCoreError'), '按错误类型给话，不是一句「连不上」')
  assert.ok(main.includes('<ConnectFailNote error={loginErr} onRetry={retryConnect} />'), '错误要显示出来（带一个真的会重跑的按钮）')
})
