// 语音输入（voice_input 模块，docs/design/voice-input.md）：手机自带 sherpa-onnx 模型识别（SherpaDictationEngine，模型见 AsrModel），
// 卡 / 配置差 / 引擎不可用时交给自己的 Core（ServerDictationEngine）。音频不出手机（交给 Core 时只发到自己的服务器）、不走云端。
// 这里是不碰系统的纯逻辑：引擎选择、识别文字接到已有文字后面。
package dev.yoli.pam.voice

object VoiceInput {
    const val MODULE = "voice_input"

    /** 为什么用不了；界面按它出一行原因。 */
    enum class Why {
        /** 没给录音权限，且系统不再弹框 */
        NoPermission,
        /** 麦克风被占用或录音出错 */
        MicBusy,
        /** 没听到话 */
        NoSpeech,
        /** 自带模型文件损坏（校验不一致）：已删掉，之后重新下载；这一次交给 Core */
        ModelCorrupt,
        /** 自带引擎起不来（原生库或模型加载失败，文件本身没问题）：这一次交给 Core */
        EngineFailed,
        /** 服务器识别的路数满了 */
        ServerBusy,
        /** 服务器识别用不了（没连上、Core 不支持或关着、出错） */
        ServerDown,
        /** 服务器识别听到一半断了（已识别的字留着） */
        ServerLost,
    }

    /** 自带模型在哪：还不知道（握手没到、本机也没有）/ 握手有清单、本机没下完 / 本机下好了 */
    enum class ModelAvail { Unknown, Hosted, Ready }

    /** 输入栏的本机引擎：还不知道 / 自带模型 / 自带模型要先下载（点了出下载行；这一次可以交给 Core）/ 这台设备跑不了自带引擎（不是 arm64 或原生库加载失败过） */
    enum class Engine { Pending, Sherpa, Offer, None }

    /** 选本机引擎：原生库在这台机器上用不了（[sherpaOk] false）= None；本机下好了 = Sherpa；握手有清单 = Offer；还不知道 = Pending。系统本机识别不参与。 */
    fun choose(model: ModelAvail, sherpaOk: Boolean): Engine = when {
        !sherpaOk -> Engine.None
        model == ModelAvail.Ready -> Engine.Sherpa
        model == ModelAvail.Hosted -> Engine.Offer
        else -> Engine.Pending
    }

    /** 音频模式（AudioManager.MODE_*）说明来电或在通话：1 响铃、2 电话、3 网络通话、4 来电筛选、5/6 通话转接。这时停听写，已识别的字留着。 */
    fun callInterrupts(audioMode: Int): Boolean = audioMode in 1..6

    /** 识别文字接在开始听之前框里已有的字后面：中文直接接；两边都是字母数字时补一个空格。 */
    fun join(prefix: String, heard: String): String {
        val h = heard.trim()
        if (h.isEmpty()) return prefix
        if (prefix.isEmpty()) return h
        val a = prefix.last()
        val b = h.first()
        return if (!a.isWhitespace() && a.isAsciiWord() && b.isAsciiWord()) "$prefix $h" else prefix + h
    }

    private fun Char.isAsciiWord() = this < '\u0080' && isLetterOrDigit()
}
