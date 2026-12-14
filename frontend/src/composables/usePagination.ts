import { computed, ref, watch, type Ref } from 'vue'

export interface PaginationOptions {
  initialPageSize?: number
  /** Reactive sources whose changes reset the current page back to 1. */
  resetOn?: Array<Ref<unknown>>
}

/** Shared client-side pagination state with automatic clamping and filter reset. */
export function usePagination<T>(items: Ref<readonly T[]>, options: PaginationOptions = {}) {
  const page = ref(1)
  const pageSize = ref(options.initialPageSize ?? 20)

  const totalItems = computed(() => items.value.length)
  const totalPages = computed(() => Math.max(1, Math.ceil(totalItems.value / pageSize.value)))

  const pagedItems = computed(() => {
    const start = (page.value - 1) * pageSize.value
    return items.value.slice(start, start + pageSize.value)
  })

  watch([pageSize, ...(options.resetOn ?? [])], () => {
    page.value = 1
  })

  watch(totalPages, (maxPage) => {
    if (page.value > maxPage) {
      page.value = maxPage
    }
  })

  function setPage(next: number) {
    page.value = Math.min(Math.max(1, Math.trunc(next)), totalPages.value)
  }

  return { page, pageSize, totalItems, totalPages, pagedItems, setPage }
}
