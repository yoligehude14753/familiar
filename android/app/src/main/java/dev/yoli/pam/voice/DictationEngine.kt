// 一次听写的统一接口：自带模型（SherpaDictationEngine）和 Core 识别（ServerDictationEngine）都实现它，输入栏只认这个。
// 回调都在主线程；text 是这一次说到现在的整句，不是增量。
package dev.yoli.pam.voice

interface DictationEngine {
    interface Callback {
        /** 引擎真的能收音了（识别器已加载、录音已开 / Core 已接受开始）：界面这时才显示「正在听」，之前是「启动中」 */
        fun onReady()
        /** Core 的识别模型还没下好（开始请求回 not_available 并带 model）：这一次不开始，界面留在「启动中」显示进度；引擎到此结束，不再回调 */
        fun onCoreModel(model: AsrRoute.CoreModel)
        /** 到目前为止听到的整句（不是增量） */
        fun onPartial(text: String)
        fun onLevel(rmsDb: Float)
        /** 说完了（引擎判断或用户点了停止），在等最终结果 */
        fun onFinishing()
        fun onDone(text: String)
        fun onFailed(why: VoiceInput.Why)
    }

    fun start()
    /** 用户点了停止：按已说的收尾 */
    fun stop()
    /** 离开页面、切会话：丢掉，不回调 */
    fun cancel()
}
