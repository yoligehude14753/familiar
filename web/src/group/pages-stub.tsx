// 无团队版（VITE_GROUP=0）的 Group 页面空壳：vite.config.ts 把 @group-pages 别名指到这里，
// 于是 pages/Projects 那一族（ProjectHome / IterationDetail / ReviewReport / ProjectSettings / ProjectMembers /
// ProjectCompare / ProjectExport / ProjectShareLinks / SharedProject / JoinTeam，以及 lib/group.ts）根本不在 import 图里，
// nogroup 产物连这些 chunk 都不会有。别往这个文件加界面或请求。
// 有团队版用的是 group/pages.tsx（真组件，懒加载）；两边导出的 API 必须一致。
export function GroupRoutePage(_props: { page: string }) {
  return null
}
