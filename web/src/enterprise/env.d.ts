// 构建期注入的环境变量声明（web/tsconfig.json 的 types 是空数组，没有引 vite/client）。
// Vite 在 build 时会把这些 import.meta.env.* 内联成字面量，所以下面只是类型声明，没有运行期成本。
export {}

declare global {
  interface ImportMeta {
    readonly env: {
      /** 版本门控：standard | enterprise。enterprise 才把治理视图打进产物。 */
      readonly VITE_EDITION?: string
      readonly [key: string]: unknown
    }
  }
}
