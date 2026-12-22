// 开发者模式开关：关于页连点版本 7 次打开（pages/Settings.tsx），存本机 localStorage。
// 放在 lib：设置页、管理页（实验组）、功能关闭提示都要读，不能让它们互相引用页面文件。
export const DEV_KEY = 'pam.dev'
export function isDevMode(): boolean {
  try { return typeof localStorage !== 'undefined' && localStorage.getItem(DEV_KEY) === '1' } catch { return false }
}
