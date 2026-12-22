// 团队开关（变体契约 §构建开关）：VITE_GROUP=0|1，默认 1。构建期由 vite.config.ts 的 define 换成 '0'/'1' 字面量，
// 运行期只读这个常量，不再看环境。
// 0 = 无团队版：团队/项目/迭代/检视/分享同步这些页面与入口整体不进包（vite 别名 @group-pages / @group-settings 指空壳，
// 见 vite.config.ts），导航不画入口，深链落回聊天，地址栏 #join= / familiar://invite#… 只画一页固定说明。
// 口径：读不到、空串、拼错一律按 1（有团队）——老包 / node 单测里没有 define 时行为不变，只有显式的 '0' 才是无团队版。
// 纯函数只依赖入参，给单测直接用（parseGroup / isGroupPage / GROUP_ROUTES 都不碰 import.meta）。

export type GroupFlag = '0' | '1'

/** 合法取值（vite.config.ts 的 groupOf 做构建期硬失败判定，与运行期同一套口径） */
export const GROUP_FLAGS: readonly GroupFlag[] = ['0', '1']

/** 纯函数：把 VITE_GROUP 的原始值解析成 '0' | '1'。只有精确的 '0' 才是无团队版 */
export function parseGroup(raw: unknown): GroupFlag {
  return raw === '0' || raw === 0 ? '0' : '1'
}

/**
 * 读构建期注入的 VITE_GROUP。两个坑同 src/config/edition.ts：
 * ① node 里跑单测没有 import.meta.env，直接点下去会抛 TypeError；
 * ② try 里必须保留 import.meta.env.VITE_GROUP 这个原样静态写法，vite 构建期才替换得掉（换成变量间接访问就替换不到）。
 */
function rawGroup(): unknown {
  try { return import.meta.env.VITE_GROUP } catch { return undefined }
}

/** 当前构建的团队开关：模块加载时定一次，运行期不切换（包内容在构建期已经决定） */
export const GROUP: GroupFlag = parseGroup(rawGroup())

/**
 * 同一档的布尔字面量（vite.config.ts 的 define：`__GROUP_ENABLED__`，取自同一个 VITE_GROUP）。
 * 作用是让 `groupEnabled` 在产物里直接变成 `false` / `true`：rolldown 不会把 `parseGroup(...)` 这种函数调用折成常量，
 * 但会把 `typeof false === 'boolean' ? false : …` 折掉，于是挂在它后面的分支（Group 路由、导航项、设置行）能真的被删掉。
 * node 单测里没有这个 define，`typeof` 取不到就当 undefined，回落到下面按 VITE_GROUP 算出来的值。
 */
declare const __GROUP_ENABLED__: boolean

/** 这份产物有没有团队功能：所有 Group 入口、页面、导航项都挂在这个常量后面 */
export const groupEnabled: boolean = typeof __GROUP_ENABLED__ === 'boolean' ? __GROUP_ENABLED__ : GROUP !== '0'

/**
 * Group 页面集合（地址是 #/ 后面的路径段，page 里带 /）：projects 列表、p/<pid>/… 项目族、shared/<tok> 访客只读页。
 * 与 lib/group.ts 的 parseGroupRoute 是同一套前缀；这里只判「属不属于 Group」，不解析具体页。
 */
export const GROUP_ROUTES: readonly string[] = ['projects', 'p/', 'shared/']

// 集合只写一次：带 / 的当前缀，其余当前缀也当下沉页（App 里路由、导航、深链都用这一个判定）
const GROUP_EXACT = new Set(GROUP_ROUTES.filter((r) => !r.endsWith('/')))
const GROUP_PREFIXES = GROUP_ROUTES.filter((r) => r.endsWith('/'))

/** 这个 page 是不是 Group 的页（纯语法判断，不看开关：开关由调用处用 groupEnabled 收口） */
export function isGroupPage(page: string): boolean {
  return GROUP_EXACT.has(page) || GROUP_PREFIXES.some((p) => page.startsWith(p))
}

// import.meta.env 的类型声明在 src/config/edition.ts 的 declare global 里（env 的形状只写一处，写两处会 TS2717）
