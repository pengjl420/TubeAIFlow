import { computed, ref, watch, type Ref } from 'vue'

export interface BatchSelectionOptions<T> {
  getId: (item: T) => string
  canSelect?: (item: T) => boolean
}

export function useBatchSelection<T>(
  allItems: Readonly<Ref<readonly T[]>>,
  pageItems: Readonly<Ref<readonly T[]>>,
  options: BatchSelectionOptions<T>,
) {
  const canSelect = options.canSelect ?? (() => true)
  const selectedIds = ref<string[]>([])
  const selectedSet = computed(() => new Set(selectedIds.value))

  const selectableAllIds = computed(() =>
    allItems.value.filter(canSelect).map(options.getId),
  )
  const selectablePageIds = computed(() =>
    pageItems.value.filter(canSelect).map(options.getId),
  )

  watch(selectableAllIds, validIds => {
    if (!selectedIds.value.length) return
    const allowed = new Set(validIds)
    const next = selectedIds.value.filter(id => allowed.has(id))
    if (next.length !== selectedIds.value.length) selectedIds.value = next
  })

  const selectedCount = computed(() => selectedIds.value.length)
  const selectedOnPageCount = computed(() =>
    selectablePageIds.value.filter(id => selectedSet.value.has(id)).length,
  )
  const allPageSelected = computed(() =>
    selectablePageIds.value.length > 0 && selectedOnPageCount.value === selectablePageIds.value.length,
  )
  const somePageSelected = computed(() =>
    selectedOnPageCount.value > 0 && selectedOnPageCount.value < selectablePageIds.value.length,
  )

  function isSelected(id: string) {
    return selectedSet.value.has(id)
  }

  function toggleItem(id: string, checked?: boolean) {
    const exists = selectedSet.value.has(id)
    const next = checked ?? !exists
    if (next && !exists) selectedIds.value = [...selectedIds.value, id]
    else if (!next && exists) selectedIds.value = selectedIds.value.filter(item => item !== id)
  }

  function togglePage(checked?: boolean) {
    const ids = selectablePageIds.value
    if (!ids.length) return
    const shouldSelect = checked ?? !allPageSelected.value
    if (shouldSelect) {
      const merged = new Set(selectedIds.value)
      for (const id of ids) merged.add(id)
      selectedIds.value = Array.from(merged)
    } else {
      const remove = new Set(ids)
      selectedIds.value = selectedIds.value.filter(id => !remove.has(id))
    }
  }

  function selectAll() {
    selectedIds.value = [...selectableAllIds.value]
  }

  function clearSelection() {
    selectedIds.value = []
  }

  function removeIds(ids: Iterable<string>) {
    const removed = new Set(ids)
    selectedIds.value = selectedIds.value.filter(id => !removed.has(id))
  }

  return {
    selectedIds,
    selectedCount,
    selectableAllCount: computed(() => selectableAllIds.value.length),
    selectablePageCount: computed(() => selectablePageIds.value.length),
    allPageSelected,
    somePageSelected,
    isSelected,
    toggleItem,
    togglePage,
    selectAll,
    clearSelection,
    removeIds,
  }
}
