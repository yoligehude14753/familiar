// 装完首屏（MVP A3，CONTRACT「装完首屏」home.first_screen）：主聊天还空着时画在聊天区——一句开场加三条固定的一键首问。
// 这里只放纯逻辑（何时显示、点了发什么、最多摆几条），组件在 components/FirstScreen.tsx；测试 web/test/firstScreen.test.ts。
// 三条由 Core [first_screen] 定死（年报 trigger + 两条 pick），一屏看完：不展开、也没有「再看几条」，多出来的第四条一律不画。
// 接了几个来源、读了多少条只在后台和设置的数据页里，这一屏不画（用户 11-12）；示例下面也不写「来自哪里」。

export interface FirstScreenStarter { id: string; kind: string; text: string; prompt: string; by: 'rules' | 'model' | 'pick' | 'fallback' | 'trigger'; sources: string[]; source_labels: string[]; refs: string[] }
/** 「正在为你做的事」：现在只有第一期动态一种。working = 后台正在写；done = 24 小时内写好了一期，units 是前几条标题 */
export interface FirstScreenDoing { kind: 'feed'; state: 'working' | 'done'; edition_id?: string; units: { unit_id: string; title: string }[] }
/** Core 还会带 state / sources / total / reading（来源与条数），前台不读 */
export interface FirstScreenData { starters: FirstScreenStarter[]; refining: boolean; updated_at: number; doing?: FirstScreenDoing | null }

/** 这些事件来了就重拉首屏：数据/资格变化（home.updated）、动态写好/结束、引导完成、队列/首条消息/清空变化 */
export const FIRST_SCREEN_EVENTS = ['home.updated', 'feed.updated', 'workflow.updated', 'onboarding.updated', 'chat.queue.updated', 'delta.message_start', 'chat.cleared']

/** 专用首屏入口被 Core 明确拒绝：新 Core 用既有 expired 码（reason 区分分支）；旧 Core 的 bad_request 原文只在兼容旧端时识别。 */
export const FIRST_SCREEN_EXPIRED = 'expired'
export const firstScreenExpired = (code?: string, raw?: string): boolean =>
  code === FIRST_SCREEN_EXPIRED
  || (code === 'bad_request' && !!raw && (raw.includes('首屏推荐已失效') || /starter has expired/i.test(raw)))

/** 只在主聊天、不是群、历史已加载且一条消息都没有时画（发出第一条后就不再画、不再拉） */
export const showFirstScreen = (o: { isMain: boolean; group: boolean; loaded: boolean; count: number }) => o.isMain && !o.group && o.loaded && o.count === 0

/** 点示例发出的参数：首屏专用触发和旧引用示例都带 first_screen_id */
export const runParams = (s: FirstScreenStarter): Record<string, unknown> => (s.by === 'rules' || s.by === 'model' || s.by === 'trigger' ? { first_screen_id: s.id } : {})

/** 首屏只摆三条固定入口（同 Core FIRST_ASK_MAX）：一屏看完，不展开，也不留「再看几条」 */
export const STARTERS_SHOWN = 3
export const shownStarters = (all: FirstScreenStarter[]) => all.slice(0, STARTERS_SHOWN)
