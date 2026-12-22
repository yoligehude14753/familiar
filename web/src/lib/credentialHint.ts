// 输入框里像是写了密码 / 验证码时，发送前在框上方提醒一句（不拦发送）。判法与 Core credentials.py、Android ui/CredentialHint.kt 同，三边测试读同一份正反例 core/tests/data/credential_cases.json：
// 「密码 / 支付密码 / 验证码 / 口令 / PIN / password …」或「你可以输 / 帮我输」（这条里另提到密码、验证码、支付）后面紧跟 4–8 位数字或带数字的口令串；
// 订单号、金额、件数、带单位的数字不算。发出去 Core 也会把值换成「（已隐去的密码）」，这里只是让他先知道。
const CODE_KEY = String.raw`(?:短信|手机|登录|动态)?(?:验证码|校验码|动态码|安全码)|\b(?:otp|verification code|security code|one[- ]time code)\b`
const PW_KEY = String.raw`(?:支付|银行卡|信用卡|储蓄卡|交易|登录|登陆|开机|锁屏|解锁|取款|账户|账号|网银|微信|支付宝|钱包|App|app|手机|电脑|wifi|WiFi|WIFI|Wi-Fi)?(?:密码|口令)|PIN码?|\b(?:password|passwd|passcode|pwd|pin)\b`
const WEAK_KEY = String.raw`(?:(?:你|您)(?:可以|就|直接|帮我|替我|给我|先)?|帮我|替我)(?:输入?|填(?:入|上)?)`
const GAP = String.raw`(?:\s*(?:is|was|:)\s*|[\s:：=，,、是为就也成用的了]{0,6})["'“‘「『（(\[]?\s*`
const UNIT = String.raw`(?!\s*(?:年|月|日|号|位|元|块|毛|角|次|个|分钟|分|秒|岁|%|％|天|小时|件|斤|公斤|克|kg|g\b|ml|米|km|楼|层|室|栋|单元|折|人|台|张|条|家))`
// 不用后行断言：旧版 WKWebView（Safari 16.4 以前）不认，整页会起不来；数字总紧跟在说法或 GAP 后面，前一个字符不会是数字
const DIGITS = String.raw`\d{4,8}(?![\d.,，]\d|\d)${UNIT}`
const MIXED = String.raw`(?=[A-Za-z0-9!@#$%^&*_\-+=.]*\d)(?=[A-Za-z0-9!@#$%^&*_\-+=.]*[A-Za-z])[A-Za-z0-9!@#$%^&*_\-+=.]{6,32}(?![A-Za-z0-9!@#$%^&*_\-+=.])`
const STRONG = new RegExp(`(?:${CODE_KEY}|${PW_KEY})${GAP}(?:${DIGITS}|${MIXED})`, 'i')
const WEAK = new RegExp(`${WEAK_KEY}${GAP}${DIGITS}`, 'i')
const CONTEXT = /密码|口令|验证码|校验码|动态码|支付|付款|指纹|\b(?:password|passcode|pin|otp)\b/i

export function looksLikeCredential(text: string): boolean {
  const t = text || ''
  return STRONG.test(t) || (CONTEXT.test(t) && WEAK.test(t))
}
