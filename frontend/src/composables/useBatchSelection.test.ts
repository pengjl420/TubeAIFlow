import { describe, expect, it } from 'vitest'
import { computed, nextTick, ref } from 'vue'
import { useBatchSelection } from './useBatchSelection'

interface Item {
  id: string
  running?: boolean
}

describe('useBatchSelection', () => {
  it('toggles individual items, page selection, and select all while skipping non-selectable items', async () => {
    const items = ref<Item[]>([
      { id: '1' },
      { id: '2', running: true },
      { id: '3' },
      { id: '4' },
    ])
    const page = ref(1)
    const pageItems = computed(() => page.value === 1 ? items.value.slice(0, 3) : items.value.slice(3))

    const selection = useBatchSelection(items, pageItems, {
      getId: item => item.id,
      canSelect: item => !item.running,
    })

    expect(selection.selectableAllCount.value).toBe(3)
    expect(selection.selectablePageCount.value).toBe(2)

    selection.toggleItem('1', true)
    expect(selection.selectedCount.value).toBe(1)
    expect(selection.somePageSelected.value).toBe(true)
    expect(selection.allPageSelected.value).toBe(false)

    selection.togglePage(true)
    expect(selection.selectedIds.value).toEqual(['1', '3'])
    expect(selection.allPageSelected.value).toBe(true)
    expect(selection.somePageSelected.value).toBe(false)

    selection.selectAll()
    expect(selection.selectedIds.value).toEqual(['1', '3', '4'])

    selection.togglePage(false)
    expect(selection.selectedIds.value).toEqual(['4'])

    selection.clearSelection()
    expect(selection.selectedCount.value).toBe(0)
  })

  it('prunes selected ids when items are filtered out or become non-selectable', async () => {
    const items = ref<Item[]>([{ id: 'a' }, { id: 'b' }, { id: 'c' }])
    const pageItems = computed(() => items.value)

    const selection = useBatchSelection(items, pageItems, {
      getId: item => item.id,
      canSelect: item => !item.running,
    })

    selection.selectAll()
    expect(selection.selectedIds.value).toEqual(['a', 'b', 'c'])

    items.value = [{ id: 'a' }, { id: 'b', running: true }]
    await nextTick()
    expect(selection.selectedIds.value).toEqual(['a'])

    selection.removeIds(['a'])
    expect(selection.selectedCount.value).toBe(0)
  })
})
