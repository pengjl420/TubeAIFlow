<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import { ArrowUpRight, Check, ChevronLeft, ChevronRight, Link2, ListChecks as EmptyIcon, Plus, RefreshCw, X } from 'lucide-vue-next'
import {
  batchDeleteProductions, deleteProduction, getProduction, listProductions, publishProduction, saveProductionLinks,
  saveProductionProgress, saveProductionReleaseDate, undoProductionPublication,
  type Production, type ProductionDetail, type ProductionLinks, type ProductionStatus, type Stage,
} from '../api/videoProductions'
import { listBooks, listMediaBatches, listShotBookVoiceTasks } from '../api/shotBooks'
import { listReader } from '../api/listCache'
import BatchActionBar from '../components/common/BatchActionBar.vue'
import ListEmpty from '../components/common/ListEmpty.vue'
import ListSkeleton from '../components/common/ListSkeleton.vue'
import ListPagination from '../components/common/ListPagination.vue'
import ListStatusTabs from '../components/common/ListStatusTabs.vue'
import ReleaseDateFilter from '../components/common/ReleaseDateFilter.vue'
import ReleaseDateInput from '../components/common/ReleaseDateInput.vue'
import SearchField from '../components/common/SearchField.vue'
import { useBatchSelection } from '../composables/useBatchSelection'
import { usePagination } from '../composables/usePagination'
import { ApiError } from '../api/client'
import { confirmAction, showToast } from '../services/feedback'
import { formatDateTime, formatDuration } from '../utils/time'
import { isDrawerBackdropClick } from '../utils/dialog'
import { compareByReleaseDate, matchesReleaseDate, productionReleaseTone, releaseDateFromToday, shiftReleaseDate } from '../utils/releaseDate'

const stageNames: Record<Stage, string> = {
  voice: 'TTS 配音', excel: '分镜 Excel', batch: '批量生成与合并', edit: '剪映导出', upload: 'YouTube 上传',
}
const stages = Object.keys(stageNames) as Stage[]
const filters: Record<'all' | ProductionStatus, string> = {
  all: '全部视频', running: '进行中', waiting: '待接手', attention: '需处理', published: '已发布',
}
const labels: Record<string, string> = {
  ...filters, completed: '已完成', queued: '排队中', paused: '已暂停', failed: '失败', cancelled: '已终止',
  images: '生成图片中', videos: '生成视频中', merge_pending: '等待合并', merging: '合并中',
  merge_failed: '合并失败', succeeded: '已合并', linked: '更新关联', created: '创建记录',
  published: '已发布', unpublished: '撤销上传标记', youtube_link_updated: '更新链接',
  release_date_updated: '修改发布日期', renamed: '修改名称',
}
const nextActions: Record<Stage, string> = {
  voice: '等待配音', excel: '制作并导入分镜 Excel', batch: '创建批量生成任务',
  edit: '剪辑并导出成片', upload: '上传后可手动标记，视频链接选填',
}
const readRecords = listReader('productions', listProductions)
const records = shallowRef<Production[]>([])
const initialized = ref(false)
const query = ref('')
const stageFilter = ref<Stage | ''>('')
const releaseDateFilter = ref('')
const releaseCalendar = ref(new Date())
type StatusFilter = keyof typeof filters
const filter = ref<StatusFilter>('all')
const tabId = (id: StatusFilter) => 'production-results-status-' + id
const hasFilters = computed(() => !!query.value || !!stageFilter.value || !!releaseDateFilter.value || filter.value !== 'all')
const listViewport = ref<HTMLElement>()
const loading = ref(false)
const error = ref('')
const detail = ref<ProductionDetail>()
const detailId = ref('')
const drawer = ref<HTMLDialogElement>()
const heading = ref<HTMLElement>()
const drawerError = ref('')
const drawerLoading = ref(false)
const saving = ref(false)
const mode = ref<'detail' | 'progress' | 'links' | 'history'>('detail')
const releaseDateDraft = ref<string | null>(null)
const releaseDateBase = computed(() => releaseDateDraft.value || releaseDateFromToday(0, releaseCalendar.value))
const previousReleaseDate = computed(() => shiftReleaseDate(releaseDateBase.value, -1))
const nextReleaseDate = computed(() => shiftReleaseDate(releaseDateBase.value, 1))
const links = ref<ProductionLinks>({ title: '', voice_task_id: '', book_id: '', batch_id: '' })
type Option = { id: string, name: string }
const voiceOptions = ref<Option[]>([])
const bookOptions = ref<Option[]>([])
const batchOptions = ref<Option[]>([])
const linkOptionsLoading = ref(false)
const linkOptionsError = ref('')
const batchOptionsLoading = ref(false)
const batchOptionsError = ref('')
const batchOptionsRetry = ref(0)
const progressStage = ref<Stage>('excel')
const progressStatus = ref('running')
const progressStart = ref('')
const progressEnd = ref('')
const progressNote = ref('')
const youtube = ref('')
let detailRevision = 0
let linkOptionsRevision = 0
let timer: number | undefined

const counts = computed(() => {
  const count = { all: records.value.length, running: 0, waiting: 0, attention: 0, published: 0 }
  for (const record of records.value) count[record.status]++
  return count
})
const compareProductions = compareByReleaseDate<Production>(row => row.status === 'published')
const filtered = computed(() => {
  const term = query.value.trim().toLowerCase()
  return records.value.filter(row => (filter.value === 'all' || row.status === filter.value)
    && (!stageFilter.value || row.active_stage === stageFilter.value)
    && matchesReleaseDate(releaseDateFilter.value, row.release_date)
    && (!term || [row.id, row.title, row.voice_task_id, row.book_id, row.batch_id, row.youtube_url]
      .some(value => value?.toLowerCase().includes(term))))
    .sort(compareProductions)
})
const {
  page,
  pageSize,
  totalPages: pages,
  pagedItems: paged,
} = usePagination(filtered, { initialPageSize: 10, resetOn: [query, filter, stageFilter, releaseDateFilter] })
const {
  selectedIds,
  selectedCount,
  selectableAllCount,
  allPageSelected,
  somePageSelected,
  isSelected,
  toggleItem,
  togglePage,
  selectAll,
  clearSelection,
  removeIds,
} = useBatchSelection(filtered, paged, { getId: row => row.id })
const editable = computed(() => stages.filter(stage =>
  stage !== 'edit' && stage !== 'upload' && detail.value?.stages[stage].source === 'manual',
))
const drawerTitle = computed(() => ({
  detail: detail.value?.title || '视频详情', links: detailId.value ? '编辑关联' : '新建视频记录',
  progress: '调整进度', history: '变更记录',
})[mode.value])

watch(() => detail.value?.release_date, value => { releaseDateDraft.value = value ?? null })
watch(() => detail.value?.youtube_url, value => { youtube.value = value ?? '' })
watch([query, filter, stageFilter, releaseDateFilter, pageSize, page], () => { listViewport.value?.scrollTo(0, 0) }, { flush: 'post' })
watch(progressStage, fillProgress)
watch([() => links.value.book_id, mode, batchOptionsRetry], async ([id, view], _, onCleanup) => {
  let current = true
  onCleanup(() => { current = false })
  batchOptions.value = []
  batchOptionsError.value = ''
  batchOptionsLoading.value = !!id && view === 'links'
  if (!batchOptionsLoading.value || !id) return
  try {
    const batches = await listMediaBatches(id)
    if (current) batchOptions.value = batches.map(batch => ({
      id: batch.id,
      name: '批次 · ' + formatDateTime(new Date(batch.created_at * 1000).toISOString()) + ' · ' + label(batch.paused ? 'paused' : batch.status),
    }))
  } catch {
    if (current) batchOptionsError.value = '批量生成任务加载失败。'
  } finally {
    if (current) batchOptionsLoading.value = false
  }
})

function clearFilters() {
  query.value = ''
  stageFilter.value = ''
  releaseDateFilter.value = ''
  filter.value = 'all'
}

function label(value: string) { return labels[value] || value }
function tone(value: string) {
  return ({ published: 'completed', attention: 'failed', waiting: 'queued' } as Record<string, string>)[value] || value
}
function duration(start: string, end?: string | null) {
  return formatDuration(((end ? Date.parse(end) : Date.now()) - Date.parse(start)) / 1000, '')
}
function stageText(row: Production, stage: Stage) {
  const item = row.stages[stage]
  if (item.status === 'waiting' && stage !== row.active_stage) return '待开始'
  if (stage === 'upload' && row.published_at) return '已发布'
  if (item.detail === 'imported') return '已导入'
  if (stage === 'excel' && item.detail === 'storyboard_stage1_queued') return 'Stage 1 排队中'
  if (stage === 'excel' && item.detail === 'storyboard_stage1_running') return 'Stage 1 策划中'
  if (stage === 'excel' && item.detail === 'storyboard_stage1_validating') return 'Stage 1 校验中'
  if (stage === 'excel' && item.detail === 'storyboard_stage1_ready') return 'Stage 1 待确认'
  if (stage === 'excel' && item.detail === 'storyboard_queued') return 'AI 分镜排队中'
  if (stage === 'excel' && item.detail === 'storyboard_running') {
    const p = row.storyboard_progress
    return p && p.total ? `AI 分镜 ${p.completed}/${p.total} 批` : 'AI 分镜生成中'
  }
  if (stage === 'excel' && item.detail === 'storyboard_needs_review') return '待确认导入'
  if (stage === 'excel' && item.detail === 'storyboard_failed') return 'AI 分镜失败'
  if (stage === 'excel' && item.detail === 'storyboard_cancelled') return '已取消'
  if (stage === 'batch' && item.status !== 'paused' && item.detail && item.source === 'auto') return label(item.detail)
  if (item.status === 'running' && stage === 'voice') return '配音中'
  if (item.status === 'running' && stage === 'edit') return '剪辑中'
  if (item.status === 'running' && stage === 'upload') return '上传中'
  return label(item.status)
}
function rowHint(row: Production) {
  const stage = row.active_stage
  const item = row.stages[stage]
  if (row.youtube_url) return '已保存 YouTube 视频链接'
  if (item.error) return item.error
  if (item.status === 'waiting' && row.waiting_since) return nextActions[stage] + ' · 等待 ' + duration(row.waiting_since)
  if (item.status === 'running' && item.started_at) return '已运行 ' + duration(item.started_at)
  return item.status === 'queued' ? '已提交任务，等待执行' : nextActions[stage]
}
function stageHint(row: Production, stage: Stage) {
  const item = row.stages[stage]
  const parts = [
    item.started_at && formatDateTime(item.started_at) + ' 开始',
    item.finished_at && formatDateTime(item.finished_at) + (item.detail === 'imported' ? ' 导入' : item.status === 'completed' ? ' 完成' : ' 结束'),
    item.started_at && '用时 ' + duration(item.started_at, item.finished_at),
    item.source === 'manual' && item.detail && (item.detail === 'imported_history' ? '已关联历史分镜' : item.detail),
  ]
  return parts.filter(Boolean).join(' · ') || nextActions[stage]
}
const voiceLink = (row: Production) => ({ path: '/voice-generation', query: { task: row.voice_task_id } })
const bookLink = (row: Production, batch = false) => ({
  path: '/shot-books', query: { book: row.book_id, ...(batch ? { batch: row.batch_id } : {}) },
})
const storyboardTaskLink = (row: Production) => ({
  path: '/shot-books', query: { storyboard_task: row.storyboard_task_id },
})
const aiGenerateLink = (row: Production) => ({
  path: '/shot-books',
  query: { ai_generate: '1', ...(row.voice_task_id ? { voice_task_id: row.voice_task_id } : {}) },
})
const importExcelLink = { path: '/shot-books', query: { import: '1' } }

const deleting = ref(false)
async function removeRecord(row: Production) {
  if (deleting.value) return
  const confirmed = await confirmAction({
    title: '删除制作记录',
    description: `删除「${row.title}」的制作记录及进度历史？关联任务和本地文件将保留。`,
    confirmText: '删除',
    tone: 'danger',
  })
  if (!confirmed) return
  deleting.value = true
  try {
    await deleteProduction(row.id)
    records.value = records.value.filter(record => record.id !== row.id)
    removeIds([row.id])
    error.value = ''
  } catch (err) {
    error.value = (err as Error).message
  } finally {
    deleting.value = false
  }
}

async function removeSelectedRecords() {
  if (deleting.value || !selectedCount.value) return
  const ids = [...selectedIds.value]
  const confirmed = await confirmAction({
    title: '批量删除制作记录',
    description: `确定删除选中的 ${ids.length} 条制作记录及进度历史吗？`,
    detail: '关联的配音任务、分镜文档和本地文件将保留。',
    confirmText: '批量删除',
    tone: 'danger',
  })
  if (!confirmed) return
  deleting.value = true
  try {
    const result = await batchDeleteProductions(ids)
    const deletedSet = new Set(result.deleted)
    records.value = records.value.filter(record => !deletedSet.has(record.id))
    removeIds(result.deleted)
    if (detailId.value && deletedSet.has(detailId.value)) drawer.value?.close()
    error.value = ''
    if (result.failed.length) {
      showToast({
        title: `已删除 ${result.deleted.length} 条记录，${result.failed.length} 条失败`,
        description: result.failed[0].error,
        tone: result.deleted.length ? 'warning' : 'danger',
      })
    } else {
      showToast({ title: `已删除 ${result.deleted.length} 条制作记录`, tone: 'success' })
    }
  } catch (err) {
    error.value = (err as Error).message
  } finally {
    deleting.value = false
  }
}

async function refresh(poll = false) {
  releaseCalendar.value = new Date()
  if (loading.value || deleting.value) return
  loading.value = true
  try {
    const result = await readRecords(poll && !error.value, rows => {
      if (!initialized.value) records.value = rows
    })
    if (result) records.value = result
    initialized.value = true
    error.value = ''
  }
  catch (err) {
    error.value = err instanceof ApiError && err.status === 404
      ? '当前后端未提供制作管理接口。请确认前后端版本一致后重试。'
      : (err as Error).message
  }
  finally { loading.value = false }
}
async function refreshDetail(background = false) {
  if (!detailId.value || saving.value || drawerLoading.value) return
  const revision = ++detailRevision
  if (!background) drawerLoading.value = true
  try {
    const result = await getProduction(detailId.value)
    if (revision === detailRevision) {
      detail.value = result
      if (!background) drawerError.value = ''
    }
  } catch (err) {
    if (revision === detailRevision && !background) drawerError.value = (err as Error).message
  } finally {
    if (revision === detailRevision) drawerLoading.value = false
  }
}
function setMode(next: typeof mode.value) {
  mode.value = next
  drawerError.value = ''
  void nextTick(() => heading.value?.focus())
}
async function open(row: Production, focusYoutube = false) {
  detail.value = undefined
  detailId.value = row.id
  youtube.value = row.youtube_url || ''
  setMode('detail')
  drawer.value?.showModal()
  await refreshDetail()
  await nextTick()
  if (focusYoutube) drawer.value?.querySelector<HTMLInputElement>('#production-youtube-url')?.focus()
}
function openLinks(row?: Production) {
  links.value = {
    title: row?.title || '', voice_task_id: row?.voice_task_id || '',
    book_id: row?.book_id || '', batch_id: row?.batch_id || '',
  }
  setMode('links')
  if (!drawer.value?.open) drawer.value?.showModal()
  batchOptionsRetry.value++
  void loadLinkOptions()
}
async function loadLinkOptions() {
  const revision = ++linkOptionsRevision
  linkOptionsLoading.value = true
  linkOptionsError.value = ''
  const [voices, books] = await Promise.allSettled([listShotBookVoiceTasks(), listBooks()])
  if (revision !== linkOptionsRevision) return
  voiceOptions.value = voices.status === 'fulfilled'
    ? voices.value.map(item => ({ id: item.id, name: item.title || '未命名配音任务' }))
    : []
  bookOptions.value = books.status === 'fulfilled'
    ? books.value.map(item => ({ id: item.id, name: item.project_title || item.workbook_name || '未命名分镜文档' }))
    : []
  const failed = [voices.status === 'rejected' && '配音任务', books.status === 'rejected' && '分镜文档'].filter(Boolean)
  if (failed.length) linkOptionsError.value = failed.join('和') + '加载失败。'
  linkOptionsLoading.value = false
}
function afterClose() {
  detailRevision++
  linkOptionsRevision++
  detailId.value = ''
  detail.value = undefined
  drawerLoading.value = false
  mode.value = 'detail'
}
function localTime(value?: string | null) {
  if (!value) return ''
  const date = new Date(value)
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16)
}
function fillProgress() {
  const item = detail.value?.stages[progressStage.value]
  progressStatus.value = item?.status === 'completed' ? 'completed' : 'running'
  progressStart.value = localTime(item?.started_at)
  progressEnd.value = localTime(item?.finished_at)
  progressNote.value = item?.detail === 'imported_history' ? '' : (item?.detail || '')
}
function openProgress() {
  const active = detail.value?.active_stage
  progressStage.value = (active && editable.value.includes(active) ? active : editable.value[0]) || 'excel'
  fillProgress()
  setMode('progress')
}
async function save(action: () => Promise<ProductionDetail>) {
  if (saving.value) return
  ++detailRevision
  saving.value = true
  drawerError.value = ''
  try {
    const result = await action()
    detail.value = result
    detailId.value = result.id
    if (mode.value !== 'detail') setMode('detail')
    if (records.value.some(row => row.id === result.id)) {
      records.value = records.value.map(row => row.id === result.id ? result : row)
    } else records.value = [result, ...records.value]
    void refresh()
  } catch (err) { drawerError.value = (err as Error).message }
  finally { saving.value = false; drawerLoading.value = false }
}
function saveLinks() {
  const input = links.value
  void save(() => saveProductionLinks({
    title: input.title.trim(), voice_task_id: input.voice_task_id?.trim() || null,
    book_id: input.book_id?.trim() || null, batch_id: input.batch_id?.trim() || null,
  }, detailId.value || undefined))
}
async function saveReleaseDate(value: string | null) {
  if (!detail.value || saving.value) return
  if (value !== detail.value.release_date) await save(() => saveProductionReleaseDate(detailId.value, value))
  releaseDateDraft.value = detail.value.release_date
}
function saveProgress() {
  void save(() => saveProductionProgress(detailId.value, {
    stage: progressStage.value, status: progressStatus.value,
    started_at: progressStatus.value !== 'waiting' && progressStart.value ? new Date(progressStart.value).toISOString() : undefined,
    finished_at: progressStatus.value === 'completed' && progressEnd.value ? new Date(progressEnd.value).toISOString() : undefined,
    note: progressNote.value,
  }))
}
async function completeExport() {
  await save(() => saveProductionProgress(detailId.value, {
    stage: 'edit', status: 'completed', note: detail.value?.stages.edit.detail || '',
  }))
  drawer.value?.querySelector<HTMLInputElement>('#production-youtube-url')?.focus()
}
function saveYoutubeLink() {
  void save(() => publishProduction(detailId.value, youtube.value))
}
async function deleteYoutubeLink() {
  await save(() => undoProductionPublication(detailId.value))
  drawer.value?.querySelector<HTMLButtonElement>('#production-complete-export')?.focus()
}
onMounted(() => {
  void refresh()
  timer = window.setInterval(() => {
    if (document.hidden) return
    void refresh(true)
    if (mode.value === 'detail') void refreshDetail(true)
  }, 5000)
})
onUnmounted(() => { window.clearInterval(timer); detailRevision++ })
</script>


<template>
  <section class="taf-list-view">
    <header class="taf-view-heading taf-compact-heading taf-list-heading">
      <h1>制作管理</h1>
      <ListStatusTabs :pending="!initialized && !records.length" v-model="filter" :labels="filters" :counts="counts" label="制作状态" panel-id="production-results" />
      <div class="taf-toolbar taf-list-toolbar">
        <SearchField v-model="query" label="搜索视频制作记录" placeholder="搜索视频名称、任务 ID 或 YouTube 链接" />
        <select v-model="stageFilter" aria-label="当前环节">
          <option value="">全部环节</option>
          <option v-for="stage in stages" :key="stage" :value="stage">{{ stageNames[stage] }}</option>
        </select>
        <ReleaseDateFilter v-model="releaseDateFilter" :records="records" />
        <button v-if="hasFilters" type="button" class="taf-list-action" aria-label="清除筛选" title="清除筛选" @click="clearFilters">
          <X :size="15" aria-hidden="true" /><span>清除筛选</span>
        </button>
        <button type="button" class="taf-list-action" aria-label="刷新" title="刷新" :disabled="loading" @click="refresh()">
          <RefreshCw :size="15" aria-hidden="true" /><span>刷新</span>
        </button>
        <button type="button" class="taf-list-action primary" aria-label="新建视频记录" title="新建视频记录" aria-haspopup="dialog" @click="openLinks()">
          <Plus :size="16" aria-hidden="true" /><span>新建视频记录</span>
        </button>
      </div>
    </header>
    <div id="production-results" ref="listViewport" class="taf-list-scroll" role="tabpanel" :aria-labelledby="tabId(filter)" tabindex="0">
      <div v-if="error" class="prod-message prod-error" role="alert">{{ error }} <button class="prod-button" @click="refresh()">重试</button></div>
      <ListSkeleton v-else-if="loading && !records.length" label="正在加载视频制作记录…" />
      <ListEmpty v-else-if="!records.length" :icon="EmptyIcon" title="还没有制作记录"
        action="添加历史视频" @action="openLinks()">
        提交配音时开启「同步到制作管理」，即可在这里跟踪制作进度和发布日期。
      </ListEmpty>
      <div v-else-if="!filtered.length" class="prod-message" role="status">
        没有符合筛选条件的视频。<button class="prod-button" @click="clearFilters">清除全部筛选</button>
      </div>
      <div v-if="!initialized && records.length && loading" class="taf-sync-banner" role="status">正在核对上次保存的制作记录…</div>
      <div v-if="filtered.length" class="prod-table" :inert="!initialized">
        <table aria-label="视频制作记录">
          <thead><tr><th scope="col" class="prod-select-col"><input type="checkbox" aria-label="全选本页制作记录" :checked="allPageSelected" :indeterminate="somePageSelected" :disabled="deleting || !paged.length" @change="togglePage(($event.target as HTMLInputElement).checked)" /></th><th scope="col">视频</th><th scope="col" aria-sort="descending">发布日期 ↓</th><th scope="col">配音时长</th><th scope="col">当前环节</th><th scope="col">状态 / 下一步</th><th scope="col">快捷入口</th><th scope="col">最近更新</th><th scope="col">操作</th></tr></thead>
          <tbody>
            <tr v-for="row in paged" :key="row.id" :class="{ 'is-selected': isSelected(row.id) }">
              <td class="prod-select-col">
                <input type="checkbox" :aria-label="`选择制作记录 ${row.title}`" :checked="isSelected(row.id)" :disabled="deleting"
                  @change="toggleItem(row.id, ($event.target as HTMLInputElement).checked)" />
              </td>
              <th scope="row">
                <button class="prod-title" :title="row.title" @click="open(row)">{{ row.title }}</button>
                <small>建于 {{ formatDateTime(row.created_at) }}</small>
              </th>
              <td class="prod-release-cell">
                <span v-if="row.release_date" class="taf-release-tag"
                  :data-tone="productionReleaseTone(row.release_date, releaseCalendar)">{{ row.release_date }}</span>
                <span v-else>—</span>
              </td>
              <td class="prod-duration-cell">{{ formatDuration(row.voice_duration, '—') }}</td>
              <td class="prod-stage-cell"><strong>{{ stageNames[row.active_stage] }}</strong>
                <div class="prod-steps" aria-hidden="true">
                  <i v-for="stage in stages" :key="stage" :title="stageNames[stage]" :data-status="row.stages[stage].status" />
                </div>
              </td>
              <td class="prod-status-cell"><span class="taf-status" :data-status="tone(row.status === 'attention' ? row.stages[row.active_stage].status : row.status)">{{ row.status === 'attention' ? '需处理' : stageText(row, row.active_stage) }}</span>
                <small>{{ rowHint(row) }}</small></td>
              <td><div class="prod-jumps">
                <button v-if="row.active_stage === 'upload' && !row.youtube_url" class="prod-link" @click="open(row, true)">{{ row.published_at ? '补充链接' : '标记已上传' }}</button>
                <RouterLink v-if="row.batch_available" :to="bookLink(row, true)">查看批次 <ArrowUpRight :size="13" /></RouterLink>
                <RouterLink v-else-if="row.book_available" :to="bookLink(row)">查看分镜 <ArrowUpRight :size="13" /></RouterLink>
                <RouterLink v-if="row.voice_available && !row.youtube_url" :to="voiceLink(row)">查看配音 <ArrowUpRight :size="13" /></RouterLink>
                <a v-if="row.youtube_url" :href="row.youtube_url" target="_blank" rel="noopener noreferrer">打开视频 <ArrowUpRight :size="13" /></a>
              </div></td>
              <td class="prod-date">{{ formatDateTime(row.updated_at) }}</td>
              <td><div class="row-actions">
                <button class="prod-button compact" @click="open(row)">详情</button>
                <button class="prod-button compact delete-record" :disabled="deleting || loading" @click="removeRecord(row)">删除</button>
              </div></td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <ListPagination v-if="filtered.length" v-model:page="page" v-model:page-size="pageSize" :pages="pages" :total="filtered.length" />
    <BatchActionBar
      :selected-count="selectedCount"
      :total-selectable-count="selectableAllCount"
      :deleting="deleting"
      @select-all="selectAll"
      @clear="clearSelection"
      @delete="removeSelectedRecords"
    />

    <dialog ref="drawer" class="taf-drawer prod-drawer" aria-labelledby="production-drawer-title"
      @close="afterClose" @cancel="saving && $event.preventDefault()"
      @click="isDrawerBackdropClick($event) && !saving && drawer?.close()">
      <header class="taf-drawer-header">
        <div><small v-if="detail">{{ mode === 'detail' ? '视频详情' : detail.title }}</small>
          <h2 id="production-drawer-title" ref="heading" tabindex="-1">{{ drawerTitle }}</h2>
          <p v-if="mode === 'detail' && detail" class="prod-drawer-meta">
            <span class="taf-status" :data-status="tone(detail.status)">{{ label(detail.status) }}</span>
            <small>建于 {{ formatDateTime(detail.created_at) }}</small>
          </p>
          <form v-if="mode === 'detail' && detail" class="prod-release-editor" @submit.prevent="saveReleaseDate(releaseDateDraft)">
            <label for="production-release-date">发布日期</label>
            <div class="prod-release-controls">
              <button class="prod-button compact" type="button" aria-label="上一天" title="上一天"
                :disabled="saving || !previousReleaseDate" @click="previousReleaseDate && saveReleaseDate(previousReleaseDate)">
                <ChevronLeft :size="16" aria-hidden="true" />
              </button>
              <ReleaseDateInput id="production-release-date" v-model="releaseDateDraft" :disabled="saving" />
              <button class="prod-button compact" type="button" aria-label="下一天" title="下一天"
                :disabled="saving || !nextReleaseDate" @click="nextReleaseDate && saveReleaseDate(nextReleaseDate)">
                <ChevronRight :size="16" aria-hidden="true" />
              </button>
              <button v-if="releaseDateDraft !== detail.release_date" class="prod-button compact" type="submit" :disabled="saving">保存日期</button>
              <button v-else-if="detail.release_date" class="prod-link" type="button" :disabled="saving" @click="saveReleaseDate(null)">清除日期</button>
            </div>
          </form>
        </div>
        <button class="prod-button compact" aria-label="关闭" :disabled="saving" @click="drawer?.close()"><X :size="17" /></button>
      </header>
      <div class="taf-drawer-body prod-body">
        <p v-if="drawerError" class="prod-error" role="alert">{{ drawerError }}
          <button v-if="!detail && detailId" class="prod-button compact" @click="refreshDetail()">重试</button></p>
        <p v-if="drawerLoading && !detail" role="status">正在读取制作记录…</p>
        <template v-if="detail && mode === 'detail'">
          <div class="prod-subhead"><h3>制作生命周期</h3><button class="prod-link" @click="setMode('history')">变更记录</button></div>
          <ol class="prod-timeline">
            <li v-for="stage in stages" :key="stage">
              <span class="prod-node" :data-status="detail.stages[stage].status">
                <Check v-if="detail.stages[stage].status === 'completed'" :size="14" /><span v-else>•</span>
              </span>
              <article :class="{ current: detail.active_stage === stage && !detail.published_at }">
                <header><strong>{{ stageNames[stage] }}</strong><span class="taf-status" :data-status="tone(detail.stages[stage].status)">{{ stageText(detail, stage) }}</span></header>
                <p v-if="detail.stages[stage].error" class="stage-error">{{ detail.stages[stage].error }}</p>
                <p v-if="stage !== 'upload' || detail.active_stage !== 'upload' || detail.youtube_url">{{ stageHint(detail, stage) }}</p>
                <template v-if="stage === 'excel' && !detail.book_available && detail.storyboard_progress?.total && detail.stages.excel.status === 'running'">
                  <small>AI 分镜进度 · {{ detail.storyboard_progress.completed }} / {{ detail.storyboard_progress.total }} 批</small>
                  <progress :value="detail.storyboard_progress.completed" :max="detail.storyboard_progress.total" aria-label="AI 分镜生成进度" />
                </template>
                <template v-if="stage === 'batch' && detail.batch_progress?.total">
                  <small>图片 {{ detail.batch_progress.images }} / {{ detail.batch_progress.total }} · 视频 {{ detail.batch_progress.videos }} / {{ detail.batch_progress.total }}</small>
                  <progress :value="detail.stages.batch.detail === 'images' ? detail.batch_progress.images : detail.batch_progress.videos" :max="detail.batch_progress.total" aria-label="当前批次镜头进度" />
                </template>
                <div class="prod-jumps">
                  <RouterLink v-if="stage === 'voice' && detail.voice_available" :to="voiceLink(detail)">打开配音任务 <ArrowUpRight :size="13" /></RouterLink>
                  <RouterLink v-if="stage === 'excel' && detail.book_available" :to="bookLink(detail)">打开分镜文档 <ArrowUpRight :size="13" /></RouterLink>
                  <RouterLink v-else-if="stage === 'excel' && detail.storyboard_task_id" :to="storyboardTaskLink(detail)">查看 AI 分镜任务 <ArrowUpRight :size="13" /></RouterLink>
                  <template v-else-if="stage === 'excel' && !detail.published_at">
                    <RouterLink :to="aiGenerateLink(detail)">AI 生成分镜 <ArrowUpRight :size="13" /></RouterLink>
                    <RouterLink :to="importExcelLink">导入 Excel <ArrowUpRight :size="13" /></RouterLink>
                  </template>
                  <RouterLink v-if="stage === 'batch' && detail.batch_available" :to="bookLink(detail, true)">打开批次 <ArrowUpRight :size="13" /></RouterLink>
                  <a v-if="stage === 'upload' && detail.youtube_url" :href="detail.youtube_url" target="_blank" rel="noopener noreferrer">打开视频 <ArrowUpRight :size="13" /></a>
                  <small>{{ detail.stages[stage].source === 'auto' ? '自动同步' : '手动' }}</small>
                </div>
                <button v-if="stage === 'edit' && detail.active_stage === 'edit'" id="production-complete-export" class="prod-button primary prod-stage-action"
                  type="button" :disabled="saving" @click="completeExport">标记剪映导出完成</button>
                <form v-if="stage === 'upload' && detail.active_stage === 'upload'" class="prod-form prod-stage-action" @submit.prevent="saveYoutubeLink">
                  <label>YouTube 视频链接（选填）
                    <input id="production-youtube-url" v-model.trim="youtube" type="url" maxlength="2048"
                      :disabled="saving" placeholder="https://www.youtube.com/watch?v=…" />
                  </label>
                  <div class="prod-jumps">
                    <button class="prod-button primary" type="submit" :disabled="saving || (!!detail.published_at && (!youtube || youtube === detail.youtube_url))">{{ detail.published_at ? '保存链接' : '标记已上传' }}</button>
                    <button v-if="detail.published_at" class="prod-button" type="button" :disabled="saving"
                      @click="deleteYoutubeLink">撤销上传标记</button>
                  </div>
                </form>
              </article>
            </li>
          </ol>
        </template>
        <form v-if="mode === 'links'" id="production-links" class="prod-form" @submit.prevent="saveLinks">
          <label>视频名称<input v-model="links.title" required maxlength="200" /></label>
          <label>配音任务（选填）
            <select v-model="links.voice_task_id" :disabled="saving || linkOptionsLoading">
              <option value="">{{ linkOptionsLoading ? '正在加载配音任务…' : '不关联配音任务' }}</option>
              <option v-if="links.voice_task_id && !voiceOptions.some(item => item.id === links.voice_task_id)" :value="links.voice_task_id">
                {{ linkOptionsLoading ? '正在加载已关联的配音任务…' : '已关联的配音任务不可用' }}
              </option>
              <option v-for="item in voiceOptions" :key="item.id" :value="item.id">{{ item.name }}</option>
            </select>
          </label>
          <label>分镜文档（选填）
            <select v-model="links.book_id" :disabled="saving || linkOptionsLoading" @change="links.batch_id = ''">
              <option value="">{{ linkOptionsLoading ? '正在加载分镜文档…' : '不关联分镜文档' }}</option>
              <option v-if="links.book_id && !bookOptions.some(item => item.id === links.book_id)" :value="links.book_id">
                {{ linkOptionsLoading ? '正在加载已关联的分镜文档…' : '已关联的分镜文档不可用' }}
              </option>
              <option v-for="item in bookOptions" :key="item.id" :value="item.id">{{ item.name }}</option>
            </select>
          </label>
          <p v-if="linkOptionsError" class="prod-error" role="alert">{{ linkOptionsError }}
            <button type="button" class="prod-button compact" :disabled="saving" @click="loadLinkOptions">重试</button>
          </p>
          <label>批量生成任务（选填）
            <select v-model="links.batch_id" :disabled="saving || !links.book_id || batchOptionsLoading">
              <option value="">{{ !links.book_id ? '请先选择分镜文档' : batchOptionsLoading ? '正在加载批次…' : '不关联批次' }}</option>
              <option v-if="links.batch_id && !batchOptions.some(item => item.id === links.batch_id)" :value="links.batch_id">
                {{ batchOptionsLoading ? '正在加载已关联的批次…' : '已关联的批次不可用' }}
              </option>
              <option v-for="item in batchOptions" :key="item.id" :value="item.id">{{ item.name }}</option>
            </select>
          </label>
          <p v-if="batchOptionsError" class="prod-error" role="alert">{{ batchOptionsError }}
            <button type="button" class="prod-button compact" :disabled="saving" @click="batchOptionsRetry++">重试</button>
          </p>
        </form>
        <form v-if="mode === 'progress' && detail" id="production-progress" class="prod-form" @submit.prevent="saveProgress">
          <p class="prod-notice">{{ stageNames[progressStage] }} · {{ stageText(detail, progressStage) }}</p>
          <label>处理环节<select v-model="progressStage"><option v-for="stage in editable" :key="stage" :value="stage">{{ stageNames[stage] }}</option></select></label>
          <label>更新状态<select v-model="progressStatus"><option value="waiting">待接手</option><option value="running">进行中</option><option value="completed">已完成</option></select></label>
          <label v-if="progressStatus !== 'waiting'">实际开始时间<input v-model="progressStart" type="datetime-local" /></label>
          <label v-if="progressStatus === 'completed'">实际完成时间<input v-model="progressEnd" type="datetime-local" /></label>
          <label>备注（选填）<textarea v-model="progressNote" rows="3" maxlength="1000" /></label>
          <small>此次调整会保存在变更记录中。时间可留空，也可事后补录。</small>
        </form>
        <ol v-if="mode === 'history' && detail" class="prod-history">
          <li v-for="event in detail.events" :key="event.id">
            <strong>{{ event.stage ? stageNames[event.stage] + ' · ' : '' }}{{ label(event.action) }}</strong>
            <small>{{ formatDateTime(event.created_at) }} · {{ event.source === 'auto' ? '自动' : '手动' }}</small>
            <p v-if="event.note">{{ event.note }}</p>
          </li>
        </ol>
      </div>
      <footer class="prod-footer">
        <template v-if="mode === 'detail' && detail">
          <button class="prod-button" :disabled="saving" @click="openLinks(detail)"><Link2 :size="15" /> 编辑关联</button>
          <button v-if="!detail.published_at && editable.length && !['edit', 'upload'].includes(detail.active_stage)"
            class="prod-button" :disabled="saving" @click="openProgress">调整进度</button>
        </template>
        <template v-else>
          <button class="prod-button" :disabled="saving" @click="detail ? setMode('detail') : drawer?.close()">{{ detail ? '返回详情' : '取消' }}</button>
          <button v-if="mode === 'links'" class="prod-button primary" type="submit" form="production-links" :disabled="saving">保存记录</button>
          <button v-if="mode === 'progress'" class="prod-button primary" type="submit" form="production-progress" :disabled="saving">保存进度</button>
        </template>
      </footer>
    </dialog>
  </section>
</template>


<style scoped>
.prod-button { display:inline-flex; align-items:center; justify-content:center; gap:6px; min-height:38px; padding:6px 12px; border:1px solid var(--line-strong); border-radius:8px; background:var(--surface); color:var(--ink); font-size:13px; font-weight:600; white-space:nowrap; transition:border-color .14s ease, background-color .14s ease, color .14s ease; }
.prod-button:hover:enabled { border-color:#9bb6e4; background:#f5f8ff; color:var(--primary); }
.prod-button.primary { background:var(--primary); border-color:var(--primary); color:#fff; }
.prod-button.primary:hover:enabled { background:var(--primary-hover); border-color:var(--primary-hover); color:#fff; }
.prod-button.compact { min-height:32px; padding:4px 10px; }
.row-actions { display:flex; flex-wrap:nowrap; justify-content:flex-end; gap:6px; }
.delete-record { color:#b42335; }
.delete-record:hover:enabled { border-color:#e8aab5; background:#fff1f2; color:#93162e; }
.prod-form :is(input,select,textarea) { min-height:40px; border:1px solid var(--line-strong); border-radius:8px; color:var(--ink); background-color:var(--surface); font-size:13px; }
.prod-table,.prod-message { border:1px solid var(--line); border-radius:var(--radius-lg); background:var(--surface); box-shadow:var(--shadow-card); }
.prod-table { min-width:780px; overflow:hidden; }
.prod-message { padding:24px 20px; display:flex; align-items:center; justify-content:center; flex-wrap:wrap; gap:12px; color:var(--ink-soft); font-size:14px; }
table { border-spacing:0; width:100%; font-size:13px; text-align:left; }
thead th { position:sticky; top:0; z-index:1; background:var(--surface-soft); color:var(--ink-soft); font-size:12.5px; font-weight:650; white-space:nowrap; user-select:none; }
thead th:first-child { border-start-start-radius:var(--radius-lg); }
thead th:last-child { border-start-end-radius:var(--radius-lg); }
tbody tr { transition:background-color .12s ease; }
tbody tr > * { border-top:1px solid var(--line); vertical-align:middle; }
tbody tr:hover { background:#f6f9ff; }
tbody tr.is-selected { background:#eaf1ff; }
tbody tr.is-selected:hover { background:#e2ecff; }
th,td { padding:12px 14px; }
.prod-select-col { width:38px; padding-right:4px; }
.prod-select-col input { width:16px; height:16px; margin:0; vertical-align:middle; accent-color:var(--primary); cursor:pointer; }
td:last-child,th:last-child { text-align:right; }
tbody th { min-width:160px; width:23%; }
.prod-release-cell { color:var(--ink-soft); white-space:nowrap; }
.prod-duration-cell { color:var(--ink-soft); white-space:nowrap; font-variant-numeric:tabular-nums; }
.prod-stage-cell { min-width:110px; }
.prod-status-cell { width:26%; }
small { display:block; margin-top:4px; color:var(--ink-soft); font-size:12px; font-weight:400; overflow-wrap:anywhere; }
.prod-title,.prod-link { padding:0; min-height:0; background:none; text-align:left; color:var(--ink); font-weight:650; }
.prod-title:hover,.prod-link:hover,.prod-jumps a:hover { text-decoration:underline; }
.prod-link,.prod-jumps a { display:inline-flex; align-items:center; gap:4px; color:#1558bb; white-space:nowrap; font-size:12px; font-weight:600; }
.prod-jumps { display:flex; align-items:center; flex-wrap:wrap; gap:4px 10px; }
.prod-jumps small { margin:0; }
.prod-steps { display:flex; gap:4px; margin-top:7px; }
.prod-steps i { width:16px; height:4px; border-radius:999px; background:#e4eaf3; transition:background-color .2s ease; }
.prod-steps i[data-status="completed"] { background:#10a372; }
.prod-steps i:is([data-status="running"],[data-status="queued"]) { background:#3b82f6; }
.prod-steps i:is([data-status="failed"],[data-status="cancelled"]) { background:#e04f5f; }
.prod-steps i[data-status="paused"] { background:#e29a24; }
.prod-date { color:var(--ink-soft); }
.prod-drawer { --drawer-width:510px; }
.prod-drawer[open] { display:flex; flex-direction:column; }
.prod-drawer-meta { display:flex; align-items:center; gap:9px; margin:6px 0 0; }
.prod-release-editor { display:grid; gap:4px; margin-top:10px; font-size:13px; }
.prod-release-controls { display:flex; flex-wrap:wrap; align-items:center; gap:5px; }
.prod-release-controls input { width:134px; max-width:100%; min-height:32px; padding:4px 6px; border:1px solid var(--line-strong); border-radius:8px; color:var(--ink); background:var(--surface); font-size:13px; }
.prod-body { padding:14px 22px; }
.prod-subhead,.prod-timeline article header { display:flex; align-items:center; justify-content:space-between; gap:8px; }
.prod-subhead h3 { margin:0; font-size:15px; }
.prod-timeline { list-style:none; margin:10px 0 0; padding:0; }
.prod-timeline li { position:relative; padding:0 0 8px 34px; }
.prod-timeline li:not(:last-child)::before { content:""; position:absolute; width:1px; left:11px; top:16px; bottom:-16px; background:var(--line-strong); }
.prod-node { position:absolute; left:0; top:12px; width:23px; height:23px; display:grid; place-items:center; border-radius:50%; background:#f1f5fa; border:1px solid var(--line); color:#68758a; }
.prod-node[data-status="completed"] { color:#14825e; background:#e5f6ed; }
.prod-node[data-status="running"] { color:var(--primary); background:var(--primary-soft); }
.prod-timeline article { border:1px solid var(--line); border-radius:9px; padding:9px 12px; font-size:14px; }
.prod-timeline article.current { background:#f7faff; border-color:#b8d0ff; }
.prod-timeline article p { margin:4px 0; color:var(--ink-soft); font-size:12px; overflow-wrap:anywhere; }
.prod-timeline article .stage-error { color:#a61f38; }
.prod-timeline progress { width:100%; height:7px; margin:6px 0; accent-color:var(--primary); }
.prod-stage-action { margin-top:10px; }
.prod-footer { display:flex; justify-content:flex-end; flex-wrap:wrap; gap:8px; padding:12px 22px; border-top:1px solid var(--line); }
.prod-form { display:grid; gap:14px; }
.prod-form label { display:grid; gap:5px; font-size:13px; font-weight:650; }
.prod-form :is(input,textarea) { padding:8px 11px; font-weight:400; }
.prod-form label select { min-width:0; padding-inline-start:11px; }
.prod-form textarea { resize:vertical; }
.prod-notice,.prod-error { margin:0; padding:9px 11px; border:1px solid; border-radius:8px; font-size:13px; }
.prod-notice { color:#164eae; background:#f7faff; border-color:#b8d0ff; }
.prod-error { color:#a61f38; background:#ffedf0; border-color:#f1c9d0; }
.prod-error + * { margin-top:12px; }
.prod-history { display:grid; gap:8px; padding:0; margin:0; list-style:none; font-size:13px; }
.prod-history li { border:1px solid var(--line); border-radius:8px; padding:8px 11px; }
.prod-history p { margin:3px 0 0; overflow-wrap:anywhere; }
@media (max-width:760px) {
  .prod-body { padding-inline:14px; }
}
</style>

