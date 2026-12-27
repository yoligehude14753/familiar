/** 壳声明给网页的能力（window.__PAM_NATIVE__.capabilities）。声明了的网页才交给壳做（web lib/bridge.ts NATIVE_MESSAGES）；没声明的走浏览器做法。
 *  mic：网页可以在窗口里录音（getUserMedia，只放行同源、仅音频，见 navigation.ts mediaPermissionAllowed）；语音输入走 Core 识别。壳不内置识别引擎。 */
/** 这一包跑在哪个壳上：web 的 isWindowsShell / isLinuxShell 按它分（同一份 Electron 壳出 Windows 与 Linux 两种包） */
export const shellPlatform = (platform: string): 'windows' | 'linux' => (platform === 'linux' ? 'linux' : 'windows')

export function shellCapabilities(localCoreBundled: boolean): string[] {
  return ['share_code', 'share_check', 'custom_entry', 'update_on_connect', 'mic', 'exec_mode_confirmation',
    'native_transport', 'node_projects',
    ...(localCoreBundled ? ['local_core', 'own_familiar', 'keep_awake', 'login_item'] : [])]
}

/** Contract v1 descriptor injected as window.__PAM_NATIVE__.transport when Electron main owns the native transport. */
export const nativeTransportDescriptor = () => ({
  protocol: 1 as const,
  mode: 'native' as const,
  auth: ['login', 'device', 'refresh', 'join'] as Array<'login' | 'device' | 'refresh' | 'join'>,
  relay_tunnel: true,
  ws_tunnel: true,
})
