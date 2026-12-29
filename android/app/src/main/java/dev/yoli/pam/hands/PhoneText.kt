// 手机任务的提示和进度按渠道取词，内部动作描述仍用于日志。
// 由手机任务和通知调用，依赖应用字符串资源。
// JVM 单测没有 Android Context，测试用同一组资源文件提供取词函数。
package dev.yoli.pam.hands

import dev.yoli.pam.R
import dev.yoli.pam.tr

internal var phoneStrings: (Int, Array<out Any?>) -> String = ::tr

internal fun phoneText(id: Int, vararg args: Any?): String = phoneStrings(id, args)

internal fun phoneAppName(label: String?): String = when {
    label == "微信" -> phoneText(R.string.phone_step_wechat)
    label.isNullOrBlank() || packageName.matches(label) -> phoneText(R.string.phone_step_app)
    else -> label
}

private val packageName = Regex("""[a-zA-Z][\w]*(?:\.[a-zA-Z][\w]*){2,}""")

// 手机交接历史的旧问句包含主机附加的操作说明，只取其中的具体问题。
internal fun handoverQuestion(prompt: String): String {
    val prefix = "这一步要你自己在手机上做："
    if (!prompt.startsWith(prefix)) return prompt
    val question = prompt.removePrefix(prefix)
    return question.split(Regex("。(?=「[^」]*」那一页|已经试着把「)"), limit = 2).first()
}
