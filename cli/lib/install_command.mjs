// 安装 / 卸载命令的唯一来源：npm 包名只在这里出现一次，其余地方的命令串都从它拼出来（i18n、README、文档、
// 站点下载页、Core 的配置表与卸载清单）。要改包名只改这里的默认值，再跑 ops/ci/sync_install_copy.py --apply。
//
// 为什么包名不是 familiar：npm 上的 familiar 是另一个项目（0.2.0，"a command line-based 'helper' for Git"），
// 照 `npx familiar install` 打字的用户装到的是别人的 CLI，本产品一个字节都没装上。命令名仍是 familiar（bin 不变），
// 只有包名带作用域。产品要换发布身份时，改默认值（或构建时设 FAMILIAR_NPM_PACKAGE）并同步 cli/package.json，
// 发布门禁 ops/ci/check_release_identity.py 会拦两边不一致。

export const PACKAGE_NAME_DEFAULT = '@yoliyoli/familiar'

// 包名只在启动时解析一次：文案、门禁、测试读到的是同一个值，不会因为读到一半改了环境变量而分成两个。
export function resolvePackageName(env = process.env) {
  const v = String(env.FAMILIAR_NPM_PACKAGE ?? '').trim()
  return v || PACKAGE_NAME_DEFAULT
}

export const PACKAGE_NAME = resolvePackageName()

export const INSTALL_CMD = `npx ${PACKAGE_NAME} install`
export const UNINSTALL_CMD = `npx ${PACKAGE_NAME} uninstall`

// `npx <包名> <子命令>`：owner 这类多段子命令用，避免各处再手抄一次包名。
export function npxCmd(sub) {
  return `npx ${PACKAGE_NAME} ${sub}`
}

// 旧写法（`npx familiar`，可跟安装 / 卸载 / owner 等子命令，也可带 @latest）→ 现在的命令。
// 已经带包名的 `npx @scope/familiar` 不匹配：npx 后面必须直接跟 familiar，中间只有空格。
// 紧跟在 `/` 后面说明这是正则字面量（`/npx familiar uninstall/`），替换时把包名里的斜杠转义，否则正则语法就断了。
// 幂等：对改写过的文本再跑一次没有任何变化。
const LEGACY_RE = /(?<![\w.-])npx[ \t]+familiar(?![-\w.])/g
const ESCAPED_NAME = PACKAGE_NAME.replace(/\//g, '\\/')

export function rewrite(text) {
  return String(text).replace(LEGACY_RE, (match, offset, whole) =>
    `npx ${offset > 0 && whole[offset - 1] === '/' ? ESCAPED_NAME : PACKAGE_NAME}`)
}

export function hasLegacy(text) {
  return new RegExp(LEGACY_RE.source).test(String(text))
}
