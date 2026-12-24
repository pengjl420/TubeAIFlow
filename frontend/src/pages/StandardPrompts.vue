<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { ArrowDown, ArrowUp, Check, Copy, Download, Eye, FileText, Pencil, Plus, Settings2, Trash2, Upload, X } from 'lucide-vue-next'
import MarkdownPreview from '../components/common/MarkdownPreview.vue'
import SearchField from '../components/common/SearchField.vue'
import {
  createStandardPrompt, deleteStandardPrompt, exportPromptCategories, importPromptCategories,
  listPromptCategories, listStandardPrompts, TRANSCRIPT_PROMPT_KEY, updatePromptCategories,
  updateStandardPrompt, updateStandardPromptOrder,
  type CategoryFields, type PromptCategory, type PromptFields, type StandardPrompt,
} from '../api/standardPrompts'
import { confirmAction, showToast, usePageFeedback } from '../services/feedback'
import { buildExportFilename, downloadJsonFile, parsePromptCategoryBundle } from '../utils/promptCategoryBundle'

const prompts = ref<StandardPrompt[]>([])
const categories = ref<PromptCategory[]>([])
const activeCategory = ref<string | null>(null)
const query = ref('')
const selectedKey = ref<string | null>(null)
const draft = ref<PromptFields | null>(null)
const loading = ref(true)
const loaded = ref(false)
const saving = ref(false)
const loadError = ref('')
const operationError = ref('')
const nameInput = ref<HTMLInputElement>()
const contentInput = ref<HTMLTextAreaElement>()
const categoryImportInput = ref<HTMLInputElement>()
const newPromptButton = ref<HTMLButtonElement>()
const tabList = ref<HTMLElement>()
const list = ref<HTMLElement>()
const contentView = ref<'preview' | 'edit'>('preview')
const copied = ref(false)
let copiedTimer: ReturnType<typeof setTimeout> | undefined

const exportDialog = ref<HTMLDialogElement>()
const selectedExportCategoryIds = ref<string[]>([])
const exportingCategories = ref(false)
const importingCategories = ref(false)
const exportError = ref('')

const categoryDialog = ref<HTMLDialogElement>()
const newCategoryInput = ref<HTMLInputElement>()
const categoryName = ref('')
const categoryError = ref('')
const categoryDraft = ref<Array<CategoryFields & { rowKey: string }>>([])
const savingCategories = ref(false)
let nextCategoryRow = 0

const counts = computed(() => {
  const result = new Map<string, number>()
  for (const { category_id } of prompts.value) {
    if (category_id !== null) result.set(category_id, (result.get(category_id) ?? 0) + 1)
  }
  return result
})
const categoryNames = computed(() => new Map(categories.value.map(({ id, name }) => [id, name])))
const showCategoryTag = computed(() => activeCategory.value === null)
const promptCategoryName = (prompt: StandardPrompt) =>
  prompt.category_id ? (categoryNames.value.get(prompt.category_id) ?? '未分类') : '未分类'
const isUncategorized = (prompt: StandardPrompt) =>
  !prompt.category_id || !categoryNames.value.has(prompt.category_id)
const tabs = computed(() => [
  { id: null, name: '全部', count: prompts.value.length },
  ...categories.value.map(({ id, name }) => ({ id, name, count: counts.value.get(id) ?? 0 })),
])
const visiblePrompts = computed(() => activeCategory.value === null
  ? prompts.value
  : prompts.value.filter(prompt => prompt.category_id === activeCategory.value))
const matchingPrompts = computed(() => {
  const term = query.value.trim().toLocaleLowerCase()
  return visiblePrompts.value.filter(prompt =>
    !term
    || prompt.title.toLocaleLowerCase().includes(term)
    || prompt.content.toLocaleLowerCase().includes(term)
    || (prompt.usage_notes ?? '').toLocaleLowerCase().includes(term)
    || (showCategoryTag.value && promptCategoryName(prompt).toLocaleLowerCase().includes(term)))
})
const canReorder = computed(() => activeCategory.value !== null && matchingPrompts.value.length > 1)
const comparePromptPosition = (first: StandardPrompt, second: StandardPrompt) => first.position - second.position
const selected = computed(() => prompts.value.find(prompt => prompt.key === selectedKey.value))
const selectedIndex = computed(() => selectedKey.value === null
  ? -1
  : matchingPrompts.value.findIndex(prompt => prompt.key === selectedKey.value))
const canReorderSelected = computed(() => canReorder.value && selectedIndex.value >= 0)
const canMoveSelectedUp = computed(() => canReorderSelected.value && selectedIndex.value > 0)
const canMoveSelectedDown = computed(() => canReorderSelected.value && selectedIndex.value < matchingPrompts.value.length - 1)
const dirty = computed(() => {
  if (!draft.value) return false
  const original = selected.value
  if (!original) {
    return Boolean(
      draft.value.title
      || draft.value.content
      || draft.value.usage_notes
      || draft.value.category_id !== activeCategory.value,
    )
  }
  return draft.value.title !== original.title
    || draft.value.content !== original.content
    || draft.value.usage_notes !== (original.usage_notes ?? '')
    || draft.value.category_id !== original.category_id
})
const canSave = computed(() => dirty.value && draft.value?.title.trim() && draft.value?.content.trim())
const savedCategoryFields = computed(() => categories.value.map(({ id, name }) => ({ id, name })))
const proposedCategoryFields = computed(() => categoryDraft.value.map(({ id, name }) => ({ id, name: name.trim() })))
const removedCategoryIds = computed(() => {
  const kept = new Set(categoryDraft.value.map(row => row.id).filter((id): id is string => id !== null))
  return categories.value.map(row => row.id).filter(id => !kept.has(id))
})
const removedCategoryPromptCount = computed(() =>
  removedCategoryIds.value.reduce((total, id) => total + (counts.value.get(id) ?? 0), 0))
const categoryDirty = computed(() => JSON.stringify(savedCategoryFields.value) !== JSON.stringify(proposedCategoryFields.value)
  || Boolean(categoryName.value.trim()))

const errorMessage = (error: unknown, fallback: string) => error instanceof Error ? error.message : fallback
usePageFeedback(operationError, undefined, { errorTitle: '标准提示词操作失败' })

const busy = computed(() => saving.value || exportingCategories.value || importingCategories.value)
const selectedExportPromptCount = computed(() =>
  selectedExportCategoryIds.value.reduce((total, id) => total + (counts.value.get(id) ?? 0), 0))
const allCategoriesSelectedForExport = computed(() =>
  categories.value.length > 0 && selectedExportCategoryIds.value.length === categories.value.length)

function beforeUnload(event: BeforeUnloadEvent) {
  if (dirty.value || (categoryDialog.value?.open && categoryDirty.value) || busy.value || savingCategories.value) {
    event.preventDefault()
    event.returnValue = ''
  }
}

onBeforeRouteLeave(async () => {
  if (busy.value || savingCategories.value) return false
  const dialog = categoryDialog.value
  const categoryOpen = Boolean(dialog?.open)
  if (!dirty.value && !(categoryOpen && categoryDirty.value)) return true
  if (categoryOpen) dialog?.close()
  const confirmed = await confirmAction({
    title: '有未保存的修改',
    description: '离开页面会丢弃尚未保存的修改。',
    confirmText: '放弃修改并离开',
  })
  if (!confirmed && categoryOpen) dialog?.showModal()
  return confirmed
})

onMounted(() => {
  window.addEventListener('beforeunload', beforeUnload)
  void load()
})
onBeforeUnmount(() => {
  window.removeEventListener('beforeunload', beforeUnload)
  if (copiedTimer) clearTimeout(copiedTimer)
})

function resetCopied() {
  copied.value = false
  if (copiedTimer) {
    clearTimeout(copiedTimer)
    copiedTimer = undefined
  }
}

function selectPrompt(prompt?: StandardPrompt) {
  resetCopied()
  selectedKey.value = prompt?.key ?? null
  draft.value = prompt
    ? { title: prompt.title, content: prompt.content, usage_notes: prompt.usage_notes ?? '', category_id: prompt.category_id }
    : null
  contentView.value = prompt ? 'preview' : 'edit'
}

async function load() {
  loading.value = true
  loadError.value = ''
  try {
    const [promptRows, categoryRows] = await Promise.all([listStandardPrompts(), listPromptCategories()])
    prompts.value = promptRows
    categories.value = categoryRows
    const transcript = promptRows.find(prompt => prompt.key === TRANSCRIPT_PROMPT_KEY)
    activeCategory.value = transcript?.category_id ?? null
    query.value = ''
    selectPrompt(transcript ?? visiblePrompts.value[0])
    loaded.value = true
  } catch (error) {
    loadError.value = errorMessage(error, '加载标准提示词失败')
  } finally {
    loading.value = false
  }
}

function mayDiscardPrompt() {
  return !dirty.value || confirmAction({
    title: '有未保存的提示词',
    description: '放弃后将丢失当前修改。',
    confirmText: '放弃修改',
  })
}

async function openPrompt(prompt: StandardPrompt) {
  if (selectedKey.value !== prompt.key && !saving.value && await mayDiscardPrompt()) selectPrompt(prompt)
}

async function openCategory(id: string | null) {
  if (activeCategory.value === id || saving.value || !(await mayDiscardPrompt())) return false
  activeCategory.value = id
  query.value = ''
  selectPrompt(visiblePrompts.value[0])
  return true
}

async function onTabKey(event: KeyboardEvent, index: number) {
  const lastIndex = tabs.value.length - 1
  const positions: Record<string, number> = {
    ArrowLeft: index === 0 ? lastIndex : index - 1,
    ArrowRight: index === lastIndex ? 0 : index + 1,
    Home: 0,
    End: lastIndex,
  }
  const target = positions[event.key]
  if (target === undefined) return
  event.preventDefault()
  if (await openCategory(tabs.value[target].id)) {
    await nextTick()
    tabList.value?.querySelectorAll<HTMLButtonElement>('[role=tab]')[target]?.focus()
  }
}

async function newPrompt() {
  if (saving.value) return
  if (!draft.value || selectedKey.value !== null) {
    if (!(await mayDiscardPrompt())) return
    resetCopied()
    selectedKey.value = null
    draft.value = { title: '', content: '', usage_notes: '', category_id: activeCategory.value }
  }
  contentView.value = 'edit'
  await nextTick()
  nameInput.value?.focus()
}

async function focusSelectedPrompt() {
  await nextTick()
  if (selectedKey.value === null) newPromptButton.value?.focus()
  else list.value?.querySelector<HTMLButtonElement>('[aria-current=true]')?.focus()
}

async function moveSelectedPrompt(offset: -1 | 1, event: MouseEvent) {
  const categoryId = activeCategory.value
  const index = selectedIndex.value
  const prompt = index >= 0 ? matchingPrompts.value[index] : undefined
  const neighbor = index >= 0 ? matchingPrompts.value[index + offset] : undefined
  if (categoryId === null || saving.value || !prompt || !neighbor) return
  const button = event.currentTarget as HTMLButtonElement
  const expected = visiblePrompts.value.map(item => item.key)
  const keys = [...expected]
  keys[expected.indexOf(prompt.key)] = neighbor.key
  keys[expected.indexOf(neighbor.key)] = prompt.key
  saving.value = true
  operationError.value = ''
  try {
    const rows = await updateStandardPromptOrder(categoryId, expected, keys)
    const positions = new Map(rows.map(({ key, position }) => [key, position]))
    prompts.value = prompts.value.map(item => ({
      ...item,
      position: positions.get(item.key) ?? item.position,
    })).sort(comparePromptPosition)
    showToast({ title: '提示词顺序已保存', tone: 'success' })
  } catch (error) {
    operationError.value = errorMessage(error, '保存提示词顺序失败')
  } finally {
    saving.value = false
  }
  const restoreFocus = document.activeElement === button
  await nextTick()
  list.value?.querySelector<HTMLElement>('[aria-current=true]')?.scrollIntoView({ block: 'nearest' })
  if (restoreFocus && document.activeElement === document.body) button.focus()
}

async function savePrompt() {
  if (!draft.value || !canSave.value || saving.value) return
  saving.value = true
  operationError.value = ''
  const fields = {
    ...draft.value,
    title: draft.value.title.trim(),
    usage_notes: draft.value.usage_notes.trim() ? draft.value.usage_notes : '',
  }
  try {
    const saved = selectedKey.value === null
      ? await createStandardPrompt(fields)
      : await updateStandardPrompt(selectedKey.value, fields)
    prompts.value = [...prompts.value.filter(prompt => prompt.key !== saved.key), saved]
      .sort(comparePromptPosition)
    if (activeCategory.value !== null) activeCategory.value = saved.category_id
    selectPrompt(saved)
    showToast({ title: '提示词已保存', tone: 'success' })
  } catch (error) {
    operationError.value = errorMessage(error, '保存提示词失败')
    return
  } finally {
    saving.value = false
  }
  await focusSelectedPrompt()
}

async function removePrompt() {
  const prompt = selected.value
  if (!prompt || saving.value || !(await confirmAction({
    title: '删除提示词',
    description: `确定删除「${prompt.title}」？`,
    confirmText: '删除提示词',
    tone: 'danger',
  }))) return
  saving.value = true
  operationError.value = ''
  try {
    await deleteStandardPrompt(prompt.key)
    prompts.value = prompts.value.filter(row => row.key !== prompt.key)
    selectPrompt(visiblePrompts.value[0])
    showToast({ title: '提示词已删除', tone: 'success' })
  } catch (error) {
    operationError.value = errorMessage(error, '删除提示词失败')
    return
  } finally {
    saving.value = false
  }
  await focusSelectedPrompt()
}

async function copyPrompt() {
  if (!draft.value?.content) return
  try {
    await navigator.clipboard.writeText(draft.value.content)
    copied.value = true
    if (copiedTimer) clearTimeout(copiedTimer)
    copiedTimer = setTimeout(() => {
      copied.value = false
      copiedTimer = undefined
    }, 1500)
    showToast({ title: '内容已复制', tone: 'success' })
  } catch {
    contentView.value = 'edit'
    await nextTick()
    contentInput.value?.focus()
    contentInput.value?.select()
    showToast({ title: '已选中内容，按 Ctrl+C 复制' })
  }
}

function triggerCategoryImport() {
  if (busy.value) return
  categoryImportInput.value?.click()
}

async function onCategoryImportFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file || busy.value) return
  if (!(await mayDiscardPrompt())) return

  operationError.value = ''
  let bundle
  try {
    const text = await file.text()
    bundle = parsePromptCategoryBundle(text)
  } catch (error) {
    operationError.value = errorMessage(error, '读取分类导入文件失败')
    return
  }

  const categoryCount = bundle.categories.length
  const promptCount = bundle.categories.reduce((total, item) => total + item.prompts.length, 0)
  const previewNames = bundle.categories.slice(0, 5).map(item => `「${item.name}」`).join('、')
  const suffix = categoryCount > 5 ? ` 等 ${categoryCount} 个分类` : ''
  const confirmed = await confirmAction({
    title: '确认导入分类',
    description: `即将导入 ${previewNames}${suffix}（共 ${promptCount} 条提示词）。若本地已存在同名分类，将自动添加秒级时间戳后缀。`,
    confirmText: '确认导入',
  })
  if (!confirmed) return

  importingCategories.value = true
  try {
    const result = await importPromptCategories(bundle)
    categories.value = [...categories.value, ...result.categories].sort((a, b) => a.position - b.position)
    prompts.value = [...prompts.value, ...result.prompts].sort(comparePromptPosition)
    const firstImported = result.categories[0]
    if (firstImported) {
      activeCategory.value = firstImported.id
      query.value = ''
      selectPrompt(visiblePrompts.value[0])
    }
    const renamedNotice = result.renamed.length ? '，同名分类已自动添加时间戳后缀' : ''
    showToast({
      title: `已导入 ${result.categories.length} 个分类（共 ${result.prompts.length} 条提示词）${renamedNotice}`,
      tone: 'success',
    })
  } catch (error) {
    operationError.value = errorMessage(error, '导入分类失败')
  } finally {
    importingCategories.value = false
  }
}

function openExportDialog() {
  if (busy.value || !categories.value.length) return
  exportError.value = ''
  if (activeCategory.value !== null && categories.value.some(row => row.id === activeCategory.value)) {
    selectedExportCategoryIds.value = [activeCategory.value]
  } else {
    selectedExportCategoryIds.value = categories.value.map(row => row.id)
  }
  exportDialog.value?.showModal()
}

function closeExportDialog() {
  if (!exportingCategories.value) exportDialog.value?.close()
}

function toggleExportCategory(id: string) {
  exportError.value = ''
  if (selectedExportCategoryIds.value.includes(id)) {
    selectedExportCategoryIds.value = selectedExportCategoryIds.value.filter(item => item !== id)
  } else {
    selectedExportCategoryIds.value = [...selectedExportCategoryIds.value, id]
  }
}

function toggleSelectAllExportCategories() {
  exportError.value = ''
  if (allCategoriesSelectedForExport.value) {
    selectedExportCategoryIds.value = []
  } else {
    selectedExportCategoryIds.value = categories.value.map(row => row.id)
  }
}

async function confirmExportCategories() {
  if (exportingCategories.value) return
  if (!selectedExportCategoryIds.value.length) {
    exportError.value = '请至少选择一个需要导出的分类。'
    return
  }
  exportError.value = ''
  exportingCategories.value = true
  try {
    const bundle = await exportPromptCategories(selectedExportCategoryIds.value)
    const exportedNames = bundle.categories.map(item => item.name)
    const promptCount = bundle.categories.reduce((total, item) => total + item.prompts.length, 0)
    downloadJsonFile(bundle, buildExportFilename(exportedNames))
    exportDialog.value?.close()
    showToast({
      title: `已导出 ${bundle.categories.length} 个分类（共 ${promptCount} 条提示词）`,
      tone: 'success',
    })
  } catch (error) {
    exportError.value = errorMessage(error, '导出分类失败')
  } finally {
    exportingCategories.value = false
  }
}

function openCategoryManager() {
  categoryDraft.value = savedCategoryFields.value.map(row => ({ ...row, rowKey: row.id }))
  categoryName.value = ''
  categoryError.value = ''
  categoryDialog.value?.showModal()
}

function closeCategoryManager() {
  if (!savingCategories.value) categoryDialog.value?.close()
}

function validCategoryNames(names: string[]) {
  if (names.some(name => !name || name === '全部' || name === '未分类') || new Set(names).size !== names.length) {
    categoryError.value = '请输入有效且不重复的分类名称。'
    return false
  }
  return true
}

function addCategory() {
  categoryError.value = ''
  const name = categoryName.value.trim()
  if (!validCategoryNames([...proposedCategoryFields.value.map(row => row.name), name])) return
  categoryDraft.value.push({ id: null, name, rowKey: `new-${++nextCategoryRow}` })
  categoryName.value = ''
  newCategoryInput.value?.focus()
}

async function moveCategory(index: number, offset: number, event: MouseEvent) {
  const target = index + offset
  const row = categoryDraft.value[index]
  if (!row || target < 0 || target >= categoryDraft.value.length) return
  const button = event.currentTarget as HTMLButtonElement
  const input = button.closest('.category-row')?.querySelector('input')
  categoryDraft.value.splice(index, 1)
  categoryDraft.value.splice(target, 0, row)
  await nextTick()
  if (button.disabled) input?.focus()
  else button.focus()
}

function categoryPromptCount(id: string | null) {
  return id === null ? 0 : (counts.value.get(id) ?? 0)
}

function removeCategory(index: number) {
  categoryError.value = ''
  categoryDraft.value.splice(index, 1)
  newCategoryInput.value?.focus()
}

async function saveCategories() {
  if (savingCategories.value) return
  categoryError.value = ''
  if (categoryName.value.trim()) {
    categoryError.value = '请先点击「添加分类」，或清空新分类名称。'
    return
  }
  if (!categoryDirty.value) {
    closeCategoryManager()
    return
  }
  if (!validCategoryNames(proposedCategoryFields.value.map(row => row.name))) return

  const deletedIds = new Set(removedCategoryIds.value)
  savingCategories.value = true
  try {
    categories.value = await updatePromptCategories(savedCategoryFields.value, proposedCategoryFields.value)
    if (deletedIds.size) {
      prompts.value = prompts.value.filter(prompt => !prompt.category_id || !deletedIds.has(prompt.category_id))
    }
    const activeDeleted = activeCategory.value !== null && !categories.value.some(row => row.id === activeCategory.value)
    if (activeDeleted) activeCategory.value = null
    const selectedDeleted = selectedKey.value !== null && !prompts.value.some(prompt => prompt.key === selectedKey.value)
    if (selectedDeleted || (activeDeleted && !draft.value)) {
      selectPrompt(visiblePrompts.value[0])
    } else if (draft.value?.category_id && !categories.value.some(row => row.id === draft.value?.category_id)) {
      draft.value.category_id = null
    }
    categoryDialog.value?.close()
    showToast({ title: '分类已保存', tone: 'success' })
  } catch (error) {
    categoryError.value = errorMessage(error, '保存分类失败')
  } finally {
    savingCategories.value = false
  }
}

const tabId = (id: string | null) => `standard-prompt-tab-${id ?? 'all'}`
</script>

<template>
  <section class="prompt-page taf-list-view">
    <header v-if="loaded" class="taf-view-heading taf-compact-heading taf-list-heading">
      <h1>标准提示词</h1>
      <div ref="tabList" class="prompt-tabs" role="tablist" aria-label="提示词分类">
        <button
          v-for="(tab, index) in tabs" :id="tabId(tab.id)" :key="tab.id ?? 'all'" type="button" role="tab"
          aria-controls="standard-prompt-workspace" :aria-selected="activeCategory === tab.id"
          :tabindex="activeCategory === tab.id ? 0 : -1" :disabled="saving"
          @click="openCategory(tab.id)" @keydown="onTabKey($event, index)"
        >
          {{ tab.name }} <span>{{ tab.count }}</span>
        </button>
      </div>
      <div class="taf-toolbar taf-list-toolbar">
        <input
          ref="categoryImportInput"
          hidden
          type="file"
          accept=".json,application/json"
          @change="onCategoryImportFile"
        >
        <button class="prompt-button" type="button" :disabled="busy" @click="triggerCategoryImport">
          <Upload :size="16" aria-hidden="true" />{{ importingCategories ? '正在导入…' : '导入分类' }}
        </button>
        <button
          class="prompt-button"
          type="button"
          :disabled="busy || !categories.length"
          :title="categories.length ? '选择分类并导出为 JSON 文件' : '暂无可导出的分类'"
          @click="openExportDialog"
        >
          <Download :size="16" aria-hidden="true" />导出分类
        </button>
        <button class="prompt-button" type="button" :disabled="busy" @click="openCategoryManager">
          <Settings2 :size="16" aria-hidden="true" />分类管理
        </button>
        <button ref="newPromptButton" class="prompt-button accent" type="button" :disabled="busy" @click="newPrompt">
          <Plus :size="16" aria-hidden="true" />新建提示词
        </button>
      </div>
    </header>

    <div v-if="loading || loadError" class="taf-state">
      <p v-if="loading" role="status">正在加载提示词…</p>
      <template v-else>
        <p role="alert">{{ loadError }}</p>
        <button type="button" @click="load">重新加载</button>
      </template>
    </div>

    <div v-else id="standard-prompt-workspace" class="prompt-workspace" role="tabpanel" :aria-labelledby="tabId(activeCategory)">
      <section class="prompt-panel prompt-list-panel" aria-labelledby="prompt-list-title">
        <header class="panel-heading taf-toolbar">
          <h2 id="prompt-list-title">提示词列表</h2><span class="muted" role="status">{{ matchingPrompts.length }} 条</span>
          <SearchField v-if="visiblePrompts.length" v-model="query" label="搜索提示词" placeholder="搜索名称或内容" />
        </header>
        <div ref="list" class="prompt-list">
          <button
            v-for="prompt in matchingPrompts"
            :key="prompt.key"
            class="prompt-row"
            type="button"
            :title="showCategoryTag ? `${prompt.title} · ${promptCategoryName(prompt)}` : prompt.title"
            :aria-current="prompt.key === selectedKey"
            :disabled="saving"
            @click="openPrompt(prompt)"
          >
            <FileText :size="15" aria-hidden="true" />
            <span class="prompt-row-title">{{ prompt.title }}</span>
            <span
              v-if="showCategoryTag"
              class="prompt-row-category"
              :class="{ 'is-uncategorized': isUncategorized(prompt) }"
            >
              {{ promptCategoryName(prompt) }}
            </span>
          </button>
          <p v-if="!matchingPrompts.length" class="prompt-list-empty" role="status">
            {{ visiblePrompts.length ? '没有匹配的提示词。' : '当前分类暂无提示词。' }}
          </p>
        </div>
      </section>

      <form v-if="draft" class="prompt-panel prompt-editor" @submit.prevent="savePrompt">
        <header class="panel-heading">
          <h2>{{ selected ? (contentView === 'preview' ? '提示词详情' : '编辑提示词') : '新建提示词' }}</h2>
          <div class="prompt-actions">
            <div v-if="canReorderSelected" class="prompt-order-group" role="group" aria-label="调整提示词顺序">
              <button
                type="button"
                title="上移"
                :aria-label="`上移 ${selected?.title ?? '当前提示词'}`"
                :aria-disabled="saving || !canMoveSelectedUp"
                @click="moveSelectedPrompt(-1, $event)"
              >
                <ArrowUp :size="15" aria-hidden="true" />
              </button>
              <button
                type="button"
                title="下移"
                :aria-label="`下移 ${selected?.title ?? '当前提示词'}`"
                :aria-disabled="saving || !canMoveSelectedDown"
                @click="moveSelectedPrompt(1, $event)"
              >
                <ArrowDown :size="15" aria-hidden="true" />
              </button>
            </div>
            <span v-if="canReorderSelected && selected" class="prompt-actions-divider" aria-hidden="true" />
            <button v-if="selected" class="prompt-button danger" type="button" :disabled="saving" @click="removePrompt">
              <Trash2 :size="16" aria-hidden="true" />删除
            </button>
          </div>
        </header>
        <div class="prompt-fields">
          <label>名称<input ref="nameInput" v-model="draft.title" maxlength="80" required :disabled="saving"></label>
          <label>分类
            <select v-model="draft.category_id" :disabled="saving">
              <option :value="null">未分类</option>
              <option v-for="category in categories" :key="category.id" :value="category.id">{{ category.name }}</option>
            </select>
          </label>
        </div>
        <div class="prompt-usage-field">
          <label for="standard-prompt-usage">
            <span class="prompt-label-row">使用说明<span class="prompt-field-optional">选填</span></span>
          </label>
          <textarea
            id="standard-prompt-usage"
            v-model="draft.usage_notes"
            class="prompt-usage-input"
            rows="2"
            placeholder="选填，说明该提示词的适用场景、输入要求或使用步骤…"
            :disabled="saving"
          />
        </div>
        <div class="prompt-content-field">
          <div class="prompt-content-header">
            <label v-if="contentView === 'edit'" for="standard-prompt-content">提示词内容</label>
            <span v-else class="prompt-field-label">提示词内容</span>
            <div class="prompt-content-tools">
              <button
                v-if="selected || draft.content"
                class="prompt-copy-button"
                :class="{ 'is-copied': copied }"
                type="button"
                :disabled="saving || !draft.content"
                @click="copyPrompt"
              >
                <Check v-if="copied" :size="14" aria-hidden="true" />
                <Copy v-else :size="14" aria-hidden="true" />
                {{ copied ? '已复制' : '复制内容' }}
              </button>
              <div class="prompt-view-switch" role="group" aria-label="内容显示模式">
                <button
                  type="button"
                  :aria-pressed="contentView === 'preview'"
                  :disabled="saving"
                  @click="contentView = 'preview'"
                >
                  <Eye :size="14" aria-hidden="true" />预览
                </button>
                <button
                  type="button"
                  :aria-pressed="contentView === 'edit'"
                  :disabled="saving"
                  @click="contentView = 'edit'"
                >
                  <Pencil :size="14" aria-hidden="true" />编辑
                </button>
              </div>
            </div>
          </div>
          <MarkdownPreview
            v-if="contentView === 'preview'"
            class="prompt-markdown-preview"
            :content="draft.content"
            empty-text="暂无内容，切换到「编辑」开始编写。"
          />
          <textarea
            v-else
            id="standard-prompt-content"
            ref="contentInput"
            v-model="draft.content"
            required
            :disabled="saving"
          />
        </div>
        <footer class="prompt-footer">
          <small :class="{ 'is-dirty': dirty }">{{ dirty ? '未保存' : selected ? '已保存' : '新建' }} · {{ draft.content.length.toLocaleString('zh-CN') }} 字符</small>
          <button class="prompt-button accent" type="submit" :disabled="!canSave || saving">{{ saving ? '正在保存…' : '保存提示词' }}</button>
        </footer>
      </form>
      <section v-else class="prompt-panel prompt-empty">
        <h2>暂无提示词</h2>
        <p>可在当前分类下新建一条提示词。</p>
        <button class="prompt-button accent" type="button" @click="newPrompt">新建提示词</button>
      </section>
    </div>

    <dialog ref="categoryDialog" class="category-dialog" aria-labelledby="prompt-category-title" @cancel.prevent="closeCategoryManager">
      <header class="category-header">
        <div>
          <h2 id="prompt-category-title">分类管理</h2>
          <p class="category-note">调整顺序将同步顶部分类标签排列，点击名称可直接编辑。</p>
        </div>
        <button class="category-close-btn" type="button" aria-label="关闭分类管理" :disabled="savingCategories" @click="closeCategoryManager">
          <X :size="17" aria-hidden="true" />
        </button>
      </header>
      <div class="category-body">
        <form class="category-add" @submit.prevent="addCategory">
          <input
            ref="newCategoryInput"
            v-model="categoryName"
            maxlength="30"
            required
            placeholder="输入新分类名称…"
            aria-label="新分类名称"
            :disabled="savingCategories"
            @input="categoryError = ''"
          >
          <button class="prompt-button" type="submit" :disabled="savingCategories || !categoryName.trim()">
            <Plus :size="15" aria-hidden="true" />添加分类
          </button>
        </form>
        <div v-if="categoryDraft.length" class="category-list">
          <div v-for="(row, index) in categoryDraft" :key="row.rowKey" class="category-row">
            <span class="category-index" aria-hidden="true">{{ index + 1 }}</span>
            <input
              v-model="row.name"
              class="category-name-input"
              maxlength="30"
              :aria-label="`第 ${index + 1} 个分类名称`"
              :disabled="savingCategories"
              @input="categoryError = ''"
            >
            <span class="category-count" :class="{ 'is-new': row.id === null }">
              {{ row.id === null ? '新建' : `${categoryPromptCount(row.id)} 条` }}
            </span>
            <div class="category-row-actions">
              <div class="prompt-order-group is-compact" role="group" :aria-label="`调整 ${row.name || '分类'} 顺序`">
                <button
                  type="button"
                  title="上移"
                  :aria-label="`上移 ${row.name}`"
                  :disabled="savingCategories || index === 0"
                  @click="moveCategory(index, -1, $event)"
                >
                  <ArrowUp :size="14" aria-hidden="true" />
                </button>
                <button
                  type="button"
                  title="下移"
                  :aria-label="`下移 ${row.name}`"
                  :disabled="savingCategories || index === categoryDraft.length - 1"
                  @click="moveCategory(index, 1, $event)"
                >
                  <ArrowDown :size="14" aria-hidden="true" />
                </button>
              </div>
              <button
                class="category-delete-btn"
                type="button"
                :title="categoryPromptCount(row.id) > 0 ? `删除分类及该分类下的 ${categoryPromptCount(row.id)} 条提示词` : '删除分类'"
                :aria-label="`删除分类 ${row.name}`"
                :disabled="savingCategories"
                @click="removeCategory(index)"
              >
                <Trash2 :size="14" aria-hidden="true" />
              </button>
            </div>
          </div>
        </div>
        <p v-else class="category-empty" role="status">暂无分类，可在上方输入名称添加。</p>
        <p v-if="categoryError" class="category-error" role="alert">{{ categoryError }}</p>
      </div>
      <footer class="category-footer">
        <small class="category-summary" :class="{ 'is-dirty': categoryDirty }">
          {{
            removedCategoryPromptCount > 0
              ? `保存后将同时删除 ${removedCategoryPromptCount} 条提示词`
              : categoryDirty
                ? '有未保存的修改'
                : `共 ${categoryDraft.length} 个分类`
          }}
        </small>
        <div class="category-footer-actions">
          <button class="prompt-button" type="button" :disabled="savingCategories" @click="closeCategoryManager">取消</button>
          <button class="prompt-button accent" type="button" :disabled="savingCategories" @click="saveCategories">{{ savingCategories ? '正在保存…' : '保存分类' }}</button>
        </div>
      </footer>
    </dialog>

    <dialog ref="exportDialog" class="category-dialog" aria-labelledby="prompt-export-title" @cancel.prevent="closeExportDialog">
      <header class="category-header">
        <div>
          <h2 id="prompt-export-title">导出分类</h2>
          <p class="category-note">勾选需要导出的分类，生成 JSON 文件后可在其他电脑直接导入。</p>
        </div>
        <button class="category-close-btn" type="button" aria-label="关闭导出分类" :disabled="exportingCategories" @click="closeExportDialog">
          <X :size="17" aria-hidden="true" />
        </button>
      </header>
      <div class="category-body">
        <div class="export-toolbar">
          <label class="export-select-all">
            <input
              type="checkbox"
              :checked="allCategoriesSelectedForExport"
              :indeterminate="selectedExportCategoryIds.length > 0 && !allCategoriesSelectedForExport"
              :disabled="exportingCategories || !categories.length"
              @change="toggleSelectAllExportCategories"
            >
            <span>{{ allCategoriesSelectedForExport ? '取消全选' : '全选所有分类' }}</span>
          </label>
          <span class="export-selected-summary">
            已选 {{ selectedExportCategoryIds.length }} / {{ categories.length }} 个分类（{{ selectedExportPromptCount }} 条提示词）
          </span>
        </div>
        <p v-if="dirty" class="export-dirty-note" role="status">
          当前编辑区有未保存的修改，导出文件仅包含已保存的内容。
        </p>
        <div class="category-list export-category-list">
          <label
            v-for="category in categories"
            :key="category.id"
            class="category-row export-category-row"
            :class="{ 'is-selected': selectedExportCategoryIds.includes(category.id) }"
          >
            <input
              type="checkbox"
              :checked="selectedExportCategoryIds.includes(category.id)"
              :disabled="exportingCategories"
              @change="toggleExportCategory(category.id)"
            >
            <span class="export-category-name">{{ category.name }}</span>
            <span class="category-count">{{ categoryPromptCount(category.id) }} 条</span>
          </label>
        </div>
        <p v-if="exportError" class="category-error" role="alert">{{ exportError }}</p>
      </div>
      <footer class="category-footer">
        <small class="category-summary">
          共导出 {{ selectedExportPromptCount }} 条提示词
        </small>
        <div class="category-footer-actions">
          <button class="prompt-button" type="button" :disabled="exportingCategories" @click="closeExportDialog">取消</button>
          <button
            class="prompt-button accent"
            type="button"
            :disabled="exportingCategories || !selectedExportCategoryIds.length"
            @click="confirmExportCategories"
          >
            {{ exportingCategories ? '正在导出…' : '导出所选分类' }}
          </button>
        </div>
      </footer>
    </dialog>
  </section>
</template>

<style scoped>
.prompt-tabs { flex: 1 1 180px; display: flex; gap: clamp(10px, 1.5vw, 20px); min-width: 0; overflow-x: auto; }
.prompt-tabs button { display: flex; align-items: center; gap: 6px; white-space: nowrap; padding: 6px 2px; min-height: 34px; border: 0; border-radius: 0; border-bottom: 2px solid transparent; background: transparent; color: var(--ink-soft); font-size: 12.5px; font-weight: 650; }
.prompt-tabs button[aria-selected=true] { color: var(--primary); border-bottom-color: var(--primary); }
.prompt-tabs button:focus-visible { outline-offset: -3px; }
.prompt-tabs span { border-radius: 999px; padding-inline: 5px; background: var(--surface-soft); font-size: 11px; }
.prompt-tabs button[aria-selected=true] span { background: var(--primary-soft); }
.prompt-button { display: inline-flex; align-items: center; justify-content: center; gap: 5px; min-height: 32px; border: 1px solid var(--line-strong); border-radius: 7px; padding: 0 10px; background: var(--surface); color: var(--ink); font-size: 12.5px; font-weight: 600; white-space: nowrap; user-select: none; transition: background-color .14s ease, border-color .14s ease, color .14s ease, box-shadow .14s ease; }
.prompt-button:hover:not(:disabled) { background: #f5f8ff; border-color: #9bb6e4; color: var(--primary); }
.prompt-button.accent { background: var(--primary); border-color: var(--primary); color: white; box-shadow: 0 1px 2px rgba(7, 91, 245, 0.18); }
.prompt-button.accent:hover:not(:disabled) { background: var(--primary-hover); border-color: var(--primary-hover); color: white; box-shadow: 0 4px 12px rgba(7, 91, 245, 0.24); }
.prompt-button.danger, .category-error { color: #b42737; }
.prompt-button.danger:hover:not(:disabled) { background: #fff1f2; border-color: #e8aab5; color: #93162e; }
.prompt-page > .prompt-workspace { flex: 1 1 0; min-height: 0; display: grid; grid-template-columns: minmax(200px, 255px) minmax(0, 1fr); align-items: stretch; gap: 12px; overflow: hidden; }
.prompt-panel { min-width: 0; min-height: 0; background: var(--surface); border: 1px solid var(--line); border-radius: 10px; box-shadow: var(--shadow-card); }
.panel-heading { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px; min-height: 44px; padding: 8px 12px; border-bottom: 1px solid var(--line); }
.prompt-panel h2 { margin: 0; font-size: 14.5px; }
.prompt-list-panel { display: grid; grid-template-rows: auto minmax(0, 1fr); height: 100%; overflow: hidden; }
.prompt-list { display: grid; align-content: start; gap: 2px; padding: 6px; overflow-y: auto; overscroll-behavior: contain; }
.prompt-row { display: flex; align-items: center; gap: 7px; width: 100%; min-width: 0; min-height: 31px; padding: 5px 8px; text-align: left; border: 1px solid transparent; border-radius: 6px; background: var(--surface); color: var(--ink); font-size: 12.5px; font-weight: 600; }
.prompt-row svg { flex: none; color: var(--ink-soft); }
.prompt-row:hover { background: var(--surface-soft); }
.prompt-row[aria-current=true] { background: var(--primary-soft); border-color: #cbdcff; color: var(--primary); }
.prompt-row[aria-current=true] svg { color: var(--primary); }
.prompt-row-title { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.prompt-row-category { flex: 0 1 auto; max-width: 92px; padding: 2px 7px; border: 1px solid var(--line); border-radius: 999px; background: var(--surface-soft); color: var(--ink-soft); font-size: 11px; font-weight: 600; line-height: 1.35; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.prompt-row-category.is-uncategorized { border-style: dashed; background: transparent; opacity: 0.78; }
.prompt-row:hover .prompt-row-category { background: var(--surface); }
.prompt-row:hover .prompt-row-category.is-uncategorized { background: transparent; }
.prompt-row[aria-current=true] .prompt-row-category { border-color: #c3d6ff; background: #ffffffc7; color: var(--primary); }
.prompt-row[aria-current=true] .prompt-row-category.is-uncategorized { border-color: #c3d6ff; background: transparent; opacity: 0.85; }
.prompt-list-empty, .prompt-empty p, .prompt-footer small, .category-note { color: var(--ink-soft); }
.prompt-list-empty { margin: 0; padding: 13px 8px; }
.prompt-editor { display: flex; flex-direction: column; height: 100%; padding-inline: 14px; overflow-y: auto; }
.prompt-editor .panel-heading { flex-shrink: 0; padding-inline: 0; min-height: 46px; }
.prompt-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.prompt-order-group { display: inline-flex; align-items: stretch; min-height: 36px; border: 1px solid var(--line); border-radius: var(--radius-sm); background: var(--surface); overflow: hidden; }
.prompt-order-group.is-compact { min-height: 32px; }
.prompt-order-group button { display: inline-flex; align-items: center; justify-content: center; width: 34px; padding: 0; border: 0; border-radius: 0; background: transparent; color: var(--ink); }
.prompt-order-group.is-compact button { width: 30px; }
.prompt-order-group button + button { border-left: 1px solid var(--line); }
.prompt-order-group button:hover:not(:disabled):not([aria-disabled=true]) { background: var(--surface-soft); }
.prompt-order-group button:disabled,
.prompt-order-group button[aria-disabled=true] { opacity: 0.4; cursor: default; }
.prompt-order-group button:focus-visible { outline-offset: -2px; }
.prompt-actions-divider { width: 1px; height: 20px; background: var(--line); }
.prompt-fields { flex-shrink: 0; display: grid; grid-template-columns: minmax(0, 2fr) minmax(130px, 1fr); gap: 14px; margin: 14px 0 12px; }
.prompt-usage-field { flex-shrink: 0; display: grid; gap: 6px; margin-bottom: 12px; }
.prompt-label-row { display: inline-flex; align-items: center; gap: 6px; }
.prompt-field-optional { font-size: 12px; font-weight: 500; color: var(--ink-soft); }
.prompt-editor label, .prompt-field-label { display: grid; gap: 6px; font-weight: 650; }
.prompt-content-field { flex: 1 1 0; min-height: 180px; display: flex; flex-direction: column; gap: 6px; }
.prompt-content-header { flex-shrink: 0; display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px; }
.prompt-content-tools { display: inline-flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.prompt-copy-button { display: inline-flex; align-items: center; justify-content: center; gap: 5px; min-height: 34px; padding: 0 11px; border: 1px solid var(--line); border-radius: var(--radius-sm); background: var(--surface); color: var(--ink); font-size: 13px; font-weight: 650; white-space: nowrap; transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease; }
.prompt-copy-button:hover:not(:disabled) { background: var(--surface-soft); border-color: var(--line-strong); }
.prompt-copy-button.is-copied { background: #ecfdf3; border-color: #abefc6; color: #067647; }
.prompt-copy-button:disabled { opacity: 0.5; cursor: not-allowed; }
.prompt-view-switch { display: inline-flex; padding: 2px; border: 1px solid var(--line); border-radius: var(--radius-sm); background: var(--surface-soft); }
.prompt-view-switch button { display: inline-flex; align-items: center; gap: 5px; min-height: 28px; padding: 0 10px; border-radius: calc(var(--radius-sm) - 2px); background: transparent; color: var(--ink-soft); font-size: 13px; font-weight: 650; }
.prompt-view-switch button[aria-pressed=true] { background: var(--surface); color: var(--primary); box-shadow: 0 1px 2px rgba(23, 32, 51, 0.08); }
.prompt-view-switch button:hover:not(:disabled):not([aria-pressed=true]) { color: var(--ink); }
.prompt-content-field .prompt-markdown-preview { flex: 1 1 0; min-height: 0; overflow: hidden; }
.prompt-editor input, .prompt-editor select, .prompt-editor textarea, .category-dialog input:not([type=checkbox]) { width: 100%; min-width: 0; min-height: 39px; padding: 8px 11px; border: 1px solid var(--line-strong); border-radius: var(--radius-sm); background-color: var(--surface); color: var(--ink); font-weight: 400; }
.prompt-editor select { padding-right: 34px; }
.prompt-editor textarea.prompt-usage-input { flex: 0 0 auto; height: auto; min-height: 64px; max-height: 160px; resize: vertical; overflow-y: auto; overscroll-behavior: contain; line-height: 1.6; }
.prompt-content-field textarea { flex: 1 1 0; min-height: 0; height: 100%; resize: none; overflow-y: auto; overscroll-behavior: contain; line-height: 1.8; }
.prompt-footer { flex-shrink: 0; display: flex; align-items: center; justify-content: space-between; gap: 8px; margin: 12px 0 14px; }
.prompt-footer small.is-dirty, .category-summary.is-dirty { color: #855500; }
.prompt-empty { display: flex; flex-direction: column; align-items: center; justify-content: center; height: 100%; padding: 46px 15px; text-align: center; }
.prompt-empty p { margin: 6px 0 15px; }
.category-dialog { width: min(520px, calc(100% - 28px)); max-height: min(640px, calc(100% - 28px)); padding: 0; overflow: hidden; border: 1px solid var(--line); border-radius: 16px; background: var(--surface); color: var(--ink); box-shadow: 0 24px 68px rgba(15, 23, 42, 0.24); }
.category-dialog[open] { display: flex; flex-direction: column; }
.category-dialog::backdrop { background: rgba(15, 23, 42, 0.4); backdrop-filter: blur(3px); -webkit-backdrop-filter: blur(3px); }
.category-header { flex-shrink: 0; display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; padding: 18px 20px 14px; border-bottom: 1px solid var(--line); }
.category-header h2 { margin: 0; font-size: 17px; }
.category-note { margin: 4px 0 0; font-size: 13px; }
.category-close-btn { flex: none; display: inline-flex; align-items: center; justify-content: center; width: 32px; height: 32px; padding: 0; border: 1px solid transparent; border-radius: var(--radius-sm); background: transparent; color: var(--ink-soft); }
.category-close-btn:hover:not(:disabled) { background: var(--surface-soft); color: var(--ink); }
.category-body { flex: 1 1 auto; min-height: 0; display: flex; flex-direction: column; gap: 12px; padding: 16px 20px; overflow: hidden; }
.category-add { flex-shrink: 0; display: flex; align-items: center; gap: 8px; }
.category-add input { flex: 1 1 auto; min-height: 36px; padding: 6px 11px; }
.category-add .prompt-button { flex: none; }
.category-list { flex: 1 1 auto; min-height: 0; overflow-y: auto; overscroll-behavior: contain; border: 1px solid var(--line); border-radius: var(--radius-sm); background: var(--surface); }
.category-row { display: flex; align-items: center; gap: 8px; padding: 6px 8px 6px 10px; transition: background-color 0.12s ease; }
.category-row + .category-row { border-top: 1px solid var(--line); }
.category-row:hover { background: var(--surface-soft); }
.category-index { flex: none; width: 20px; text-align: center; font-size: 12px; font-weight: 650; color: var(--ink-soft); font-variant-numeric: tabular-nums; }
.category-dialog input.category-name-input { flex: 1 1 auto; width: auto; min-width: 0; min-height: 32px; padding: 4px 8px; border: 1px solid transparent; border-radius: var(--radius-sm); background-color: transparent; font-weight: 500; }
.category-dialog input.category-name-input:hover:not(:disabled):not(:focus) { border-color: var(--line); background-color: var(--surface); }
.category-dialog input.category-name-input:focus { border-color: var(--primary); background-color: var(--surface); }
.category-count { flex: none; padding: 2px 7px; border-radius: 999px; background: var(--surface-soft); color: var(--ink-soft); font-size: 12px; font-weight: 600; white-space: nowrap; }
.category-row:hover .category-count { background: var(--surface); }
.category-count.is-new { background: var(--primary-soft); color: var(--primary); }
.category-row-actions { flex: none; display: inline-flex; align-items: center; gap: 6px; }
.category-delete-btn { display: inline-flex; align-items: center; justify-content: center; width: 32px; height: 32px; padding: 0; border: 1px solid var(--line); border-radius: var(--radius-sm); background: var(--surface); color: #b42737; }
.category-delete-btn:hover:not(:disabled):not([aria-disabled=true]) { background: #fef3f2; border-color: #fecdca; }
.category-delete-btn[aria-disabled=true] { opacity: 0.4; }
.category-empty { margin: 0; padding: 24px 12px; text-align: center; border: 1px dashed var(--line); border-radius: var(--radius-sm); color: var(--ink-soft); font-size: 13px; }
.category-error { flex-shrink: 0; margin: 0; padding: 8px 10px; border: 1px solid #fecdca; border-radius: var(--radius-sm); background: #fef3f2; font-size: 13px; }
.category-footer { flex-shrink: 0; display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 12px 20px; border-top: 1px solid var(--line); background: var(--surface-soft); }
.category-summary { color: var(--ink-soft); font-size: 13px; }
.category-footer-actions { display: inline-flex; align-items: center; gap: 8px; }
.export-toolbar { flex-shrink: 0; display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.export-select-all { display: inline-flex; align-items: center; gap: 8px; font-size: 13px; font-weight: 600; cursor: pointer; }
.export-select-all input, .export-category-row input { flex: none; margin: 0; cursor: pointer; }
.export-selected-summary { font-size: 13px; color: var(--ink-soft); }
.export-dirty-note { flex-shrink: 0; margin: 0; padding: 8px 10px; border: 1px solid #f4d69c; border-radius: var(--radius-sm); background: #fff9ec; color: #855500; font-size: 13px; }
.export-category-row { min-height: 42px; padding: 8px 12px; cursor: pointer; }
.export-category-row.is-selected { background: var(--primary-soft); }
.export-category-row.is-selected:hover { background: var(--primary-soft); }
.export-category-row.is-selected .export-category-name { color: var(--primary); font-weight: 600; }
.export-category-row.is-selected .category-count { background: #ffffffc7; color: var(--primary); }
.export-category-name { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 500; }
@media (max-width: 950px) {
  .prompt-page > .prompt-workspace { grid-template-columns: minmax(160px, 220px) minmax(0, 1fr); gap: 12px; }
  .prompt-row-category { max-width: 68px; }
}
@media (max-width: 720px) {
  .prompt-page > .prompt-workspace { grid-template-columns: minmax(0, 1fr); grid-template-rows: 190px minmax(560px, 1fr); overflow-y: auto; }
  .prompt-editor { padding-inline: 13px; }
}
@media (max-width: 420px) {
  .prompt-fields { grid-template-columns: minmax(0, 1fr); }
  .prompt-actions-divider { display: none; }
  .category-header { padding: 14px; }
  .category-body { padding: 12px 14px; }
  .category-footer { padding: 10px 14px; }
  .category-count { display: none; }
}
</style>
