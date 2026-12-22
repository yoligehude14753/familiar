// 字节编码的两个小工具（共享口令网页预检 shareWebCheck 和自己的机器 ownMachine 共用，原来各写了一份）。不引任何依赖。

const B32 = 'abcdefghijklmnopqrstuvwxyz234567'

/** RFC 4648 base32，小写、不补 =（和通道 / 壳的设备编号同一写法） */
export function base32(b: Uint8Array): string {
  let out = '', bits = 0, v = 0
  for (const x of b) { v = (v << 8) | x; bits += 8; while (bits >= 5) { out += B32[(v >>> (bits - 5)) & 31]; bits -= 5 } }
  if (bits > 0) out += B32[(v << (5 - bits)) & 31]
  return out
}

/** 字节 → base64url（不补 =）。注意 noise.ts 里同名 b64u 是反方向（字符串 → 字节） */
export const b64uEncode = (b: Uint8Array): string => btoa(String.fromCharCode(...b)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
