// 顶层错误边界的路由复位判断（纯函数，单测直接测；组件见 components/AppErrorBoundary.tsx）
export type BoundaryState = { failed: boolean; at: string }
/** 出错后换了路由（hash 变了）就复位：一页的异常不该把后面每一页都带成错误页；还在原路由上则保持错误页 */
export const resetOnRoute = (s: BoundaryState, hash: string): BoundaryState => (s.failed && s.at !== hash ? { failed: false, at: hash } : s)
