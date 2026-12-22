// standard 构建的 AdminConsole 空壳（WP-01）：vite.config.ts 把 @enterprise-console 别名指到这里，
// 于是企业版管理页（含它全部文案）根本不进 standard 包。别往这个文件加任何界面或请求。
export function AdminConsole() { return null }
