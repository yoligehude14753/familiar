// Transport factory: browser shells keep the WebSocket/Noise web transport; native shells with the
// contract v1 descriptor use the Native Transport adapter. Unknown/legacy shells fall back to web.
import { isNativeTransportShell, isNative } from '../bridge'
import { isTransportDescriptor } from './contract'
import type { NativeSession, StoredSession } from '../bridge'
import type { CoreTransport, TransportMode } from './types'
import { NativeTransport } from './nativeTransport'
import { WebTransport } from './webTransport'

export * from './types'
export * from './contract'
export { NativeTransport, nativeAuthLogin, nativeAuthDevice, nativeAuthRefresh, nativeAuthJoin, nativeAuthCancel } from './nativeTransport'
export { WebTransport } from './webTransport'

export function detectTransportMode(): TransportMode {
  try {
    const t = (globalThis as any).window?.__PAM_NATIVE__?.transport
    return isNative() && isNativeTransportShell() && isTransportDescriptor(t) ? 'native' : 'web'
  } catch { return 'web' }
}

export function createTransport(prefs: { mode?: TransportMode; session: StoredSession | NativeSession }): CoreTransport {
  const mode = prefs.mode ?? detectTransportMode()
  if (mode === 'native') return new NativeTransport(prefs.session)
  return new WebTransport(prefs.session)
}
