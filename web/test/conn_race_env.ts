// 浏览器打包页的全局常量桩（vite.config.ts 的 define 在 rolldown 里没有）；必须第一个 import。conn_race_browser.mjs 用。
const g = globalThis as any
g.__PAM_LOCALE__ ??= 'zh'; g.__PAM_VERSION__ ??= '0.0.0-test'; g.__PAM_BUILD__ ??= ''; g.__PAM_NOTES__ ??= ''
export {}
