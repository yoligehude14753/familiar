// 浏览器里的入口：把真 CoreClient 挂到 window，让 conn_race_browser.mjs 用 Playwright 驱动。
import './conn_race_env'
import { CoreClient } from '../src/lib/client'
const w = window as any
w.__start = (session: unknown) => { localStorage.clear(); const c = new CoreClient(session as any); w.__c = c; c.start(); return true }
w.__state = () => { const c = w.__c; return { state: c?.info?.state, via: c?.via, coreId: c?.info?.coreId } }
