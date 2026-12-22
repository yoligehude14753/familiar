// avatar policy 的本地状态（B:soul-avatar）：打包默认值 + localStorage 缓存 + 服务端值。全是纯函数，可注入 storage，不依赖 React / Core，单测见 test/policyStore.test.ts。
// 只接收随包策略中的字段，旧几何、颜色和微行为不会从缓存或旧 Core 回流。
import bundled from './defaults.json'
import type { Policy } from './pv'

export type Storage = { getItem(k: string): string | null; setItem(k: string, v: string): void }

export const POLICY_KEY = 'pam.chat.avatar.policy'

/** 深合并：b 覆盖 a，数组和标量整体替换 */
export const merge = (a: any, b: any): any => {
  if (!b || typeof b !== 'object' || Array.isArray(b) || !a || typeof a !== 'object' || Array.isArray(a)) return b ?? a
  const out: any = { ...a }
  for (const k of Object.keys(b)) out[k] = merge(a[k], b[k])
  return out
}

/** 拿得到就返回 localStorage，拿不到（隐私模式、node、被禁用）返回 null，不抛 */
export function safeStorage(): Storage | null {
  try { return typeof localStorage !== 'undefined' && localStorage ? localStorage : null } catch { return null }
}

const isObj = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v)

function supported(values: Policy, schema: Policy = bundled): Policy {
  const clean: Policy = {}
  for (const [key, value] of Object.entries(values)) {
    if (!Object.hasOwn(schema, key)) continue
    const expected = schema[key]
    if (isObj(expected)) {
      if (!isObj(value)) continue
      const child = supported(value, expected)
      if (Object.keys(child).length) clean[key] = child
    } else if (Array.isArray(expected) ? Array.isArray(value) : typeof value === typeof expected) clean[key] = value
  }
  return clean
}

export function readPolicyCache(s: Storage | null): Policy | null {
  if (!s) return null
  try {
    const raw = s.getItem(POLICY_KEY)
    const values = JSON.parse(raw || 'null')
    if (!isObj(values)) return null
    const clean = supported(values)
    if (JSON.stringify(clean) !== raw) writePolicyCache(s, clean)
    return clean
  } catch { return null }
}

export function writePolicyCache(s: Storage | null, values: Policy) {
  try { s?.setItem(POLICY_KEY, JSON.stringify(values)) } catch { /* 存不上就算了 */ }
}

/** design.policy.get 的错误码里，哪些说明这是不支持该方法的旧 Core（打包值就是它的值，算已知）；网络失败、超时不算 */
export const OLD_CORE_CODES = new Set(['unknown_method', 'method_not_found'])  // Core 的未知方法码是 unknown_method（entry/rpc.py）；not_found 是真的“没有这条”，不能算旧 Core

/** avatar policy 的状态：current 是 defaults 叠缓存 / 服务端值；known：有缓存、拉到了、或旧 Core 明确不支持 */
export function createPolicyStore(defaults: Policy, storage: Storage | null) {
  const cached = readPolicyCache(storage)
  let current: Policy = cached ? merge(defaults, cached) : defaults
  let known = !!cached
  const subs = new Set<() => void>()
  const emit = () => subs.forEach((f) => f())
  return {
    get: () => current,
    known: () => known,
    /** 服务端返回的 values：覆盖缓存并热切换 */
    apply(values: unknown) {
      if (!isObj(values)) return
      const clean = supported(values)
      writePolicyCache(storage, clean)
      current = merge(defaults, clean)
      known = true
      emit()
    },
    /** 请求失败：错误码是旧 Core → 它的值就是打包值：不管之前有没有缓存，current 回到 defaults、缓存覆盖成 {}、算已知；其他失败（离线、超时）保持原状 */
    fail(code: string | undefined) {
      if (!code || !OLD_CORE_CODES.has(code)) return
      writePolicyCache(storage, {})
      current = defaults
      known = true
      emit()
    },
    subscribe(f: () => void) { subs.add(f); return () => { subs.delete(f) } },
  }
}

/** design.policy.get 一次：成功 apply；失败把错误码（CoreError.code，其他异常无码）交给 fail。policy.ts 用，单测直接调 */
export async function pullPolicy(store: Pick<ReturnType<typeof createPolicyStore>, 'apply' | 'fail'>, request: () => Promise<{ values?: unknown } | null | undefined>) {
  try {
    const r = await request()
    store.apply(r?.values)
  } catch (e) {
    const code = (e as { code?: unknown } | null)?.code
    store.fail(typeof code === 'string' ? code : undefined)
  }
}
