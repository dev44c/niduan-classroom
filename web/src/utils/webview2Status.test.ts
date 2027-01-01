import { describe, expect, it } from 'vitest'
import {
  isWebView2Missing,
  isWebView2Ready,
  webview2MajorVersion,
  webview2ShortLabel,
  webview2TagType,
  webview2Tooltip,
  WEBVIEW2_SILENT_INSTALL_CMD,
} from './webview2Status'

describe('webview2Status helpers', () => {
  it('treats unreported (null/undefined) devices as unknown rather than missing', () => {
    expect(isWebView2Missing({})).toBe(false)
    expect(isWebView2Missing({ webview2_available: null })).toBe(false)
    expect(isWebView2Ready({ webview2_available: null })).toBe(false)
    expect(webview2ShortLabel({})).toBe('-')
    expect(webview2TagType({})).toBe('info')
  })

  it('formats installed WebView2 versions and flags fallback when missing', () => {
    const ok = { webview2_available: true, webview2_version: '135.0.3179.54', ui_mode: 'webview2' }
    expect(isWebView2Ready(ok)).toBe(true)
    expect(isWebView2Missing(ok)).toBe(false)
    expect(webview2MajorVersion(ok.webview2_version)).toBe('135')
    expect(webview2ShortLabel(ok)).toBe('WebView2 135')
    expect(webview2TagType(ok)).toBe('success')
    expect(webview2Tooltip(ok)).toContain('135.0.3179.54')

    const missing = {
      webview2_available: false,
      webview2_version: '',
      ui_mode: 'legacy_tk',
      ui_fallback_reason: 'webview2_missing',
    }
    expect(isWebView2Missing(missing)).toBe(true)
    expect(isWebView2Ready(missing)).toBe(false)
    expect(webview2ShortLabel(missing)).toBe('自绘降级')
    expect(webview2TagType(missing)).toBe('warning')
    expect(webview2Tooltip(missing)).toContain('Python 自绘窗口')
    expect(WEBVIEW2_SILENT_INSTALL_CMD).toContain('/silent /install')
  })
})
