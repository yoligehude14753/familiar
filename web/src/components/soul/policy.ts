// soul 形象参数（B:soul-avatar）：打包默认值 defaults.json（由 core `uv run python -m pam.chat.avatar` 生成，和 policies/avatar.toml 一致），
// 连上 Core 后用 design.policy.get {domain:"avatar"} 的值深合并覆盖并缓存（localStorage pam.chat.avatar.policy，冷启动先用）；收到 design.updated 重拉。旧 Core 没这个方法时一直用打包值。
// 用法：const pol = useAvatarPolicy()；pv(pol, 'events.base_debounce_ms', 300)
import { useEffect, useSyncExternalStore } from 'react'
import { useCore } from '../../lib/core'
import type { CoreClient } from '../../lib/client'
import defaults from './defaults.json'
import { createPolicyStore, pullPolicy, safeStorage } from './policyStore'

import { pv, type Policy } from './pv'

export { pv, type Policy }

// 仅合并当前客户端支持的键，衣橱的每日选择独立存储。
const store = createPolicyStore(defaults as Policy, safeStorage())
let bound: CoreClient | null = null

/** 旧 Core（unknown_method 等）算已知用打包值并覆盖缓存；离线、超时保持原状（policyStore.ts pullPolicy / fail） */
const pull = (c: CoreClient) => pullPolicy(store, () => c.request<{ values: Policy }>('design.policy.get', { domain: 'avatar' }, 8_000))

function bind(c: CoreClient) {
  if (bound === c) return
  bound = c
  c.on((e) => {
    if (e.event === '_connected') void pull(c)
    else if (e.event === 'design.updated' && (e.payload as any)?.domain === 'avatar') void pull(c)
  })
  void pull(c)
}

export function useAvatarPolicy(): Policy {
  const core = useCore()
  useEffect(() => { if (core) bind(core) }, [core])
  // 第三个参数是服务端渲染用的快照：不订阅、直接给当前值（打包默认值或本地缓存）。
  // 没有它会抛 "Missing getServerSnapshot" —— 任何走 PageState（内含 SoulAvatar）的 SSR / 组件测试都会炸。
  return useSyncExternalStore(store.subscribe, store.get, store.get)
}

export const getPolicy = store.get
