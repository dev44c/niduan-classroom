// 浏览器 WebAuthn 适配层：
//   服务端给的 PublicKeyCredentialCreationOptions / RequestOptions 字段是
//   base64url 字符串，浏览器 navigator.credentials API 需要 ArrayBuffer。
//   这里负责双向转换。

function b64uToBuf(s: string): ArrayBuffer {
  // base64url → base64：替换字符 + 按 4 对齐补 '='
  const b64 = (s || '').replace(/-/g, '+').replace(/_/g, '/')
  const pad = (4 - (b64.length % 4)) % 4
  const padded = b64 + '='.repeat(pad)
  const bin = atob(padded)
  const buf = new Uint8Array(bin.length)
  for (let i = 0; i < bin.length; i++) buf[i] = bin.charCodeAt(i)
  return buf.buffer
}

function bufToB64u(buf: ArrayBuffer | Uint8Array): string {
  const bytes = buf instanceof Uint8Array ? buf : new Uint8Array(buf)
  let bin = ''
  for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i])
  return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
}

/** WebAuthn 是否可用（浏览器原生支持） */
export function isPasskeySupported(): boolean {
  return (
    typeof window !== 'undefined' &&
    !!window.PublicKeyCredential &&
    typeof navigator !== 'undefined' &&
    !!navigator.credentials
  )
}

/** 询问平台是否可用本机认证器（Touch ID / Windows Hello / 指纹） */
export async function isPlatformAuthenticatorAvailable(): Promise<boolean> {
  if (!isPasskeySupported()) return false
  try {
    return await window.PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable()
  } catch {
    return false
  }
}

/** 把服务端 options（base64url 字段）转换成浏览器可用的对象，调用 navigator.credentials.create */
export async function createPasskey(options: any): Promise<any> {
  const o = JSON.parse(JSON.stringify(options))
  o.challenge = b64uToBuf(o.challenge)
  if (o.user?.id) o.user.id = b64uToBuf(o.user.id)
  if (Array.isArray(o.excludeCredentials)) {
    o.excludeCredentials = o.excludeCredentials.map((c: any) => ({
      ...c,
      id: b64uToBuf(c.id)
    }))
  }
  const cred = (await navigator.credentials.create({ publicKey: o })) as PublicKeyCredential
  if (!cred) throw new Error('用户取消或浏览器拒绝创建通行密钥')
  const resp = cred.response as AuthenticatorAttestationResponse

  const transports: string[] =
    typeof (resp as any).getTransports === 'function' ? (resp as any).getTransports() : []
  return {
    id: cred.id,
    rawId: bufToB64u(cred.rawId),
    type: cred.type,
    authenticatorAttachment: cred.authenticatorAttachment,
    response: {
      clientDataJSON: bufToB64u(resp.clientDataJSON),
      attestationObject: bufToB64u(resp.attestationObject),
      transports
    }
  }
}

/** 调用 navigator.credentials.get，返回服务端期望的 JSON */
export async function getPasskey(options: any): Promise<any> {
  const o = JSON.parse(JSON.stringify(options))
  o.challenge = b64uToBuf(o.challenge)
  if (Array.isArray(o.allowCredentials)) {
    o.allowCredentials = o.allowCredentials.map((c: any) => ({
      ...c,
      id: b64uToBuf(c.id)
    }))
  }
  const cred = (await navigator.credentials.get({ publicKey: o })) as PublicKeyCredential
  if (!cred) throw new Error('用户取消或未选择通行密钥')
  const resp = cred.response as AuthenticatorAssertionResponse
  return {
    id: cred.id,
    rawId: bufToB64u(cred.rawId),
    type: cred.type,
    authenticatorAttachment: cred.authenticatorAttachment,
    response: {
      clientDataJSON: bufToB64u(resp.clientDataJSON),
      authenticatorData: bufToB64u(resp.authenticatorData),
      signature: bufToB64u(resp.signature),
      userHandle: resp.userHandle ? bufToB64u(resp.userHandle) : null
    }
  }
}
