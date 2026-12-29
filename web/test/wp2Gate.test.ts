// 干什么：模型闸门（任务 2.4 / W01）：
//   D5 + D4（冻结版 D4 取代旧的「可展开」形态）：能装时主推 <EngineInstall />（models.engine_install），主按钮下面「使用自己的 API Key」
//     与「粘贴朋友的算力链接」**常驻**、不再折进 details；checking / unsupported / choose 三相位由 engineSetup.gatePhase 定（见 engineSetup.test.ts）；
//   unavailableLine 去重（不再「跑不动…跑不了」说两遍）；unsupported 时给清晰的「怎么弄到 Key / 算力链接」引导（空手低配机不停在闸门上，D10）。
// 怎么跑（web/ 下）：bash test/run_all.sh wp2Gate
// 需要：web/node_modules；只读源码 + 纯函数，不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { unavailableLine, type EnginePlan } from '../src/lib/engineSetup'

const plain = (o: Partial<EnginePlan>): EnginePlan => ({ ok: false, ...o })
const src = (p: string) => readFileSync(p, 'utf8')
/** 剥掉注释：结构断言只认代码（同行注释里写了 <details 也不算、没写也不算） */
const strip = (s: string) => s.replace(/\/\*[\s\S]*?\*\//g, '').split('\n').map((l) => l.replace(/(^|[^:])\/\/.*$/, '$1')).join('\n')

// ---- 2.4 unavailableLine 去重 ----

test('D5/D10：装不了那行小字去重——reason 和 fail_text 说的是同一件事时只说一次', () => {
  const same = plain({ reason: '这台机器跑不动 Strata', fail_text: '这台机器跑不动 Strata' })
  assert.equal(unavailableLine(same), '这台机器跑不动 Strata', '完全相同：一份')
  const contained = plain({ reason: '这台机器跑不动 Strata', fail_text: '这台机器跑不动 Strata，可以填 API Key' })
  assert.equal(unavailableLine(contained), '这台机器跑不动 Strata', '一段包含另一段：只留原因，不出现「跑不动…跑不动」')
  const distinct = plain({ reason: '这台机器没有可用显卡', fail_text: '填一个 API Key，或用朋友的算力链接。' })
  assert.equal(unavailableLine(distinct), '这台机器没有可用显卡 填一个 API Key，或用朋友的算力链接。', '两段不同：原因 + 下一步')
  assert.equal(unavailableLine(plain({ reason: '只有原因' })), '只有原因')
  assert.equal(unavailableLine(plain({ fail_text: '只有下一步' })), '只有下一步')
  assert.equal(unavailableLine(plain({})), '')
})

test('2.4 源码：unavailableLine 只此一份（不再有 [reason, fail_text].join 的老写法）', () => {
  const s = src('src/lib/engineSetup.ts')
  assert.ok(!/\[p\.reason, p\.fail_text\]\.filter\(Boolean\)\.join/.test(s), '老写法已删')
  assert.match(s, /export function unavailableLine\(p: EnginePlan\): string \{/)
})

// ---- 2.4 ModelGate ----

test('D4 / D5：能装时主推「帮我装一个」（engine_install），下面两个次级入口**常驻**、不折进 details', () => {
  const s = strip(src('src/components/NoModelEntry.tsx'))
  assert.match(s, /<EngineInstall known=\{plan\} view=\{v\.data\} onDone=\{reload\} onChanged=\{reload\} \/>/, '主推一键装本机模型（复用计划，完成后刷新同页）')
  assert.match(s, /<EngineList engines=\{engines\} view=\{v\.data\} onStarted=\{reload\} onAdopted=\{reload\} onChanged=\{reload\} \/>/, '引擎接入/启动绑定真实完成回调')
  assert.match(s, /<RecoveryPanel view=\{v\.data\} compact localIds=\{localIds\} onChanged=\{reload\}/, '恢复面板绑定刷新回调')
  assert.match(s, /\{shareBlock\}\n\s+\{phase !== 'unsupported' && keyEntry\}/, '算力链接 + API Key 两块常驻在主按钮下面')
  assert.match(s, /t\('使用自己的 API Key'\)/, '退路口径：「使用自己的 API Key」')
  assert.ok(!/<details/.test(s), 'D4：不再用 details 把退路折起来（无论能不能装都摆在外面）')
})

test('页面完成动作：LocalEngine 等成功后才返回，失败/仅受理不提前执行页面返回', () => {
  const noModel = strip(src('src/components/NoModelEntry.tsx'))
  const models = strip(src('src/pages/Models.tsx'))
  const local = models.slice(models.indexOf('function LocalEngine'), models.indexOf('function ShareRedeem'))
  assert.match(local, /const reload = \(\) => \{ onChanged\?\.\(\); setTick\(\(n\) => n \+ 1\); if \(found\) void find\(\) \}/, '成功时刷新同页与发现结果')
  assert.match(local, /onAdopted=\{onDone\} onStarted=\{onDone\}/, '接入/恢复成功才执行页面返回回调')
  assert.match(noModel, /if \(o\.kind === 'ready'\)[\s\S]{0,220}?notifyDone\(\)/, '安装/恢复只在对应 operation ready 后完成一次')
  assert.match(noModel, /out\.kind === 'running'\) \{[\s\S]{0,600}?pending\.start\(p\)/, '仅受理 running 时只登记等待，不触发完成回调')
  assert.match(noModel, /if \(supported\) setMsg\(\(m\) => m \|\| t\('引擎已安装，正在等待服务器完成验证和接入。'\)\)/, '安装进度 done 只停在等待验证，不提前 notifyDone')
})

test('D10：空手低配机有引导——两样都没有时去哪儿弄算力链接 / API Key，都在闸门页里说清', () => {
  const s = src('src/components/NoModelEntry.tsx')
  assert.match(s, /t\('两样都没有？可以这样弄到：'\)/)
  assert.match(s, /t\('· 算力链接：让有 Familiar 的朋友或同事在他们的 Familiar 里打开 设置 › 模型 › 分享我的算力，生成一条发给你。'\)/, '知道该找谁要算力链接')
  assert.match(s, /t\('· API Key：在模型来源的后台生成一个（多数要自己充点钱），或者直接用上面那家现成的。'\)/, '知道 API Key 从哪来')
  // unsupported：填 Key 就是最靠前的那条路（整行，不是折叠里的小按钮）
  assert.match(s, /phase === 'unsupported'\n\s+\? \(\n\s+<button className="set-row dev-row" onClick=\{openKey\}>/, '直达 API Key')
  assert.match(s, /const why = plan \? unavailableLine\(plan\) : ''/, '装不了的原因走去重后的那一句')
  assert.match(s, /phase === 'checking' && !found && !foundErr \? searchingLine\(false\) : ''/, '等待本机发现时不先推荐安装')
  assert.match(s, /offerInstall = installing \|\| \(!connect && !!found\)/)
  assert.match(s, /offerInstall && <EngineInstall/)
})

