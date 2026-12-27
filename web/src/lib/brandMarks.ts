// 品牌矢量图标的 Web 侧查表 / 归一化（唯一源在 core/src/pam/annual_report/brand_marks.py，
// 生成物 brandMarks.generated.ts 由 ops/ci/gen_brand_marks.py --write 产出，不手改）。
// 只按 Core 的闭集 brand_id 精确查表；认不出的一律落到该侧 unknown 中性标，绝不返回空。
import {
  AGENT_BRAND_ALIASES,
  AGENT_BRAND_IDS,
  BRAND_MARKS,
  MODEL_ALIASES,
  MODEL_BRAND_PREFIXES,
  MODEL_FAMILY_HINTS,
  MODEL_ROUTE_PREFIXES,
  MODEL_SPELLING_FIXES,
  MODEL_VENDOR_PREFIXES,
  PRESET_BRAND_IDS,
  type BrandKind as GeneratedBrandKind,
  type BrandPlate,
  type GeneratedBrandMark,
} from './brandMarks.generated'

export type BrandKind = GeneratedBrandKind
export type BrandMark = GeneratedBrandMark
export type { BrandPlate }

export const UNKNOWN_BRAND = 'unknown'

const ROUTE = new Set(MODEL_ROUTE_PREFIXES)
const VENDOR = new Set(MODEL_VENDOR_PREFIXES)
const TRAILING_WORDS = ['-preview-latest', '-preview', '-latest']
const BILLING_SUFFIXES = ['-per-call', '-per-token', '-percall', '-metered', '-flat']
const DATE_SUFFIXES: RegExp[] = [
  /-(?:19|20)\d{2}-\d{2}-\d{2}-v\d+$/,
  /-(?:19|20)\d{6}-v\d+$/,
  /-(?:19|20)\d{2}-\d{2}-\d{2}$/,
  /-(?:19|20)\d{6}$/,
  /-\d{8}$/,
  /-v\d+:\d+$/,
]
const DATE_MMDD = /([a-z])-(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])$/

/** 与 core pricing._brand_key 同一套归一：小写；- 空格 . \\ / 折成下划线；多余下划线折掉。 */
function brandKey(raw: string): string {
  let s = raw.trim().toLowerCase()
  if (s.startsWith('agent_runtime:')) s = s.slice('agent_runtime:'.length)
  if (s.startsWith('agent:')) s = s.slice('agent:'.length)
  if (s.startsWith('agent.')) s = s.slice('agent.'.length)
  // source 可能是 agent.claude_code.sessions：只取第一段逻辑 agent。
  if (s.includes('.')) s = s.split('.')[0] ?? ''
  for (const sep of ['-', ' ', '.', '\\', '/']) s = s.split(sep).join('_')
  while (s.includes('__')) s = s.replace(/__/g, '_')
  return s.replace(/^_+|_+$/g, '')
}

/** agent 键 / source / origin → 规范 brand_id（§2.1 闭集；认不出 unknown）。 */
export function brandIdForAgent(agent: string | null | undefined): string {
  const key = brandKey(String(agent ?? ''))
  if (!key) return UNKNOWN_BRAND
  return AGENT_BRAND_IDS[key] ?? AGENT_BRAND_ALIASES[key] ?? UNKNOWN_BRAND
}

/** 与 core pricing.normalize_model 对齐的 Web 侧规范化（只用于查模型家族标，不参与计费）。 */
function normalizeModel(raw: string): string {
  let s = raw.trim().toLowerCase()
  if (!s) return ''
  while (s.includes('/')) {
    const i = s.indexOf('/')
    const head = s.slice(0, i)
    const tail = s.slice(i + 1).trim()
    if (!tail) { s = head; break }
    if (ROUTE.has(head) || VENDOR.has(head) || MODEL_FAMILY_HINTS.some((h) => tail.includes(h))) { s = tail; continue }
    break
  }
  if (s.includes('.')) {
    const i = s.indexOf('.')
    const head = s.slice(0, i)
    const tail = s.slice(i + 1)
    if (tail && (ROUTE.has(head) || VENDOR.has(head))) s = tail
  }
  if (s.includes('@')) s = s.split('@')[0] ?? s
  if (s.includes(':')) s = s.split(':')[0] ?? s
  s = s.replace(/_/g, '-')
  while (s.includes('--')) s = s.replace(/--/g, '-')
  s = s.replace(/^-+|-+$/g, '')
  if (s.startsWith('gpt5')) s = 'gpt-5' + s.slice(4)
  for (const pair of MODEL_SPELLING_FIXES) {
    const from = pair[0] ?? ''
    const to = pair[1] ?? ''
    if (from) s = s.split(from).join(to)
  }
  let changed = true
  while (changed && s) {
    changed = false
    for (const word of [...TRAILING_WORDS, ...BILLING_SUFFIXES]) {
      if (s.endsWith(word) && s.length > word.length) { s = s.slice(0, -word.length); changed = true }
    }
    for (const re of DATE_SUFFIXES) {
      const trimmed = s.replace(re, '')
      if (trimmed && trimmed !== s) { s = trimmed; changed = true }
    }
    const trimmed = s.replace(DATE_MMDD, '$1')
    if (trimmed && trimmed !== s) { s = trimmed; changed = true }
  }
  return Object.prototype.hasOwnProperty.call(MODEL_ALIASES, s) ? MODEL_ALIASES[s]! : s
}

/** canonical 模型 id → 模型家族 brand_id（§2.2 闭集；认不出 unknown）。 */
export function brandIdForModel(model: string | null | undefined): string {
  const canonical = normalizeModel(String(model ?? ''))
  if (!canonical) return UNKNOWN_BRAND
  for (const row of MODEL_BRAND_PREFIXES) {
    if (row.prefixes.some((prefix) => canonical.startsWith(prefix))) return row.brand
  }
  return UNKNOWN_BRAND
}

/** 服务商预设 id / 厂商名（显式映射）→ 模型 brand_id；不靠名称正则猜。 */
export function brandIdForPreset(preset: string | null | undefined): string {
  const key = String(preset ?? '').trim().toLowerCase()
  if (!key) return UNKNOWN_BRAND
  return PRESET_BRAND_IDS[key] ?? UNKNOWN_BRAND
}

/** 模型来源行（Models.tsx 的 Source）→ brand_id：先看 model，再看 preset / name 的显式映射。 */
export function modelSourceBrand(source: { model?: string | null; preset?: string | null; name?: string | null }): string {
  const fromModel = brandIdForModel(source.model ?? '')
  if (fromModel !== UNKNOWN_BRAND) return fromModel
  const fromPreset = brandIdForPreset(source.preset ?? '')
  if (fromPreset !== UNKNOWN_BRAND) return fromPreset
  return brandIdForPreset(source.name ?? '')
}

export const brandForAgent = brandIdForAgent
export const brandForModel = brandIdForModel
export const brandForPreset = brandIdForPreset

/** 精确查表，不带模糊匹配；未命中回该侧 unknown。返回的 mark 永远非空。 */
export function brandMark(kind: BrandKind, brandId: string | null | undefined): BrandMark {
  const side: BrandKind = kind === 'model' ? 'model' : 'agent'
  const id = String(brandId ?? '').trim()
  const hit = BRAND_MARKS[`${side}:${id}`]
  const mark = hit ?? BRAND_MARKS[`${side}:${UNKNOWN_BRAND}`]!
  return { label: mark.label, color: mark.color, plate: mark.plate, light: mark.light, art: mark.art }
}

/** 这个 brand_id 在该侧是否有真实标（不是 unknown 兜底）。 */
export function hasBrandMark(kind: BrandKind, brandId: string | null | undefined): boolean {
  const side: BrandKind = kind === 'model' ? 'model' : 'agent'
  return Object.prototype.hasOwnProperty.call(BRAND_MARKS, `${side}:${String(brandId ?? '').trim()}`)
}

export function brandMarkCount(): number { return Object.keys(BRAND_MARKS).length }
