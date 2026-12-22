# 语音输入：流式听写（voice.dictation.start / finish / cancel + 0x56 二进制帧 + voice.transcript 事件）、识别模型分发（asr_dist）、Core 上的流式识别（stream_asr）。
# 用法：from pam.voice import get_voice; get_voice(app).open_dictation(conn, 16000)
from .service import VoiceService, get_voice

__all__ = ["VoiceService", "get_voice"]
