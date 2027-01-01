export interface WebView2StatusLike {
  webview2_available?: boolean | null
  webview2_version?: string
  ui_mode?: string
  ui_fallback_reason?: string
}

export const WEBVIEW2_INSTALLER_FILENAME = 'MicrosoftEdgeWebView2RuntimeInstallerX64.exe'
export const WEBVIEW2_SILENT_INSTALL_CMD = `${WEBVIEW2_INSTALLER_FILENAME} /silent /install`
export const WEBVIEW2_OFFICIAL_DOWNLOAD_URL = 'https://developer.microsoft.com/microsoft-edge/webview2/'

/** 明确上报了缺失 WebView2（忽略旧版客户端未上报的 null/undefined）。 */
export function isWebView2Missing(d?: WebView2StatusLike | null): boolean {
  return d?.webview2_available === false
}

export function isWebView2Ready(d?: WebView2StatusLike | null): boolean {
  return d?.webview2_available === true && d?.ui_mode !== 'legacy_tk'
}

export function webview2MajorVersion(ver?: string): string {
  const s = String(ver || '').trim()
  if (!s) return ''
  const dot = s.indexOf('.')
  return dot > 0 ? s.slice(0, dot) : s
}

export function webview2ShortLabel(d?: WebView2StatusLike | null): string {
  if (!d) return '-'
  if (d.webview2_available === true) {
    if (d.ui_mode === 'legacy_tk') return 'WebView2(已回退)'
    const major = webview2MajorVersion(d.webview2_version)
    return major ? `WebView2 ${major}` : 'WebView2'
  }
  if (d.webview2_available === false) {
    return '自绘降级'
  }
  return '-'
}

export function webview2TagType(d?: WebView2StatusLike | null): 'success' | 'warning' | 'info' {
  if (d?.webview2_available === true && d?.ui_mode !== 'legacy_tk') return 'success'
  if (d?.webview2_available === false || d?.ui_mode === 'legacy_tk') return 'warning'
  return 'info'
}

export function webview2Tooltip(d?: WebView2StatusLike | null): string {
  if (!d || d.webview2_available == null) {
    return '暂未上报客户端运行环境信息（可能为旧版学生端或非 Windows 设备）'
  }
  if (d.webview2_available === true) {
    const ver = d.webview2_version ? ` (${d.webview2_version})` : ''
    if (d.ui_mode === 'legacy_tk') {
      const reason = d.ui_fallback_reason ? `，原因：${d.ui_fallback_reason}` : ''
      return `已检测到 WebView2 运行时${ver}，但当前界面暂时回退为 Python 自绘模式${reason}。`
    }
    return `已安装 Microsoft Edge WebView2 运行时${ver}，商城、聊天、考试、课堂互动等界面以原生硬件加速模式运行。`
  }
  return (
    '该设备未安装 Microsoft Edge WebView2 运行时，学生端已自动降级为 Python 自绘窗口。' +
    '如暂不部署，教学、文件传输、广播与考试等基础功能仍可正常使用，但商城/聊天/互动弹窗等复杂界面流畅度与动效会受限；' +
    '如需启用完整 WebView2 界面，可在学生机静默安装官方离线包（安装后约 1 分钟内自动切换，无需重启客户端）。'
  )
}
