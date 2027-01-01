import { ref, computed, watch, type Ref } from 'vue'

export function useDualView(storageKey: string, isMobile: Ref<boolean>) {
  const saved = localStorage.getItem(storageKey)
  const viewMode = ref<'grid' | 'list'>(saved === 'list' ? 'list' : 'grid')
  watch(viewMode, v => localStorage.setItem(storageKey, v))
  // 移动端强制网格(列表行窄屏不好用)
  const effectiveView = computed<'grid' | 'list'>(() =>
    isMobile.value ? 'grid' : viewMode.value)
  return { viewMode, effectiveView }
}
