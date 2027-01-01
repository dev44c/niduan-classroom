/**
 * Typed bridge between Student Vue 3 UI and the native C++ WebView2 host
 * (classroom_ui_host.exe) over window.chrome.webview.postMessage / message events.
 */

export interface HostEnvelope {
  type: 'invoke' | 'reply' | 'event' | 'ready'
  id?: number
  op?: string
  payload?: Record<string, unknown>
}

export type HostEventHandler = (op: string, payload: Record<string, unknown>) => void

interface WebViewHostApi {
  postMessage: (msg: string | Record<string, unknown>) => void
  addEventListener: (event: 'message', listener: (ev: { data: unknown }) => void) => void
  removeEventListener: (event: 'message', listener: (ev: { data: unknown }) => void) => void
}

declare global {
  interface Window {
    chrome?: {
      webview?: WebViewHostApi
    }
    __CLASSROOM_SURFACE__?: string
  }
}

class ClassroomHostBridge {
  private nextId = 1
  private pending = new Map<
    number,
    { resolve: (v: Record<string, unknown>) => void; reject: (err: Error) => void; timer: number }
  >()
  private listeners = new Set<HostEventHandler>()
  private initialized = false
  private mockHandler: ((op: string, payload: Record<string, unknown>) => Promise<Record<string, unknown>>) | null = null

  private ensureInit() {
    if (this.initialized) return
    this.initialized = true
    const wv = window.chrome?.webview
    if (!wv) return
    wv.addEventListener('message', (ev) => {
      const raw = ev.data
      let msg: HostEnvelope | null = null
      if (typeof raw === 'string') {
        try {
          msg = JSON.parse(raw) as HostEnvelope
        } catch {
          return
        }
      } else if (raw && typeof raw === 'object') {
        msg = raw as HostEnvelope
      }
      if (!msg) return
      if (msg.type === 'reply' && typeof msg.id === 'number') {
        const entry = this.pending.get(msg.id)
        if (entry) {
          this.pending.delete(msg.id)
          window.clearTimeout(entry.timer)
          entry.resolve((msg.payload ?? {}) as Record<string, unknown>)
        }
      } else if (msg.type === 'event' && typeof msg.op === 'string') {
        this.dispatchEvent(msg.op, (msg.payload ?? {}) as Record<string, unknown>)
      }
    })
  }

  private dispatchEvent(op: string, payload: Record<string, unknown>) {
    for (const fn of this.listeners) {
      try {
        fn(op, payload)
      } catch {
        // Isolate listener failures
      }
    }
  }

  getSurface(): string {
    const params = new URLSearchParams(window.location.search)
    return params.get('surface') || window.__CLASSROOM_SURFACE__ || 'shop'
  }

  isNativeHost(): boolean {
    return Boolean(window.chrome?.webview)
  }

  assetUrl(assetId: string): string {
    if (!assetId) return ''
    return `https://assets.classroom.local/${encodeURIComponent(assetId)}`
  }

  memoryAssetUrl(transferId: string, size?: number): string {
    if (!transferId) return ''
    const base = `https://assets.classroom.local/__mem/${encodeURIComponent(transferId)}`
    return typeof size === 'number' && size >= 0 ? `${base}?size=${Math.floor(size)}` : base
  }

  builtinPetUrl(filename: string): string {
    if (!filename) return ''
    return `https://assets.classroom.local/__builtin_pet/${encodeURIComponent(filename)}`
  }

  resourceUrl(resourceId: string): string {
    if (!resourceId) return ''
    return `https://assets.classroom.local/__res/${encodeURIComponent(resourceId)}`
  }

  setMockHandler(fn: ((op: string, payload: Record<string, unknown>) => Promise<Record<string, unknown>>) | null) {
    this.mockHandler = fn
  }

  emitMockEvent(op: string, payload: Record<string, unknown> = {}) {
    this.dispatchEvent(op, payload)
  }

  private readySent = false

  signalReady(surface?: string) {
    this.ensureInit()
    if (this.readySent) return
    this.readySent = true
    const wv = window.chrome?.webview
    if (!wv) return
    wv.postMessage(
      JSON.stringify({
        type: 'ready',
        payload: { surface: surface || this.getSurface() },
      })
    )
  }

  copyText(text: string): Promise<{ ok: boolean; error?: string }> {
    return this.invoke('__host_copy_text', { text }, 5000)
  }

  setTopmost(value: boolean): Promise<{ ok: boolean; topmost?: boolean; error?: string }> {
    return this.invoke('__host_set_topmost', { value }, 5000)
  }

  setBlockClose(value: boolean): Promise<{ ok: boolean; block_close?: boolean; error?: string }> {
    return this.invoke('__host_set_block_close', { value }, 5000)
  }

  setFullscreen(value: boolean): Promise<{ ok: boolean; fullscreen?: boolean; error?: string }> {
    return this.invoke('__host_set_fullscreen', { value }, 5000)
  }

  setBounds(width: number, height: number, center = true): Promise<{ ok: boolean; error?: string }> {
    return this.invoke('__host_set_bounds', { width: Math.round(width), height: Math.round(height), center }, 5000)
  }

  hideWindow(): Promise<{ ok: boolean; error?: string }> {
    return this.invoke('__host_hide', {}, 5000)
  }

  pickAndUpload(opts: {
    multiple?: boolean
    title?: string
    maxBytes?: number
    extra?: Record<string, unknown>
  } = {}): Promise<{ ok: boolean; cancelled?: boolean; results?: Record<string, unknown>[]; error?: string }> {
    return this.invoke(
      '__host_pick_and_upload',
      {
        multiple: Boolean(opts.multiple),
        title: opts.title ?? '选择要上传的文件',
        max_bytes: opts.maxBytes ?? 100 * 1024 * 1024,
        extra: opts.extra ?? {},
      },
      600000
    )
  }

  downloadAndSave(opts: {
    resourceId: string
    defaultName: string
    title?: string
    openAfter?: boolean
  }): Promise<{ ok: boolean; cancelled?: boolean; name?: string; bytes?: number; error?: string }> {
    return this.invoke(
      '__host_download_and_save',
      {
        resource_id: opts.resourceId,
        default_name: opts.defaultName,
        title: opts.title ?? '保存文件',
        open_after: Boolean(opts.openAfter),
      },
      600000
    )
  }

  downloadToFolder(opts: {
    items: Array<{ resource_id: string; name: string }>
    title?: string
  }): Promise<{ ok: boolean; cancelled?: boolean; saved?: number; failed?: number; errors?: string[]; error?: string }> {
    return this.invoke(
      '__host_download_to_folder',
      {
        items: opts.items,
        title: opts.title ?? '选择保存文件夹',
      },
      600000
    )
  }

  invoke<T = Record<string, unknown>>(
    op: string,
    payload: Record<string, unknown> = {},
    timeoutMs = 20000
  ): Promise<T> {
    this.ensureInit()
    const wv = window.chrome?.webview
    if (!wv) {
      if (this.mockHandler) {
        return this.mockHandler(op, payload) as Promise<T>
      }
      return Promise.resolve({ ok: false, error: 'host_unavailable' } as unknown as T)
    }
    const id = this.nextId++
    return new Promise<T>((resolve, reject) => {
      const timer = window.setTimeout(() => {
        this.pending.delete(id)
        reject(new Error(`Host RPC timeout: ${op}`))
      }, timeoutMs)
      this.pending.set(id, {
        resolve: resolve as (v: Record<string, unknown>) => void,
        reject,
        timer,
      })
      wv.postMessage(JSON.stringify({ type: 'invoke', id, op, payload }))
    })
  }

  onEvent(handler: HostEventHandler): () => void {
    this.ensureInit()
    this.listeners.add(handler)
    return () => {
      this.listeners.delete(handler)
    }
  }
}

export const hostBridge = new ClassroomHostBridge()
