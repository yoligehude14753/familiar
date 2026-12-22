// mili 每日衣橱，主助手在同一 Core 的所有头像共用一个快照。
// 组件调用 useWardrobe()，用 wear(造型目录名) 选择今天的衣服。
// 依赖 wardrobe.get / wardrobe.wear / wardrobe.updated，旧 Core 只在本机保存。
import { useSyncExternalStore } from 'react'
import type { CoreClient } from '../../lib/client'
import { useCoreMaybe } from '../../lib/core'
import { t } from '../../lib/i18n'
import { OLD_CORE_CODES, safeStorage } from './policyStore'
import { MOODS, type Mood } from './reducer'

export const OUTFITS = ['00-white', '01-bare', '02-dots', '03-sprinkles', '04-gingham', '05-stars', '06-plaid', '07-crayon', '08-monochrome', '09-stickers', '10-leopard', '11-christmas', '12-new-year'] as const
const isOutfit = (s: unknown): s is string => typeof s === 'string' && (OUTFITS as readonly string[]).includes(s)
type Look = { date: string; outfit: string; mood: Mood; manual: boolean; rev: number }
type Snapshot = Look & { saving: boolean; localOnly: boolean; error: string }
const pad = (n: number) => String(n).padStart(2, '0')
const dayOf = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`

// 与 Core 平静时的日历一致。只用本地日历年月日算日序，夏令时不会挪动一天。
const rotation: [Mood, number][] = [
  ['happy', 2], ['thinking', 4], ['playful', 3], ['proud', 5], ['sleepy', 0],
  ['excited', 7], ['listening', 6], ['surprised', 9], ['working', 8], ['playful', 10],
]
export function dailyLook(d: Date): Look {
  const date = dayOf(d)
  const day = Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()) / 864e5
  const holiday = /-12-2[45]$/.test(date) ? 11 : date.endsWith('-01-01') ? 12 : 0
  const [mood, index] = rotation[((day % rotation.length) + rotation.length) % rotation.length]
  return { date, outfit: OUTFITS[holiday || index], mood: holiday ? 'excited' : mood, manual: false, rev: 0 }
}

function parseLook(raw: unknown, date: string, minRev = 1): Look | null {
  if (!raw || typeof raw !== 'object') return null
  const v = raw as Look
  if (v.date !== date || !isOutfit(v.outfit) || !MOODS.includes(v.mood) || typeof v.manual !== 'boolean' || !Number.isSafeInteger(v.rev) || v.rev < minRev) return null
  return { date, outfit: v.outfit, mood: v.mood, manual: v.manual, rev: v.rev }
}

// 没有 host_id 的旧 Core 以入口和 core_id 区分。主助手的衣橱不跟会话切换。
function cacheKey(c: CoreClient) {
  const s = c.session
  if (!s?.owner_id) return ''
  const host = s.host_id || s.core_pub || [s.base, c.info?.coreId || s.roster?.[0]?.core_id]
  return 'pam.mili.' + JSON.stringify([host, s.owner_id, 'bot_main'])
}

export function createWardrobeStore(c: CoreClient, now = () => new Date()) {
  const storage = safeStorage()
  const listeners = new Set<() => void>()
  let key = cacheKey(c)
  const load = () => {
    const look = dailyLook(now())
    try { return parseLook(JSON.parse(key && storage?.getItem(key) || 'null'), look.date, 0) ?? look } catch { return look }
  }
  let saved = load()
  let snapshot: Snapshot = { ...saved, saving: false, localOnly: false, error: '' }
  // 连上新一轮会话时，导入或重置后的 Core 版本号可以小于旧缓存。
  let serverRev = 0
  let generation = 0, online = false, reading = false, writing = false, localOnly = false
  let desired = '', error = ''
  let timer: ReturnType<typeof setTimeout> | undefined
  let offState: (() => void) | undefined, offEvent: (() => void) | undefined
  const emit = () => {
    snapshot = { ...saved, ...(desired && { outfit: desired, manual: true }), saving: !!desired, error, localOnly }
    listeners.forEach((fn) => fn())
  }
  const save = (look: Look) => {
    saved = look
    try { if (key) storage?.setItem(key, JSON.stringify(look)) } catch { /* 隐私模式仍可在本页换装 */ }
    emit()
  }
  const accept = (raw: unknown) => {
    const next = parseLook(raw, saved.date)
    if (!next) return false
    if (next.rev >= serverRev) { serverRev = next.rev; save(next) }
    return true
  }
  const owned = (token: number) => token === generation && key === cacheKey(c) && saved.date === dayOf(now())
  const unsupported = (e: unknown) => OLD_CORE_CODES.has((e as { code?: string })?.code ?? '')
  async function read() {
    if (!online || reading || localOnly) return
    const token = generation
    reading = true
    try {
      const value = await c.request('wardrobe.get', { date: saved.date }, 8_000)
      if (owned(token)) accept(value)
    } catch (e) {
      if (owned(token) && unsupported(e)) { localOnly = true; emit() }
    } finally { if (token === generation) reading = false }
  }
  // 一次只发一笔写。预览始终跟随最后一次点选，旧响应只能更新失败时回退的快照。
  async function write() {
    if (writing) return
    writing = true
    const token = generation
    while (owned(token) && desired) {
      const outfit = desired
      if (localOnly) {
        desired = ''
        save({ ...saved, outfit, manual: true, rev: 0 })
        break
      }
      try {
        const value = await c.request('wardrobe.wear', { date: saved.date, outfit }, 8_000)
        if (!owned(token)) return
        if (!accept(value)) throw new Error('invalid wardrobe response')
      } catch (e) {
        if (!owned(token)) return
        if (unsupported(e)) { localOnly = true; continue }
        if (desired === outfit && !(saved.manual && saved.outfit === outfit)) error = t('换装没有保存，请稍后再试')
      }
      if (desired === outfit || (saved.manual && saved.outfit === desired)) desired = ''
    }
    if (token === generation) { writing = false; emit() }
  }
  function refresh() {
    const current = now(), nextKey = cacheKey(c)
    const up = c.info.state === 'connected' || c.info.state === 'local'
    const changed = key !== nextKey || saved.date !== dayOf(current)
    const reconnect = up !== online
    if (changed || reconnect) {
      generation++
      serverRev = 0
      reading = writing = false
      if (reconnect || key !== nextKey) localOnly = false
      error = !changed && !up && desired ? t('重新连接后才能换装') : ''
      desired = ''
      online = up
      key = nextKey
      if (changed) saved = load()
      emit()
    }
    clearTimeout(timer)
    const midnight = new Date(current.getFullYear(), current.getMonth(), current.getDate() + 1)
    timer = setTimeout(refresh, midnight.getTime() - current.getTime() + 25)
    void read()
  }
  function wear(outfit: string) {
    if (!isOutfit(outfit)) return
    if (saved.date !== dayOf(now()) || key !== cacheKey(c)) refresh()
    if (!online && !localOnly) { error = t('重新连接后才能换装'); emit(); return }
    error = ''
    if (!writing && saved.manual && saved.outfit === outfit) { emit(); return }
    desired = outfit
    emit()
    void write()
  }
  const visible = (e: Event) => { if (!document.hidden && (e as CustomEvent).detail !== false) refresh() }
  function subscribe(fn: () => void) {
    listeners.add(fn)
    if (!offState) {
      offEvent = c.on((e) => {
        if (online && e.event === 'wardrobe.updated' && owned(generation)) accept(e.payload)
      })
      // onState 订阅时立即给当前状态，随后只需在连通性或归属变化时刷新。
      offState = c.onState((info) => {
        const up = info.state === 'connected' || info.state === 'local'
        if (!timer || up !== online || key !== cacheKey(c)) refresh()
      })
      document.addEventListener('visibilitychange', visible)
      window.addEventListener('pageshow', visible)
      window.addEventListener('pam-native-visible', visible)
    }
    return () => {
      listeners.delete(fn)
      // 同一渲染周期里替换头像（包括 StrictMode 重新挂载）复用当前请求。
      if (!listeners.size) queueMicrotask(() => {
        if (listeners.size || !offState) return
        offState(); offEvent?.(); offState = offEvent = undefined
        clearTimeout(timer); timer = undefined
        document.removeEventListener('visibilitychange', visible)
        window.removeEventListener('pageshow', visible)
        window.removeEventListener('pam-native-visible', visible)
      })
    }
  }
  return { subscribe, get: () => snapshot, wear }
}

const stores = new WeakMap<CoreClient, ReturnType<typeof createWardrobeStore>>()
const guest: Snapshot = { ...dailyLook(new Date()), saving: false, localOnly: false, error: '' }
const noCore = { subscribe: () => () => {}, get: () => guest, wear: (_outfit: string) => {} }
export function useWardrobe() {
  const c = useCoreMaybe()
  if (c && !stores.has(c)) stores.set(c, createWardrobeStore(c))
  const store = c ? stores.get(c)! : noCore
  return { ...useSyncExternalStore(store.subscribe, store.get, store.get), wear: store.wear }
}
