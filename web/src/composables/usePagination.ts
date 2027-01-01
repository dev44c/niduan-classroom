import { ref, computed, type Ref } from 'vue'

export function usePagination<T>(data: Ref<T[]>, defaultPageSize = 20) {
  const currentPage = ref(1)
  const pageSize = ref(defaultPageSize)

  const total = computed(() => data.value.length)

  const paginatedData = computed(() => {
    const start = (currentPage.value - 1) * pageSize.value
    return data.value.slice(start, start + pageSize.value)
  })

  function handlePageChange(page: number) {
    currentPage.value = page
  }

  function handleSizeChange(size: number) {
    pageSize.value = size
    currentPage.value = 1
  }

  // Reset to page 1 when data changes significantly
  function resetPage() {
    currentPage.value = 1
  }

  return {
    currentPage,
    pageSize,
    total,
    paginatedData,
    handlePageChange,
    handleSizeChange,
    resetPage
  }
}
