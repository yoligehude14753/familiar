// 干什么：「+ 添加模型来源」里切服务商预设时，地址 / 模型该不该跟着换（WP-2 复审 P1-b）：
//   OpenAI → 本地算力 → DeepSeek 这条路上，进入「本地算力」只改 preset；再选 API 服务商时若拿 'local' 当基准，
//   就找不到上一家的默认值，于是把 OpenAI 的默认地址当成「用户手填」保留下来——界面选着 DeepSeek，测试却往 OpenAI 地址提交。
//   规则在 lib/modelSource.pickPreset（组件里的 pick 直接调它），这里按三步走逐条断言。
// 怎么跑（web/ 下）：bash test/run_all.sh presetSwitch
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { pickPreset, presetFields } from '../src/lib/modelSource'

type P = { id: string; base_url: string; model: string }
const OPENAI: P = { id: 'openai', base_url: 'https://api.openai.com/v1', model: 'gpt-4o' }
const DEEPSEEK: P = { id: 'deepseek', base_url: 'https://api.deepseek.com/v1', model: 'deepseek-chat' }
const CUSTOM: P = { id: 'custom', base_url: '', model: '' }
const LOCAL: P = { id: 'local', base_url: '', model: '' }
/** 端上「本地算力」不是 Core 预设：presets 里没有它（prevOf 也就查不到），这正是 P1-b 的成因 */
const prevOf = (id: string) => [OPENAI, DEEPSEEK, CUSTOM].find((x) => x.id === id)

test('P1-b：OpenAI → 本地算力 → DeepSeek，最后提交的地址 / 模型是 DeepSeek 的默认值', () => {
  // 新建页自动选中 OpenAI：字段就是它的默认值
  let st = { preset: 'openai', lastApi: 'openai', url: OPENAI.base_url, model: OPENAI.model }
  // 1) 切到「本地算力」：面板换成引擎安装，字段回到「本地算力」自己的默认值（空），lastApi 记着刚才那家 API 服务商
  st = pickPreset(st, LOCAL, prevOf)
  assert.deepEqual(st, { preset: 'local', lastApi: 'openai', url: '', model: '' }, '本地算力没有默认地址；lastApi 不被吃掉（这是 P1-b 的关键）')
  // 2) 再切到 DeepSeek：基准是 lastApi（openai），字段还是它的默认值 → 换成 DeepSeek 的
  st = pickPreset(st, DEEPSEEK, prevOf)
  assert.equal(st.preset, 'deepseek')
  assert.equal(st.url, DEEPSEEK.base_url, 'base_url 属于 DeepSeek（不是 OpenAI 留下的那个）')
  assert.equal(st.model, DEEPSEEK.model, 'model 同理')
  assert.equal(st.lastApi, 'deepseek', 'lastApi 跟着换成新选的那家')
})

test('P1-b：用户真手改过的地址 / 模型不被覆盖（只在「空着」或「还是上一家的默认值」时换）', () => {
  let st = { preset: 'openai', lastApi: 'openai', url: 'https://my-proxy.example/v1', model: 'my-model' }
  st = pickPreset(st, LOCAL, prevOf)
  st = pickPreset(st, DEEPSEEK, prevOf)
  assert.equal(st.url, 'https://my-proxy.example/v1', '手填的地址保留')
  assert.equal(st.model, 'my-model', '手填的模型保留')
})

test('P1-b：空字段一律换成新预设的默认值；自定义预设的默认值是空', () => {
  const empty = { preset: 'custom', lastApi: 'custom', url: '', model: '' }
  assert.deepEqual(pickPreset(empty, DEEPSEEK, prevOf), { preset: 'deepseek', lastApi: 'deepseek', url: DEEPSEEK.base_url, model: DEEPSEEK.model })
  const filled = { preset: 'openai', lastApi: 'openai', url: OPENAI.base_url, model: OPENAI.model }
  assert.deepEqual(pickPreset(filled, CUSTOM, prevOf), { preset: 'custom', lastApi: 'custom', url: '', model: '' }, '切回「自定义」清空默认值')
})

test('presetFields：判据只有一条——空着，或等于上一家的默认值', () => {
  assert.deepEqual(presetFields({ url: '', model: '' }, OPENAI, DEEPSEEK), { url: DEEPSEEK.base_url, model: DEEPSEEK.model })
  assert.deepEqual(presetFields({ url: OPENAI.base_url, model: OPENAI.model }, OPENAI, DEEPSEEK), { url: DEEPSEEK.base_url, model: DEEPSEEK.model })
  assert.deepEqual(presetFields({ url: OPENAI.base_url + '/x', model: OPENAI.model }, OPENAI, DEEPSEEK), { url: OPENAI.base_url + '/x', model: DEEPSEEK.model })
  // prev 查不到（上一家不是 API 预设）：只认「空」，非空一律当用户手填
  assert.deepEqual(presetFields({ url: OPENAI.base_url, model: OPENAI.model }, undefined, DEEPSEEK), { url: OPENAI.base_url, model: OPENAI.model })
})
