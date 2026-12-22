// 页面级「加载中…」的兜底：等久了换一句「网络有点慢」，再久就说没加载出来并给重试，不会一直转下去（Mac 网页冒烟 74 F6：经通道访问时设置页一直停在「加载中…」）。
// 门槛用同一组数：和连接条（lib/net.ts CONN_UI）一样，慢网络上第一次拉页面常要 3–10 s，太早报错会把能通的也吓回去。
// 纯函数；组件在 components/ui.tsx LoadingPage。测试：web/test/loadGuard.test.ts
export const LOAD = { slowMs: 8_000, failMs: 25_000 }
export type LoadPhase = 'loading' | 'slow' | 'failed'
export const loadPhase = (elapsedMs: number): LoadPhase => (elapsedMs >= LOAD.failMs ? 'failed' : elapsedMs >= LOAD.slowMs ? 'slow' : 'loading')
