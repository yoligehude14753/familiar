// 有团队版（VITE_GROUP=1，默认）的 Group 路由入口：vite.config.ts 把 @group-pages 别名指到这里。
// 真分发仍在 pages/Projects.tsx 的 GroupRoutePage（懒加载），所以这一份只是「知道去哪儿取」的一行 import，
// Group 那一族页面与 lib/group.ts 留在按需块里，首包不因此变大。
// 无团队版用的是 group/pages-stub.tsx（渲染 null）；两边导出的 API 必须一致。
import { lazy } from 'react'

export const GroupRoutePage = lazy(() => import('../pages/Projects').then((m) => ({ default: m.GroupRoutePage })))
