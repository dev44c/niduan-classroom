// 共享的 Monaco 懒加载器：模块级缓存，跨组件实例持久。
//
// monaco-editor 是一个很大的按需 chunk。把加载器从 FilePreviewDialog 抽出来，
// 让「文件管理页」能在空闲时提前预取，用户真正打开文本预览时 chunk 已在缓存中，
// 首次「查看文本」几乎无需等待编辑器下载。
let _monaco: any = null
let _monacoLoading: Promise<any> | null = null

export function getMonaco(): Promise<any> {
  if (_monaco) return Promise.resolve(_monaco)
  if (!_monacoLoading) {
    _monacoLoading = (async () => {
      await import('@/utils/monacoSetup')
      _monaco = await import('monaco-editor')
      return _monaco
    })().catch((err) => {
      _monacoLoading = null
      throw err
    })
  }
  return _monacoLoading
}

/**
 * 后台预取 Monaco chunk（不阻塞、不抛错）。在文件管理页空闲时调用，
 * 用户真正打开文本预览时 chunk 已下载好。预取失败静默——真正打开时会再试并如实报错。
 */
export function preloadMonaco(): void {
  getMonaco().catch(() => { /* 预取失败静默 */ })
}
