<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { ArrowDown, ArrowUp, Copy, Eye, FileText, Pencil, Plus, Settings2, Trash2, Upload, X } from 'lucide-vue-next'
import MarkdownPreview from '../components/common/MarkdownPreview.vue'
import SearchField from '../components/common/SearchField.vue'
import {
  createStandardPrompt, deleteStandardPrompt, listPromptCategories, listStandardPrompts,
  TRANSCRIPT_PROMPT_KEY, updatePromptCategories, updateStandardPrompt, updateStandardPromptOrder,
  type CategoryFields, type PromptCategory, type PromptFields, type StandardPrompt,
} from '../api/standardPrompts'
import { confirmAction, showToast, usePageFeedback } from '../services/feedback'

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
const markdownFileInput = ref<HTMLInputElement>()
const newPromptButton = ref<HTMLButtonElement>()
const tabList = ref<HTMLElement>()
const list = ref<HTMLElement>()
const contentView = ref<'preview' | 'edit'>('preview')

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
    !term || prompt.title.toLocaleLowerCase().includes(term) || prompt.content.toLocaleLowerCase().includes(term))
})
const canReorder = computed(() => activeCategory.value !== null && matchingPrompts.value.length > 1)
const comparePromptPosition = (first: StandardPrompt, second: StandardPrompt) => first.position - second.position
const selected = computed(() => prompts.value.find(prompt => prompt.key === selectedKey.value))
const dirty = computed(() => {
  if (!draft.value) return false
  const original = selected.value
  if (!original) return Boolean(draft.value.title || draft.value.content || draft.value.category_id !== activeCategory.value)
  return draft.value.title !== original.title || draft.value.content !== original.content
    || draft.value.category_id !== original.category_id
})
const canSave = computed(() => dirty.value && draft.value?.title.trim() && draft.value?.content.trim())
const savedCategoryFields = computed(() => categories.value.map(({ id, name }) => ({ id, name })))
const proposedCategoryFields = computed(() => categoryDraft.value.map(({ id, name }) => ({ id, name: name.trim() })))
const categoryDirty = computed(() => JSON.stringify(savedCategoryFields.value) !== JSON.stringify(proposedCategoryFields.value)
  || Boolean(categoryName.value.trim()))

const errorMessage = (error: unknown, fallback: string) => error instanceof Error ? error.message : fallback
usePageFeedback(operationError, undefined, { errorTitle: '标准提示词操作失败' })

function beforeUnload(event: BeforeUnloadEvent) {
  if (dirty.value || (categoryDialog.value?.open && categoryDirty.value) || saving.value || savingCategories.value) {
    event.preventDefault()
    event.returnValue = ''
  }
}

onBeforeRouteLeave(async () => {
  if (saving.value || savingCategories.value) return false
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
onBeforeUnmount(() => window.removeEventListener('beforeunload', beforeUnload))

function selectPrompt(prompt?: StandardPrompt) {
  selectedKey.value = prompt?.key ?? null
  draft.value = prompt ? { title: prompt.title, content: prompt.content, category_id: prompt.category_id } : null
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
    selectedKey.value = null
    draft.value = { title: '', content: '', category_id: activeCategory.value }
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

async function movePrompt(index: number, offset: number, event: MouseEvent) {
  const categoryId = activeCategory.value
  const prompt = matchingPrompts.value[index]
  const neighbor = matchingPrompts.value[index + offset]
  if (categoryId === null || saving.value || !prompt || !neighbor) return
  const button = event.currentTarget as HTMLButtonElement
  const expected = visiblePrompts.value.map(prompt => prompt.key)
  const keys = [...expected]
  keys[expected.indexOf(prompt.key)] = neighbor.key
  keys[expected.indexOf(neighbor.key)] = prompt.key
  saving.value = true
  operationError.value = ''
  try {
    const rows = await updateStandardPromptOrder(categoryId, expected, keys)
    const positions = new Map(rows.map(({ key, position }) => [key, position]))
    prompts.value = prompts.value.map(prompt => ({
      ...prompt,
      position: positions.get(prompt.key) ?? prompt.position,
    })).sort(comparePromptPosition)
    showToast({ title: '提示词顺序已保存', tone: 'success' })
  } catch (error) {
    operationError.value = errorMessage(error, '保存提示词顺序失败')
  } finally {
    saving.value = false
  }
  const restoreFocus = document.activeElement === button
  await nextTick()
  if (restoreFocus && document.activeElement === document.body) button.focus()
}

async function savePrompt() {
  if (!draft.value || !canSave.value || saving.value) return
  saving.value = true
  operationError.value = ''
  const fields = { ...draft.value, title: draft.value.title.trim() }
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
    showToast({ title: '内容已复制', tone: 'success' })
  } catch {
    contentView.value = 'edit'
    await nextTick()
    contentInput.value?.focus()
    contentInput.value?.select()
    showToast({ title: '已选中内容，按 Ctrl+C 复制' })
  }
}

function triggerImportMarkdown() {
  if (saving.value || !draft.value) return
  markdownFileInput.value?.click()
}

async function onImportMarkdownFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file || !draft.value || saving.value) return
  try {
    const text = await file.text()
    if (!text.trim()) {
      operationError.value = '导入的文件内容为空，请选择包含正文的文件。'
      return
    }
    if (draft.value.content.trim()) {
      const confirmed = await confirmAction({
        title: '替换当前内容',
        description: `导入「${file.name}」会替换当前编辑框中的内容，保存前仍可放弃修改。`,
        confirmText: '确认导入',
      })
      if (!confirmed) return
    }
    if (!draft.value.title.trim()) {
      draft.value.title = file.name.replace(/\.(md|markdown|txt)$/i, '').trim().slice(0, 80)
    }
    draft.value.content = text
    contentView.value = 'preview'
    showToast({ title: `已导入「${file.name}」，点击保存生效`, tone: 'success' })
  } catch (error) {
    operationError.value = errorMessage(error, '读取 Markdown 文件失败')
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

function removeCategory(index: number) {
  const row = categoryDraft.value[index]
  if (row.id !== null && counts.value.get(row.id)) {
    categoryError.value = '请先把该分类下的提示词移到其他分类。'
    return
  }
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

  savingCategories.value = true
  try {
    categories.value = await updatePromptCategories(savedCategoryFields.value, proposedCategoryFields.value)
    if (activeCategory.value !== null && !categories.value.some(row => row.id === activeCategory.value)) {
      activeCategory.value = null
      if (!draft.value) selectPrompt(visiblePrompts.value[0])
    }
    if (draft.value?.category_id && !categories.value.some(row => row.id === draft.value?.category_id)) {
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
    <h1 class="taf-visually-hidden">标准提示词</h1>
    <header v-if="loaded" class="taf-view-heading taf-compact-heading">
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
      <div class="taf-toolbar taf-header-toolbar">
        <button class="prompt-button" type="button" :disabled="saving" @click="openCategoryManager">
          <Settings2 :size="16" aria-hidden="true" />分类管理
        </button>
        <button ref="newPromptButton" class="prompt-button accent" type="button" :disabled="saving" @click="newPrompt">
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
          <div v-for="(prompt, index) in matchingPrompts" :key="prompt.key" class="prompt-item">
            <button class="prompt-row" type="button"
              :aria-current="prompt.key === selectedKey" :disabled="saving" @click="openPrompt(prompt)"
            >
              <FileText :size="17" aria-hidden="true" />
              <span class="prompt-row-text"><strong>{{ prompt.title }}</strong><small>{{ prompt.content }}</small></span>
            </button>
            <div v-if="canReorder" class="prompt-order-actions">
              <button class="prompt-button" type="button" title="上移" :aria-label="`上移 ${prompt.title}`"
                :aria-disabled="saving || index === 0" @click="movePrompt(index, -1, $event)"
              ><ArrowUp :size="14" aria-hidden="true" /></button>
              <button class="prompt-button" type="button" title="下移" :aria-label="`下移 ${prompt.title}`"
                :aria-disabled="saving || index === matchingPrompts.length - 1" @click="movePrompt(index, 1, $event)"
              ><ArrowDown :size="14" aria-hidden="true" /></button>
            </div>
          </div>
          <p v-if="!matchingPrompts.length" class="prompt-list-empty" role="status">
            {{ visiblePrompts.length ? '没有匹配的提示词。' : '当前分类暂无提示词。' }}
          </p>
        </div>
      </section>

      <form v-if="draft" class="prompt-panel prompt-editor" @submit.prevent="savePrompt">
        <header class="panel-heading">
          <h2>{{ selected ? (contentView === 'preview' ? '提示词详情' : '编辑提示词') : '新建提示词' }}</h2>
          <div class="prompt-actions">
            <input
              ref="markdownFileInput"
              class="taf-visually-hidden"
              type="file"
              accept=".md,.markdown,.txt,text/markdown,text/plain"
              @change="onImportMarkdownFile"
            >
            <button class="prompt-button" type="button" :disabled="saving" @click="triggerImportMarkdown">
              <Upload :size="16" aria-hidden="true" />导入 Markdown
            </button>
            <button v-if="selected || draft.content" class="prompt-button" type="button" :disabled="saving || !draft.content" @click="copyPrompt">
              <Copy :size="16" aria-hidden="true" />复制内容
            </button>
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
        <div class="prompt-content-field">
          <div class="prompt-content-header">
            <label v-if="contentView === 'edit'" for="standard-prompt-content">提示词内容</label>
            <span v-else class="prompt-field-label">提示词内容</span>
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
          <MarkdownPreview
            v-if="contentView === 'preview'"
            class="prompt-markdown-preview"
            :content="draft.content"
            empty-text="暂无内容，切换到「编辑」或点击「导入 Markdown」开始编写。"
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
      <header class="category-heading">
        <h2 id="prompt-category-title">分类管理</h2>
        <button class="prompt-button" type="button" aria-label="关闭分类管理" :disabled="savingCategories" @click="closeCategoryManager"><X :size="16" aria-hidden="true" /></button>
      </header>
      <p class="category-note">点击上移或下移，调整分类标签从左到右的顺序。</p>
      <form class="category-add" @submit.prevent="addCategory">
        <input ref="newCategoryInput" v-model="categoryName" maxlength="30" required placeholder="输入新分类名称" aria-label="新分类名称" :disabled="savingCategories">
        <button class="prompt-button" type="submit" :disabled="savingCategories">添加分类</button>
      </form>
      <div class="category-list">
        <div v-for="(row, index) in categoryDraft" :key="row.rowKey" class="category-row">
          <input v-model="row.name" maxlength="30" :aria-label="`第 ${index + 1} 个分类名称`" :disabled="savingCategories" @input="categoryError = ''">
          <div class="prompt-actions">
            <button class="prompt-button" type="button" :disabled="savingCategories || index === 0" @click="moveCategory(index, -1, $event)"><ArrowUp :size="14" aria-hidden="true" />上移</button>
            <button class="prompt-button" type="button" :disabled="savingCategories || index === categoryDraft.length - 1" @click="moveCategory(index, 1, $event)"><ArrowDown :size="14" aria-hidden="true" />下移</button>
            <button class="prompt-button danger" type="button" :aria-label="`删除分类 ${row.name}`" :disabled="savingCategories" @click="removeCategory(index)">删除</button>
          </div>
        </div>
      </div>
      <p v-if="categoryError" class="category-error" role="alert">{{ categoryError }}</p>
      <footer class="category-footer">
        <button class="prompt-button" type="button" :disabled="savingCategories" @click="closeCategoryManager">取消</button>
        <button class="prompt-button accent" type="button" :disabled="savingCategories" @click="saveCategories">{{ savingCategories ? '正在保存…' : '保存分类' }}</button>
      </footer>
    </dialog>
  </section>
</template>

<style scoped>
.prompt-tabs { flex: 1 1 180px; display: flex; gap: clamp(12px, 2vw, 23px); min-width: 0; overflow-x: auto; }
.prompt-tabs button { display: flex; align-items: center; gap: 7px; white-space: nowrap; padding: 10px 2px; border: 0; border-radius: 0; border-bottom: 3px solid transparent; background: transparent; color: var(--ink-soft); font-weight: 650; }
.prompt-tabs button[aria-selected=true] { color: var(--primary); border-bottom-color: var(--primary); }
.prompt-tabs button:focus-visible { outline-offset: -3px; }
.prompt-tabs span { border-radius: 6px; padding-inline: 6px; background: var(--surface-soft); font-size: 11px; }
.prompt-tabs button[aria-selected=true] span { background: var(--primary-soft); }
.prompt-button { display: inline-flex; align-items: center; justify-content: center; gap: 6px; min-height: 36px; border: 1px solid var(--line); border-radius: var(--radius-sm); padding: 0 12px; background: var(--surface); color: var(--ink); font-weight: 650; white-space: nowrap; }
.prompt-button:hover:not(:disabled) { background: var(--surface-soft); border-color: var(--line-strong); }
.prompt-button.accent { background: var(--primary); border-color: var(--primary); color: white; }
.prompt-button.accent:hover:not(:disabled) { background: var(--primary-hover); border-color: var(--primary-hover); }
.prompt-button.danger, .category-error { color: #b42737; }
.prompt-page { overflow: hidden; }
.prompt-page > .prompt-workspace { flex: 1 1 0; min-height: 0; display: grid; grid-template-columns: minmax(200px, 282px) minmax(0, 1fr); align-items: stretch; gap: 20px; overflow: hidden; }
.prompt-panel { min-width: 0; min-height: 0; background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius-lg); }
.panel-heading, .category-heading { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px; }
.panel-heading { min-height: 58px; padding: 12px 17px; border-bottom: 1px solid var(--line); }
.prompt-panel h2, .category-heading h2 { margin: 0; font-size: 17px; }
.prompt-list-panel { display: grid; grid-template-rows: auto minmax(0, 1fr); height: 100%; overflow: hidden; }
.prompt-list { display: grid; align-content: start; gap: 5px; padding: 9px; overflow-y: auto; overscroll-behavior: contain; }
.prompt-item { display: flex; align-items: center; gap: 4px; min-width: 0; }
.prompt-order-actions { display: grid; gap: 2px; }
.prompt-order-actions .prompt-button { min-height: 24px; width: 26px; padding: 0; }
.prompt-order-actions .prompt-button[aria-disabled=true] { opacity: 0.4; cursor: default; }
.prompt-row { display: flex; align-items: flex-start; gap: 9px; width: 100%; min-width: 0; padding: 11px 10px; text-align: left; border: 1px solid transparent; border-radius: var(--radius-sm); background: var(--surface); color: var(--ink); }
.prompt-row svg { flex: none; }
.prompt-row:hover { background: var(--surface-soft); }
.prompt-row[aria-current=true] { background: var(--primary-soft); border-color: #cbdcff; color: var(--primary); }
.prompt-row-text { display: grid; min-width: 0; gap: 3px; }
.prompt-row-text > * { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.prompt-row-text small, .prompt-list-empty, .prompt-empty p, .prompt-footer small, .category-note { color: var(--ink-soft); }
.prompt-list-empty { margin: 0; padding: 13px 8px; }
.prompt-editor { display: flex; flex-direction: column; height: 100%; padding-inline: 20px; overflow: hidden; }
.prompt-editor .panel-heading { flex-shrink: 0; padding-inline: 0; min-height: 64px; }
.prompt-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.prompt-fields { flex-shrink: 0; display: grid; grid-template-columns: minmax(0, 2fr) minmax(130px, 1fr); gap: 14px; margin: 14px 0 12px; }
.prompt-editor label, .prompt-field-label { display: grid; gap: 6px; font-weight: 650; }
.prompt-content-field { flex: 1 1 0; min-height: 0; display: flex; flex-direction: column; gap: 6px; }
.prompt-content-header { flex-shrink: 0; display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.prompt-view-switch { display: inline-flex; padding: 2px; border: 1px solid var(--line); border-radius: var(--radius-sm); background: var(--surface-soft); }
.prompt-view-switch button { display: inline-flex; align-items: center; gap: 5px; min-height: 28px; padding: 0 10px; border-radius: calc(var(--radius-sm) - 2px); background: transparent; color: var(--ink-soft); font-size: 13px; font-weight: 650; }
.prompt-view-switch button[aria-pressed=true] { background: var(--surface); color: var(--primary); box-shadow: 0 1px 2px rgba(23, 32, 51, 0.08); }
.prompt-view-switch button:hover:not(:disabled):not([aria-pressed=true]) { color: var(--ink); }
.prompt-content-field .prompt-markdown-preview { flex: 1 1 0; min-height: 0; overflow: hidden; }
.prompt-editor input, .prompt-editor select, .prompt-editor textarea, .category-dialog input { width: 100%; min-width: 0; min-height: 39px; padding: 8px 11px; border: 1px solid var(--line-strong); border-radius: var(--radius-sm); background-color: var(--surface); color: var(--ink); font-weight: 400; }
.prompt-editor select { padding-right: 34px; }
.prompt-editor textarea { flex: 1 1 0; min-height: 0; height: 100%; resize: none; overflow-y: auto; overscroll-behavior: contain; line-height: 1.8; }
.prompt-footer, .category-footer { flex-shrink: 0; display: flex; align-items: center; justify-content: space-between; gap: 8px; margin: 12px 0 14px; }
.prompt-footer small.is-dirty { color: #855500; }
.prompt-empty { display: flex; flex-direction: column; align-items: center; justify-content: center; height: 100%; padding: 46px 15px; text-align: center; }
.prompt-empty p { margin: 6px 0 15px; }
.category-dialog { width: min(570px, calc(100% - 28px)); max-height: calc(100% - 28px); overflow: auto; padding: 20px; border: 1px solid var(--line); border-radius: var(--radius-lg); background: var(--surface); color: var(--ink); box-shadow: 0 20px 70px #152b5340; }
.category-dialog::backdrop { background: #1b2c4c55; }
.category-note { margin: 8px 0 14px; }
.category-add, .category-row { display: flex; align-items: center; gap: 8px; }
.category-list { display: grid; gap: 8px; margin-top: 12px; }
.category-row { padding: 7px; border: 1px solid var(--line); border-radius: var(--radius-sm); }
.category-row .prompt-button { min-height: 34px; padding-inline: 7px; }
.category-error { margin: 8px 0 0; }
.category-footer { justify-content: flex-end; margin: 16px 0 0; }
@media (max-width: 950px) {
  .prompt-page > .prompt-workspace { grid-template-columns: minmax(160px, 220px) minmax(0, 1fr); gap: 12px; }
}
@media (max-width: 720px) {
  .prompt-page > .prompt-workspace { grid-template-columns: minmax(0, 1fr); grid-template-rows: minmax(140px, 32%) minmax(0, 1fr); }
  .prompt-editor { padding-inline: 13px; }
}
@media (max-width: 420px) {
  .prompt-fields { grid-template-columns: minmax(0, 1fr); }
  .category-dialog { padding: 13px; }
  .category-row .prompt-actions { gap: 3px; }
  .category-row .prompt-button { padding-inline: 5px; }
}
</style>
