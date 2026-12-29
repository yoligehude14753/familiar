// 401（AuthN）与 403（AuthZ）全栈分流（规范 §2.2 契约 A「AuthN(401) vs AuthZ(403) 全栈协议」）。
// 两类失败在用户看来都是「不让做」，但在端上的处置完全相反：
//   401 = 这台设备/这个令牌不再被认（token_invalid / token_expired / device_revoked）→ 清会话 + 回配对（加入）页重新接；
//   403 = 认得出你是谁，只是这件事不归你做（fence_denied / role_insufficient / os_permission_denied /
//         cloud_review_disabled / policy_locked / project_frozen / readonly_admin_violation）→ 只弹一句提示或就地内联报错，
//         绝不清登录态、绝不跳配对页、绝不触发重新登录（不然用户以为被踢出去了，其实只是没这个权限）。
// 判据是错误码优先、HTTP 状态兜底：Core 的 WS res 帧只有 code 没有状态码，HTTP 端点两样都有。
// 兜底红线：没有 code 的 5xx（502 / 503 / 504）永远不算 AuthN——它是对面坏了或正在重启，按「稍后重试」处理。
import { lang, t } from './i18n'

/** 三分类：authn（要重新配对）/ authz（就地提示）/ other（网络、5xx、业务错，两样都不是） */
export type FailureClass = 'authn' | 'authz' | 'other'

/** 401 专用码：令牌缺失 / 过期 / 签名无效 / 设备已被吊销。只有这三个该清会话 */
export const AUTHN_CODES = ['token_invalid', 'token_expired', 'device_revoked'] as const
/** 403 专用码：全部授权类拒绝。一个都不许清会话 */
export const AUTHZ_CODES = [
  'fence_denied', 'role_insufficient', 'os_permission_denied', 'cloud_review_disabled',
  'policy_locked', 'project_frozen', 'readonly_admin_violation',
  // B1：设备数超上限（16 台）。403 不是 AuthN——令牌和设备都还在，只是这台机器不能再加入。
  // 归 authz 就不会清会话、不会跳配对页，只弹一句「先去设备页移除一台」（契约第 1 条）。
  'device_limit',
] as const

const AUTHN = new Set<string>(AUTHN_CODES)
const AUTHZ = new Set<string>(AUTHZ_CODES)

export const isAuthnCode = (code: string | undefined | null): boolean => !!code && AUTHN.has(code)
export const isAuthzCode = (code: string | undefined | null): boolean => !!code && AUTHZ.has(code)

/**
 * 判定一次失败属于哪一类。顺序：码 > 状态码 > other。
 * 先看码是因为 WS 的 res 帧没有 HTTP 状态；随后按状态兜底，让老 Core（还不发这些码）也能分对。
 * 5xx / 无码 / 网络错一律 other —— 这里以前把 503 当成「要重新配对」，一次 Core 重启就把所有人踢回加入页。
 */
export function classifyFailure(status?: number, code?: string): FailureClass {
  if (isAuthnCode(code)) return 'authn'
  if (isAuthzCode(code)) return 'authz'
  if (status === 401) return 'authn'
  if (status === 403) return 'authz'
  return 'other'
}

/** 403 各码给用户的一句话（不出现码本身、不出现后端原文）；未知码给通用句 */
export function authzText(code?: string): string {
  switch (code) {
    case 'fence_denied': return t('这个位置不在你能访问的项目目录里，换项目里的文件再试。')
    case 'role_insufficient': return t('你现在只能看这个项目，改动要项目拥有者给你开权限。')
    case 'os_permission_denied': return lang === 'en' ? 'The Agent Computer denied access to this file.' : 'Agent Computer 的系统权限不允许操作这个文件。'
    case 'cloud_review_disabled': return lang === 'en' ? 'Cloud review is off for this project. Choose a model running on the Agent Computer.' : '此项目已关闭云端检视，请选用在 Agent Computer 上运行的模型。'
    case 'policy_locked': return lang === 'en' ? 'A policy on the Agent Computer locks this setting.' : 'Agent Computer 的全局策略已锁定这项设置。'
    case 'project_frozen': return t('这个项目已经冻结（从它派生出了新的一条线），不能再改。')
    case 'readonly_admin_violation': return t('管理员模式只能看，不能改别人的东西。')
    case 'device_limit': return DEVICE_LIMIT_TEXT
    default: return t('这件事现在不允许做。')
  }
}

/** 设备数超上限（14/16 台）时给用户的那一句：说清是什么、去哪儿解决（契约第 1 条逐字） */
export const DEVICE_LIMIT_TEXT = t('已达 16 台设备上限，请先在设置 › 设备移除一台')

/** 拦截器要做的两件事由界面层注入（http.ts 不 import React / 路由，单测里也好换） */
export type HttpHandlers = {
  /** 401：清会话 + 跳配对（加入）页。同一次失败风暴只叫一次 */
  relogin: (e: { code?: string; status?: number }) => void
  /** 403：只弹提示（Toast / 内联），不碰登录态 */
  notice: (text: string, e: { code?: string; status?: number }) => void
}

let handlers: HttpHandlers | null = null
/** 界面层在启动时挂上；传 null 摘掉（单测复位用） */
export function setHttpHandlers(h: HttpHandlers | null) { handlers = h }

/** 一次失败风暴（断网回来一堆请求同时 401）只跳一次：同一毫秒窗口内的重复 401 直接吞掉 */
export const AUTHN_QUIET_MS = 1_000
let lastAuthnAt = 0

/** 复位节流窗口（单测用） */
export function resetInterceptors() { lastAuthnAt = 0; handlers = null }

/**
 * 全局拦截器的唯一入口：按码/状态分流派发。
 * 返回值让调用方自己接着处理（401 的调用方仍要抛错，403 的仍要就地显示）。
 * now 可注入，单测不用等真实时间。
 */
export function interceptFailure(status: number | undefined, code: string | undefined, now = Date.now()): FailureClass {
  const cls = classifyFailure(status, code)
  if (cls === 'authn') {
    if (now - lastAuthnAt < AUTHN_QUIET_MS) return cls
    lastAuthnAt = now
    handlers?.relogin({ code, status })
    return cls
  }
  if (cls === 'authz') handlers?.notice(authzText(code), { code, status })
  return cls
}

/** 错误体最大认多大：Core 的 error 对象是几十字节的小 JSON；再大的是网关的 HTML 错误页，不去猜里面的码 */
export const MAX_ERROR_BODY = 16 * 1024

/** 从一个 HTTP 回应里取错误码（{error:{code}} 与平铺 {code} 两种都认）；取不到返回 undefined。
 *  只看副本（r.clone()），调用方还要接着用原来那个 Response 读正文。 */
export async function failureCode(r: Response): Promise<string | undefined> {
  try {
    const len = Number(r.headers.get('content-length'))
    if (Number.isFinite(len) && len > MAX_ERROR_BODY) return undefined
    const b = (await r.clone().json()) as { error?: { code?: string }; code?: string } | null
    const code = b?.error?.code ?? b?.code
    return typeof code === 'string' && code ? code : undefined
  } catch { return undefined }
}

/**
 * 带拦截器的 fetch：只有失败（且可能是 401/403）时才读一次错误码再分流，成功路径零开销。
 * 已登录会话下发的请求都走这里；访客只读链接、/v1/health 探活不在这里（它们没有「登录态」可清）。
 */
export async function httpFetch(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  const r = await fetch(input, init)
  if (!r.ok) {
    if (handlers && classifyFailure(r.status) !== 'other') void failureCode(r).then((c) => interceptFailure(r.status, c))
  }
  return r
}

/** 从抛出来的东西上取 HTTP 状态（fetch 封装里 Object.assign(new Error(..), {status}) 的写法到处都是） */
export function statusOf(e: unknown): number | undefined {
  const s = (e as { status?: unknown } | null)?.status
  return typeof s === 'number' ? s : undefined
}
