// soul 形象参数取值（纯函数，不依赖 React / Core）：pv(pol, 'events.base_debounce_ms', 300)。reducer.ts、motion.ts 和 web/test/soul.test.ts 直接用。

export type Policy = Record<string, any>

/** 按点号取值；没有或类型不对时给默认值 */
export function pv<T>(pol: Policy, path: string, dflt: T): T {
  let cur: any = pol
  for (const k of path.split('.')) { if (cur == null || typeof cur !== 'object') return dflt; cur = cur[k] }
  if (cur == null) return dflt
  if (Array.isArray(dflt) !== Array.isArray(cur)) return dflt
  if (!Array.isArray(dflt) && typeof dflt !== 'undefined' && dflt !== null && typeof cur !== typeof dflt) return dflt
  return cur as T
}
