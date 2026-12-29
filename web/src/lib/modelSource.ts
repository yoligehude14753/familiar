// 模型来源在聊天和设置里的显示（MVP A1）：回复下面默认不标来源，只有没用上本该用的来源时说一句（fallbackNote）；用了哪个来源在消息菜单里一行（sourceLine）；主力不可用、被拦在付费来源前时的「换 / 不换」；
// 官方免费算力入口开着一点即用、关着（默认）不展示。字段见 proto/CONTRACT.md「实际来源」「付费来源闸门」、models.free_compute.get。
import { t as tr } from './i18n'
import { cleanTurnFailure } from './errors'

/** 排在前面的朋友的共享没用上、这条换了来源答（Core 给好的一句话，按界面语言） */
export interface InsteadOf { id: string; name: string; code?: string | null; note?: string }
export interface ModelSource { id: string; kind: 'user' | 'share' | 'platform' | string; name: string; paid?: boolean; official?: boolean; model?: string; instead_of?: InsteadOf }
export interface PaidAsk { source: { id: string; name: string }; primary?: { id: string; name: string } }
export type PaidPolicy = 'ask' | 'allow' | 'never'
export interface FreeCompute { state: 'on' | 'off'; name?: string; id?: string | null; in_order?: boolean }

/** W2-T4：本地自有来源绑定的并发资源（models.list.sources[].resource） */
export interface SourceResource { resource_id: string; max_inflight: number; auto?: boolean }
export const MAX_INFLIGHT_MIN = 1
export const MAX_INFLIGHT_MAX = 4096

/** 可选并发上限输入：1–4096 整数（对齐 Core 的范围）；空 / 非法返回 null（按自动，不给 Core 发）。 */
export function parseMaxInflight(raw: string | number | null | undefined): number | null {
  if (raw == null) return null
  if (typeof raw === 'string' && !raw.trim()) return null
  const n = typeof raw === 'number' ? raw : Number(String(raw).trim())
  if (!Number.isFinite(n) || !Number.isInteger(n)) return null
  if (n < MAX_INFLIGHT_MIN || n > MAX_INFLIGHT_MAX) return null
  return n
}

/** 界面判断「本地自有来源」用：localhost / 回环 / 局域网 / .local / tailnet 地址。 */
export function looksLocalBaseUrl(baseUrl: string | null | undefined): boolean {
  const raw = String(baseUrl ?? '').trim()
  if (!raw) return false
  let host = ''
  try { host = new URL(raw).hostname.toLowerCase().replace(/^\[|\]$/g, '') } catch {
    const m = raw.match(/^[a-z][\w+.-]*:\/\/([^/:?#]+)/i)
    host = (m?.[1] ?? '').toLowerCase().replace(/^\[|\]$/g, '')
  }
  if (!host) return false
  if (host === 'localhost' || host === '::1' || host === '0.0.0.0' || host.endsWith('.local')) return true
  if (/^127\./.test(host) || /^10\./.test(host) || /^192\.168\./.test(host) || /^169\.254\./.test(host)) return true
  const m172 = host.match(/^172\.(\d+)\./)
  if (m172 && Number(m172[1]) >= 16 && Number(m172[1]) <= 31) return true
  const m100 = host.match(/^100\.(\d+)\./)
  return !!m100 && Number(m100[1]) >= 64 && Number(m100[1]) <= 127
}

/** 消息菜单里那一行：「来自 DeepSeek · deepseek-chat · 付费」；平台组写「平台模型」。模型名只给用户自己加的来源写：
 *  平台和共享算力背后的模型 id（qwen3.8-flash-next-gyro-…）是我们这边的内部名，用户看不懂（bugs-0.3.9.2 N14） */
export function sourceLine(s: ModelSource): string {
  const name = s.kind === 'platform' ? tr('平台模型') : s.name
  return [tr('来自 {0}', name), s.kind === 'user' ? s.model : '', s.paid ? tr('付费') : ''].filter(Boolean).join(' · ')
}

/** 回复下面唯一会出现的来源说明：「共享来源「老王」今天的额度用完了，这条改用「平台模型」回答」；正常用上了该用的来源就是空串、什么都不显示 */
export function fallbackNote(s: ModelSource): string {
  const a = s.instead_of
  if (!a || typeof a !== 'object' || !a.name) return ''
  return a.note || tr('共享来源「{0}」暂时用不了，这条改用「{1}」回答', a.name, s.kind === 'platform' ? tr('平台模型') : s.name)
}

/** delta.message_done 的 model_source（+ model）→ 消息上的 model_source；不是对象就没有 */
export function sourceOf(p: { model_source?: unknown; model?: unknown }): ModelSource | undefined {
  const s = p.model_source
  if (!s || typeof s !== 'object' || typeof (s as ModelSource).id !== 'string') return undefined
  return { ...(s as ModelSource), ...(typeof p.model === 'string' && p.model && !(s as ModelSource).model ? { model: p.model } : {}) }
}

/** delta.turn_done / chat.history 的 paid_ask：要有被拦下的来源名字才算 */
export function paidAskOf(v: unknown): PaidAsk | undefined {
  const a = v as PaidAsk | undefined
  return a && typeof a === 'object' && a.source && typeof a.source.name === 'string' && a.source.name ? a : undefined
}

type HistMsg = { message_id: string; role: string; text: string; status?: string | null; fail_reason?: string; fail_detail?: string; paid_ask?: PaidAsk
  turn_error?: { message?: string | null; detail?: string | null; paid_ask?: unknown } }

/** chat.history 重拉后把最后一轮的失败说明和「换 / 不换」挂回去（G-D26-21）：最后一条用户消息带 turn_error，
 *  它后面没有正文 → 给会话一条 failed 提示（note）；后面是出错留下的半截 → 说明挂在那条上；后面已有正常回复（重试过）就不管 */
export function turnErrorRestore<M extends HistMsg>(msgs: M[]): { messages: M[]; note?: { kind: 'failed'; after: string; reason: string; detail?: string; paid_ask?: PaidAsk } } {
  let i = msgs.length - 1
  while (i >= 0 && msgs[i].role !== 'user') i--
  const te = i >= 0 ? msgs[i].turn_error : undefined
  if (!te || typeof te !== 'object' || typeof te.message !== 'string') return { messages: msgs }
  const cleaned = cleanTurnFailure(te.message, te.detail)
  if (!cleaned.reason) return { messages: msgs }
  const ask = paidAskOf(te.paid_ask)
  const detail = cleaned.detail
  const reason = cleaned.reason
  const tail = msgs.slice(i + 1).reverse().find((m) => m.role === 'assistant' && m.text)
  if (!tail) return { messages: msgs, note: { kind: 'failed', after: msgs[i].message_id, reason, detail, paid_ask: ask } }
  if (tail.status !== 'failed') return { messages: msgs }
  return { messages: msgs.map((m) => (m === tail ? { ...m, fail_reason: m.fail_reason ?? reason, fail_detail: m.fail_detail ?? detail, paid_ask: m.paid_ask ?? ask } : m)) }
}

/** 「换 / 不换」两个按钮的文字 */
export function paidAskButtons(a: PaidAsk): { allow: string; never: string } {
  return { allow: tr('换成「{0}」', a.source.name), never: tr('不换') }
}

/** 设置 › 模型里「主力不可用时」那一行的三个选项 */
export const PAID_POLICY_LABEL: Record<PaidPolicy, string> = { ask: tr('先问我'), allow: tr('自动改用付费来源'), never: tr('不改用付费来源') }

/** 官方免费算力入口：开着给可点的「一键使用」（已加入就不再点）；关着（默认，或旧 Core 没这个字段）返回 null，整行不画、不写「即将开放」 */
export function freeComputeEntry(f: FreeCompute | undefined | null): { label: string; sub: string; disabled: boolean } | null {
  if (!f || f.state !== 'on') return null
  if (f.in_order) return { label: tr('已加入'), sub: tr('已在使用顺序里，不用填 key'), disabled: true }
  return { label: tr('一键使用'), sub: tr('不用填 key，点一下就能聊天'), disabled: false }
}

/** models.vision：现在聊天先用的模型看不看得了图（null = 来源没说，照常送图）、看不了时能替它看图转述的来源 */
export interface VisionState { sees: boolean | null; describer: string | null; model?: string }

/** 发图前输入框上方的一句：先用的模型看不了图、也没有别的来源能转述时，图不会送出去，只送文字；其余情况不提示 */
export function visionTip(v: VisionState | null | undefined): string {
  if (!v || v.sees !== false || v.describer) return ''
  return tr('现在用的模型看不了图：这张图不会送给它，只送文字。要它看图，到 设置 › 模型 换一个能看图的来源。')
}

/** 「+ 添加模型来源」切预设时，地址 / 模型要不要跟着换成新预设的默认值（WP-2 复审 P1-b）：
 *  只有「空着」或「还是上一家 API 服务商的默认值」才算没手改；用户真改过就留着。
 *  prev 必须是**上一个 API 服务商**——「本地算力」不是 API 预设，拿它当基准会把上一家的默认值误判成用户手填，
 *  于是界面选着 DeepSeek、提交的却是 OpenAI 的地址。 */
export function presetFields(
  cur: { url: string; model: string },
  prev: { base_url: string; model: string } | undefined,
  next: { base_url: string; model: string },
): { url: string; model: string } {
  const untouched = (v: string, d?: string) => !v.trim() || v.trim() === (d ?? '')
  return {
    url: untouched(cur.url, prev?.base_url) ? next.base_url : cur.url,
    model: untouched(cur.model, prev?.model) ? next.model : cur.model,
  }
}

/** 切预设这一步的状态机（Models.tsx 的 pick 直接用它，单测按 OpenAI → 本地算力 → DeepSeek 三步走）：
 *  localId（「本地算力」）不是 API 预设——切到它只改 preset，基准仍是上一个 API 服务商 lastApi；
 *  从它切回 API 服务商时，地址 / 模型的默认值按 lastApi 那家算，所以不会把上一家的默认值当成用户手填的内容。 */
export function pickPreset(
  state: { preset: string; lastApi: string; url: string; model: string },
  next: { id: string; base_url: string; model: string },
  prevOf: (id: string) => { base_url: string; model: string } | undefined,
  localId = 'local',
): { preset: string; lastApi: string; url: string; model: string } {
  const prev = prevOf(state.preset === localId ? state.lastApi : state.preset)
  const f = presetFields({ url: state.url, model: state.model }, prev, next)
  return { preset: next.id, lastApi: next.id === localId ? state.lastApi : next.id, url: f.url, model: f.model }
}

/** 上游返回的一个模型（models.upstream_models）。 */
export interface UpstreamModel { id: string; owned_by?: string; name?: string }

/** 把草稿文本拆成模型 ID：按换行 / 中英文逗号分隔，去首尾空白、去掉空项，按首次出现顺序去重。 */
export function parseModelDraft(text: string): string[] {
  const out: string[] = []
  const seen = new Set<string>()
  for (const part of String(text ?? '').split(/[\r\n,，]+/)) {
    const id = part.trim()
    if (!id || seen.has(id)) continue
    seen.add(id)
    out.push(id)
  }
  return out
}

/** 拼回草稿文本：1 个时单行，多个时每行一个；顺带去空、去重。 */
export function formatModelDraft(models: string[]): string {
  return parseModelDraft((models ?? []).join('\n')).join('\n')
}

/** 勾选 / 取消勾选一个上游模型：保留草稿里其他手填模型及其顺序。 */
export function toggleDraftModel(draft: string, modelId: string): string {
  const id = String(modelId ?? '').trim()
  const list = parseModelDraft(draft)
  if (!id) return formatModelDraft(list)
  const at = list.indexOf(id)
  if (at >= 0) list.splice(at, 1)
  else list.push(id)
  return formatModelDraft(list)
}

/** 按 id / owned_by / name 大小写不敏感筛选上游模型；空查询返回全部。 */
export function filterUpstreamModels(models: UpstreamModel[], query: string): UpstreamModel[] {
  const q = String(query ?? '').trim().toLowerCase()
  if (!q) return (models ?? []).slice()
  return (models ?? []).filter((m) => [m.id, m.owned_by, m.name].some((v) => typeof v === 'string' && v.toLowerCase().includes(q)))
}

const NAME_MAX = 40

/** 保存时给这条来源起名：单模型沿用原命名规则（填了名称用名称，否则预设名，再否则模型 ID）；
 *  多模型批量保存时填了名称拼成「名称 · 模型 ID」，未填直接用模型 ID；都截断到 40 字（与 Core 保存一致）。 */
export function draftSourceName(baseName: string, modelId: string, total: number, fallbackPresetName?: string): string {
  const base = String(baseName ?? '').trim()
  const id = String(modelId ?? '').trim()
  const preset = String(fallbackPresetName ?? '').trim()
  if (total <= 1) return (base || preset || id).slice(0, NAME_MAX)
  return (base ? `${base} · ${id}` : id).slice(0, NAME_MAX)
}
