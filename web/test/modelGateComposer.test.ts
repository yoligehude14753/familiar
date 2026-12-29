// 干什么：模型门（components/NoModelEntry.tsx）的 DOM 断言，三块：
//   ① 主聊天「没有可用模型」空态 GatedComposer：输入框在、灰着，一句话说怎么开，一下就到 设置 › 模型；
//   ② 装引擎的进度卡 EngineInstall：运行中不再是灰按钮，阶段 / 百分比 / 大小 / 速率 / 剩余 / 取消逐项都在，缺字段不印 null；
//   ③ 引擎行 EngineList：Core 放行手动启动（start_allowed）的停着引擎才给「启动」，拦住时 busy / vram 换成人话。
//   V5 现场（_verify_evidence/V5/shots/20-chat-main-full.png）：整页只有一张引导卡片 —— 输入框整个不见了，
//   没有一句话说「为什么不能打字」，点首屏气泡 / 「用这条」屏幕一点变化都没有。这是「有意」（没配模型不让发），
//   所以空态必须自己把话说清：① 输入框在、灰着；② 一句话说怎么开；③ 一下就到 设置 › 模型（真链接，点了就有反应）。
//   这里锁住这三条 + 主聊天闸门分支确实把它摆出来了（只摆了闸门卡就等于退回 V5 那个洞）。
//   提示与链接**必须是两个独立节点**：早先它们首尾相接，渲染成「先在 设置 › 模型 里配一个模型去设置 › 模型」，
//   一句黏成两句、还重复了一遍「设置 › 模型」（.composer-tip 现在是 flex，见 styles.css）。
// 怎么跑（web/ 下）：npx rolldown test/modelGateComposer.test.ts --file /tmp/modelGateComposer.test.mjs --platform node --module-types .css=empty && node --test /tmp/modelGateComposer.test.mjs
// 需要：web/node_modules；不依赖 Core、不依赖浏览器（react-dom/server 静态渲染，useEffect / 轮询都不会跑）。
import './focus-stub'   // window.matchMedia / 事件表：lib/core、components/ui 加载时就读（要在 env-stub 前）
import './env-stub'
import './purify-stub'  // lib/format 顶层要 DOMPurify(window)（NoModelEntry 的下游 import 链会走到）
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { createElement as h, type ReactElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { EngineInstall, EngineList, GatedComposer, startRefusal } from '../src/components/NoModelEntry'
import { RecoveryPanel, choiceRequest } from '../src/components/ModelRecovery'
import { CoreCtx } from '../src/lib/core'
import type { Engine, EnginePlan, InstallProgress } from '../src/lib/engineSetup'
import { SETUP_ROUTE } from '../src/lib/modelSetup'
import { buildHash } from '../src/lib/router'

const HINT = '先配一个模型才能开始聊天'
const LINK = '去设置 › 模型'
const html = renderToStaticMarkup(h(GatedComposer))
const tag = (re: RegExp) => (html.match(re) ?? [''])[0]
const css = readFileSync(resolve(process.cwd(), 'src/styles.css'), 'utf8')
const ruleOf = (sel: string) => (css.match(new RegExp(sel.replace(/\./g, '\\.') + ' \\{[^}]*\\}')) ?? [''])[0]

/** 静态渲染要一个 Core：这里只用到 request（进度卡 / 引擎行首帧都不会真的发请求），给个空壳就够 */
const core: any = { info: { state: 'connected' }, request: async () => ({}) }
const inCore = (el: ReactElement) => renderToStaticMarkup(h(CoreCtx.Provider, { value: core }, el))

test('空态里输入框还在，但是灰着的（能看见「在哪儿打字」，也知道现在不能打）', () => {
  const ta = tag(/<textarea[^>]*>/)
  assert.ok(ta, '没有输入框：闸门又把键入区整块换掉了（V5 就是这么丢掉「真发一条消息」这条路）')
  assert.match(ta, /\sdisabled(=""|\s|>)/, '输入框没有 disabled：看着能打字，打了却发不出去')
  assert.match(ta, /\sreadonly(=""|\s|>)/i)
  assert.match(ta, /placeholder="消息"/)
  assert.ok(!ta.includes(HINT), '输入框不重复上方的配模型提示')
})

test('提示和「去设置 › 模型」是两个独立节点，不再黏成一句、也不再重复「设置 › 模型」', () => {
  assert.ok(html.includes(HINT), '缺那句话：用户只能猜为什么打不了字')
  // 提示自己先说「先配一个模型才能开始聊天」，去哪儿由右边那条链接说 —— 两段各说一件事，不重复
  assert.ok(!HINT.includes('设置 › 模型'), `提示里不该再重复一遍「${LINK}」：${HINT}`)
  const text = tag(/<span class="composer-tip-text">[^<]*<\/span>/)
  assert.equal(text, `<span class="composer-tip-text">${HINT}</span>`, '提示要是独立的一节（.composer-tip-text），不能和链接拼在一起')
  const a = tag(/<a [^>]*>[^<]*<\/a>/)
  assert.ok(a, '没有跳转入口：空态只能是死路')
  assert.ok(a.includes(`>${LINK}</a>`), `链接上的字要是「${LINK}」：${a}`)
  assert.ok(!html.includes(`${HINT}${LINK}`), '两句又黏在一起了：中间必须有独立节点（flex 的 gap 才隔得开）')
  const href = buildHash({ page: SETUP_ROUTE.page, q: SETUP_ROUTE.q })  // 路由怎么拼就怎么拼，别在这里另写一套
  assert.equal(href, '#/settings?p=model&s=new')                          // 契约：填 key / 口令都在 设置 › 模型 › 添加来源 这页
  assert.ok(a.includes(`href="${href.replace(/&/g, '&amp;')}"`), `跳转指向 ${href}，实际是：${a}`)
  assert.ok(!a.includes('target="_blank"'), '别开新窗口：就地到 设置 › 模型')
})

test('.composer-tip 是 flex 布局：提示与链接自动隔开，窄屏换行不溢出', () => {
  const rule = ruleOf('.composer-tip')
  assert.ok(rule, 'styles.css 里找不到 .composer-tip')
  for (const decl of ['display: flex', 'gap: 8px', 'flex-wrap: wrap', 'align-items: center']) {
    assert.ok(rule.includes(decl), `.composer-tip 缺 ${decl}（窄屏会挤成一行、或者两段贴在一起）：${rule}`)
  }
})

test('发送键也灰着（空态不假装能发）', () => {
  const send = tag(/<button[^>]*class="send"[^>]*>/)
  assert.ok(send, '没有发送键：输入框看着像能发')
  assert.match(send, /\sdisabled(=""|\s|>)/)
})

test('主聊天闸门分支同时摆闸门卡和这条灰着的输入框', () => {
  const src = readFileSync(resolve(process.cwd(), 'src/pages/Chat.tsx'), 'utf8')
  assert.match(src, /gate && !editing \? <>\s*<ModelGate \/>\s*<GatedComposer \/>/, '闸门分支只剩 ModelGate：又回到「整页只有引导卡片」')
  assert.match(src, /import \{[^}]*GatedComposer[^}]*\} from '\.\.\/components\/NoModelEntry'/)
})

test('闸门下点首屏气泡不再发一条注定发不出去的消息，而是送到配模型的地方', () => {
  const src = readFileSync(resolve(process.cwd(), 'src/pages/Chat.tsx'), 'utf8')
  assert.match(src, /if \(gated\) \{ toast\(tr\('先在 设置 › 模型 里配一个模型'\)\); go\(SETUP_ROUTE\.page, SETUP_ROUTE\.q\); return \}/)
  assert.match(src, /<Thread key=\{store\.key\(sid\)\}[\s\S]{0,400}?gated=\{gate\}/, 'Thread 没拿到 gated：首屏气泡又照旧 store.send')
})

// ---- 装引擎的进度卡（EngineInstall 运行中）----
const install = (progress: InstallProgress) => inCore(h(EngineInstall, { known: { ok: true, progress } as EnginePlan, onDone: () => {} }))
const running = (over: Partial<InstallProgress> = {}): InstallProgress => ({ state: 'running', step: 'model', text: '正在下载…', ...over })

test('装引擎运行中渲染进度卡：阶段 + 精确百分比 + 大小 + 速率 + 剩余 + 取消', () => {
  const card = install(running({ stage: 'model', step_index: 2, step_total: 4, percent: 38, done_gb: 1.8, total_gb: 12.4, mbps: 12.3, eta_min: 3 }))
  assert.ok(card.includes('第 2/4 步 · 下载引擎与模型'), `阶段那行要写第几步 + 4 阶段名：${card}`)
  assert.ok(card.includes('38%'), '有 percent 就要写精确百分比')
  assert.match(card, /aria-valuenow="38"/)
  assert.ok(!card.includes('indet'), '有精确百分比时不该再画流动条')
  assert.ok(card.includes('1.8 / 12.4 GB'), '已下 / 总量')
  assert.ok(card.includes('12.3 MB/s'), '当前速率')
  assert.ok(card.includes('约 3 分钟'), '预计剩余')
  assert.ok(card.includes('取消安装'), '运行中必须能取消（以前只有一颗灰按钮）')
  assert.match(card, /role="progressbar"/)
})

test('没有百分比时画流动条，缺的字段一项都不印（不出现 null / NaN / 0.0 GB）', () => {
  const card = install(running({ stage: 'unit', text: '设置开机自动启动…' }))
  assert.ok(card.includes('indet'), '准备 / 装配阶段给不出 percent：进度条要流动')
  assert.ok(card.includes('装配'), 'stage 要折成 4 个用户可见阶段之一')
  assert.ok(card.includes('设置开机自动启动…'), 'Core 自己写的话原样显示')
  assert.ok(card.includes('取消安装'))
  for (const bad of ['NaN', 'null', 'undefined', '0.0 GB']) assert.ok(!card.includes(bad), `界面上不该出现 ${bad}：${card}`)
})

test('只有总量、percent 是 0：写 0%，总量单独成段，不印「0 GB / 12.4 GB」', () => {
  const card = install(running({ stage: 'download', percent: 0, total_gb: 12.4 }))
  assert.ok(card.includes('0%'), '0 是真的 0%，不是「不知道」')
  assert.ok(card.includes('共 12.4 GB'), card)
  assert.ok(!card.includes('0 / 12.4 GB'), '还没下到东西时别印 0')
  assert.ok(!card.includes('indet'))
})

test('停着的引擎只要 Core 放行手动启动（start_allowed）就有「启动」，拦下来的原因写在行下', () => {
  const base: Engine = { kind: 'ollama', name: 'Ollama', base_url: '', where: 'local', host: '127.0.0.1', state: 'stopped', models: [], model: null, registered: false, source_id: null, n_ctx: null, note: '' }
  const rows = (list: Engine[]) => renderToStaticMarkup(h(CoreCtx.Provider, { value: core }, h(EngineList, { engines: list })))
  // 手动那条路放行（auto_start 是更严的自动拉起判定，这里故意是 false——两条路互不影响）
  const allowed = rows([{ ...base, auto_start: false, start_allowed: true }])
  assert.equal(allowed.match(/t-caption dev-sub/g)?.length, 1, '可启动时只显示一行停机状态')
  assert.ok(allowed.includes('>启动</button>'), `start_allowed 就该能点「启动」：${allowed}`)
  assert.ok(rows([{ ...base, auto_start: true }]).includes('>启动</button>'), 'auto_start 的停着引擎照样能点')
  // Core 拦住（busy / vram）：不给按钮，理由换成一句人话写在那一行下面
  const busy = rows([{ ...base, auto_start: false, start_allowed: false, start_blocked: 'busy' }])
  assert.ok(!busy.includes('>启动</button>'), `Core 说不该起就不冒出「启动」：${busy}`)
  assert.ok(busy.includes('已经有别的引擎在运行'), `busy 要换成人话：${busy}`)
  assert.doesNotMatch(busy, /已停止/)
  assert.match(busy, />已安装，未启动<\/span><span [^>]+>已经有别的引擎在运行，等它停下来再试<\/span>/)
  // 老 Core：既没说能自动拉起、也没有 start_allowed → 不给按钮，busy 理由收敛成人话写在那一行下面
  const old = rows([{ ...base, auto_start_reason: '已经有 vLLM 在运行，不自动再启动一个' }])
  assert.ok(!old.includes('>启动</button>'), `老 Core 不该冒出「启动」：${old}`)
  assert.ok(old.includes('已经有别的引擎在运行'), 'Core 说的 busy 原因应收敛为可读提示写在那一行下面')
})

test('启动被拒：busy / vram 换成人话，其余照 Core 原文', () => {
  assert.equal(startRefusal({ ok: false, reason: 'busy' }), '已经有别的引擎在运行，等它停下来再试')
  assert.equal(startRefusal({ ok: false, reason: 'vram', auto_start_reason: '这个权重实测要 24 GB 显存，这张卡 12 GB' }),
    '显存不够跑这个模型，换个小一点的：这个权重实测要 24 GB 显存，这张卡 12 GB')
  assert.equal(startRefusal({ started: false, auto_start_reason: '认不出这个引擎怎么启动，到这台机器上手动起' }), '认不出这个引擎怎么启动，到这台机器上手动起')
  assert.equal(startRefusal(null), '没启动，再试一次')
})

test('新契约引擎行：已安装未启动给「启动并使用」；只有 embedding 不出现接上按钮；登记但离线不显示绿色成功', () => {
  const base: Engine = { kind: 'strata', name: 'Strata', base_url: '', where: 'local', host: '127.0.0.1', state: 'stopped', models: [], model: null, registered: true, source_id: 's1', n_ctx: null, note: '', engine_id: 'e1', installation: 'managed', actions: ['start_and_use'], chat_capable: null }
  const view: any = { chat_state: 'blocked', order_rev: 3, active_id: null, preferred_id: 's1', recovery: { version: 1, state: 'idle', recommended_action: 'inspect_local' }, sources: [{ id: 's1', kind: 'user', enabled: true, availability: 'offline', reason_code: 'network', actions: ['verify_and_use'] }] }
  const render = (list: Engine[], v: any = view) => renderToStaticMarkup(h(CoreCtx.Provider, { value: core }, h(EngineList, { engines: list, view: v })))
  const stopped = render([base])
  assert.ok(stopped.includes('已安装，未启动'), stopped)
  assert.equal(stopped.match(/已安装，未启动/g)?.length, 1)
  assert.ok(stopped.includes('>启动并使用</button>'), stopped)
  assert.ok(!stopped.includes('not-active-green'), '不应有占位绿色')

  const embedding: Engine = { ...base, state: 'running', base_url: 'http://127.0.0.1:18099/v1', registered: false, source_id: null, engine_id: 'e2', actions: ['adopt'], chat_capable: false, models: ['bge-m3'], model: null }
  const noChat = render([embedding])
  assert.ok(noChat.includes('缺少可聊天的模型'), noChat)
  assert.ok(!noChat.includes('>接上</button>'), '只有 embedding 时不出接入动作')
  assert.ok(!noChat.includes('>接入并使用</button>'), '改名后的接入动作同样不能用于 embedding')

  const offline: Engine = { ...base, state: 'running', base_url: 'http://127.0.0.1:18099/v1', engine_id: 'e3', actions: ['verify_and_use'], chat_capable: true, model: 'qwen3', availability: 'offline' }
  const reg = render([offline])
  assert.ok(reg.includes('模型服务连接失败') || reg.includes('暂时不可用'), reg)
  assert.ok(reg.includes('验证并使用'), reg)
  assert.ok(!reg.includes('chip ok'), '已登记但离线不能显示绿色成功')

  const broken: Engine = { ...base, state: 'failed', engine_id: 'e4', actions: ['install_and_use'], start_error: { code: 'missing', text: '模型文件丢失' } }
  const fix = render([broken])
  assert.ok(fix.includes('确认安装并使用'), fix)
})

test('历史安装 done 不再返回空状态：保留「确认安装并使用」按钮；老旧 Core 给重新检查入口', () => {
  const plan: EnginePlan = { ok: true, label: 'Strata', model: 'qwen3', download_gb: 12, minutes: 5, disk_need_gb: 20, progress: { state: 'done', step: 'wait', text: '' } }
  const newer: any = { chat_state: 'blocked', recovery: { version: 1, state: 'idle', recommended_action: 'inspect_local' }, sources: [] }
  const withNew = inCore(h(EngineInstall, { known: plan, view: newer, onDone: () => {} }))
  assert.ok(withNew.includes('上次安装已完成，正在确认模型是否可用'), withNew)
  assert.ok(withNew.includes('确认安装并使用'), withNew)
  const old = inCore(h(EngineInstall, { known: plan, onDone: () => {} }))
  assert.ok(old.includes('重新检查安装状态'), old)
})

test('安装进度 done 遇 recovery running/failed：停在等待验证 / 显示真实原因与重新验证，不提前当成完成', () => {
  const plan: EnginePlan = { ok: true, label: 'Strata', model: 'qwen3', download_gb: 12, minutes: 5, disk_need_gb: 20, progress: { state: 'done', step: 'wait', text: '' } }
  const running: any = { chat_state: 'blocked', order_rev: 3, recovery: { version: 2, state: 'running', stage: 'verifying', operation_id: 'op1', recommended_action: 'wait' }, sources: [] }
  const htmlRunning = inCore(h(EngineInstall, { known: plan, view: running, onDone: () => {} }))
  assert.ok(htmlRunning.includes('引擎已安装，正在等待验证'), htmlRunning)
  assert.ok(!htmlRunning.includes('>确认安装并使用</button>'), '进度 done 但 operation 仍在 running 时不能当成完成')
  const failed: any = { chat_state: 'blocked', order_rev: 3, recovery: { version: 2, state: 'failed', stage: 'verifying', operation_id: 'op1', reason_code: 'verify_failed', recommended_action: 'retry' }, sources: [] }
  const htmlFailed = inCore(h(EngineInstall, { known: plan, view: failed, onDone: () => {} }))
  assert.ok(htmlFailed.includes('引擎已安装，但验证没有通过'), htmlFailed)
  assert.ok(htmlFailed.includes('验证没有通过，原配置已保留'), htmlFailed)
  assert.ok(htmlFailed.includes('重新验证'), htmlFailed)
  assert.ok(!htmlFailed.includes('>确认安装并使用</button>'), '验证失败提供重新验证，不再触发安装')
})

test('新版目标 choice 请求保留 engine_id / model / 原 choice revision；旧 adopt 继续走兼容路径', () => {
  const ch = { action: 'verify_and_use', source_id: 's1', engine_id: 'e1', model: 'qwen3', revision: 11 }
  assert.deepEqual(choiceRequest(ch, 11), { action: 'verify_and_use', source_id: 's1', engine_id: 'e1', model: 'qwen3', rev: 11 })
  assert.deepEqual(choiceRequest({ action: 'verify_and_use', engine_id: 'e1', model: 'qwen3', revision: 12 }, 12),
    { action: 'verify_and_use', engine_id: 'e1', model: 'qwen3', rev: 12 })
  assert.equal(choiceRequest({ action: 'verify_and_use', revision: 3 }, 3), null, 'verify_and_use 必须带 source_id 或 engine_id')
  assert.equal(choiceRequest({ action: 'adopt', base_url: 'http://127.0.0.1:18099/v1' }, 4), null, 'adopt 由旧版兼容分支处理')
})

test('RecoveryPanel 失败终态带进行中 stage 时不再禁用检查/重试按钮', () => {
  const failed: any = {
    chat_state: 'blocked', order_rev: 7, preferred_id: 's1', active_id: null,
    recovery: { version: 2, state: 'failed', stage: 'verifying', operation_id: 'op1', reason_code: 'verify_failed', recommended_action: 'retry', revision: 7 },
    sources: [{ id: 's1', kind: 'user', enabled: true, availability: 'offline', reason_code: 'network' }],
  }
  const html = inCore(h(RecoveryPanel, { view: failed }))
  assert.ok(html.includes('恢复没有成功'), html)
  const retry = (html.match(/<button[^>]*>[^<]*重试检查[^<]*<\/button>/) ?? [''])[0]
  assert.ok(retry, html)
  assert.ok(!/disabled/.test(retry), `失败后检查按钮必须可点：${retry}`)
})

test('RecoveryPanel 投影 Core 结论：逐项显示离线/凭据原因并可发起原生恢复；旧 Core 明确不支持；付费确认保留双按钮', () => {
  const blocked: any = {
    usable: true, chat_state: 'blocked', chat_reason: 'all_sources_unavailable', preferred_id: 's1', active_id: null, order_rev: 7,
    recovery: { version: 1, state: 'idle', recommended_action: 'inspect_local', revision: 7 },
    sources: [
      { id: 's1', kind: 'user', enabled: true, availability: 'offline', reason_code: 'network' },
      { id: 's2', kind: 'share', enabled: true, availability: 'offline', reason_code: 'owner_offline' },
      { id: 's3', kind: 'user', enabled: true, availability: 'credential_error', reason_code: 'credential_unreadable' },
    ],
  }
  const htmlBlocked = inCore(h(RecoveryPanel, { view: blocked }))
  assert.ok(htmlBlocked.includes('当前没有可以正常回复的模型'), htmlBlocked)
  assert.ok(htmlBlocked.includes('模型服务连接失败'), htmlBlocked)
  assert.ok(htmlBlocked.includes('对方暂时不在线'), htmlBlocked)
  assert.ok(htmlBlocked.includes('凭据读不出来了，需要重新填写'), htmlBlocked)
  assert.ok(htmlBlocked.includes('让 mili 帮我恢复'), htmlBlocked)
  const legacy = inCore(h(RecoveryPanel, { view: { usable: false, sources: [] } as any }))
  assert.ok(legacy.includes('当前服务器版本不支持原生模型恢复'), legacy)
  const paid: any = { ...blocked, chat_reason: 'paid_confirmation_required', needs_paid_confirmation: true, recovery: { version: 1, state: 'blocked', recommended_action: 'inspect_local', revision: 7 } }
  const htmlPaid = inCore(h(RecoveryPanel, { view: paid }))
  assert.ok(htmlPaid.includes('改用付费来源'), htmlPaid)
  assert.ok(htmlPaid.includes('不改用付费来源'), htmlPaid)
})

test('无关的全局恢复失败不劫持安装卡：仍显示确认安装并使用，而不是「验证没有通过 / 重新验证」', () => {
  const plan: EnginePlan = { ok: true, label: 'Strata', model: 'qwen3', download_gb: 12, minutes: 5, disk_need_gb: 20, progress: { state: 'done', step: 'wait', text: '' } }
  const unrelated: any = {
    chat_state: 'blocked', order_rev: 3,
    recovery: { version: 2, action: 'verify_and_use', state: 'failed', stage: 'verifying', operation_id: 'op_other', engine_id: 'e_other', source_id: 's_other', reason_code: 'verify_failed', recommended_action: 'retry' },
    sources: [],
  }
  const html = inCore(h(EngineInstall, { known: plan, view: unrelated, onDone: () => {} }))
  assert.ok(html.includes('上次安装已完成，正在确认模型是否可用'), html)
  assert.ok(html.includes('确认安装并使用'), html)
  assert.ok(!html.includes('引擎已安装，但验证没有通过'), html)
  assert.ok(!html.includes('>重新验证</button>'), html)
  // 安装操作本身失败仍属于本次安装，继续显示真实原因与重新验证。
  const installFailed: any = { ...unrelated, recovery: { ...unrelated.recovery, action: 'install_and_use' } }
  assert.ok(inCore(h(EngineInstall, { known: plan, view: installFailed, onDone: () => {} })).includes('引擎已安装，但验证没有通过'))
})

test('EngineList：Core 拦下的 stopped 引擎即使 actions 里带 start 也不显示启动按钮，并写出 busy/vram 原因', () => {
  const base: Engine = { kind: 'ollama', name: 'Ollama', base_url: '', where: 'local', host: '127.0.0.1', state: 'stopped', models: [], model: null, registered: false, source_id: null, n_ctx: null, note: '', chat_capable: true, actions: ['start'], start_allowed: false, start_blocked: 'busy' }
  const html = inCore(h(EngineList, { engines: [base] }))
  assert.ok(!html.includes('>启动</button>'), html)
  assert.ok(html.includes('已经有别的引擎在运行'), html)
})

test('「仍然安装」在闸门 unsupported 相位可见，并走恢复契约（带 allow_untested），旧 Core 回退安装器后自动继续 verify/start_and_use', () => {
  const src = readFileSync(resolve(process.cwd(), 'src/components/NoModelEntry.tsx'), 'utf8')
  const gate = src.slice(src.indexOf('export function ModelGate()'), src.indexOf('export function GatedComposer'))
  assert.match(gate, /phase === 'choose' \|\| \(phase === 'unsupported' && canForceInstall\(plan\)\)/, 'unsupported 相位也要渲染可强装的安装入口')
  assert.match(gate, /<EngineInstall known=\{plan\} view=\{v\.data\} onDone=\{reload\} onChanged=\{reload\} \/>/)
  const install = src.slice(src.indexOf('export function EngineInstall('), src.indexOf('/** 进聊前的硬闸门'))
  assert.match(install, /recoverModels\(c, \{ \.\.\.base, allow_untested: true \}\)/, '先按恢复契约尝试带 allow_untested 的一次安装')
  assert.match(install, /models\.engine_install/, '旧 Core 不认 allow_untested 字段时回退到安装器启动')
  assert.match(install, /const installedFollow = useCallback/, '装完后发现引擎并用恢复契约继续验证 / 启动')
  assert.match(install, /recoverModels\(c, req\)/)
  assert.match(install, /startAndUse\(c, stopped\.engine_id, recoveryRevision\(viewRef\.current\), RECOVER_MS\)/)

  const plan = { ok: false, fail_code: 'memory_untested' as const, reason: '这台 Mac 统一内存 24 GB', fail_text: '想自己试可以点「仍然安装」', platform: 'macos-arm64', gpu: 'Apple M4' }
  const card = inCore(h(EngineInstall, { known: plan, view: { chat_state: 'blocked', recovery: { version: 2, state: 'idle', recommended_action: 'inspect_local' }, sources: [] }, onDone: () => {} }))
  assert.ok(card.includes('仍然安装（官方没在这么小的内存上测过）'), card)
  assert.ok(card.includes('这台 Mac 统一内存 24 GB'), card)
})
