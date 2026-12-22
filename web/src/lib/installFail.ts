// 安装失败给人看的：脚本 / 命令给的原始报错（多半是英文）只放进「查看详情」，主行只写一句通用的话。
// 分类由 Core 的 fail_code 给（装推理引擎，lib/engineSetup.ts failureView）；这里的来源（装 Familiar 到自己的服务器、脚本经中继带回一句原因）没有结构化类别，
// 不按报错原文猜原因（不用正则 / 关键词理解文字）。已经是中文的说明（install_core.sh 的 die / STEP:fail 自带中文原因和下一步）原样保留，不重复包一层。
// 测试：web/test/installFail.test.ts
import { t } from './i18n'

const CJK = /[\u4e00-\u9fff]/

/** line：给人看的一句；detail：原始报错（展示在「查看详情」里，没有则 null）。
 *  原文本来就是中文说明（脚本自带原因和下一步）：原样当 line，不再包一层、也没有详情 */
export function installFailure(raw: string | null | undefined): { line: string; detail: string | null } {
  const text = (raw ?? '').trim()
  if (!text) return { line: t('安装失败，请重试'), detail: null }
  if (CJK.test(text)) return { line: text, detail: null }
  return { line: t('没装成。再点一次；还不行，点开「查看详情」，把内容发给我们。'), detail: text }
}
