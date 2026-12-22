# UI 架构根治 · 实施契约（子任务共享）

> 依据：`/Users/yoligehude/Downloads/familiar_ui_architecture_remediation_spec.md`
> 代码库：`/Users/yoligehude/Documents/Familiar147`（**不要提交 git，不要改 core/ 里与本任务无关的文件**）
> 本文是并行开发的接口契约；与 spec 冲突时以 spec 为准，并在回报里说明。

## 0. 通用约束

- 只改自己被分配的文件；需要改别的文件时在回报里写出来，不要擅自改。
- 不跑全量 `npm run build`（并发会互相踩）；只跑与自己文件相关的 `web/test/run_all.sh <name>` 或 `node --test`。
- TS 严格模式（`strict`、`noUnusedLocals`、`isolatedModules`），不要 `any` 兜底；不新增依赖。
- 保留现有中文注释风格；新增导出写一句用途注释。
- 所有新模块必须能在 **node 无 DOM 环境**下被 import（浏览器 API 用 `typeof window !== 'undefined'` 守卫或用依赖注入），否则单测会崩。

## 1. `web/src/lib/layerManager.ts`

```ts
export type LayerKind = 'dialog'|'drawer'|'palette'|'viewer'|'lightbox'|'panel'|'menu'|'popover'
export type CloseReason = 'esc'|'backdrop'|'route-change'|'button'|'programmatic'
export type RoutePolicy = 'close-on-route'|'persist'
export interface LayerRegistration {
  id: string
  kind: LayerKind
  routePolicy?: RoutePolicy            // 默认 close-on-route
  closeOnEsc?: boolean                 // 默认 true
  beforeClose?: (reason: CloseReason) => boolean
  onClose: (reason: CloseReason) => void
}
export interface LayerSnapshot { id: string; kind: LayerKind; zIndex: number }
export interface LayerManagerAPI {
  register(layer: LayerRegistration): () => void
  registerEscapeConsumer(c: { id: string; handleEscape(e: KeyboardEvent): boolean }): () => void
  hasOpenLayers(): boolean
  getStackSnapshot(): ReadonlyArray<LayerSnapshot>
  getZIndex(id: string): number
  notifyRouteChange(prevRouteKey: string, nextRouteKey: string): void
  dispatchEscape(e: Pick<KeyboardEvent,'key'|'isComposing'|'keyCode'|'preventDefault'|'stopImmediatePropagation'>): boolean
}
export function createLayerManager(opts?: { baseZ?: number }): LayerManagerAPI
export const layerManager: LayerManagerAPI
```

- 单一 `window` keydown **capture** 监听器只在 `layerManager` 单例首次使用时安装；`createLayerManager` 纯逻辑，不装监听。
- `dispatchEscape` 顺序：`isComposing || keyCode===229` → false；EscapeConsumer 逆序，命中 true 即消费；否则栈顶 `closeOnEsc!==false` → `beforeClose?.('esc')===false` 则消费但不关；否则 `onClose('esc')`；有层被处理时 `preventDefault` + `stopImmediatePropagation`，返回 true；无层返回 false。
- `zIndex = baseZ(1000) + index*10`；同 id 再注册移到栈顶并重算；注销后重算。
- `notifyRouteChange` 自顶向下关闭 `routePolicy!=='persist'` 的层（`onClose('route-change')`）。
- 不 import `router`（避免环）；路由联动由 `useLayer.ts` 订阅 `router` 完成（见 §2），或用注入的 `onRouteChange`。

## 2. `web/src/lib/useLayer.ts`

```ts
export function useLayer(open: boolean, opts: Omit<LayerRegistration,'id'> & { id?: string }): number // 返回 zIndex
export function useEscapeConsumer(active: boolean, handle: (e: KeyboardEvent) => boolean): void
```

- 内部 `useRef` 保存最新回调，`useId` 或自增 id；`open` 变化才注册/注销。
- 模块加载时（浏览器）订阅 `router.onRouteChange`，把 `prev/next` 转给 `layerManager.notifyRouteChange`；node 环境跳过。
- 返回的 zIndex 用于浮层根节点 `style={{ zIndex }}`。

## 3. `web/src/lib/router.ts`

```ts
export interface RouteLocation { page: string; q?: Record<string,string|undefined> }
export interface RouterAPI {
  push(page: string, q?: Record<string,string|undefined>): void
  replace(page: string, q?: Record<string,string|undefined>): void
  back(fallback: RouteLocation): void
  registerLeaveGuard(guard: () => boolean): () => void
  canGoBack(): boolean
  getLocation(): RouteLocation
  subscribe(fn: () => void): () => void
}
export function onRouteChange(fn: (prevKey: string, nextKey: string) => void): () => void
export function buildHash(loc: RouteLocation): string
export function parseHash(hash: string): RouteLocation
export function routeKey(loc: RouteLocation): string
export function defaultBack(loc: RouteLocation): RouteLocation
export function createRouter(deps: { history: History; location: Location; sessionStorage: Storage }): RouterAPI
export const router: RouterAPI
```

- `history.state` 写 `{ __familiarSessionId, __familiarIdx }`；初始 `replaceState` idx=0；`push` idx+1；`replace` 保持 idx；`canGoBack` 要求同 session 且 idx>0。
- 监听 `popstate` 与 `hashchange`（去重：同一个 key 只通知一次），通知 subscribe 与 onRouteChange。
- `back`: 任一 LeaveGuard 返回 false 则中止；`canGoBack()` → `history.back()`；否则 `replace(fallback.page, fallback.q)`。
- `defaultBack`：`settings?p=developer`→`settings?p=about`；`import-memory|legal`→`settings?p=data-controls`；其它 `settings?p=*`→`settings`；`admin?p=feature|experiments`→`admin?p=advanced`；`admin?p=advanced`→`settings`；`workflow_run`→`workflows`；`chat`→`chat`；其余一级页→`chat`。
- node 测试用假 history/location/sessionStorage。

## 4. 设置 SSOT

- `web/scripts/gen_settings_keys.py`：读 `core/src/pam/modules/settings_rows.toml`，生成 `web/src/generated/settingsRowKeys.ts`：
  ```ts
  export type CoreSettingsRowKey = 'admin' | ...
  export type WebSettingsRowKey = ...   // platforms 含 web/all，缺省视为 web
  ```
  toml 每行新增 `kind = "subpage"|"own_page"`、`platforms = ["web","android",...]`（缺省按 `["all"]` 处理）。
- `web/src/lib/settingsRegistry.ts`：`SETTINGS_ROW_SPECS satisfies Record<WebSettingsRowKey, SettingsEntrySpec>` + `EXTRA_SETTINGS_SUBPAGES` + `ALL_SETTINGS_ENTRIES`；不编辑 `Settings.tsx`（由另一个任务迁移）。
- `web/src/components/ResourceStateView.tsx`：`ResourceState<T>` 四态 + `<ResourceStateView state=... notFound=... />`，不依赖具体页面。

## 5. 门禁脚本

- `web/scripts/check_i18n.py`：缺译 / 占位符 / `@@` 精确键 / 孤儿（allowlist `web/src/i18n/dynamicKeys.allowlist.json`）；退出码非零即失败。
- `web/scripts/check_ui_invariants.py`：禁止 `web/src/**`（白名单 `lib/layerManager.ts`）注册 window/document keydown Escape；禁止 `location.hash =` 与业务页 `history.back()`（白名单 `lib/router.ts`、`lib/core.tsx` 迁移期）；Core↔Registry 行契约。
- `web/package.json` 加 `check:i18n` / `check:ui` 脚本；不改其它脚本。

## 6. 迁移约定（第二批任务）

- `Dialog`：内部用 `useLayer(true, { kind:'dialog', onClose })`，删 `dialogStack` 与私有 keydown；保留焦点圈定；根节点 `style={{ zIndex }}`。
- 抽屉 / 命令面板 / 放大 / 看图 / 灯箱 / 面板 / 菜单 / 气泡：删除各自 Esc 监听与元素级 Escape 分支（方向键保留），改 `useLayer`。
- 页面返回：`router.back(fallback)`；`App.pageBack()` 改为 `layerManager.hasOpenLayers()` 判断 + `router.back(defaultBack(route))`，不再查 DOM。
- `Admin` 的 `adv` 派生自 `route.q`，切换用 `router.replace`。
- `FeatureDetail` 用 `ResourceState` 区分 loading / not_found / error。

## 7. 回报格式

每个子任务结束时回报：改了哪些文件（绝对路径）、新增导出、跑过的验证命令与结果、未完成/风险、需要 lead 决策的点。
