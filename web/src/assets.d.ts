// 图片资源按地址导入（Vite 把小于 4 KB 的内联成 data URI，其余出独立文件）；tsconfig 的 types 为空，不加载 vite/client，这里只声明用到的类型
declare module '*.svg' {
  const assetUrl: string
  export default assetUrl
}
