// 占位识别服务：系统要求数字助理声明 recognitionService；不导出、不进系统识别器候选，收到请求直接回错误。
// 语音这一期不做。
package dev.yoli.pam.assist

import android.content.Intent
import android.speech.RecognitionService
import android.speech.SpeechRecognizer

class FamiliarRecognitionService : RecognitionService() {
    override fun onStartListening(recognizerIntent: Intent?, listener: Callback?) {
        runCatching { listener?.error(SpeechRecognizer.ERROR_CLIENT) }
    }
    override fun onCancel(listener: Callback?) {}
    override fun onStopListening(listener: Callback?) {}
}
