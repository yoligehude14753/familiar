// 详情页的统一异步状态模型（UI 根治 spec §4.4，根治 F-10：`#/admin?p=feature&id=<不存在>` 永久卡在加载态）。
// 干什么：把「注册表 / 列表还没回来」和「回来了但没有这一条」分成两件事，四态齐全、纯展示：
//   loading（还没回来）/ ready（有数据）/ not_found（回来了但没这一条，必须给出口）/ error（请求失败，可重试）。
// 怎么用：FeatureDetail / GoalDetail / IdeaDetail / ArtifactView 把 useQuery 的 loading / error / 空结果折成 ResourceState，再交给本组件画；
//         ready 的内容由调用方自己渲染（本组件不碰数据、不发请求、不看路由），所以不会把详情页的逻辑又收进一个「通用大组件」里。
// 为什么不 import components/ui.tsx 的 Empty / ErrorState / Loading：ui.tsx 在模块顶层读 window.matchMedia（主题）、document.documentElement，
//    import 进来这个文件就不能在 node 单测里跑了（契约 §0：新模块必须能在无 DOM 环境 import）。这里用同一组 class 画同样的东西，
//    样式仍然来自 styles.css（.empty / .empty-text / .empty-act / .loading-inline / .err-inline），不会出现第二套观感。
import type { ReactNode } from 'react'
import { t } from '../lib/i18n'

/** 一个详情资源（功能模块 / 目标 / 点子 / 产物）的四种状态。resourceId 只用于文案与埋点，不参与请求 */
export type ResourceState<T> =
  | { kind: 'loading' }
  | { kind: 'ready'; data: T }
  | { kind: 'not_found'; resourceId: string }
  | { kind: 'error'; message: string; onRetry: () => void }

export type ResourceStateViewProps<T> = {
  state: ResourceState<T>
  /** not_found 自己画（比如「返回」按钮要调 router.back）：不传就是默认空态 */
  notFound?: ReactNode
  /** error 自己画：不传就用默认错误态（带 state.onRetry 的重试按钮） */
  error?: ReactNode
  /** loading 自己画（骨架屏 / 整页占位）：不传是行内三点 */
  loading?: ReactNode
  /** ready 时画什么：内容由调用方给，本组件只管状态切换 */
  children?: ReactNode
}

/** 四态 → 画面。只做状态分发，不读数据、不发请求、不改路由 */
export function ResourceStateView<T>({ state, notFound, error, loading, children }: ResourceStateViewProps<T>): ReactNode {
  switch (state.kind) {
    case 'loading':
      // 同 components/ui.tsx 的 Loading：三点 + 读屏文字
      return loading ?? (
        <div className="loading-inline" role="status">
          <span className="dots" aria-hidden="true"><span /><span /><span /></span>
          <span className="sr-only">{t('正在加载')}</span>
        </div>
      )
    case 'ready':
      return children ?? null
    case 'not_found':
      // 找不到不是错误：不给「重试」（重试再多次也还是没有），给的是「返回」这类出口，由调用方通过 notFound 传
      return notFound ?? (
        <div className="empty">
          <div className="t-body empty-text">{t('找不到这项内容，可能已经删掉了。')}</div>
        </div>
      )
    case 'error':
      // 同 components/ui.tsx 的 ErrorState（非 compact）：标题 + 用户文案 + 重试；message 由调用方用 userMessage / q.error 翻成人话
      return error ?? (
        <div className="empty" role="alert">
          <div className="t-card-title">{t('没加载出来')}</div>
          <div className="t-body empty-text">{state.message || t('出了点问题，再试一次。')}</div>
          <div className="empty-act"><button className="btn sm" onClick={state.onRetry}>{t('重试@@加载')}</button></div>
        </div>
      )
  }
}

/** 还没开始 / 正在拉：注册表没回来、请求在飞 */
export const resourceLoading = (): ResourceState<never> => ({ kind: 'loading' })
/** 拿到了：data 交给调用方渲染 */
export const resourceReady = <T,>(data: T): ResourceState<T> => ({ kind: 'ready', data })
/** 拉完了但没有这一条（id 不存在 / 已移除 / 当前 Core 不支持）：resourceId 进文案 */
export const resourceNotFound = (resourceId: string): ResourceState<never> => ({ kind: 'not_found', resourceId })
/** 请求失败：message 用 userMessage / q.error 翻成人话，onRetry 接 refetch */
export const resourceError = (message: string, onRetry: () => void): ResourceState<never> => ({ kind: 'error', message, onRetry })

/** 类型收窄：ready 才拿得到 data（详情页开头 if (!isResourceReady(st)) return <ResourceStateView state={st} …>;） */
export const isResourceReady = <T,>(state: ResourceState<T>): state is Extract<ResourceState<T>, { kind: 'ready' }> => state.kind === 'ready'
