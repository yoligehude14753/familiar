// 输入栏麦克风怎么显示（语音输入 voice_input，docs/design/voice-input.md）。用哪个引擎、Core 能不能识别由 lib/dictation 判（握手的 hello_ok.voice.server 在那里读）。
//   回复进行中也照常可用（T-390）：说的字进输入框、不自动发，按发送才走排队列表；顺序 + 输入框 麦克风 发送 停止。
//   hidden：不放（模块关着、或这台设备没有可用的识别引擎）；off：有引擎但用不了（缺权限等），灰掉，点了说原因；
//   ready：能用；preparing：还没开始听——浏览器在装语言包、或 Core 在下识别模型（显示进度），点了取消；listening：正在听；
//   finishing：说完了，等最后一段识别（≤2 秒），不可点。
export type MicState = 'hidden' | 'off' | 'ready' | 'preparing' | 'listening' | 'finishing'
export function micState(o: { moduleOn: boolean; hasEngine: boolean; blocked: boolean; phase: 'idle' | 'starting' | 'preparing' | 'listening' | 'stopping'; downloading?: boolean }): MicState {
  if (!o.moduleOn || !o.hasEngine) return 'hidden'
  if (o.phase === 'stopping') return 'finishing'
  if (o.phase === 'preparing' || (o.phase === 'starting' && o.downloading)) return 'preparing'
  if (o.phase !== 'idle') return 'listening'
  return o.blocked ? 'off' : 'ready'
}
