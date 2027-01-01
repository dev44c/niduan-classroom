import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import {
  listBookmarks, createBookmark, updateBookmark, deleteBookmark, touchBookmark,
  type Bookmark, type CreateBookmarkPayload, type UpdateBookmarkPayload,
} from '@/api/bookmarks'
import { createLatestRequest } from '@/utils/latestRequest'

export const useBookmarksStore = defineStore('bookmarks', () => {
  const items = ref<Bookmark[]>([])
  const loading = ref(false)
  const loaded = ref(false)
  const loadGuard = createLatestRequest()

  // 按分组聚合：{ category, items[] }，分组内沿用后端排序（常用靠前）
  const grouped = computed(() => {
    const map = new Map<string, Bookmark[]>()
    for (const b of items.value) {
      const cat = b.category || '常用'
      if (!map.has(cat)) map.set(cat, [])
      map.get(cat)!.push(b)
    }
    return Array.from(map.entries()).map(([category, list]) => ({ category, items: list }))
  })

  const categories = computed(() => Array.from(new Set(items.value.map(b => b.category || '常用'))))

  async function load(force = false) {
    if (loading.value && !force) return
    if (loaded.value && !force) return
    const token = loadGuard.next()
    loading.value = true
    try {
      const res = await listBookmarks()
      if (!loadGuard.isCurrent(token)) return
      items.value = res.items || []
      loaded.value = true
    } finally {
      if (loadGuard.isCurrent(token)) {
        loading.value = false
      }
    }
  }

  async function add(payload: CreateBookmarkPayload) {
    await createBookmark(payload)
    await load(true)
  }

  async function update(id: number, payload: UpdateBookmarkPayload) {
    await updateBookmark(id, payload)
    await load(true)
  }

  async function remove(id: number) {
    await deleteBookmark(id)
    await load(true)
  }

  // 推送后打点（不阻塞、不报错）
  function touch(id: number) {
    touchBookmark(id).catch(() => {})
  }

  return { items, loading, loaded, grouped, categories, load, add, update, remove, touch }
})
