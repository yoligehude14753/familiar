// 本机核这一版的依赖没装上、先用上一版的环境起（docs/design/deps-mirror.md、proto/CONTRACT.md hello_ok.deps）：每次 hello_ok 读 deps.ok，Core 后台补装好了发 deps.status 收起提示；旧 Core 没有这个字段按装好了。
import { useSyncExternalStore } from 'react'
import type { CoreClient } from './client'
import { t } from './i18n'

let ok = true
const subs = new Set<() => void>()
const attached = new WeakSet<CoreClient>()

/** {ok} → 装好没有；只有明确 ok === false 才算没装上 */
export const depsOk = (d: unknown): boolean => (d as { ok?: unknown } | null)?.ok !== false

export function setDepsOk(v: boolean) {
  if (v === ok) return
  ok = v
  subs.forEach((f) => f())
}

/** 挂到连接上（main.tsx 里和 attachDisk 一起） */
export function attachDeps(c: CoreClient) {
  if (attached.has(c)) return
  attached.add(c)
  c.on((e) => {
    if (e.event === '_connected') setDepsOk(depsOk((e.payload as { deps?: unknown } | null)?.deps))
    else if (e.event === 'deps.status') setDepsOk(depsOk(e.payload))
  })
}

const subscribe = (f: () => void) => { subs.add(f); return () => { subs.delete(f) } }
export const currentDepsOk = () => ok
export function useDepsOk(): boolean { return useSyncExternalStore(subscribe, currentDepsOk) }

export function depsHint(v: boolean): string | null {
  return v ? null : t('更新依赖没装上，部分功能暂不可用。')
}
