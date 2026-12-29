// 干什么：模型引擎自动接入的纯逻辑（src/lib/engineSetup.ts，docs/design/onboarding.md §3.1 / §3.3）：autosetup 结果变成一句话、引擎一行怎么写、
//         入口框里粘贴的是什么（契约 4 的四步识别顺序，含 16 位裸口令）、进聊闸门的三个相位、停着的引擎怎么启动、旧 Core 怎么认；
//         外加自动接入 / 启动的请求形状、并发抑制、闸门接线审计及英文文案覆盖。
// 怎么跑（web/ 下）：npx rolldown test/engineSetup.test.ts --file /tmp/engineSetup.test.mjs --platform node && node --test /tmp/engineSetup.test.mjs
// 需要：web/node_modules；不连接 Core；用假 client 验证公开的自动接入操作。
import './env-stub'
import './dom-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { en } from '../src/i18n/en'
import { EngineList, runEngineSetup, startEngine } from '../src/components/NoModelEntry'
import { CoreCtx } from '../src/lib/core'
import { RECOVER_MS } from '../src/lib/modelRecovery'
import { INSTALL_POLL_MS, adoptError, autosetupLine, bareCode, canAdopt, canStart, conciseStartReason, engineCanPlainStart, engineCanStartAndUse, engineConnectMode, engineForDiscoveryAction, engineLabel, engineSub, gatePhase, hasEngineSetup, installPollMs, localActionSourceIds, machineLine, noEngineSetup, normalizeProgress, parseEntryInput, progressPercent, reasonLine, searchingLine, sortEngines, stageLabel, startBlocked, startError, startFailClass, startFailure, startLine, type Engine } from '../src/lib/engineSetup'
import { findCode } from '../src/lib/shareCode'
const JOIN_PREFIX = 'familiar://join#'

const eng = (o: Partial<Engine> = {}): Engine => ({ kind: 'ollama', name: 'Ollama', base_url: 'http://127.0.0.1:11434/v1', where: 'local', host: '127.0.0.1', state: 'running',
  models: ['qwen2.5:7b', 'nomic-embed-text'], model: 'qwen2.5:7b', registered: false, source_id: null, n_ctx: 32768, note: '', ...o })
const vllm = eng({ kind: 'vllm', name: 'vLLM', base_url: 'http://192.168.1.20:8000/v1', where: 'lan', host: '192.168.1.20', models: ['Qwen/Qwen3-32B'], model: 'Qwen/Qwen3-32B' })
const b64u = (s: string | Uint8Array) => Buffer.from(s).toString('base64').replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
const link = (o: unknown) => JOIN_PREFIX + b64u(JSON.stringify(o))
const good = link({ v: 1, t: 'ppt_abc', r: [{ url: 'https://relay.example/h/aaaaaaaaaaaaaaaa', kind: 'relay' }], k: b64u(Uint8Array.from({ length: 32 }, (_, i) => i)), h: 'h1' })

test('autosetup 结果变成一句话', () => {
  assert.equal(autosetupLine({ status: 'ok', adopted: { id: 'u1', name: 'Ollama', model: 'qwen2.5:7b', base_url: 'http://127.0.0.1:11434/v1' }, candidates: [], reason: '' }), '接上了「Ollama · qwen2.5:7b」')
  assert.equal(autosetupLine({ status: 'ok', candidates: [], reason: '' }), '接上了一个模型引擎')
  assert.equal(autosetupLine({ status: 'already', candidates: [], reason: '' }), '已经有可用的模型')
  assert.equal(autosetupLine({ status: 'choose', candidates: [vllm, eng({ where: 'lan', host: '192.168.1.35' })], reason: '' }), '局域网里找到 2 个模型引擎，点一下接上')
  assert.equal(autosetupLine({ status: 'choose', candidates: [vllm], reason: '' }), '局域网里找到 1 个模型引擎，点一下接上')
})

test('没找到：Core 给了原因就用它，没给按找没找局域网写', () => {
  assert.equal(autosetupLine({ status: 'none', candidates: [], reason: 'Ollama 装了但没在运行' }), 'Ollama 装了但没在运行')
  assert.equal(autosetupLine({ status: 'none', candidates: [], reason: '' }), 'Agent Computer 上没找到在运行的模型引擎')
  assert.equal(autosetupLine({ status: 'none' }, true), 'Agent Computer 和局域网里都没找到在运行的模型引擎')
})

test('找到了但自检没过：带上原因（reason，没有就取候选的 note）', () => {
  assert.equal(autosetupLine({ status: 'failed', candidates: [eng({ note: '不支持工具调用' })], reason: 'qwen2.5:7b 不支持工具调用' }), '找到了但没通过检查：qwen2.5:7b 不支持工具调用')
  assert.equal(autosetupLine({ status: 'failed', candidates: [eng(), eng({ note: '不支持工具调用' })], reason: '' }), '找到了但没通过检查：不支持工具调用')
  assert.equal(autosetupLine({ status: 'failed', candidates: [], reason: '' }), '找到了模型引擎，但没通过检查')
})

test('进行中的那句分本机 / 本机加局域网', () => {
  assert.equal(searchingLine(false), '正在查找 Agent Computer 上的模型引擎…')
  assert.equal(searchingLine(true), '正在查找 Agent Computer 和局域网里的模型引擎…')
})

test('引擎一行：名字 · 本机 / 地址，下面写模型或说明', () => {
  assert.equal(engineLabel(eng()), 'Ollama · 本机')
  assert.equal(engineLabel(vllm), 'vLLM · 192.168.1.20')
  assert.equal(engineLabel(eng({ name: '', kind: 'sglang', where: 'lan', host: '10.0.0.8' })), 'SGLang · 10.0.0.8')
  assert.equal(engineSub(eng()), 'qwen2.5:7b')
  assert.equal(engineSub(eng({ model: null })), '引擎运行中，尚未确认可聊天的模型') // 不再从 models[0] 自推聊天候选
  assert.equal(engineSub(eng({ model: null, models: ['nomic-embed-text'], chat_capable: false })), '引擎运行中，但缺少可聊天的模型')
  const stopped = engineSub(eng({ state: 'stopped', models: [], model: null, note: '装了但没在运行（启动：sudo systemctl start vllm.service）；暂未测到模型显存占用，当前空闲 8.5 GB 显存' }))
  assert.equal(stopped, '已安装，未启动')
  assert.doesNotMatch(stopped, /sudo|systemctl|docker start|显存占用|当前空闲/)
  assert.equal(engineSub(eng({ state: 'stopped', models: [], model: null })), '已安装，未启动')
  assert.equal(engineSub(eng({ models: [], model: null })), '引擎运行中，尚未确认可聊天的模型')
  assert.equal(engineSub(eng({ state: 'failed', models: [], model: null })), '启动失败')
})

test('能点「接上」：在跑、有模型、还没登记', () => {
  assert.equal(canAdopt(eng()), true)
  assert.equal(canAdopt(eng({ registered: true })), false)
  assert.equal(canAdopt(eng({ state: 'stopped' })), false)
  assert.equal(canAdopt(eng({ models: [], model: null })), false)
  assert.equal(canAdopt(eng({ models: ['nomic-embed-text'], model: null, chat_capable: false })), false) // 只有 embedding 不接
  assert.equal(canAdopt(eng({ models: ['qwen2.5:7b'], model: null })), false) // 只认 Core 明确选出的聊天模型
})

test('列表顺序：本机在前、在跑的在前，其余不动', () => {
  const stopped = eng({ kind: 'llamacpp', name: 'llama.cpp', state: 'stopped' })
  const lan2 = eng({ where: 'lan', host: '192.168.1.35' })
  assert.deepEqual(sortEngines([vllm, stopped, lan2, eng()]).map(engineLabel), ['Ollama · 本机', 'llama.cpp · 本机', 'vLLM · 192.168.1.20', 'Ollama · 192.168.1.35'])
})

test('platform 是逻辑分组：来源动作不冒充本机，发现行改走精确引擎动作', () => {
  const platform = eng({ engine_id: 'e:strata:127.0.0.1:18099', source_id: 'platform', registered: true, actions: ['verify_and_use'] })
  const own = eng({ engine_id: 'e:ollama:127.0.0.1:11434', source_id: 's-own', registered: true, actions: ['verify_and_use'] })
  const lan = eng({ where: 'lan', source_id: 's-lan' })
  assert.deepEqual([...localActionSourceIds({ engines: [platform, own, lan] })], ['s-own'])
  const action = engineForDiscoveryAction(platform, 's-other')
  assert.equal(action.source_id, null)
  assert.equal(action.engine_id, platform.engine_id, '动作仍精确绑定发现到的引擎实例')
  assert.equal(engineForDiscoveryAction(platform, 'platform').source_id, 'platform', '平台已经在用时保留绑定，显示重新验证')
  const core: any = { info: { state: 'connected' }, request: async () => ({}) }
  const view: any = {
    chat_state: 'ready', active_id: 's-other', preferred_id: 's-other', order_rev: 3,
    recovery: { version: 2, state: 'ready', recommended_action: 'none' },
    sources: [{ id: 'platform', kind: 'platform', enabled: true, availability: 'ready', actions: ['verify_and_use', 'test'] }],
  }
  const html = renderToStaticMarkup(h(CoreCtx.Provider, { value: core }, h(EngineList, { engines: [action], view })))
  assert.match(html, />接入并使用<\/button>/)
  assert.doesNotMatch(html, /切回本机/)
  const active = { ...view, active_id: 'platform', preferred_id: 'platform' }
  const row = (model: string) => renderToStaticMarkup(h(CoreCtx.Provider, { value: core },
    h(EngineList, { engines: [platform], view: { ...active, sources: [{ ...view.sources[0], model }] } })))
  assert.match(row('deepseek-chat'), />接入并使用<\/button>/)
  assert.match(row(platform.model!), />重新验证<\/button>/)
  const exact = engineForDiscoveryAction(platform, 'platform', 'deepseek-chat')
  assert.equal(exact.engine_id, platform.engine_id)
  assert.equal(exact.source_id, null)
})

test('局域网首次接入与本机按钮同名，仍走 adopt', () => {
  const remote = { ...vllm, engine_id: 'e:vllm:192.168.1.20:8000', actions: ['adopt'], chat_capable: true }
  const view = { chat_state: 'ready', recovery: { version: 2, state: 'idle' } }
  assert.equal(engineConnectMode(remote, view), 'adopt')
  const html = renderToStaticMarkup(h(CoreCtx.Provider, { value: {} as any }, h(EngineList, { engines: [remote], view })))
  assert.match(html, />接入并使用<\/button>/)
  assert.doesNotMatch(html, />接上<\/button>/)
})

test('adopt 没存上的原因：error，没有就取没过的那项检查', () => {
  assert.equal(adoptError({ saved: false, error: '这个模型不支持工具调用', checks: [] }), '这个模型不支持工具调用')
  assert.equal(adoptError({ saved: false, checks: [{ id: 'reply', ok: true }, { id: 'tools', ok: false, error: '工具调用没通过' }] }), '工具调用没通过')
  assert.equal(adoptError({ saved: false }), '没接上，再试一次')
})

test('机器一行：有什么写什么', () => {
  assert.equal(machineLine({ gpu_info: 'NVIDIA RTX 4090 24 GB', cpu_cores: 16, mem_gb: 63.7 }), 'NVIDIA RTX 4090 24 GB · 16 核 · 64 GB 内存')
  assert.equal(machineLine({ cpu_cores: 8 }), '8 核')
  assert.equal(machineLine({}), '')
  assert.equal(machineLine(null), '')
})

test('入口框：加入链接（整条、带空白、夹在别的字里）', () => {
  assert.deepEqual(parseEntryInput(good), { kind: 'join', link: good })
  assert.deepEqual(parseEntryInput(`  ${good}\n`), { kind: 'join', link: good })
  assert.deepEqual(parseEntryInput(`加入链接：${good}（5 分钟内有效）`), { kind: 'join', link: good })
  assert.deepEqual(parseEntryInput(JOIN_PREFIX + 'abc'), { kind: 'unknown' }) // 像加入链接但解不开：不当成地址去连
  assert.deepEqual(parseEntryInput(`${good} FAMILIAR-1TC2-CZP1-2XGX-FCD5`), { kind: 'join', link: good }) // 加入链接优先于口令
})

test('入口框：入口地址（http(s):// 开头，或「域名/h/xxx」补上 https）', () => {
  assert.deepEqual(parseEntryInput('https://relay.yoliyoli.uk/h/abcdefghijklmnop/'), { kind: 'url', base: 'https://relay.yoliyoli.uk/h/abcdefghijklmnop' })
  assert.deepEqual(parseEntryInput('relay.yoliyoli.uk/h/abcdefghijklmnop'), { kind: 'url', base: 'https://relay.yoliyoli.uk/h/abcdefghijklmnop' })
  assert.deepEqual(parseEntryInput('http://192.168.1.5:18810'), { kind: 'url', base: 'http://192.168.1.5:18810' })
  assert.deepEqual(parseEntryInput('HTTPS://familiar.example.com'), { kind: 'url', base: 'HTTPS://familiar.example.com' })
})

test('入口框：其他一律认不出', () => {
  for (const s of ['', '   ', '我的服务器', 'relay.yoliyoli.uk', 'ssh root@1.2.3.4', 'https://', 'http://a b', null, undefined])
    assert.deepEqual(parseEntryInput(s), { kind: 'unknown' }, String(s))
})

test('旧 Core：models.list 没有 autosetup 就不出入口；没有方法 / 模块关着的错误不提示', () => {
  assert.equal(hasEngineSetup({}), false)
  assert.equal(hasEngineSetup(null), false)
  assert.equal(hasEngineSetup({ autosetup: { state: 'idle' } }), true)
  assert.equal(noEngineSetup({ code: 'unknown_method' }), true)
  assert.equal(noEngineSetup({ code: 'method_not_found' }), true)
  assert.equal(noEngineSetup({ code: 'module_disabled' }), true)
  assert.equal(noEngineSetup({ code: 'timeout' }), false)
  assert.equal(noEngineSetup(new Error('x')), false)
  assert.equal(noEngineSetup(null), false)
})

// ---- 翻译键覆盖 ----
const read = (f: string) => readFileSync(f, 'utf8')

// 本包（W01）新增的中文文案：代码里直接用中文（构建期换词），英文由 WP-7 统一补进 src/i18n/en.ts。
// 新的中文键必须逐个列在这里——「等 WP-7 补」不等于「谁都不用管」；漏列一条这条测试就红，WP-7 拿这份清单落盘。
const PENDING_EN = new Set([
  '启动',
  '正在启动…',
  '没启动，再试一次',
  '这个版本还不能直接启动引擎，先在系统里手动起一下',
  '使用自己的 API Key',
  '没认出算力口令。它是一整条 …/s#… 的算力链接、FAMILIAR- 开头的那串，或 16 位算力口令。',
])

test('新文案在 en.ts 里都有英文（本包新增的列在 PENDING_EN 交 WP-7 落盘）', () => {
  const en = read('src/i18n/en.ts')
  const files = ['src/lib/engineSetup.ts', 'src/components/NoModelEntry.tsx', 'src/components/FirstOpen.tsx'].map(read).join('\n') + read('src/pages/Models.tsx').match(/function AutoFind[\s\S]*?\n}\n/)![0]
  const keys = [...files.matchAll(/(?<![\w$.])t\('((?:[^'\\\n]|\\.)*)'/g)].map((m) => m[1])
  assert.ok(keys.length > 0, '应解析到引擎配置文案键')
  const hasEnglish = (k: string) => {
    const escaped = k.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
    const quotedValue = `(?:"(?:[^"\\\\]|\\\\.)+"|'(?:[^'\\\\]|\\\\.)+')`
    return new RegExp(`(?:'${escaped}'|"${escaped}")\\s*:\\s*${quotedValue}`).test(en)
  }
  const missing = keys.filter((k) => !hasEnglish(k) && !PENDING_EN.has(k))
  assert.deepEqual(missing, [], '新增文案要么在 en.ts 里，要么列进 PENDING_EN 交给 WP-7')
  // 清单不许留空转项：列了却已经不在代码里，说明清单过期了（新增的又漏列时就靠这条兜住）
  assert.deepEqual([...PENDING_EN].filter((k) => !keys.includes(k)), [], 'PENDING_EN 里有过期的键')
})

test('手动帮配：始终调用 models.recover inspect，不依赖聊天模型；并发抑制、超时按未确认处理、旧 Core 明确不支持', async () => {
  const calls: unknown[] = []
  let reject!: (error: unknown) => void
  let resolve!: (value: unknown) => void
  const c = { request: (method: string, params: unknown, timeout: number) => {
    calls.push([method, params, timeout])
    return new Promise((ok, fail) => { resolve = ok; reject = fail })
  } } as any
  const first = runEngineSetup(c, false)
  await runEngineSetup(c, true)
  assert.deepEqual(calls, [['models.recover', { action: 'inspect' }, RECOVER_MS]], '正在检查时不叠请求')
  reject({ code: 'timeout' })
  const out = await first
  assert.equal(out.kind, 'uncertain')
  assert.equal(out.ok, false)
  const retry = runEngineSetup(c, true)
  assert.deepEqual(calls.at(-1), ['models.recover', { action: 'inspect' }, RECOVER_MS])
  assert.equal(calls.length, 2)
  reject({ code: 'unknown_method' })
  const legacy = await retry // 旧 Core 不支持时明确返回 unsupported，不抛错、不伪造成功
  assert.equal(legacy.kind, 'unsupported')
  assert.equal(legacy.ok, false)
  const third = runEngineSetup(c, true)
  resolve({ ok: true, state: 'awaiting_confirmation', stage: 'awaiting_confirmation', choices: [{ action: 'start_and_use', engine_id: 'e1' }] })
  const awaiting = await third
  assert.equal(awaiting.kind, 'awaiting')
  assert.equal(awaiting.ok, false)
})

test('安装推理引擎：什么时候显示、按钮上的字（估算和进度由 Core 写好）', async () => {
  const { showInstall, installTitle } = await import('../src/lib/engineSetup')
  const plan = { ok: true, download_gb: 69, disk_need_gb: 84, minutes: 77, text: '要下载约 69 GB' }
  assert.equal(showInstall(plan), true)
  assert.equal(showInstall({ ...plan, already_running: true }), false)
  assert.equal(showInstall({ ok: false, reason: '这台机器没有 NVIDIA 显卡' }), false) // 没显卡：不给这个入口，只有填 key / 口令
  assert.equal(showInstall({ ok: false, progress: { state: 'running', step: 'model', text: '已下 3.0 / 69 GB' } }), true) // 在装：计划变了也照样显示进度
  assert.equal(showInstall({ ...plan, progress: { state: 'done', step: 'wait', text: '' } }), true) // 历史 done 不再藏掉按钮/造成空状态
  assert.equal(showInstall(null), false)
  assert.equal(installTitle(plan, 'idle'), '安装推理引擎（约 77 分钟、占 84 GB）')
  assert.equal(installTitle({ ok: true }, undefined), '安装推理引擎')
  assert.equal(installTitle(plan, 'failed'), '重试安装（接着已下好的继续）')
})

test('安装推理引擎：装不了时给分类好的原因和下一步；一块显卡都没有的机器不出现', async () => {
  const { showUnavailable, canForceInstall, failureLine, unavailableLine, showInstall, hasGpu } = await import('../src/lib/engineSetup')
  const mac24 = { ok: false, fail_code: 'memory_untested', reason: '这台 Mac 统一内存 24 GB', fail_text: '想自己试可以点「仍然安装」', platform: 'macos-arm64', gpu: 'Apple M4' }
  assert.equal(showInstall(mac24), false)
  assert.equal(showUnavailable(mac24), true)
  assert.equal(canForceInstall(mac24), true) // 只有「官方没实测过」这一类给「仍然安装」，别的原因点了也没用
  assert.equal(canForceInstall({ ...mac24, fail_code: 'memory' }), false)
  const unavailable = unavailableLine(mac24)
  assert.ok(unavailable.includes(mac24.reason))
  assert.ok(unavailable.includes(mac24.fail_text))
  assert.equal(showUnavailable({ ok: false, fail_code: 'gpu_unsupported', reason: '没检测到 Strata 支持的显卡', fail_text: '改用云 API', platform: 'linux-x86_64', gpu: '' }), false) // 普通云主机：只留填 key / 口令
  assert.equal(showUnavailable({ ok: false, fail_code: 'gpu_unsupported', reason: 'AMD 显卡不在支持清单里', fail_text: '改用云 API', platform: 'windows-x86_64', gpu: '' }), false)
  assert.equal(showUnavailable({ ok: false, fail_code: 'gpu_unsupported', reason: '这台 Mac 是 Intel 芯片', fail_text: '改用云 API', platform: 'macos-arm64', gpu: '' }), true) // Mac 装不了要说清楚
  assert.equal(showUnavailable({ ok: false, fail_code: 'os_version', reason: 'macOS 14 太旧', fail_text: '升级系统', platform: 'macos-arm64', gpu: 'Apple M2' }), true)
  assert.equal(showUnavailable({ ok: false, fail_code: 'manual_model', reason: 'Intel Arc 要自己准备权重', fail_text: '改用云 API', platform: 'linux-x86_64', gpu: 'Arc A770' }), true)
  assert.equal(showUnavailable({ ok: false, fail_code: 'unknown', reason: 'x' }), false)
  assert.equal(showUnavailable({ ok: true }), false)
  assert.equal(showUnavailable(null), false)
  const failure = { text: '', error: '磁盘只剩 20 GB', fail_text: '清出磁盘空间后重试' }
  assert.ok(failureLine(failure).includes(failure.error))
  assert.ok(failureLine(failure).includes(failure.fail_text))
  assert.equal(failureLine({ text: '', error: '没装成，清出磁盘空间后重试', fail_text: '清出磁盘空间后重试' }), '没装成，清出磁盘空间后重试') // 原因里已经带了下一步：不重复
  assert.equal(failureLine({ text: '', error: '老 Core 没有分类', fail_text: null }), '老 Core 没有分类')
  assert.equal(failureLine(null), '')
  assert.equal(hasGpu({ has_gpu: true, has_nvidia: false }), true) // AMD / Apple 芯片
  assert.equal(hasGpu({ has_nvidia: true }), true) // 旧 Core 只报 has_nvidia
  assert.equal(hasGpu({ has_gpu: false, has_nvidia: true }), false)
  assert.equal(hasGpu(null), false)
})

// 真实回归：完整分享链接必须先分流，不能当 Core 地址导航并丢掉 # 后的口令。
test('分享口令和链接走算力接收，绝不作为登录地址', () => {
  const code = 'FAMILIAR-1TC2-CZP1-2XGX-FCD5'
  for (const input of [code, `https://familiar.yoliyoli.uk/s#${code}&amt=10M`, `朋友发来的口令：${code}`]) {
    assert.deepEqual(parseEntryInput(input), { kind: 'share', code })
  }
  assert.deepEqual(parseEntryInput('https://user:secret@example.com'), { kind: 'unknown' })
})

// ---- 契约 4 第 4 步（D11）：16 位裸口令 ----

const BARE = 'K3M7X7QAP2WD4HRB'
const CANON = 'FAMILIAR-K3M7-X7QA-P2WD-4HRB'

test('16 位裸口令：整段去分隔符恰 16 位就认，规范成 FAMILIAR-XXXX-XXXX-XXXX-XXXX', () => {
  for (const input of [BARE, BARE.toLowerCase(), 'k3m7-x7qa-p2wd-4hrb', 'k3m7 x7qa p2wd 4hrb', '  k3m7_x7qa_p2wd_4hrb  ', 'k3m7‐x7qa－p2wd−4hrb'])
    assert.deepEqual(parseEntryInput(input), { kind: 'share', code: CANON }, JSON.stringify(input))
  assert.equal(bareCode(BARE), CANON)
  // 归一化与 codes.generated 同一套：O 折 0、I / L 折 1
  assert.equal(bareCode('K3M7X7QAP2WD4HRO'), 'FAMILIAR-K3M7-X7QA-P2WD-4HR0')
  assert.equal(bareCode('K3M7X7QAP2WD4HRL'), 'FAMILIAR-K3M7-X7QA-P2WD-4HR1')
  assert.equal(bareCode('K3M7X7QAP2WD4HRI'), 'FAMILIAR-K3M7-X7QA-P2WD-4HR1')
})

test('16 位裸口令：纯数字 / 位数不对 / 有字母表外的字符 一律不认（银行卡、运单号不误判）', () => {
  for (const input of ['1234567890123456', '1234-5678-9012-3456', '1234 5678 9012 3456'])
    assert.deepEqual(parseEntryInput(input), { kind: 'unknown' }, input) // 16 位纯数字：认成口令就等于把卡号当口令
  for (const input of ['K3M7X7QAP2WD4HR', 'K3M7X7QAP2WD4HRBB', 'K3M7X7QAP2WD4HRU', 'K3M7X7QAP2WD4HR!', '口令K3M7X7QAP2WD4HR', 'K3M7X7QAP2WD4HRB。'])
    assert.deepEqual(parseEntryInput(input), { kind: 'unknown' }, input) // 整段才算：夹在字里 / 位数不对不认
  assert.equal(bareCode(''), null)
  assert.equal(bareCode(null), null)
  assert.equal(bareCode(undefined), null)
})

// 折叠在前、判纯数字在后（同 macos/Sources/PamMac/FirstOpen.swift 的 bareCode、Android ShareCode.bare）：
// 先判纯数字、后折叠会让「折完就是 16 位纯数字」的输入漏过去，把银行卡号 / 运单号当口令兑换。
test('16 位裸口令：先折 O/I/L 再判纯数字——折完是纯数字的一律不认（与 macOS / Android 同一顺序）', () => {
  for (const input of ['OOOOOOOOOOOOOOOO', 'OOOO-OOOO-OOOO-OOOO', 'oooo oooo oooo oooo', '123456789012345o', '123456789012345O', '123456789012345I', '123456789012345L'])
    assert.deepEqual(parseEntryInput(input), { kind: 'unknown' }, input) // 折完是 16 位纯数字：不是口令
  assert.equal(bareCode('OOOOOOOOOOOOOOOO'), null)
  assert.equal(bareCode('123456789012345o'), null)
})

test('16 位裸口令：先折后判不影响真口令——小写 + 易混字符抄错仍归一', () => {
  // K0M1-X7QA-P2WD-4HRB 抄成 O / I 之后（O→0、I→1）：折完仍是合法 16 位、不是纯数字
  assert.equal(bareCode('komix7qap2wd4hrb'), 'FAMILIAR-K0M1-X7QA-P2WD-4HRB')
  assert.equal(bareCode('KOMIX7QAP2WD4HRB'), 'FAMILIAR-K0M1-X7QA-P2WD-4HRB')
  assert.equal(bareCode('K0M1-X7QA-P2WD-4HRB'), 'FAMILIAR-K0M1-X7QA-P2WD-4HRB')
  assert.equal(bareCode('KLm1x7qap2wd4hrb'), 'FAMILIAR-K1M1-X7QA-P2WD-4HRB') // L 也折 1
  assert.deepEqual(parseEntryInput('komi x7qa p2wd 4hrb'), { kind: 'share', code: 'FAMILIAR-K0M1-X7QA-P2WD-4HRB' })
})

test('契约 4 的识别顺序：加入链接 → 带前缀口令 → 地址 → 裸口令，一步不越位', () => {
  assert.deepEqual(parseEntryInput(`${good} ${BARE}`), { kind: 'join', link: good }) // ① 先认加入链接
  assert.deepEqual(parseEntryInput(`朋友说 ${CANON} 给你用`), { kind: 'share', code: CANON }) // ② 带前缀的（夹在话里也认）
  assert.deepEqual(parseEntryInput('https://relay.yoliyoli.uk/h/k3m7x7qap2wd4hrb'), { kind: 'url', base: 'https://relay.yoliyoli.uk/h/k3m7x7qap2wd4hrb' }) // ③ 地址先于裸口令
  assert.deepEqual(parseEntryInput(BARE), { kind: 'share', code: CANON }) // ④ 最后才是裸本体
  // 契约 4：严禁放宽 findCode —— 自由文本 / 剪贴板扫描仍然只认带前缀的
  assert.equal(findCode(BARE), null)
  assert.equal(findCode('k3m7-x7qa-p2wd-4hrb'), null)
  assert.equal(findCode(CANON), CANON)
})

// ---- 停着的引擎：启动（models.engine_start）----

test('停着的引擎：Core 说 auto_start 才给「启动」，起不来的诊断收成一句人话', () => {
  assert.equal(canStart(eng({ state: 'stopped', auto_start: true })), true)
  assert.equal(canStart(eng({ state: 'stopped', auto_start: false })), false)
  assert.equal(canStart(eng({ state: 'stopped' })), false) // 老 Core 没有 auto_start：不给按钮（点了也必失败）
  assert.equal(canStart(eng({ auto_start: true })), false) // 在跑的走「接上」
  assert.equal(startBlocked(eng({ state: 'stopped', auto_start: false, auto_start_reason: '需要约 9 GB 显存，空闲 2 GB' })), '显存不够跑这个模型，换个小一点的')
  assert.equal(startBlocked(eng({ state: 'stopped', auto_start: true })), '')
  assert.equal(startBlocked(eng({ state: 'stopped' })), '')
  assert.equal(startBlocked(eng({ auto_start: false, auto_start_reason: 'x' })), '')
  assert.equal(startError({ started: false, auto_start_reason: '已经有 Ollama 在运行，不自动再启动一个' }), '已经有别的引擎在运行，等它停下来再试')
  assert.equal(startError({ started: false, reason: '没有这个引擎' }), '没有这个引擎')
  assert.equal(startError({ started: false }), '')
  assert.equal(startError(null), '')
})

test('启动请求：只报是哪一台（停着的引擎 base_url 是空串，按 kind + host 认），Core 拦下来时说原因', async () => {
  const calls: unknown[] = []
  let reply: Record<string, unknown> = { started: true, state: 'running' }
  const c = { request: (method: string, params: unknown, timeout: number) => {
    calls.push([method, params, timeout])
    return Promise.resolve(reply)
  } } as any
  const stopped = eng({ state: 'stopped', base_url: '', models: [], model: null, auto_start: true, note: '装了，但没在运行' })
  assert.equal(await startEngine(c, stopped), '')
  assert.deepEqual(calls.at(-1), ['models.engine_start', { kind: 'ollama' }, 120_000])
  reply = { started: false, auto_start_reason: '需要约 9 GB 显存，空闲 2 GB' } // 资源不够：Core 先拦下来，防 OOM
  assert.equal(await startEngine(c, stopped), '显存不够跑这个模型，换个小一点的')
  reply = { started: true, state: 'stopped' } // 回 started 但状态还是停着：按没起来说
  assert.equal(await startEngine(c, stopped), '没启动，再试一次')
  const offline = { request: () => Promise.reject({ code: 'unknown_method' }) } as any
  assert.equal(await startEngine(offline, stopped), '这个版本还不能直接启动引擎，先在系统里手动起一下')
  const broken = { request: () => Promise.reject(new Error('connection lost')) } as any
  assert.ok((await startEngine(broken, stopped)).length > 0)
})

// ---- 进聊闸门的三个相位（BUG-45 / D4）----

test('闸门相位：checking → unsupported | choose', () => {
  // 还没问完：不下结论
  assert.equal(gatePhase(null, null), 'checking')
  // 能装：主按钮「帮我装一个」
  const installable = { ok: true, minutes: 77, disk_need_gb: 84, text: '要下载约 69 GB' }
  assert.equal(gatePhase(installable, null), 'choose')
  assert.equal(gatePhase(installable, { engines: [] }), 'choose')
  // 探到引擎（含没在跑的）：有得选
  assert.equal(gatePhase(null, { engines: [eng()] }), 'choose')
  assert.equal(gatePhase({ ok: false, fail_code: 'gpu_unsupported' as const, reason: '没检测到显卡', platform: 'linux-x86_64' }, { engines: [eng({ state: 'stopped', auto_start: true })] }), 'choose')
  // 装不了又没引擎：直出显卡原因 + 直达 API Key
  const mac = { ok: false, fail_code: 'memory' as const, reason: '这台 Mac 内存 8 GB，放不下模型', fail_text: '改用 API', platform: 'macos-arm64', gpu: 'Apple M2' }
  assert.equal(gatePhase(mac, null), 'unsupported') // 有明确原因：不用等 discover
  assert.equal(gatePhase(mac, { engines: [] }), 'unsupported')
  // 没有原因（无显卡云主机）：等 discover 回来再定，期间只摆次级入口
  const cloud = { ok: false, fail_code: 'gpu_unsupported' as const, reason: '', platform: 'linux-x86_64', gpu: '' }
  assert.equal(gatePhase(cloud, null), 'checking')
  assert.equal(gatePhase(cloud, { engines: [] }), 'unsupported')
  // 装完了 / 早就有引擎在跑：也算有得选
  assert.equal(gatePhase({ ok: true, already_running: true }, { engines: [] }), 'choose')
  assert.equal(gatePhase({ ok: false, progress: { state: 'done', step: 'wait', text: '' } }, { engines: [] }), 'choose')
})

// ---- 闸门接线审计（门禁：D4 常驻退路、engine_install 而非 autosetup、不得调 onboarding.complete）----

const src = (p: string) => readFileSync(p, 'utf8')
/** 剥掉注释（同行 / 整块）：审计只认代码，不认「注释里写了就有」 */
const strip = (s: string) => s.replace(/\/\*[\s\S]*?\*\//g, '').split('\n').map((l) => l.replace(/(^|[^:])\/\/.*$/, '$1')).join('\n')
/** 抠出一个顶层函数的体：到下一条顶层 `export function` / `const` 为止 */
function bodyOf(code: string, decl: string): string {
  const at = code.indexOf(decl)
  if (at < 0) return ''
  const rest = code.slice(at + decl.length)
  const end = rest.search(/\nexport function |\nconst NO_ENGINES/)
  return end < 0 ? rest : rest.slice(0, end)
}

test('ModelGate 接线：并发拉 engine_plan + discover，启动/接上/装机各有出口，且绝不调 onboarding.complete', () => {
  const file = strip(src('src/components/NoModelEntry.tsx'))
  const gate = bodyOf(file, 'export function ModelGate()')
  assert.ok(gate, '应能抠出 ModelGate 的函数体')
  assert.match(gate, /models\.engine_plan/) // 这台机器能装什么
  assert.match(gate, /models\.discover/) // 已经装好什么（含没在跑的）
  assert.match(gate, /gatePhase\(/) // checking → unsupported | choose
  assert.match(gate, /<EngineList /) // 在跑的「接上」/ 停着的「启动」
  assert.match(gate, /<EngineInstall [^>]*known=\{plan\}/) // 「帮我装一个」复用闸门已经问到的计划，不再问第二遍
  assert.doesNotMatch(gate, /onboarding\.complete/) // 严禁：模型配没配好只看 models.list
  assert.doesNotMatch(gate, /models\.autosetup|runEngineSetup/) // 闸门不接 autosetup（那是就绪页 / 聊天条的事）
  assert.doesNotMatch(gate, /<details/) // D4：两个次级入口常驻，不折进 details
  assert.match(gate, /使用自己的 API Key/)
  assert.match(gate, /粘贴朋友给的算力链接/)
  assert.match(gate, /pendingToAsk\(\)/) // 已有待确认口令：先弹 ShareAccept
  assert.match(gate, /parseEntryInput\(/) // 契约 4 的四步识别（含 16 位裸口令）
  // 「帮我装一个」只走 models.engine_install；「启动」只走 models.engine_start，且不把命令交给前端
  const install = bodyOf(file, 'export function EngineInstall(')
  assert.match(install, /models\.engine_install/)
  assert.match(file, /'models\.engine_start'/)
  const list = bodyOf(file, 'export function EngineList(')
  assert.match(list, /canStart\(/) // 停着的才给「启动」
  assert.match(list, /startBlocked\(/) // auto_start === false：auto_start_reason 写在那一行下面
  assert.match(list, /finishStarted\(/) // 完成/刷新统一收口（新版不在进程 running 时提前触发）
  assert.match(list, /if \(!hasRecoveryContract\(view\)\)/) // 旧 Core 仅由进程就绪完成启动；新版只刷新引擎事实
  // auto_start 的判定本身在 lib（有单测），组件只消费
  assert.match(strip(src('src/lib/engineSetup.ts')), /auto_start/)
  assert.doesNotMatch(file, /start_cmd/) // 停着引擎的启动命令不落到前端手里（BUG-41：Core 只按白名单组装）
})

// ---- install_progress 的量化进度（契约：text 之外新增 8 个可选字段，缺就是 None）----
// 原始 dict 来自脚本写进日志的 JSON：可能缺字段、可能把数字写成字符串、可能被写坏。规整函数是前端唯一入口 —— 组件不许自己 parse。

const RAW_KEYS = ['percent', 'done_gb', 'total_gb', 'mbps', 'eta_min', 'step_index', 'step_total', 'stage'] as const

test('进度规整：8 个字段全缺时全是 undefined（不是 0）', () => {
  const p = normalizeProgress({ state: 'running', step: 'download', text: '正在下载' })
  for (const k of RAW_KEYS) assert.equal(p[k], undefined, k)
  assert.equal(p.state, 'running')
  assert.equal(p.step, 'download')
  assert.equal(p.text, '正在下载')
})

test('进度规整：字符串数字变数字（脚本把数字写成 "3.5" 这种）', () => {
  const p = normalizeProgress({ state: 'running', step: 'model', text: '', percent: '42', done_gb: ' 3.5 ', total_gb: '69', mbps: '11.2', eta_min: '7', step_index: '2', step_total: '5', stage: 'model' })
  assert.equal(p.percent, 42)
  assert.equal(p.done_gb, 3.5)
  assert.equal(p.total_gb, 69)
  assert.equal(p.mbps, 11.2)
  assert.equal(p.eta_min, 7)
  assert.equal(p.step_index, 2)
  assert.equal(p.step_total, 5)
  assert.equal(p.stage, 'model')
})

test('进度规整：percent 越界夹到 0–100', () => {
  const p = (v: unknown) => normalizeProgress({ state: 'running', step: '', text: '', percent: v }).percent
  assert.equal(p(130), 100)
  assert.equal(p('250'), 100)
  assert.equal(p(-20), 0)
  assert.equal(p(0), 0) // 真有 0%：不换成 undefined
  assert.equal(p(100), 100)
  assert.equal(p(37.5), 37.5)
})

test('进度规整：done_gb > total_gb 时按 total 封顶', () => {
  const over = normalizeProgress({ state: 'running', step: 'model', text: '', done_gb: 80, total_gb: 69 })
  assert.equal(over.done_gb, 69)
  assert.equal(over.total_gb, 69)
  // 只有 done、没有 total：total 未知不等于 0，done 原样留着（进度条那步自会回 undefined）
  assert.equal(normalizeProgress({ done_gb: 80 }).done_gb, 80)
  assert.equal(progressPercent(over), 100)
})

test('进度规整：NaN / Infinity / 垃圾值一律丢弃', () => {
  for (const bad of [NaN, Infinity, -Infinity, 'NaN', 'Infinity', '-Infinity', '', '  ', 'abc', null, true, {}, []]) {
    const p = normalizeProgress({ state: 'running', step: '', text: '', percent: bad, done_gb: bad, total_gb: bad, mbps: bad, eta_min: bad, step_index: bad, step_total: bad, stage: bad })
    for (const k of RAW_KEYS) assert.equal(p[k], undefined, `${k} ← ${String(bad)}`)
  }
  // 负数的大小 / 速率 / 分钟没有任何意义：当没给（不是夹成 0）
  assert.equal(normalizeProgress({ done_gb: -3, mbps: -1, eta_min: -5 }).done_gb, undefined)
  assert.equal(normalizeProgress({ mbps: -1 }).mbps, undefined)
  assert.equal(normalizeProgress({ eta_min: -5 }).eta_min, undefined)
})

test('进度规整：认不出的 stage 丢掉（不原样透传脚本字符串）', () => {
  const st = (v: unknown) => normalizeProgress({ stage: v }).stage
  for (const s of ['detect', 'plan', 'download', 'model', 'unit', 'wait', 'done']) assert.equal(st(s), s)
  for (const s of ['Downloading', 'download ', 'unknown', '', 'done!', 42, null, undefined, {}]) assert.equal(st(s), undefined, String(s))
})

test('进度规整：原始 dict 是 null / undefined / 非对象时回空进度，且绝不抛', () => {
  for (const raw of [null, undefined, 'running', 42, true, [], [{}], () => 1]) {
    let p
    assert.doesNotThrow(() => { p = normalizeProgress(raw) }, String(raw))
    assert.equal(p!.state, 'idle', String(raw))
    assert.equal(p!.step, '', String(raw))
    assert.equal(p!.text, '', String(raw))
    for (const k of RAW_KEYS) assert.equal(p![k], undefined, `${k} ← ${String(raw)}`)
  }
})

test('进度规整：state / fail_code 也按白名单认（认不出的不落成非法枚举）', () => {
  assert.equal(normalizeProgress({ state: 'done' }).state, 'done')
  assert.equal(normalizeProgress({ state: 'Downloading' }).state, 'idle')
  assert.equal(normalizeProgress({ state: 'running', fail_code: 'network' }).fail_code, 'network')
  assert.equal(normalizeProgress({ state: 'failed', fail_code: 'nope' }).fail_code, null)
  assert.equal(normalizeProgress({ state: 'running', error: 'e', fail_text: 'n' }).fail_text, 'n')
})

// ---- 两个派生量：阶段名、进度百分比 ----

test('stageLabel：detect/plan → 准备，download/model → 下载引擎与模型，unit → 装配，wait → 等待就绪，done → 完成', () => {
  assert.equal(stageLabel('detect'), '准备')
  assert.equal(stageLabel('plan'), '准备')
  assert.equal(stageLabel('download'), '下载引擎与模型')
  assert.equal(stageLabel('model'), '下载引擎与模型')
  assert.equal(stageLabel('unit'), '装配')
  assert.equal(stageLabel('wait'), '等待就绪')
  assert.equal(stageLabel('done'), '完成')
  // 没有 / 认不出：空串（这一行不显示），不显示英文码
  assert.equal(stageLabel(undefined), '')
  assert.equal(stageLabel(null), '')
  assert.equal(stageLabel('Downloading'), '')
})

test('progressPercent：有 percent 用它；只有 gb 就换算；都没有 undefined（流动条，不是 0）', () => {
  assert.equal(progressPercent({ percent: 42, done_gb: 10, total_gb: 20 }), 42) // 有 percent 时以它为准
  assert.equal(progressPercent({ done_gb: 34.5, total_gb: 69 }), 50)
  assert.equal(progressPercent({ done_gb: 0, total_gb: 69 }), 0) // 真·0%：算得出来就是 0
  assert.equal(progressPercent({ done_gb: 10 }), undefined) // 只有已下、不知道总量
  assert.equal(progressPercent({ total_gb: 69 }), undefined) // 只有总量、不知道已下
  assert.equal(progressPercent({ total_gb: 0, done_gb: 0 }), undefined) // 分母 0：不拿 0 假装有进度
  assert.equal(progressPercent({ percent: null, done_gb: null, total_gb: null }), undefined)
  assert.equal(progressPercent({}), undefined)
  assert.equal(progressPercent(null), undefined)
  assert.equal(progressPercent(undefined), undefined)
  assert.equal(progressPercent({ percent: 130 }), 100) // 直接塞对象（没走规整）也夹紧
  assert.equal(progressPercent({ percent: NaN, done_gb: 1, total_gb: 4 }), 25) // NaN 当没给，退到 gb 换算
})

// ---- models.engine_start：ok / starting / reason 三种文案 ----

test('engine_start 结果映射：busy / vram / 其它字符串 各一句话', () => {
  assert.equal(startLine({ ok: false, reason: 'busy' }), '已经有别的引擎在运行，等它停下来再试')
  assert.equal(startLine({ ok: false, reason: 'vram' }), '显存不够跑这个模型，换个小一点的')
  assert.equal(startLine({ ok: false, reason: '没有这个引擎' }), '没有这个引擎') // 其余字符串：Core 写什么就显示什么
  assert.equal(startLine({ ok: true, starting: true }), '正在启动…')
  assert.equal(startLine({ ok: true }), '正在启动…') // 只回 ok、没回 starting
  // 老 Core 的形状（started / state / auto_start_reason）仍然兜得住
  assert.equal(startLine({ started: false, auto_start_reason: '已经有 Ollama 在运行，不自动再启动一个' }), '已经有别的引擎在运行，等它停下来再试')
  assert.equal(startLine({ started: false }), '没启动，再试一次')
  assert.equal(startLine({ ok: false, reason: '  busy  ' }), '已经有别的引擎在运行，等它停下来再试') // 带空白也认
  assert.equal(startLine(null), '没启动，再试一次')
  assert.equal(startLine(undefined), '没启动，再试一次')
})

// ---- 轮询节奏：默认落在 2–3 秒，可传参覆盖，调用形状不变 ----

test('轮询间隔：默认 2500ms，可传参覆盖，调用方照旧用 INSTALL_POLL_MS 就拿到新默认值', () => {
  assert.equal(INSTALL_POLL_MS, 2500)
  assert.ok(INSTALL_POLL_MS >= 2000 && INSTALL_POLL_MS <= 3000, '默认值要落在 2–3 秒区间')
  assert.equal(installPollMs(), INSTALL_POLL_MS)
  assert.equal(installPollMs(undefined), INSTALL_POLL_MS)
  assert.equal(installPollMs(null), INSTALL_POLL_MS)
  assert.equal(installPollMs(1000), 1000) // 想更密就传自己的
  assert.equal(installPollMs(4000.4), 4000) // 小数取整
  for (const bad of [0, -1, NaN, Infinity, -Infinity]) assert.equal(installPollMs(bad), INSTALL_POLL_MS, String(bad))
})

// ---- start_allowed / start_blocked：Core 的 start_verdict 把「自动拉起」和「手动点启动」拆成两条路（契约新增字段）----

test('停着的引擎：start_allowed 放行也给「启动」（auto_start 更严，不能只认它）', () => {
  // 权重还没扫到：自动那条 false、手动那条 true —— 这种引擎在端上必须还有按钮
  assert.equal(canStart(eng({ state: 'stopped', auto_start: false, start_allowed: true })), true)
  assert.equal(canStart(eng({ state: 'stopped', auto_start: true, start_allowed: false })), true) // 自动能起当然也能手动
  assert.equal(canStart(eng({ state: 'stopped', auto_start: false, start_allowed: false })), false)
  assert.equal(canStart(eng({ state: 'running', start_allowed: true })), false) // 在跑的走「接上」
  // 老 Core 两个字段都不给：口径不变（只认 auto_start）
  assert.equal(canStart(eng({ state: 'stopped', auto_start: false })), false)
  assert.equal(canStart(eng({ state: 'stopped', auto_start: true })), true)
})

test('start_blocked：放行时不写「起不来」，拒绝时只显示稳定短文案', () => {
  // 手动放行：auto_start_reason 说的是「自动拉起」那条路的事，别再写在行下面
  assert.equal(startBlocked(eng({ state: 'stopped', auto_start: false, start_allowed: true, auto_start_reason: '还没扫到权重' })), '')
  // 拒绝：Core 同时给了探针数字，也只显示稳定原因
  const measured = 'ENTRY 的模型约 9 GB，实测空闲显存 2 GB，放不下'
  assert.equal(startBlocked(eng({ state: 'stopped', auto_start: false, start_allowed: false, start_blocked: 'vram', auto_start_reason: measured })), '显存不够跑这个模型，换个小一点的')
  // 只有码：换成 i18n 的一句话（英文构建也要有话说）
  assert.equal(startBlocked(eng({ state: 'stopped', auto_start: false, start_allowed: false, start_blocked: 'busy' })), '已经有别的引擎在运行，等它停下来再试')
  assert.equal(startBlocked(eng({ state: 'stopped', auto_start: false, start_allowed: false, start_blocked: 'vram' })), '显存不够跑这个模型，换个小一点的')
  assert.equal(startBlocked(eng({ state: 'stopped', auto_start: false, start_allowed: false, start_blocked: '契约外的理由' })), '契约外的理由')
  // 老 Core（没有稳定码）：同样收成短原因；命令和“未知占用”不显示
  assert.equal(startBlocked(eng({ state: 'stopped', auto_start: false, auto_start_reason: '需要约 9 GB 显存，空闲 2 GB' })), '显存不够跑这个模型，换个小一点的')
  assert.equal(conciseStartReason('启动：sudo systemctl start qwen35-vllm.service'), '')
  assert.equal(conciseStartReason('docker start paper-ollama-18300'), '')
  assert.equal(conciseStartReason('暂未测到模型显存占用，当前空闲 8.5 GB 显存'), '')
  assert.equal(startBlocked(eng({ state: 'stopped', auto_start: true })), '')
  assert.equal(startBlocked(eng({ auto_start: false, auto_start_reason: 'x' })), '')
})

test('reasonLine：拒绝码换一句话，契约外的原文照旧（startLine 与 startBlocked 共用同一套）', () => {
  assert.equal(reasonLine('busy'), '已经有别的引擎在运行，等它停下来再试')
  assert.equal(reasonLine('vram'), '显存不够跑这个模型，换个小一点的')
  assert.equal(reasonLine('  busy  '), '已经有别的引擎在运行，等它停下来再试')
  assert.equal(reasonLine('没有这个引擎'), '没有这个引擎') // 其余字符串：Core 写什么显示什么
  assert.equal(reasonLine(''), '')
  assert.equal(reasonLine(null), '')
  assert.equal(reasonLine(undefined), '')
})


test('外部引擎普通启动：Core 显式 actions:["start"] 转原 models.engine_start，旧 Core 无 actions 保留 start_allowed / auto_start', () => {
  const ext = eng({ state: 'stopped', chat_capable: true, actions: ['start'] })
  assert.equal(canStart(ext), true)
  assert.equal(engineCanPlainStart(ext), true)
  assert.equal(engineCanStartAndUse(ext), false, '普通启动不是恢复原子操作')
  assert.equal(startBlocked(ext), '')
  const rec = eng({ state: 'stopped', chat_capable: true, actions: ['start_and_use'] })
  assert.equal(engineCanStartAndUse(rec), true)
  assert.equal(engineCanPlainStart(rec), false)
  // 旧 Core 没有任何 actions 时口径不变
  assert.equal(canStart(eng({ state: 'stopped', auto_start: true })), true)
  assert.equal(canStart(eng({ state: 'stopped', auto_start: false, start_allowed: true })), true)
  assert.equal(canStart(eng({ state: 'stopped', auto_start: false })), false)
  assert.equal(engineCanPlainStart(eng({ state: 'stopped', auto_start: true })), false)
})

test('Core 判定手动启动被拦（start_allowed=false）时，即使 actions 里残留 ["start"] 也不放行且显示 busy/vram 原因', () => {
  const blocked = eng({ state: 'stopped', chat_capable: true, actions: ['start'], start_allowed: false, start_blocked: 'busy' })
  assert.equal(canStart(blocked), false)
  assert.equal(engineCanPlainStart(blocked), false)
  assert.equal(engineConnectMode(blocked), null)
  assert.equal(startBlocked(blocked), '已经有别的引擎在运行，等它停下来再试')
  const vram = eng({ state: 'stopped', chat_capable: true, actions: ['start'], start_allowed: false, start_blocked: 'vram' })
  assert.equal(startBlocked(vram), '显存不够跑这个模型，换个小一点的')
  assert.equal(engineCanStartAndUse(eng({ state: 'stopped', chat_capable: true, actions: ['start_and_use'], start_allowed: false })), false)
})

test('内部 reason_code 不直接上屏：adoptError / autosetupLine 把稳定码换成可读原因', () => {
  assert.equal(adoptError({ saved: false, error: 'no_chat_model' }), '引擎没有可聊天的模型')
  assert.equal(adoptError({ saved: false, error: 'ambiguous_target' }), '这个引擎里有多个模型，请先选择一个具体模型再接入。')
  assert.equal(adoptError({ saved: false, error: '这个模型不支持工具调用' }), '这个模型不支持工具调用')
  assert.equal(autosetupLine({ status: 'failed', candidates: [], reason: 'no_chat_model' }), '找到了但没通过检查：引擎没有可聊天的模型')
  assert.match(autosetupLine({ status: 'failed', candidates: [], reason: '找到了 Ollama，但没通过检查：no_chat_model' }), /^找到了 Ollama，但没通过检查：引擎没有可聊天的模型$/)
})

test('启动失败分类：Core 的 unknown 码仍扫原文（crashed 可达），Permission denied 不再被权重名误判成 model', () => {
  assert.equal(startFailClass('container exited with code 137', 'unknown'), 'crashed')
  assert.equal(startFailClass('Permission denied: /models/qwen/model.safetensors', 'unknown'), 'permission')
  assert.equal(startFailClass('CUDA error: out of memory', 'unknown'), 'vram')
  assert.equal(startFailClass('', 'unknown'), 'unknown')
  assert.equal(startFailClass('anything', 'missing'), 'model')
})

test('发现行启动失败只显示分类文案，Docker / CUDA 原文只留在详情', () => {
  const docker = startFailure({ state: 'stopped', start_error: { code: 'docker', text: 'Cannot connect to the Docker daemon', log: 'Cannot connect to the Docker daemon' } })!
  assert.equal(docker.line, '容器服务没就绪（Docker 连不上或显卡运行时缺失）。')
  assert.doesNotMatch(docker.line, /Cannot connect|daemon/)
  assert.equal(docker.detail, 'Cannot connect to the Docker daemon')

  const vram = startFailure({ state: 'stopped', start_error: { code: 'vram', text: 'CUDA error: out of memory; free 2048 MiB', log: 'CUDA error: out of memory' } })!
  assert.equal(vram.line, '显存不够放下这个模型。')
  assert.doesNotMatch(vram.line, /CUDA|MiB|out of memory/)
  assert.equal(vram.detail, null)
})
