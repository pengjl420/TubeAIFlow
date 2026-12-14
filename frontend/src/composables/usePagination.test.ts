import { nextTick, ref } from 'vue'
import { describe, expect, it } from 'vitest'
import { usePagination } from './usePagination'

describe('usePagination', () => {
  it('slices items by page and pageSize and clamps out-of-range pages', async () => {
    const items = ref(Array.from({ length: 25 }, (_, i) => i + 1))
    const { page, pageSize, totalPages, pagedItems, setPage } = usePagination(items, {
      initialPageSize: 10,
    })

    expect(totalPages.value).toBe(3)
    expect(pagedItems.value).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9, 10])

    setPage(3)
    expect(pagedItems.value).toEqual([21, 22, 23, 24, 25])

    setPage(99)
    expect(page.value).toBe(3)

    // Shrinking item count clamps current page automatically
    items.value = [1, 2, 3]
    await nextTick()
    expect(totalPages.value).toBe(1)
    expect(page.value).toBe(1)
    expect(pagedItems.value).toEqual([1, 2, 3])

    pageSize.value = 2
    await nextTick()
    expect(totalPages.value).toBe(2)
    expect(page.value).toBe(1)
  })

  it('resets page to 1 when resetOn filter sources change', async () => {
    const items = ref([1, 2, 3, 4, 5])
    const filter = ref('all')
    const { page, setPage } = usePagination(items, {
      initialPageSize: 2,
      resetOn: [filter],
    })

    setPage(2)
    expect(page.value).toBe(2)

    filter.value = 'active'
    await nextTick()
    expect(page.value).toBe(1)
  })
})
