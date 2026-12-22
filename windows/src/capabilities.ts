/** 壳声明给网页的能力（window.__PAM_NATIVE__.capabilities）。声明了的网页才交给壳做（web lib/bridge.ts NATIVE_MESSAGES）；没声明的走浏览器做法。
 *  mic：网页可以在窗口里录音（getUserMedia，只放行同源、仅音频，见 navigation.ts mediaPermissionAllowed）；语音输入走 Core 识别。壳不内置识别引擎。 */
export function shellCapabilities(localCoreBundled: boolean): string[] {
  return ['share_code', 'share_check', 'custom_entry', 'update_on_connect', 'mic', 'exec_mode_confirmation', ...(localCoreBundled ? ['local_core', 'own_familiar', 'keep_awake', 'login_item'] : [])]
}
