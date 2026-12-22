// 界面语言：构建期选定（VITE_LOCALE=zh|en，npm run build:zh / build:en），产物只含一种语言，不做运行时切换
// 写法 t('中文原文', ...args)，{0}{1} 按位替换；英文资源在 ../i18n/en.ts，构建时由 vite.config.ts 的 i18n 插件
// 把 t('原文') 直接替换成目标语言的字面量，所以产物里没有另一种语言的字典。'xx@@ctx' 用于同字不同义，中文显示 @@ 前的部分
declare const __PAM_LOCALE__: string // vite.config.ts define，取自 VITE_LOCALE
export type Lang = 'zh' | 'en'
export const lang: Lang = __PAM_LOCALE__ === 'en' ? 'en' : 'zh'
/** Intl 用的 BCP 47 标签 */
export const locale = lang === 'zh' ? 'zh-CN' : 'en-US'

export function t(key: string, ...args: unknown[]): string {
  let s = key.split('@@')[0]
  if (args.length) s = s.replace(/\{(\d+)\}/g, (_, i) => { const v = args[+i]; return v == null || v === false ? '' : String(v) })
  return s
}

export const num = (n: number, o?: Intl.NumberFormatOptions) => new Intl.NumberFormat(locale, o).format(n)
