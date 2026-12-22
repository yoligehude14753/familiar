// 无团队版（VITE_GROUP=0）设置首页的团队入口空壳：vite.config.ts 把 @group-settings 别名指到这里。
// 「团队项目」「项目功能」两行与「检视与云端（全局默认）」整块都不画，pages/ProjectSettings 也不进 nogroup 包。
// 别往这个文件加界面或请求。有团队版用的是 group/settings.tsx；两边导出的 API 必须一致。
export function ProjectEntry() {
  return null
}
