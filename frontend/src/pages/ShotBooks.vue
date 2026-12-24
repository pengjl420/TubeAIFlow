<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ArrowDownToLine, ChevronLeft, ChevronRight, Clapperboard, Images, ListChecks, ListOrdered, MoreHorizontal, Plus, Sparkles, Upload, Workflow, X } from 'lucide-vue-next'
import { listReader } from '../api/listCache'
import BatchActionBar from '../components/common/BatchActionBar.vue'
import ListSkeleton from '../components/common/ListSkeleton.vue'
import ListPagination from '../components/common/ListPagination.vue'
import ListStatusTabs from '../components/common/ListStatusTabs.vue'
import ReleaseDateFilter from '../components/common/ReleaseDateFilter.vue'
import SearchField from '../components/common/SearchField.vue'
import { useBatchSelection } from '../composables/useBatchSelection'
import { compareByReleaseDate, matchesReleaseDate } from '../utils/releaseDate'
import { isDrawerBackdropClick } from '../utils/dialog'
import { formatDuration } from '../utils/time'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router'
import ShotBookLibrary from '../components/common/ShotBookLibrary.vue'
import ShotBookImportDrawer from '../components/common/ShotBookImportDrawer.vue'
import Stage1ImportDrawer from '../components/common/Stage1ImportDrawer.vue'
import ShotBatchCreateDrawer, { type BatchCreatePayload } from '../components/common/ShotBatchCreateDrawer.vue'
import ShotBatchQueueDialog from '../components/common/ShotBatchQueueDialog.vue'
import ShotCloudTest from '../components/common/ShotCloudTest.vue'
import { canPauseBatch, downloadLabel, mergeDescription, useShotMediaBatches } from '../workflows/useShotMediaBatches'
import { ApiError } from '../api/client'
import { confirmAction, showToast } from '../services/feedback'
import {
  batchDeleteBooks, createMediaBatch, deleteBook, deleteShot, getBook, getBookProduction, getShot, listBookAssets, listBooks,
  mediaBatchVideoUrl, pendingExportCleanup, retryExportCleanup, referenceImageUrl, renameBook, saveBookResolution, saveBookReleaseDate,
  saveShot, selectGeneratedReference, setReferenceRequirement, uploadReference, type AssetWithDependencies, type BookAsset,
  type BookDetails, type ProductionAssociation, type Reference, type ShotBook,
  type ShotDetails, type ShotFields,
} from '../api/shotBooks'
import { listStoryboardTasks, type StoryboardTask } from '../api/storyboardTasks'
import { isStoryboardTaskActive } from '../utils/storyboardTaskHistory'

const sources = { generate_image: '生成图片', source_asset: '外部素材', reuse_shot: '复用镜头' }
const fields: { key: keyof ShotFields; label: string; rows: number; empty?: string }[] = [
  { key: 'image_prompt', label: '图片生成提示词', rows: 4, empty: '此镜头未填写图片生成提示词' },
  { key: 'motion_prompt', label: '视频生成提示词', rows: 4, empty: '此镜头未填写视频生成提示词' },
  { key: 'negative_prompt', label: '图片负向提示词', rows: 2, empty: '此镜头未填写图片负向提示词' },
  { key: 'visual_description', label: '画面描述', rows: 3 },
  { key: 'review_note', label: '审核备注', rows: 3 },
]
const promptFields = fields.filter(field => field.key !== 'review_note')
const route = useRoute()
const router = useRouter()
const readBooks = listReader('books', listBooks)
const initialized = ref(false)
const books = ref<ShotBook[]>([])
const bookStatusLabels = {
  all: '全部', running: '生成中', queued: '排队中', paused: '已暂停',
  failed: '失败', completed: '已完成', stopped: '已停止', noBatch: '暂无批次',
}
type BookStatusFilter = keyof typeof bookStatusLabels
type BookStatus = Exclude<BookStatusFilter, 'all'>
const batchStatusFilters: Partial<Record<string, BookStatus>> = {
  images: 'running', videos: 'running', merge_pending: 'running', merging: 'running',
  queued: 'queued', failed: 'failed', merge_failed: 'failed', succeeded: 'completed',
  batch_skipped: 'stopped', cancelled: 'stopped',
}
const bookStatusFilter = ref<BookStatusFilter>('all')
const bookStatuses = computed(() => books.value.map(item => {
  const statuses = new Set<BookStatus>()
  const batch = item.batch_status
  if (batch && (batch.status !== 'queued' || !item.queued_batches?.length)) {
    const status = batch.paused ? 'paused' : batchStatusFilters[batch.status]
    if (status) statuses.add(status)
  }
  for (const queued of item.queued_batches ?? []) {
    statuses.add(queued.paused ? 'paused' : 'queued')
  }
  if (!batch && !statuses.size) statuses.add('noBatch')
  return { item, statuses }
}))
const bookStatusCounts = computed(() => {
  const counts = {
    all: books.value.length, running: 0, queued: 0, paused: 0,
    failed: 0, completed: 0, stopped: 0, noBatch: 0,
  }
  for (const { statuses } of bookStatuses.value) {
    for (const status of statuses) counts[status]++
  }
  return counts
})
const listRefreshFailed = ref(false)
const book = ref<BookDetails>()
const bookQuery = ref('')
const releaseDateFilter = ref('')
const releaseCalendar = ref(new Date())
const bookSearchTerm = computed(() => bookQuery.value.trim().toLowerCase())
const compareBooks = compareByReleaseDate<ShotBook>(item =>
  !item.batch_status?.paused && item.batch_status?.status === 'succeeded')
const matchingBooks = computed(() => {
  const term = bookSearchTerm.value
  const status = bookStatusFilter.value
  return bookStatuses.value.filter(({ item, statuses }) => (status === 'all' || statuses.has(status))
    && matchesReleaseDate(releaseDateFilter.value, item.release_date)
    && (!term || [item.project_title, item.workbook_name, item.source_name]
      .some(value => value.toLowerCase().includes(term))))
    .map(({ item }) => item)
    .sort(compareBooks)
})
const bookPage = ref(1)
const bookPageSize = ref(10)
const libraryViewport = ref<HTMLElement>()
const bookPages = computed(() => Math.max(1, Math.ceil(matchingBooks.value.length / bookPageSize.value)))
const pagedBooks = computed(() => {
  const start = (bookPage.value - 1) * bookPageSize.value
  return matchingBooks.value.slice(start, start + bookPageSize.value)
})
const {
  selectedIds: selectedBookIds,
  selectedCount: selectedBookCount,
  selectableAllCount: selectableBookAllCount,
  allPageSelected: allBookPageSelected,
  somePageSelected: someBookPageSelected,
  toggleItem: toggleBookSelection,
  togglePage: toggleBookPage,
  selectAll: selectAllBooks,
  clearSelection: clearBookSelection,
  removeIds: removeSelectedBookIds,
} = useBatchSelection(matchingBooks, pagedBooks, { getId: item => item.id })
const selectedBookSet = computed(() => new Set(selectedBookIds.value))
watch([bookSearchTerm, bookStatusFilter, releaseDateFilter, bookPageSize], () => { bookPage.value = 1 })
watch(bookPages, count => { bookPage.value = Math.min(bookPage.value, count) })
watch([bookSearchTerm, bookStatusFilter, releaseDateFilter, bookPageSize, bookPage], () => { libraryViewport.value?.scrollTo(0, 0) }, { flush: 'post' })

function clearBookFilters() {
  bookQuery.value = ''
  bookStatusFilter.value = 'all'
  releaseDateFilter.value = ''
}

const resolutions = ['640x360', '854x480', '1280x720', '1920x1080', '2560x1440', '3840x2160']
const resolutionLabels: Record<string, string> = { '1280x720': '（默认）', '2560x1440': '（2K）', '3840x2160': '（4K UHD）' }
const highResolutions = new Set(['2560x1440', '3840x2160'])
const resolutionDialog = ref<HTMLDialogElement>()
const resolutionTargetBook = computed(() => book.value ?? quickBatchBook.value ?? undefined)
const preset = ref('')
const width = ref(1280)
const height = ref(720)
const savingResolution = ref(false)
const resolutionError = ref('')

function openResolution() {
  const current = resolutionTargetBook.value?.book.video_resolution || ''
  preset.value = !current || resolutions.includes(current) ? current : 'custom'
  const dimensions = (current || '1280x720').split('x').map(Number)
  width.value = dimensions[0]
  height.value = dimensions[1]
  resolutionError.value = ''
  resolutionDialog.value?.showModal()
}

async function saveResolution() {
  const id = resolutionTargetBook.value?.book.id
  if (!id || savingResolution.value) return
  const value = preset.value === 'custom' ? width.value + 'x' + height.value : preset.value
  if (preset.value === 'custom' && width.value <= height.value) {
    resolutionError.value = '横屏视频的宽度须大于高度。'
    return
  }
  savingResolution.value = true
  try {
    const updated = await saveBookResolution(id, value)
    if (book.value?.book.id === id) book.value.book.video_resolution = updated.video_resolution
    if (quickBatchBook.value?.book.id === id) quickBatchBook.value.book.video_resolution = updated.video_resolution
    books.value = books.value.map(item => item.id === id ? { ...item, video_resolution: updated.video_resolution } : item)
    resolutionDialog.value?.close()
    showToast({ title: '项目视频分辨率已更新', tone: 'success' })
  } catch (reason) {
    resolutionError.value = (reason as Error).message
  } finally {
    savingResolution.value = false
  }
}

const renameDialog = ref<HTMLDialogElement>()
const renameInput = ref<HTMLInputElement>()
const renameTitle = ref('')
const renameError = ref('')
const renaming = ref(false)
const canRename = computed(() => {
  const title = renameTitle.value.trim()
  return !!book.value && !!title && title !== book.value.book.project_title
})
const importOpen = ref(false)
const stage1Open = ref(false)
const activeStoryboardTaskId = ref('')
const initialStoryboardVoiceTaskId = ref('')
const storyboardTasks = ref<StoryboardTask[]>([])
const pendingStoryboardTaskCount = computed(() =>
  storyboardTasks.value.filter(
    task => isStoryboardTaskActive(task.status) || task.status === 'stage1_ready' || task.status === 'needs_review',
  ).length,
)
function openStage1Create(voiceId = '') {
  activeStoryboardTaskId.value = ''
  initialStoryboardVoiceTaskId.value = voiceId
  stage1Open.value = true
}
function openStoryboardTask(taskId: string) {
  activeStoryboardTaskId.value = taskId
  initialStoryboardVoiceTaskId.value = ''
  stage1Open.value = true
}
function openStoryboardBook(id: string) {
  stage1Open.value = false
  activeStoryboardTaskId.value = ''
  initialStoryboardVoiceTaskId.value = ''
  void router.push({ query: { book: id } })
}
function closeStage1Drawer() {
  stage1Open.value = false
  activeStoryboardTaskId.value = ''
  initialStoryboardVoiceTaskId.value = ''
  if (route.query.ai_generate || route.query.voice_task_id || route.query.storyboard_task) {
    const nextQuery = { ...route.query }
    delete nextQuery.ai_generate
    delete nextQuery.voice_task_id
    delete nextQuery.storyboard_task
    void router.replace({ query: nextQuery })
  }
}
function handleStoryboardTaskUpdated(updated: StoryboardTask) {
  const exists = storyboardTasks.value.some(item => item.id === updated.id)
  storyboardTasks.value = exists
    ? storyboardTasks.value.map(item => (item.id === updated.id ? updated : item))
    : [updated, ...storyboardTasks.value]
  if (updated.status === 'succeeded' && updated.book_id && !books.value.some(b => b.id === updated.book_id)) {
    void refreshLibraryStatus()
  }
}
function handleStoryboardTaskDeleted(deletedId: string) {
  storyboardTasks.value = storyboardTasks.value.filter(item => item.id !== deletedId)
}
function handleStoryboardTasksCleaned(deletedIds: string[]) {
  const deletedSet = new Set(deletedIds)
  storyboardTasks.value = storyboardTasks.value.filter(item => !deletedSet.has(item.id))
}
async function refreshStoryboardTasks() {
  if (bookId.value || disposed) return
  try {
    const previousActive = new Set(
      storyboardTasks.value
        .filter(t => isStoryboardTaskActive(t.status))
        .map(t => t.id),
    )
    const rows = await listStoryboardTasks(50)
    if (disposed || bookId.value) return
    storyboardTasks.value = rows
    const newlyImported = rows.some(
      t => previousActive.has(t.id) && t.status === 'succeeded' && t.book_id && !books.value.some(b => b.id === t.book_id),
    )
    if (newlyImported) void refreshLibraryStatus()
  } catch {
    // Keep previous task list on transient polling errors.
  }
}
const pageHeading = ref<HTMLElement>()
const shotViewport = ref<HTMLElement>()
const bookId = computed(() => typeof route.query.book === 'string' ? route.query.book : '')
const assets = ref<AssetWithDependencies[]>([])
const assetId = ref('')
const assetQuery = ref('')
const assetFilter = ref<'all' | 'ready' | 'missing'>('all')
const issueQuery = ref('')
const issueFilterType = ref<'all' | 'shots' | 'cues' | 'other'>('all')
const assetBusy = ref(false)
const assetError = ref('')
const currentAsset = computed(() => assets.value.find(asset => asset.asset_id === assetId.value))
const orderedAssets = computed(() => [...assets.value].sort((left, right) =>
  Number(left.image_status !== 'missing') - Number(right.image_status !== 'missing') ||
  right.required_by.length - left.required_by.length))
const matchingAssets = computed(() => {
  const term = assetQuery.value.trim().toLowerCase()
  return orderedAssets.value.filter(asset =>
    (assetFilter.value === 'all' || (assetFilter.value === 'missing') === (asset.image_status === 'missing')) &&
    [asset.display_name, asset.variant_key, asset.asset_id].some(value => value.toLowerCase().includes(term)))
})
const availableCount = computed(() => assets.value.filter(asset => asset.image_status !== 'missing').length)
const assetStatus = { missing: '缺少参考图', review: '已有参考图', approved: '已有参考图' }
const workspaceTabs = [
  { id: 'shots', label: '镜头工作台', icon: Clapperboard },
  { id: 'assets', label: '参考资产', icon: Images },
  { id: 'batch', label: '批量生成', icon: Workflow },
  { id: 'issues', label: '审核提醒', icon: ListChecks },
] as const
const view = ref<typeof workspaceTabs[number]['id']>('shots')
const shotTab = ref<'prompts' | 'context'>('prompts')
const batchMode = computed(() => view.value === 'batch')
let disposed = false
const detail = ref<ShotDetails>()
const draft = ref<ShotFields>()
const shotHeading = ref<HTMLElement>()
const shotListHeading = ref<HTMLElement>()
const shotRows = ref<HTMLElement>()
const query = ref('')
const source = ref('')
const selected = ref('')
const page = ref(1)
const loading = ref(false)
const fetchingShot = ref(false)
const saving = ref(false)
const deleting = ref(false)
const deleteFeedback = ref('')
const cleanupCount = ref(0)
const cleanupBusy = ref(false)
const cleanupError = ref('')

async function checkCleanup(retry = false) {
  if (cleanupBusy.value) return
  cleanupBusy.value = true
  cleanupError.value = ''
  try {
    cleanupCount.value = await (retry ? retryExportCleanup() : pendingExportCleanup())
    if (retry && !cleanupCount.value) showToast({ title: '已清理删除任务的残留缓存', tone: 'success' })
  } catch (reason) {
    cleanupError.value = (reason as Error).message
  } finally {
    cleanupBusy.value = false
  }
}

onMounted(() => void checkCleanup())
const feedback = ref('')
const error = ref('')
const pageSize = 10
const shotIndex = computed(() => filtered.value.findIndex(shot => shot.shot_id === selected.value))
const issueCounts = computed(() => {
  const counts = new Map<string, number>()
  for (const issue of book.value?.issues || []) counts.set(issue.object_id, (counts.get(issue.object_id) || 0) + 1)
  return counts
})
const issueFilter = ref(false)
let detailRequest = 0
let inventoryRequest = 0

async function refreshReferences() {
  const id = book.value?.book.id
  if (!id || disposed) return
  const request = ++inventoryRequest
  try {
    const inventory = await listBookAssets(id)
    if (disposed || book.value?.book.id !== id || request !== inventoryRequest) return
    assets.value = inventory
    for (const reference of detail.value?.references || []) {
      const asset = inventory.find(item => item.asset_id === reference.asset_id)
      if (asset) {
        reference.image_status = asset.image_status
        reference.image_sha256 = asset.image_sha256
      }
    }
  } catch (reason) {
    if (book.value?.book.id === id && request === inventoryRequest) assetError.value = (reason as Error).message
  }
}

const filtered = computed(() => {
  const term = query.value.trim().toLowerCase()
  return (book.value?.shots || []).filter(shot =>
    (!source.value || shot.visual_source === source.value) &&
    (!issueFilter.value || issueCounts.value.has(shot.shot_id)) &&
    [shot.shot_id, String(shot.shot_order), shot.visual_description].some(value => value.toLowerCase().includes(term)),
  )
})
const pages = computed(() => Math.max(1, Math.ceil(filtered.value.length / pageSize)))
const visible = computed(() => filtered.value.slice((page.value - 1) * pageSize, page.value * pageSize))
const dirty = computed(() => fields.some(({ key }) => draft.value?.[key] !== detail.value?.shot[key]))
const {
  batchBusy, batchConnection, batchConfigLoading, batchConfigError, retryLowCpu,
  useLatestVideos, batchHistory, batchId,
  batchDetails, batchRefreshError, batchResult, activeBatch,
  batchHistoryError, overviewBatch, queuedBatches,
  batchCompleted, batchLabels,
  batchStatus, batchHasLoaded, refreshBatchConfig, refreshBatches,
  resetBatchState, resetBatchRequest, submitBatch, changeBatch,
  batchTime,
} = useShotMediaBatches({ book, batchMode, dirty, assetBusy, deleting })
const queueDialogOpen = ref(false)

function queuePositionSaved() {
  showToast({ title: '排队位次已更新', tone: 'success' })
  void refreshLibraryStatus()
}

const batchOverviewLabel = computed(() => {
  const run = overviewBatch.value
  if (batchHistoryError.value) return run ? `${batchStatus(run)} · 更新失败` : '读取失败'
  if (!batchHasLoaded.value) return '读取中…'
  if (!run) return '暂无批次'
  return activeBatch.value && queuedBatches.value.length
    ? `${batchStatus(run)} · ${queuedBatches.value.length} 个待执行`
    : batchStatus(run)
})
const batchDrawerRef = ref<InstanceType<typeof ShotBatchCreateDrawer>>()
const batchDrawerOpen = ref(false)
const productionLink = ref<ProductionAssociation | null>()
const productionLinkLoading = ref(false)
const productionLinkError = ref('')
let productionLinkRequest = 0

async function loadProductionLink() {
  const id = bookId.value
  const request = ++productionLinkRequest
  productionLinkError.value = ''
  productionLinkLoading.value = !!id
  if (!id) { productionLink.value = undefined; return }
  try {
    const data = await getBookProduction(id)
    if (request === productionLinkRequest) productionLink.value = data
  } catch (err) {
    if (request === productionLinkRequest) {
      productionLink.value = undefined
      productionLinkError.value = (err as Error).message
    }
  } finally {
    if (request === productionLinkRequest) productionLinkLoading.value = false
  }
}
watch([bookId, batchMode], () => {
  productionLink.value = undefined
  if (batchMode.value) void loadProductionLink()
  else { productionLinkRequest++; productionLinkLoading.value = false }
})
const batchPage = ref(1)
const batchPageInput = ref('1')
const batchTable = ref<HTMLElement>()
const batchPageSize = 10
const batchPageCount = computed(() => Math.max(1, Math.ceil((batchDetails.value?.items.length || 0) / batchPageSize)))
const batchPageItems = computed(() => batchDetails.value?.items.slice((batchPage.value - 1) * batchPageSize, batchPage.value * batchPageSize) || [])
const mergeStatus = computed(() => {
  if (batchDetails.value?.status === 'merging' && batchDetails.value.merge_progress) return batchDetails.value.merge_progress
  const status = batchDetails.value?.status
  return status && ['merge_pending', 'merging', 'succeeded', 'merge_failed'].includes(status) ? batchLabels[status] : '未开始'
})

watch(() => route.query.batch, async id => {
  if (typeof id !== 'string' || !id || book.value?.book.id !== bookId.value) return
  view.value = 'batch'
  await Promise.all([refreshBatchConfig(), selectBatch(id)])
})
watch(batchId, () => { batchPage.value = 1 })
watch(batchPageCount, count => { batchPage.value = Math.min(batchPage.value, count) })
watch([batchId, batchPage, batchPageCount], () => {
  batchPageInput.value = String(batchPage.value)
}, { flush: 'post' })
watch([batchId, batchPage], () => {
  if (batchTable.value) batchTable.value.scrollTop = 0
}, { flush: 'post' })

function jumpToBatchPage() {
  const input = batchPageInput.value.trim()
  if (/^[0-9]+$/.test(input) && Number.isSafeInteger(Number(input))) {
    batchPage.value = Math.max(1, Math.min(Number(input), batchPageCount.value))
  }
  batchPageInput.value = String(batchPage.value)
}

async function selectBatch(id: string) {
  if (batchId.value === id) return
  batchId.value = id
  batchDetails.value = undefined
  batchResult.value = ''
  await refreshBatches()
}

function openBatchDrawer() {
  batchResult.value = ''
  resetBatchRequest()
  void loadProductionLink()
  batchDrawerOpen.value = true
}

function handleBatchDrawerClosed() {
  batchDrawerOpen.value = false
  resetBatchRequest()
}

async function createBatch(payload: BatchCreatePayload) {
  const created = await submitBatch(payload)
  if (created) batchDrawerRef.value?.forceClose()
  void loadProductionLink()
}

const quickBatchDrawerRef = ref<InstanceType<typeof ShotBatchCreateDrawer>>()
const quickBatchBook = ref<BookDetails | null>(null)
const quickBatchLoadingId = ref('')
const quickBatchBusy = ref(false)
const quickBatchResult = ref('')
const quickBatchProductionLink = ref<ProductionAssociation | null | undefined>(undefined)
const quickBatchProductionLinkLoading = ref(false)
const quickBatchProductionLinkError = ref('')
let quickBatchOpenRequest = 0
let quickBatchProductionLinkRequest = 0
let quickBatchRequestId = ''
let quickBatchRequestKey = ''

function resetQuickBatchRequest() {
  quickBatchRequestId = ''
  quickBatchRequestKey = ''
}

async function loadQuickProductionLink(id: string) {
  const request = ++quickBatchProductionLinkRequest
  quickBatchProductionLinkError.value = ''
  quickBatchProductionLinkLoading.value = true
  try {
    const data = await getBookProduction(id)
    if (!disposed && !bookId.value && request === quickBatchProductionLinkRequest) {
      quickBatchProductionLink.value = data
    }
  } catch (reason) {
    if (!disposed && !bookId.value && request === quickBatchProductionLinkRequest) {
      quickBatchProductionLink.value = undefined
      quickBatchProductionLinkError.value = (reason as Error).message
    }
  } finally {
    if (request === quickBatchProductionLinkRequest) quickBatchProductionLinkLoading.value = false
  }
}

async function openQuickBatchDrawer(item: ShotBook) {
  if (deleting.value || quickBatchBusy.value || bookId.value) return
  const request = ++quickBatchOpenRequest
  quickBatchLoadingId.value = item.id
  quickBatchResult.value = ''
  resetQuickBatchRequest()
  quickBatchProductionLink.value = undefined
  void refreshBatchConfig()
  void loadQuickProductionLink(item.id)
  try {
    const details = await getBook(item.id)
    if (disposed || bookId.value || request !== quickBatchOpenRequest) return
    quickBatchBook.value = details
  } catch (reason) {
    if (!disposed && !bookId.value && request === quickBatchOpenRequest) {
      quickBatchProductionLinkRequest++
      quickBatchProductionLinkLoading.value = false
      showToast({
        title: '读取分镜文档失败',
        description: (reason as Error).message,
        tone: 'danger',
      })
    }
  } finally {
    if (request === quickBatchOpenRequest) quickBatchLoadingId.value = ''
  }
}

function handleQuickBatchDrawerClosed() {
  quickBatchBook.value = null
  quickBatchResult.value = ''
  quickBatchProductionLink.value = undefined
  quickBatchProductionLinkError.value = ''
  quickBatchProductionLinkLoading.value = false
  quickBatchProductionLinkRequest++
  resetQuickBatchRequest()
}

async function submitQuickBatch(payload: BatchCreatePayload) {
  const target = quickBatchBook.value
  const count = payload.shotIds ? payload.shotIds.length : target?.shots.length || 0
  if (!target || deleting.value || quickBatchBusy.value || !count) return
  const targetBookId = target.book.id
  const targetTitle = target.book.project_title
  quickBatchBusy.value = true
  quickBatchResult.value = ''
  try {
    const requestKey = JSON.stringify([
      targetBookId,
      payload.shotIds ?? null,
      !!payload.lowCpu,
      !!payload.useLinkedNarration,
      payload.linkProduction ?? null,
    ])
    if (requestKey !== quickBatchRequestKey || !quickBatchRequestId) {
      quickBatchRequestId = crypto.randomUUID()
      quickBatchRequestKey = requestKey
    }
    const created = await createMediaBatch(targetBookId, {
      request_id: quickBatchRequestId,
      shot_ids: payload.shotIds,
      low_cpu: !!payload.lowCpu,
      use_linked_narration: !payload.shotIds && !!payload.useLinkedNarration,
      link_production: payload.linkProduction,
    })
    if (disposed || quickBatchBook.value?.book.id !== targetBookId) return
    resetQuickBatchRequest()
    quickBatchDrawerRef.value?.forceClose()
    showToast({
      title: '批次已提交到队列',
      description: `${targetTitle} · ${batchStatus(created)}`,
      tone: 'success',
    })
    void refreshLibraryStatus()
  } catch (reason) {
    if (!disposed && quickBatchBook.value?.book.id === targetBookId) {
      quickBatchResult.value = (reason as Error).message
    }
  } finally {
    quickBatchBusy.value = false
  }
}

const deleteBlocked = computed(() => loading.value || fetchingShot.value || saving.value
  || assetBusy.value || batchBusy.value || quickBatchBusy.value || deleting.value || renaming.value)
const shotIds = computed(() => new Set(book.value?.shots.map(shot => shot.shot_id)))
const issueGroups = computed(() => {
  const groups: Record<'shots' | 'cues' | 'other', BookDetails['issues']> = { shots: [], cues: [], other: [] }
  for (const issue of book.value?.issues || []) {
    const isCue = issue.is_cue ?? /^C\d+$/i.test(issue.object_id)
    const group = shotIds.value.has(issue.object_id) ? 'shots' : isCue ? 'cues' : 'other'
    groups[group].push(issue)
  }
  return groups
})
const issueTabs = [
  { id: 'all', label: '全部' }, { id: 'shots', label: '镜头提醒' },
  { id: 'cues', label: '字幕提醒' }, { id: 'other', label: '其他提醒' },
] as const
const matchingIssueGroups = computed(() => {
  const term = issueQuery.value.trim().toLowerCase()
  const matches = (issue: BookDetails['issues'][number]) =>
    [issue.object_id, issue.code, issue.detail].some(value => value.toLowerCase().includes(term))
  return (['shots', 'cues', 'other'] as const)
    .filter(id => issueFilterType.value === 'all' || issueFilterType.value === id)
    .map(id => ({ id, label: issueTabs.find(tab => tab.id === id)?.label, items: issueGroups.value[id].filter(matches) }))
    .filter(group => group.items.length)
})
const shotIssues = computed(() => book.value?.issues.filter(issue => issue.object_id === selected.value) || [])

watch([query, source, issueFilter], () => { page.value = 1 }, { flush: 'sync' })
watch(() => route.query.import, value => { importOpen.value = value === '1' && !bookId.value }, { immediate: true })
watch(
  () => [route.query.ai_generate, route.query.voice_task_id, route.query.storyboard_task, bookId.value] as const,
  ([aiGenerate, voiceId, taskId, currentBookId]) => {
    if (currentBookId) return
    if (typeof taskId === 'string' && taskId.trim()) {
      openStoryboardTask(taskId.trim())
    } else if (aiGenerate === '1') {
      openStage1Create(typeof voiceId === 'string' ? voiceId.trim() : '')
    }
  },
  { immediate: true },
)
watch(pages, count => { page.value = Math.min(page.value, count) })
watch([page, selected], async () => {
  await nextTick()
  const list = shotRows.value
  if (!list) return
  const row = list.querySelector('.selected')
  if (!row) {
    list.scrollTop = 0
    return
  }
  const viewport = list.getBoundingClientRect()
  const bounds = row.getBoundingClientRect()
  if (bounds.top < viewport.top) list.scrollTop += bounds.top - viewport.top
  else if (bounds.bottom > viewport.bottom) list.scrollTop += bounds.bottom - viewport.bottom
})
onBeforeRouteLeave(() => !saving.value && !assetBusy.value && !batchBusy.value && !quickBatchBusy.value && !deleting.value && !renaming.value && confirmDiscard())
onBeforeRouteUpdate((to, from) => {
  if (to.query.book === from.query.book && to.query.batch === from.query.batch) return true
  return !deleteBlocked.value && confirmDiscard()
})
watch(bookId, async id => {
  detailRequest++
  inventoryRequest++
  book.value = undefined
  detail.value = undefined
  draft.value = undefined
  selected.value = ''
  error.value = ''
  if (id) {
    deleteFeedback.value = ''
    loading.value = true
    try {
      await openBook(id)
    } finally {
      loading.value = false
    }
  }
  await nextTick()
  if (!disposed && bookId.value === id) pageHeading.value?.focus()
})
onMounted(refresh)
let libraryStatusRequest = 0

async function refreshLibraryStatus(poll = false) {
  const request = ++libraryStatusRequest
  const current = () => !disposed && !bookId.value && request === libraryStatusRequest
  try {
    const result = await readBooks(poll && !listRefreshFailed.value)
    if (!current() || !result) return
    initialized.value = true
    books.value = result
    listRefreshFailed.value = false
    error.value = ''
  } catch {
    if (current()) listRefreshFailed.value = true
  }
}

async function saveLibraryReleaseDate(id: string, date: string | null) {
  const updated = await saveBookReleaseDate(id, date)
  books.value = books.value.map(item => item.id === id ? { ...item, ...updated } : item)
  void refreshLibraryStatus()
}

watch(bookId, (id, previous, onCleanup) => {
  queueDialogOpen.value = false
  if (id) {
    quickBatchOpenRequest++
    quickBatchLoadingId.value = ''
    handleQuickBatchDrawerClosed()
    return
  }
  let stopped = false
  let timer: number | undefined
  onCleanup(() => {
    stopped = true
    libraryStatusRequest++
    window.clearTimeout(timer)
  })
  async function pollList() {
    releaseCalendar.value = new Date()
    if (!loading.value && !document.hidden) {
      await refreshLibraryStatus(true)
      if (!stage1Open.value && (pendingStoryboardTaskCount.value > 0 || storyboardTasks.value.length === 0)) {
        await refreshStoryboardTasks()
      }
      if (cleanupCount.value) void checkCleanup()
    }
    if (!stopped) timer = window.setTimeout(() => void pollList(), 3000)
  }
  if (previous) void pollList()
  else timer = window.setTimeout(() => void pollList(), 3000)
}, { immediate: true })
onBeforeUnmount(() => {
  disposed = true
})

function confirmDiscard() {
  return !dirty.value || confirmAction({
    title: '有未保存的镜头修改',
    description: '继续会丢弃当前镜头的修改。',
    confirmText: '放弃修改并继续',
    tone: 'warning',
  })
}

function closeImport() {
  importOpen.value = false
  if (route.query.import === '1') {
    const query = { ...route.query }
    delete query.import
    void router.replace({ query })
  }
}

function openImportedBook(imported: ShotBook) {
  if (!books.value.some(item => item.id === imported.id)) books.value = [imported, ...books.value]
  importOpen.value = false
  stage1Open.value = false
  void router.push({ query: { book: imported.id }, replace: route.query.import === '1' })
}

function time(ms: number) {
  return [Math.floor(ms / 3600000), Math.floor(ms / 60000) % 60, Math.floor(ms / 1000) % 60]
    .map(value => String(value).padStart(2, '0')).join(':') + '.' + String(ms % 1000).padStart(3, '0')
}

async function refresh() {
  loading.value = true
  error.value = ''
  try {
    libraryStatusRequest++
    const result = await readBooks(false, rows => {
      if (!initialized.value && !bookId.value) books.value = rows
    })
    if (result) books.value = result
    initialized.value = true
    if (!disposed && !bookId.value) void refreshStoryboardTasks()
    if (!disposed && bookId.value) await openBook(bookId.value)
  } catch (reason) {
    error.value = (reason as Error).message
  } finally {
    loading.value = false
  }
}

async function openBook(id: string) {
  error.value = ''
  if (!books.value.some(item => item.id === id)) {
    error.value = '找不到此分镜文档。请返回列表选择文档。'
    return
  }
  try {
    const [data, inventory] = await Promise.all([getBook(id), listBookAssets(id)])
    if (disposed || bookId.value !== id) return
    book.value = data
    assets.value = inventory
    assetId.value = orderedAssets.value[0]?.asset_id || ''
    assetError.value = ''
    assetQuery.value = ''
    assetFilter.value = 'all'
    issueQuery.value = ''
    issueFilterType.value = 'all'
    view.value = 'shots'
    resetBatchState()
    query.value = ''
    source.value = ''
    issueFilter.value = false
    page.value = 1
    if (typeof route.query.batch === 'string' && route.query.batch) {
      view.value = 'batch'
      await Promise.all([refreshBatchConfig(), selectBatch(route.query.batch)])
    } else {
      await openShot(data.shots[0]?.shot_id || '', true)
    }
  } catch (reason) {
    if (!disposed && bookId.value === id) error.value = (reason as Error).message
  }
}

async function setView(next: typeof view.value) {
  const overviewId = !batchMode.value ? overviewBatch.value?.id : undefined
  view.value = next
  const refresh = next === 'batch' ? Promise.all([
    refreshBatchConfig(),
    overviewId && overviewId !== batchId.value ? selectBatch(overviewId) : refreshBatches(),
  ]) : undefined
  await refresh
}

function focusWorkspaceTab(event: KeyboardEvent, index: number) {
  const count = workspaceTabs.length
  const destinations: Record<string, number> = {
    ArrowLeft: (index + count - 1) % count,
    ArrowRight: (index + 1) % count,
    Home: 0,
    End: count - 1,
  }
  if (!Object.prototype.hasOwnProperty.call(destinations, event.key)) return
  event.preventDefault()
  document.getElementById(`workspace-tab-${workspaceTabs[destinations[event.key]].id}`)?.focus()
}

function resetFilters() {
  query.value = ''
  source.value = ''
  issueFilter.value = false
}

function moveShot(offset: number) {
  const shot = filtered.value[shotIndex.value + offset]
  if (shot) void openShot(shot.shot_id)
}

function selectAsset(id: string) {
  assetId.value = id
  assetError.value = ''
}

function showAsset(id: string) {
  assetQuery.value = ''
  assetFilter.value = 'all'
  selectAsset(id)
  void setView('assets')
}

function resetDraft() {
  if (!detail.value || saving.value || deleting.value) return
  draft.value = { ...detail.value.shot }
  feedback.value = ''
}

function updateAsset(state: BookAsset) {
  const asset = assets.value.find(item => item.asset_id === state.asset_id)
  const reference = detail.value?.references.find(item => item.asset_id === state.asset_id)
  if (asset) Object.assign(asset, state)
  if (reference) Object.assign(reference, state)
}

async function replaceReference(saveImage: (bookId: string, assetId: string) => Promise<BookAsset>) {
  if (!book.value || !currentAsset.value || assetBusy.value || deleting.value) return
  assetBusy.value = true
  assetError.value = ''
  try {
    const asset = await saveImage(book.value.book.id, currentAsset.value.asset_id)
    inventoryRequest++
    updateAsset(asset)
  } catch (reason) {
    assetError.value = (reason as Error).message
  } finally {
    assetBusy.value = false
  }
}

function pickReferenceFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (file) void replaceReference((bookId, assetId) => uploadReference(bookId, assetId, file))
}

function useGeneratedReference(jobId: string, filename: string) {
  void replaceReference((bookId, assetId) => selectGeneratedReference(bookId, assetId, jobId, filename))
}

async function toggleRequired(reference: Reference) {
  if (!book.value || !detail.value || assetBusy.value || deleting.value) return
  const shot = detail.value.shot.shot_id
  assetBusy.value = true
  error.value = ''
  try {
    reference.required = await setReferenceRequirement(book.value.book.id, shot, reference.asset_id, !reference.required)
    const asset = assets.value.find(item => item.asset_id === reference.asset_id)
    if (asset) asset.required_by = reference.required
      ? [...asset.required_by, shot]
      : asset.required_by.filter(id => id !== shot)
  } catch (reason) {
    error.value = (reason as Error).message
  } finally {
    assetBusy.value = false
  }
}

async function openShot(id: string, discard = false) {
  if (id === selected.value && detail.value) {
    view.value = 'shots'
    await nextTick()
    revealShotHeading()
    return
  }
  const currentBook = book.value
  if (!currentBook || !id || saving.value || assetBusy.value || (!discard && deleting.value)) return
  if (!discard && !await confirmDiscard()) return
  if (currentBook !== book.value) return
  if (!discard) view.value = 'shots'
  if (!filtered.value.some(shot => shot.shot_id === id)) resetFilters()
  const index = filtered.value.findIndex(shot => shot.shot_id === id)
  if (index >= 0) page.value = Math.floor(index / pageSize) + 1
  const request = ++detailRequest
  selected.value = id
  shotTab.value = 'prompts'
  detail.value = undefined
  draft.value = undefined
  fetchingShot.value = true
  feedback.value = ''
  error.value = ''
  try {
    const data = await getShot(book.value.book.id, id)
    if (request !== detailRequest) return
    detail.value = data
    draft.value = { ...data.shot }
    if (!discard) {
      await nextTick()
      if (request !== detailRequest) return
      revealShotHeading()
    }
  } catch (reason) {
    if (request === detailRequest) error.value = (reason as Error).message
  } finally {
    if (request === detailRequest) fetchingShot.value = false
  }
}

function revealShotHeading() {
  const heading = shotHeading.value
  const viewport = shotViewport.value
  if (!heading || !viewport) return
  const bounds = heading.getBoundingClientRect()
  const viewportBounds = viewport.getBoundingClientRect()
  if (bounds.top < viewportBounds.top || bounds.bottom > viewportBounds.bottom) {
    heading.focus({ preventScroll: true })
    viewport.scrollTop += bounds.top - viewportBounds.top
  }
}

async function openIssue(id: string) {
  await openShot(id)
  if (view.value === 'shots' && detail.value?.shot.shot_id === id) shotTab.value = 'context'
}

function returnToShotList() {
  shotListHeading.value?.focus({ preventScroll: true })
  shotViewport.value?.scrollTo(0, 0)
}

async function save() {
  if (!book.value || !detail.value || !draft.value || saving.value || deleting.value) return
  saving.value = true
  feedback.value = ''
  error.value = ''
  const update = Object.fromEntries(fields.map(({ key }) => [key, draft.value?.[key]])) as unknown as ShotFields
  try {
    const shot = await saveShot(book.value.book.id, detail.value.shot.shot_id, update)
    detail.value.shot = shot
    const index = book.value.shots.findIndex(item => item.shot_id === shot.shot_id)
    if (index >= 0) book.value.shots[index] = shot
    feedback.value = '已保存到本地数据库'
  } catch (reason) {
    error.value = (reason as Error).message
  } finally {
    saving.value = false
  }
}

async function openRename() {
  if (!book.value || renaming.value) return
  renameTitle.value = book.value.book.project_title
  renameError.value = ''
  renameDialog.value?.showModal()
  await nextTick()
  renameInput.value?.select()
}

function closeRename() {
  if (!renaming.value) renameDialog.value?.close()
}

async function saveBookName() {
  const id = book.value?.book.id
  if (!id || !canRename.value || renaming.value) return
  renaming.value = true
  renameError.value = ''
  try {
    const updated = await renameBook(id, renameTitle.value.trim())
    books.value = books.value.map(item => item.id === id ? { ...item, project_title: updated.project_title } : item)
    if (book.value?.book.id === id) book.value.book = updated
    await nextTick()
    renameDialog.value?.close()
    showToast({ title: '文档名称已更新', tone: 'success' })
  } catch (reason) {
    renameError.value = (reason as Error).message
  } finally {
    renaming.value = false
  }
}

async function remove(shotId?: string) {
  const current = book.value
  if (!current || deleteBlocked.value) return
  const message = shotId
    ? `删除镜头“${shotId}”及其生成记录？其余镜头保留原时间。`
    : `删除分镜文档“${current.book.project_title}”及其镜头、参考资产和生成记录？`
  const unsaved = dirty.value ? '未保存的修改也将丢失。' : ''
  const confirmed = await confirmAction({
    title: shotId ? '删除镜头' : '删除分镜文档',
    description: message,
    detail: `删除后无法撤销。保留归档素材和成片，清理相关转码缓存。${unsaved}`,
    confirmText: shotId ? '删除镜头' : '删除分镜文档',
    tone: 'danger',
  })
  if (!confirmed || current !== book.value || deleteBlocked.value) return

  deleting.value = true
  deleteFeedback.value = ''
  error.value = ''
  let removedBook = false
  try {
    const id = current.book.id
    const removeContent = (terminateTasks = false) => shotId
      ? deleteShot(id, shotId, terminateTasks)
      : deleteBook(id, terminateTasks)
    let result
    try {
      result = await removeContent()
    } catch (reason) {
      if (!(reason instanceof ApiError) || reason.code !== 'SHOT_DELETE_REQUIRES_TERMINATION') throw reason
      const batchNotice = shotId ? '包含此镜头的批次也会终止。' : ''
      const terminate = await confirmAction({
        title: '终止关联任务并删除',
        description: '该内容仍有关联的生成任务。' + batchNotice,
        detail: '如果无法确认云端任务已停止，页面会提示你在 ComfyUI 中核对。',
        confirmText: '终止任务并删除',
        tone: 'danger',
      })
      if (!terminate) return
      result = await removeContent(true)
    }
    if (shotId) {
      const index = current.shots.findIndex(shot => shot.shot_id === shotId)
      book.value = {
        ...current,
        shots: current.shots.filter(shot => shot.shot_id !== shotId),
        issues: current.issues.filter(issue => issue.object_id !== shotId),
      }
      detail.value = undefined
      draft.value = undefined
      selected.value = ''
      const next = book.value.shots[index] || book.value.shots[index - 1]
      await Promise.all([openShot(next?.shot_id || '', true), refreshReferences(), refreshBatches()])
    } else {
      books.value = books.value.filter(item => item.id !== id)
      removeSelectedBookIds([id])
      book.value = undefined
      detail.value = undefined
      draft.value = undefined
      selected.value = ''
      removedBook = true
    }
    deleteFeedback.value = shotId ? `已删除镜头 ${shotId}` : '已删除分镜文档'
    if (result.pending_cleanup) await checkCleanup()
    if (result.unconfirmed_remote) {
      deleteFeedback.value += `。有 ${result.unconfirmed_remote} 个云端任务无法确认已停止，请在 ComfyUI 队列中核对。`
    }
  } catch (reason) {
    error.value = (reason as Error).message
  } finally {
    deleting.value = false
  }
  if (removedBook) await router.replace({ query: {} })
}

async function removeSelectedBooks() {
  if (deleting.value || loading.value || !selectedBookCount.value) return
  const ids = [...selectedBookIds.value]
  const confirmed = await confirmAction({
    title: '批量删除分镜文档',
    description: `确定删除选中的 ${ids.length} 个分镜文档及其镜头、参考资产和生成记录吗？`,
    detail: '删除后无法撤销。保留归档素材和成片，清理相关转码缓存。',
    confirmText: '批量删除',
    tone: 'danger',
  })
  if (!confirmed || deleting.value) return

  deleting.value = true
  deleteFeedback.value = ''
  error.value = ''
  try {
    let result
    try {
      result = await batchDeleteBooks(ids, false)
    } catch (reason) {
      if (!(reason instanceof ApiError) || reason.code !== 'SHOT_DELETE_REQUIRES_TERMINATION') throw reason
      const details = reason.details as { book_ids?: unknown } | undefined
      const conflictCount = Array.isArray(details?.book_ids) ? details.book_ids.length : ids.length
      const terminate = await confirmAction({
        title: '终止关联任务并批量删除',
        description: `选中的分镜文档中有 ${conflictCount} 个仍有关联的生成任务。确定终止任务并删除全部 ${ids.length} 个文档吗？`,
        detail: '如果无法确认云端任务已停止，页面会提示你在 ComfyUI 中核对。',
        confirmText: '终止任务并删除',
        tone: 'danger',
      })
      if (!terminate) return
      result = await batchDeleteBooks(ids, true)
    }
    const deletedSet = new Set(result.deleted)
    if (deletedSet.size) {
      books.value = books.value.filter(item => !deletedSet.has(item.id))
      removeSelectedBookIds(result.deleted)
    }
    if (result.pending_cleanup) await checkCleanup()
    let summary = result.failed.length
      ? `已删除 ${result.deleted.length} 个分镜文档，${result.failed.length} 个失败`
      : `已删除 ${result.deleted.length} 个分镜文档`
    if (result.unconfirmed_remote) {
      summary += `。有 ${result.unconfirmed_remote} 个云端任务无法确认已停止，请在 ComfyUI 队列中核对。`
    }
    deleteFeedback.value = summary
    showToast({
      title: result.failed.length
        ? `已删除 ${result.deleted.length} 个分镜文档，${result.failed.length} 个失败`
        : `已删除 ${result.deleted.length} 个分镜文档`,
      description: result.failed[0]?.error
        || (result.unconfirmed_remote ? `有 ${result.unconfirmed_remote} 个云端任务无法确认已停止，请在 ComfyUI 队列中核对。` : undefined),
      tone: result.failed.length || result.unconfirmed_remote ? 'warning' : 'success',
    })
  } catch (reason) {
    error.value = (reason as Error).message
  } finally {
    deleting.value = false
  }
}
</script>

<template>
  <div class="shot-workspace taf-list-view">
    <header class="heading page-heading taf-view-heading"
      :class="bookId ? 'book-workspace-heading' : 'taf-compact-heading taf-list-heading'">
      <h1 v-if="!bookId">分镜管理</h1>
      <div v-if="bookId" class="book-heading">
        <div class="book-heading-text">
          <RouterLink class="book-back" :to="{ path: '/shot-books' }">
            <ChevronLeft :size="15" aria-hidden="true" /> 分镜文档
          </RouterLink>
          <h1 ref="pageHeading" tabindex="-1">{{ book?.book.project_title || '分镜文档' }}</h1>
          <p v-if="book" class="book-meta">
            <span v-if="book.book.aspect_ratio">{{ book.book.aspect_ratio }}</span>
            <span v-if="book.voice_title">关联配音 · {{ book.voice_title }}</span>
            <span>配音时长 · {{ formatDuration(book.voice_duration, '—') }}</span>
            <span>{{ book.shots.length }} 镜</span>
            <button class="resolution-link" type="button" @click="openResolution">
              视频分辨率 · {{ book.book.video_resolution?.replace('x', ' × ') || '跟随工作流' }} ▾
            </button>
          </p>
        </div>
      </div>
      <ListStatusTabs v-else :pending="!initialized && !books.length" v-model="bookStatusFilter" :labels="bookStatusLabels" :counts="bookStatusCounts"
        label="分镜生成状态" panel-id="shot-book-results" />
      <div v-if="!bookId" class="taf-toolbar taf-list-toolbar">
        <SearchField v-if="books.length" v-model="bookQuery"
          label="搜索分镜文档" placeholder="搜索标题、文件名或来源" />
        <ReleaseDateFilter v-if="books.length" v-model="releaseDateFilter" :records="books" />
        <button v-if="bookQuery || bookStatusFilter !== 'all' || releaseDateFilter" type="button" class="taf-list-action"
          aria-label="清除筛选" title="清除筛选" @click="clearBookFilters">
          <X :size="15" aria-hidden="true" /><span>清除筛选</span>
        </button>
        <button type="button" class="taf-list-action" aria-label="调整位次" title="调整位次"
          aria-haspopup="dialog" @click="queueDialogOpen = true">
          <ListOrdered :size="16" aria-hidden="true" /><span>调整位次</span>
        </button>
        <button type="button" class="taf-list-action" aria-label="AI 生成分镜"
          :title="pendingStoryboardTaskCount ? `当前有 ${pendingStoryboardTaskCount} 个进行中或待处理的 AI 分镜任务` : '新建 AI 分镜生成任务或查看生成记录'"
          aria-haspopup="dialog" @click="openStage1Create()">
          <Sparkles :size="16" aria-hidden="true" />
          <span>AI 生成分镜</span>
          <span v-if="pendingStoryboardTaskCount" class="ai-generate-badge">{{ pendingStoryboardTaskCount }}</span>
        </button>
        <button type="button" class="taf-list-action primary" aria-label="导入分镜" title="导入分镜"
          aria-haspopup="dialog" @click="importOpen = true">
          <Plus :size="16" aria-hidden="true" /><span>导入分镜</span>
        </button>
      </div>
      <button v-if="book" type="button" aria-haspopup="dialog" :disabled="deleting" @click="openRename">重命名</button>
      <details v-if="book" :key="book.book.id" class="document-actions">
        <summary class="action-trigger" aria-label="文档操作" title="文档操作"><MoreHorizontal :size="19" /></summary>
        <div class="document-menu">
          <strong>文档信息</strong>
          <dl>
            <div><dt>Excel</dt><dd>{{ book.book.workbook_name }}</dd></div>
            <div v-if="book.book.source_name"><dt>字幕来源</dt><dd>{{ book.book.source_name }}</dd></div>
          </dl>
          <button type="button" class="shot-danger" :disabled="deleteBlocked" @click="remove()">删除分镜文档</button>
        </div>
      </details>
      <div v-if="book" class="workspace-toolbar">
        <div role="tablist" aria-label="分镜工作区" class="workspace-nav">
          <button v-for="(tab, index) in workspaceTabs" :id="`workspace-tab-${tab.id}`" :key="tab.id"
            type="button" role="tab" :aria-selected="view === tab.id" :tabindex="view === tab.id ? 0 : -1"
            :aria-controls="view === tab.id ? `workspace-panel-${tab.id}` : undefined"
            @click="setView(tab.id)" @keydown="focusWorkspaceTab($event, index)">
            <component :is="tab.icon" :size="16" aria-hidden="true" /> {{ tab.label }}
            <small v-if="tab.id === 'assets'">{{ availableCount }}/{{ assets.length }}</small>
            <small v-else-if="tab.id === 'batch' && !batchMode" class="batch-overview" role="status" :class="{
              'status-success': !batchHistoryError && overviewBatch?.status === 'succeeded',
              'status-warning': batchHistoryError || overviewBatch?.paused || !!overviewBatch?.error,
            }">{{ batchOverviewLabel }}</small>
            <small v-else-if="tab.id === 'issues'">{{ book.issues.length }}</small>
          </button>
        </div>
        <button v-if="batchMode" class="shot-primary" type="button" aria-haspopup="dialog"
          :disabled="batchBusy || deleting" @click="openBatchDrawer">
          <Plus :size="16" aria-hidden="true" /> 创建批次
        </button>
      </div>
    </header>
    <div ref="libraryViewport" :id="bookId ? undefined : 'shot-book-results'"
      :class="{ 'taf-list-scroll': !bookId }" :tabindex="bookId ? undefined : 0"
      :role="bookId ? undefined : 'tabpanel'" :aria-labelledby="bookId ? undefined : `shot-book-results-status-${bookStatusFilter}`">
      <h2 v-if="!bookId" id="book-library-title" class="taf-visually-hidden">分镜文档</h2>
      <ListSkeleton v-if="loading && !bookId && !books.length" label="正在读取分镜…" />
      <p v-if="loading && bookId" class="notice" role="status">正在读取分镜…</p>
      <div v-if="cleanupCount || cleanupError" class="notice" role="status">
        <span v-if="cleanupCount">有 {{ cleanupCount }} 个已删除批次的导出缓存待清理。请确认归档磁盘已连接、文件未被占用，或稍候再试。</span>
        <span v-if="cleanupError">{{ cleanupError }}</span>
        <button type="button" :disabled="cleanupBusy || deleting" @click="checkCleanup(!!cleanupCount)">
          {{ cleanupCount ? '重试清理' : '重新检查缓存' }}
        </button>
      </div>
      <p v-if="deleting || deleteFeedback" class="notice" role="status">{{ deleting ? '正在删除…' : deleteFeedback }}</p>
      <p v-if="error" role="alert" class="shot-error">{{ error }}</p>
      <button v-if="error && !book && !loading" @click="refresh">重新读取</button>
      <p v-if="!bookId && !initialized && books.length && loading" class="taf-sync-banner" role="status">正在核对上次保存的分镜记录…</p>
      <ShotBookLibrary v-if="!bookId" @import-book="importOpen = true" @reset-filters="clearBookFilters"
        @create-batch="openQuickBatchDrawer"
        @toggle-item="toggleBookSelection" @toggle-page="toggleBookPage"
        :books="pagedBooks" :has-books="books.length > 0" :loading="loading && !books.length" :has-error="!!error"
        :refresh-failed="listRefreshFailed" :release-calendar="releaseCalendar" :save-release-date="saveLibraryReleaseDate"
        :selected-ids="selectedBookSet" :all-page-selected="allBookPageSelected" :some-page-selected="someBookPageSelected"
        :deleting="deleting" :quick-batch-loading-id="quickBatchLoadingId" :preview="!initialized" />
    </div>
    <ListPagination v-if="!bookId && matchingBooks.length" v-model:page="bookPage" v-model:page-size="bookPageSize" :pages="bookPages" :total="matchingBooks.length" />
    <BatchActionBar
      v-if="!bookId"
      :selected-count="selectedBookCount"
      :total-selectable-count="selectableBookAllCount"
      :deleting="deleting"
      @select-all="selectAllBooks"
      @clear="clearBookSelection"
      @delete="removeSelectedBooks"
    />
    <ShotBookImportDrawer v-if="importOpen && !bookId" @close="closeImport" @imported="openImportedBook" />
    <Stage1ImportDrawer
      v-if="stage1Open && !bookId"
      :key="activeStoryboardTaskId || `new-${initialStoryboardVoiceTaskId}`"
      :task-id="activeStoryboardTaskId || undefined"
      :initial-voice-task-id="initialStoryboardVoiceTaskId || undefined"
      @close="closeStage1Drawer"
      @imported="openImportedBook"
      @open-book="openStoryboardBook"
      @task-updated="handleStoryboardTaskUpdated"
      @task-deleted="handleStoryboardTaskDeleted"
      @tasks-cleaned="handleStoryboardTasksCleaned"
    />
    <ShotBatchQueueDialog v-if="queueDialogOpen && !bookId" :release-calendar="releaseCalendar"
      @close="queueDialogOpen = false" @saved="queuePositionSaved" @refresh="refreshLibraryStatus" />
    <ShotBatchCreateDrawer
      v-if="quickBatchBook && !bookId"
      ref="quickBatchDrawerRef"
      :book="quickBatchBook"
      :busy="quickBatchBusy"
      :asset-busy="false"
      :deleting="deleting"
      :dirty="false"
      :batch-has-loaded="true"
      batch-refresh-error=""
      :batch-result="quickBatchResult"
      :connection="batchConnection"
      :config-loading="batchConfigLoading"
      :config-error="batchConfigError"
      :production-link="quickBatchProductionLink"
      :production-link-loading="quickBatchProductionLinkLoading"
      :production-link-error="quickBatchProductionLinkError"
      @close="handleQuickBatchDrawerClosed"
      @submit="submitQuickBatch"
      @open-resolution="openResolution"
      @retry-config="refreshBatchConfig"
      @retry-production-link="quickBatchBook && loadQuickProductionLink(quickBatchBook.book.id)"
      @clear-error="quickBatchResult = ''"
    />
    <dialog v-if="resolutionTargetBook" :key="resolutionTargetBook.book.id" ref="resolutionDialog" class="rename-dialog" aria-labelledby="resolution-title"
      @cancel="savingResolution && $event.preventDefault()"
      @click.self="!savingResolution && isDrawerBackdropClick($event) && resolutionDialog?.close()">
      <form @submit.prevent="saveResolution" @input="resolutionError = ''">
        <h2 id="resolution-title">项目视频分辨率</h2>
        <select v-model="preset" aria-label="视频分辨率" autofocus>
          <option value="">跟随工作流</option>
          <option v-for="size in resolutions" :key="size" :value="size">{{ size.replace('x', ' × ') }}{{ resolutionLabels[size] }}</option>
          <option value="custom">自定义横屏尺寸</option>
        </select>
        <div v-if="preset === 'custom'" class="resolution-size">
          <label>宽度（像素）<input v-model.number="width" type="number" min="128" max="4096" step="2" required></label>
          <label>高度（像素）<input v-model.number="height" type="number" min="128" max="4096" step="2" required></label>
        </div>
        <small>仅影响本项目新建的视频任务和批次，已排队任务和已有视频保持不变。</small>
        <small v-if="preset">宽高须为 128 至 4096 的偶数。自定义工作流需在云 GPU 设置中绑定宽高节点。</small>
        <small v-if="highResolutions.has(preset)">高分辨率输出需要更多显存，建议先试生成一个镜头，再创建批次。</small>
        <p v-if="resolutionError" class="shot-error" role="alert">{{ resolutionError }}</p>
        <div class="rename-actions">
          <button type="button" :disabled="savingResolution" @click="resolutionDialog?.close()">取消</button>
          <button type="submit" class="shot-primary" :disabled="savingResolution">{{ savingResolution ? '保存中…' : '保存' }}</button>
        </div>
      </form>
    </dialog>
    <dialog ref="renameDialog" class="rename-dialog" aria-labelledby="rename-book-title"
      @cancel.prevent="closeRename" @click.self="isDrawerBackdropClick($event) && closeRename()">
      <form @submit.prevent="saveBookName">
        <h2 id="rename-book-title">修改分镜文档名称</h2>
        <label for="rename-book-input">文档名称</label>
        <input id="rename-book-input" ref="renameInput" v-model="renameTitle" required autofocus :readonly="renaming"
          :aria-describedby="renameError ? 'rename-book-error' : undefined" @input="renameError = ''">
        <p v-if="renameError" id="rename-book-error" class="shot-error" role="alert">{{ renameError }}</p>
        <div class="rename-actions">
          <button type="button" :disabled="renaming" @click="closeRename">取消</button>
          <button type="submit" class="shot-primary" :disabled="renaming || !canRename">
            {{ renaming ? '保存中…' : '保存' }}
          </button>
        </div>
      </form>
    </dialog>

    <section v-if="book && view === 'assets'" id="workspace-panel-assets" class="taf-list-scroll" role="tabpanel" tabindex="0" aria-labelledby="workspace-tab-assets">
      <p v-if="assetError" class="shot-error" role="alert">{{ assetError }}</p>
      <p v-if="!assets.length" class="panel empty">此文档没有参考资产。</p>
      <div v-else class="asset-layout">
        <div class="panel asset-list">
          <div class="asset-filters">
            <SearchField v-model="assetQuery" label="搜索参考资产" placeholder="搜索资产名称或版本" />
            <select v-model="assetFilter" aria-label="参考图状态">
              <option value="all">全部状态</option><option value="ready">已有参考图</option><option value="missing">缺少参考图</option>
            </select>
          </div>
          <p v-if="!matchingAssets.length" class="empty" role="status">没有匹配的参考资产。</p>
          <ul v-else class="asset-rows">
            <li v-for="asset in matchingAssets" :key="asset.asset_id">
              <button type="button" class="asset-row" :aria-pressed="assetId === asset.asset_id"
                :disabled="assetBusy || loading || deleting" @click="selectAsset(asset.asset_id)">
                <span class="asset-thumb">
                  <img v-if="asset.image_status !== 'missing'" :src="referenceImageUrl(book.book.id, asset)" alt="" loading="lazy">
                  <Images v-else :size="20" aria-hidden="true" />
                </span>
                <span class="asset-row-text">
                  <strong>{{ asset.display_name }}</strong>
                  <small>{{ asset.variant_key }}</small>
                  <span class="asset-row-meta"><small>{{ asset.required_by.length }} 镜必需</small>
                    <small class="badge" :class="asset.image_status === 'missing' ? 'status-warning' : 'status-success'">{{ assetStatus[asset.image_status] }}</small>
                  </span>
                </span>
              </button>
            </li>
          </ul>
        </div>
        <article v-if="currentAsset" class="panel asset-detail">
          <header class="heading">
            <div><h3>{{ currentAsset.display_name }}</h3><small>{{ currentAsset.variant_key }}</small></div>
            <small class="badge" :class="currentAsset.image_status === 'missing' ? 'status-warning' : 'status-success'">{{ assetStatus[currentAsset.image_status] }}</small>
          </header>
          <div class="asset-content">
            <a v-if="currentAsset.image_status !== 'missing'" :href="referenceImageUrl(book.book.id, currentAsset)" target="_blank" rel="noopener">
              <img class="asset-preview" :src="referenceImageUrl(book.book.id, currentAsset)" :alt="currentAsset.display_name">
            </a>
            <div v-else class="asset-preview empty-media"><Images :size="28" /> 缺少参考图</div>
            <div class="asset-info">
              <strong>当前参考图</strong>
              <p>作为 {{ currentAsset.required_by.length }} 个镜头的必需参考。</p>
              <p v-if="currentAsset.reference_prompt || currentAsset.source_note">{{ currentAsset.reference_prompt || currentAsset.source_note }}</p>
              <label class="shot-primary asset-upload">
                <Upload :size="16" /> {{ currentAsset.image_status === 'missing' ? '导入参考图' : '替换参考图' }}
                <input type="file" accept="image/png,image/jpeg,image/webp" :disabled="assetBusy || loading || deleting" @change="pickReferenceFile">
              </label>
              <p v-if="assetBusy" role="status">正在处理参考图…</p>
            </div>
          </div>
          <details v-if="currentAsset.required_by.length" :key="currentAsset.asset_id" class="disclosure" open>
            <summary>必需参考的镜头（{{ currentAsset.required_by.length }}）</summary>
            <div class="links">
              <button v-for="id in currentAsset.required_by" :key="id" type="button"
                :disabled="assetBusy || deleting" @click="openShot(id)">{{ id }} <ChevronRight :size="14" /></button>
            </div>
          </details>
          <ShotCloudTest :key="`${book.book.id}/asset/${currentAsset.asset_id}`" :book-id="book.book.id"
            :shot-id="currentAsset.asset_id" :disabled="loading || assetBusy || deleting"
            :reference-generatable="currentAsset.reference_mode === 'generate' && !!currentAsset.reference_prompt.trim()"
            :has-reference-image="currentAsset.image_status !== 'missing'" asset @references-changed="refreshReferences" @use-generated-reference="useGeneratedReference" />
        </article>
      </div>
    </section>

    <section v-if="book && view === 'issues'" id="workspace-panel-issues" class="taf-list-scroll" role="tabpanel" tabindex="0" aria-labelledby="workspace-tab-issues">
      <div class="panel">
        <div class="heading issue-toolbar">
          <div class="subnav" role="group" aria-label="提醒类型">
            <template v-for="tab in issueTabs" :key="tab.id">
              <button v-if="tab.id !== 'other' || issueGroups.other.length" type="button"
                :aria-pressed="issueFilterType === tab.id" @click="issueFilterType = tab.id">
                {{ tab.label }} {{ tab.id === 'all' ? book.issues.length : issueGroups[tab.id].length }}
              </button>
            </template>
          </div>
          <SearchField v-model="issueQuery" class="shot-search" label="搜索审核提醒" placeholder="搜索编号或提醒内容" />
        </div>
        <p v-if="!matchingIssueGroups.length" class="empty" role="status">{{ book.issues.length ? '没有匹配的审核提醒。' : '此文档没有审核提醒。' }}</p>
        <details v-for="group in matchingIssueGroups" :key="`${issueFilterType}/${group.id}`" class="review-group"
          :open="group.id === 'shots' || issueFilterType !== 'all' || !!issueQuery.trim()">
          <summary>{{ group.label }}（{{ group.items.length }}）</summary>
          <ul class="review-list">
            <li v-for="issue in group.items" :key="issue.issue_order">
              <strong>{{ issue.object_id }}</strong><span>{{ issue.detail }}</span>
              <button v-if="group.id === 'shots'" type="button" :disabled="loading || saving || deleting"
                @click="openIssue(issue.object_id)">定位镜头 <ChevronRight :size="14" /></button>
            </li>
          </ul>
        </details>
      </div>
    </section>

    <section v-if="book && batchMode" id="workspace-panel-batch" class="taf-list-scroll batch-panel" role="tabpanel" tabindex="0" aria-labelledby="workspace-tab-batch">
      <p v-if="!batchDrawerOpen && (batchResult || batchRefreshError)" role="alert" class="batch-result">
        {{ batchResult || batchRefreshError }}
        <button v-if="batchRefreshError" type="button" @click="refreshBatches">重试</button>
      </p>
      <div class="batch-layout">
        <aside class="panel batch-library" aria-label="批量生成记录">
          <div class="heading"><h3>生成记录</h3><small>{{ batchHistory.length }} 个批次</small></div>
          <p v-if="!batchHasLoaded && !batchRefreshError" role="status">正在读取批次…</p>
          <p v-else-if="!batchHistory.length && !batchRefreshError" class="empty">暂无批量生成记录</p>
          <ul v-else class="batch-history">
            <li v-for="run in batchHistory" :key="run.id" :class="{ selected: batchId === run.id }">
              <button type="button" :aria-pressed="batchId === run.id" :disabled="batchBusy" @click="selectBatch(run.id)">
                <strong>{{ new Date(run.created_at * 1000).toLocaleString('zh-CN') }}</strong>
                <span class="badge" :class="{ 'status-success': run.status === 'succeeded', 'status-warning': run.paused || !!run.error }">{{ batchStatus(run) }}</span>
              </button>
              <button v-if="canPauseBatch(run)" type="button" class="batch-queue-action" :disabled="batchBusy || deleting"
                :aria-label="`${run.paused ? '继续' : '暂停'}批次 ${new Date(run.created_at * 1000).toLocaleString('zh-CN')}`"
                @click="changeBatch(run.paused ? 'resume' : 'pause', run.id)">{{ run.paused ? '继续' : '暂停' }}</button>
            </li>
          </ul>
        </aside>
        <article class="panel batch-monitor" aria-label="批次详情">
          <p v-if="!batchDetails && !batchRefreshError" class="empty" role="status">
            {{ batchId ? '正在读取批次详情…' : '创建批次后，可在这里查看进度与成片。' }}
          </p>
          <template v-if="batchDetails">
            <div class="batch-progress" role="group" aria-label="批次阶段进度">
              <div :class="{ current: !batchDetails.paused && batchDetails.status === 'images' }">
                <div class="batch-stage-summary"><span><strong>图片</strong>
                  <small v-if="batchDetails.image_elapsed_ms != null" title="累计已记录的 ComfyUI 执行时间，包含参考图">{{ batchTime(batchDetails.image_elapsed_ms) }}</small>
                </span><span>{{ batchCompleted.images }} / {{ batchDetails.items.length }}</span></div>
                <progress aria-label="图片生成进度" :value="batchCompleted.images" :max="batchDetails.items.length || 1" :class="{ complete: batchCompleted.images === batchDetails.items.length }" />
              </div>
              <div :class="{ current: !batchDetails.paused && batchDetails.status === 'videos' }">
                <div class="batch-stage-summary"><span><strong>视频</strong>
                  <small v-if="batchDetails.video_elapsed_ms != null" title="累计已记录的 ComfyUI 执行时间">{{ batchTime(batchDetails.video_elapsed_ms) }}</small>
                </span><span>{{ batchCompleted.videos }} / {{ batchDetails.items.length }}</span></div>
                <progress aria-label="视频生成进度" :value="batchCompleted.videos" :max="batchDetails.items.length || 1" :class="{ complete: batchCompleted.videos === batchDetails.items.length }" />
              </div>
              <div :class="{ current: batchDetails.status === 'merging' }">
                <div class="batch-stage-summary"><span><strong>合并</strong>
                  <small v-if="batchDetails.merge_elapsed_ms != null" title="本地视频合并用时">{{ batchTime(batchDetails.merge_elapsed_ms) }}</small>
                </span><span>{{ mergeStatus }}</span></div>
                <progress aria-label="合并进度" :value="batchDetails.status === 'merging' ? undefined : Number(batchDetails.status === 'succeeded')" :class="{ complete: batchDetails.status === 'succeeded' }" max="1" />
              </div>
            </div>
            <button v-if="batchDetails.status === 'failed' || (canPauseBatch(batchDetails) && !batchDetails.paused && batchDetails.has_recoverable_jobs)"
              type="button" :disabled="batchBusy || deleting" @click="changeBatch('resume')">
              {{ batchDetails.status === 'failed' ? '重试并继续' : '恢复查询和下载' }}
            </button>
            <p v-if="batchDetails.status === 'failed'" class="notice">继续原批次时保留已归档的图片和视频，从未完成的任务接着生成。</p>
            <p v-if="batchDetails.status === 'queued'" class="notice">
              {{ batchDetails.paused ? '已暂停，恢复后按队列顺序执行。' : '等待同一文档的前序批次结束及云端连接空闲。' }}
            </p>
            <p v-else-if="batchDetails.paused" class="notice">已开始提交或在云端运行的任务会继续处理并归档，剩余任务将在继续后执行。</p>
            <p v-if="batchDetails.merge_method" class="notice" role="status">
              {{ mergeDescription(batchDetails) }}
            </p>
            <p v-if="batchDetails.status === 'merging' && batchDetails.merge_warning" role="status">{{ batchDetails.merge_warning }}</p>
            <p v-if="batchDetails.error" role="alert">{{ batchDetails.error }}</p>
            <div v-if="['succeeded', 'merge_failed'].includes(batchDetails.status)" :key="batchDetails.id" class="batch-delivery">
              <div class="heading delivery-heading">
                <div><strong>合并成片</strong><small v-if="batchDetails.status === 'succeeded'">MP4 · 片长 {{ batchTime(batchDetails.duration_ms) }}</small>
                  <small v-else>合并失败，可调整选项后重试。</small></div>
                <a v-if="downloadLabel(batchDetails)" class="shot-primary" :href="mediaBatchVideoUrl(book.book.id, batchDetails.id)" download>
                  <ArrowDownToLine :size="16" /> {{ downloadLabel(batchDetails) }}
                </a>
              </div>
              <p v-if="batchDetails.cleaning" role="status">正在清理转码缓存…</p>
              <p v-else-if="batchDetails.cache_bytes === null" role="status">无法检查缓存，请确认归档路径和磁盘权限。</p>
              <p v-else-if="batchDetails.status === 'succeeded' && batchDetails.has_cache" role="status">
                成片已保存，仍有残留缓存。可在「重新合并」中清理。
              </p>
              <p v-if="batchDetails.status === 'succeeded' && batchDetails.video_available === false" role="status">成片暂不可用，请检查归档磁盘。</p>
              <details class="merge-options">
                <summary>{{ batchDetails.status === 'merge_failed' ? '重试合并' : '重新合并' }}</summary>
                <button v-if="batchDetails.has_cache ?? batchDetails.cache_bytes" type="button" :disabled="batchBusy || deleting || batchDetails.cleaning" @click="changeBatch('clear-cache')">
                  清理转码缓存{{ batchDetails.cache_bytes ? `（${(batchDetails.cache_bytes / 1048576).toFixed(1)} MiB）` : "及临时文件" }}
                </button>
                <label><input v-model="retryLowCpu" type="checkbox" :disabled="batchBusy || !!activeBatch"> 降低本地转码 CPU 占用</label>
                <small v-if="batchDetails.has_cache && retryLowCpu !== !!batchDetails.low_cpu">切换 CPU 模式后，重试转码会清理不匹配的镜头缓存并重新编码。</small>
                <label><input v-model="useLatestVideos" type="checkbox" :disabled="batchBusy || !!activeBatch"> 使用各镜头最新归档视频</label>
                <button type="button" :disabled="batchBusy || !!activeBatch || deleting || batchDetails.cleaning" @click="changeBatch('merge')">
                  {{ batchDetails.status === 'merge_failed' ? '重试合并' : '重新合并' }}
                </button>
              </details>
            </div>
            <div class="heading batch-table-heading">
              <h3 id="batch-table-title" class="batch-table-title">逐镜明细 <small>{{ batchDetails.items.length }} 镜</small></h3>
              <span v-if="productionLink?.batch_id === batchDetails.id" class="badge status-success">已关联视频制作 · {{ productionLink.title }}</span>
            </div>
            <div ref="batchTable" class="batch-table" role="region" aria-labelledby="batch-table-title" tabindex="0">
              <table>
                <thead><tr><th scope="col">镜头</th><th scope="col">图片状态</th><th scope="col">图片用时</th><th scope="col">视频状态</th><th scope="col">视频用时</th></tr></thead>
                <tbody>
                  <tr v-for="item in batchPageItems" :key="item.shot_id">
                    <td>
                      <button v-if="shotIds.has(item.shot_id)" type="button"
                        :disabled="deleting || loading || saving || assetBusy" @click="openShot(item.shot_id)">{{ item.shot_id }}</button>
                      <span v-else>{{ item.shot_id }}（已删除）</span>
                    </td>
                    <template v-for="(stage, index) in [item.image, item.video]" :key="index">
                      <td><span class="badge" :class="{ 'status-success': stage?.status === 'succeeded' || stage?.status === 'reused', 'status-warning': stage?.error }">
                        {{ index === 0 && item.reuse_shot_id && stage?.status === 'reused' ? `复用 ${item.reuse_shot_id}` : stage ? batchLabels[stage.status] || stage.status : '未开始' }}
                      </span><small v-if="stage?.error">{{ stage.error }}</small></td>
                      <td>{{ batchTime(stage?.elapsed_ms ?? null) }}</td>
                    </template>
                  </tr>
                </tbody>
              </table>
            </div>
            <nav v-if="batchPageCount > 1" class="heading pagination" aria-label="逐镜明细分页">
              <small>显示第 {{ (batchPage - 1) * batchPageSize + 1 }}–{{ Math.min(batchPage * batchPageSize, batchDetails.items.length) }} 镜</small>
              <form class="links" @submit.prevent="jumpToBatchPage">
                <button type="button" aria-label="批次明细上一页" :disabled="batchPage <= 1" @click="batchPage--"><ChevronLeft :size="16" /></button>
                <label>第 <input v-model="batchPageInput" type="text" inputmode="numeric" aria-label="跳转到指定页" /> / {{ batchPageCount }} 页</label>
                <button type="submit">跳转</button>
                <button type="button" aria-label="批次明细下一页" :disabled="batchPage >= batchPageCount" @click="batchPage++"><ChevronRight :size="16" /></button>
              </form>
            </nav>
          </template>
        </article>
      </div>
      <ShotBatchCreateDrawer
        v-if="batchDrawerOpen && book"
        ref="batchDrawerRef"
        :book="book"
        :busy="batchBusy"
        :asset-busy="assetBusy"
        :deleting="deleting"
        :dirty="dirty"
        :batch-has-loaded="batchHasLoaded"
        :batch-refresh-error="batchRefreshError"
        :batch-result="batchResult"
        :connection="batchConnection"
        :config-loading="batchConfigLoading"
        :config-error="batchConfigError"
        :production-link="productionLink"
        :production-link-loading="productionLinkLoading"
        :production-link-error="productionLinkError"
        @close="handleBatchDrawerClosed"
        @submit="createBatch"
        @open-resolution="openResolution"
        @retry-config="refreshBatchConfig"
        @retry-batches="refreshBatches"
        @retry-production-link="loadProductionLink"
        @clear-error="batchResult = ''"
      />
    </section>

    <div v-if="book" v-show="view === 'shots'" id="workspace-panel-shots" ref="shotViewport" role="tabpanel" tabindex="0" aria-labelledby="workspace-tab-shots" class="workspace-grid taf-list-scroll">
      <section class="panel shot-list" aria-labelledby="shot-list-title">
        <div class="heading"><h2 id="shot-list-title" ref="shotListHeading" tabindex="-1">镜头列表</h2><small>{{ filtered.length }} / {{ book.shots.length }} 镜</small></div>
        <div class="filters taf-toolbar">
          <SearchField v-model="query" class="shot-search" label="搜索镜头" placeholder="搜索编号或画面描述" />
          <select v-model="source" aria-label="视觉来源">
            <option value="">全部来源</option>
            <option v-for="(label, value) in sources" :key="value" :value="value">{{ label }}</option>
          </select>
          <label v-if="book.issues.length" class="check"><input v-model="issueFilter" type="checkbox"> 仅有提醒</label>
        </div>
        <div v-if="!filtered.length" class="empty">
          {{ book.shots.length ? '没有匹配的镜头' : '此文档没有镜头' }}
          <button v-if="book.shots.length" @click="resetFilters">清除筛选</button>
        </div>
        <div ref="shotRows" class="shot-rows">
          <button v-for="shot in visible" :key="shot.shot_id" class="shot-row" :class="{ selected: selected === shot.shot_id }"
            :aria-pressed="selected === shot.shot_id" :disabled="loading || saving || assetBusy || deleting" @click="openShot(shot.shot_id)">
            <span class="heading"><strong>{{ shot.shot_id }}</strong><small class="badge">{{ sources[shot.visual_source] }}</small></span>
            <span class="shot-description">{{ shot.visual_description || '未填写画面描述' }}</span>
            <span class="heading"><small>{{ time(shot.start_ms) }} · {{ shot.duration_ms / 1000 }} 秒</small>
              <small v-if="issueCounts.has(shot.shot_id)" class="warning-text">{{ issueCounts.get(shot.shot_id) }} 条提醒</small></span>
          </button>
        </div>
        <footer v-if="filtered.length" class="heading pagination">
          <button aria-label="上一页" :disabled="page <= 1" @click="page--"><ChevronLeft :size="17" /></button>
          <span>{{ (page - 1) * pageSize + 1 }}–{{ Math.min(page * pageSize, filtered.length) }} / {{ filtered.length }} 镜</span>
          <button aria-label="下一页" :disabled="page >= pages" @click="page++"><ChevronRight :size="17" /></button>
        </footer>
      </section>

      <section class="panel details-panel" aria-label="镜头详情">
        <p v-if="fetchingShot" role="status" class="empty">正在读取镜头…</p>
        <div v-else-if="!detail" class="empty">
          {{ selected ? '镜头读取失败' : '请选择镜头' }}
          <button v-if="selected" @click="openShot(selected)">重新读取</button>
        </div>
        <template v-if="detail && draft">
          <header class="shot-detail-header">
            <div class="heading">
              <h2 ref="shotHeading" tabindex="-1">{{ detail.shot.shot_id }}</h2>
              <div class="links">
                <button class="back-to-list" @click="returnToShotList">镜头列表</button>
                <button aria-label="上一镜" :disabled="shotIndex <= 0 || deleteBlocked" @click="moveShot(-1)"><ChevronLeft :size="17" /></button>
                <small v-if="shotIndex >= 0">{{ shotIndex + 1 }} / {{ filtered.length }}</small>
                <button aria-label="下一镜" :disabled="shotIndex < 0 || shotIndex >= filtered.length - 1 || deleteBlocked" @click="moveShot(1)"><ChevronRight :size="17" /></button>
                <details :key="detail.shot.shot_id" class="document-actions">
                  <summary class="action-trigger" aria-label="镜头操作" title="镜头操作"><MoreHorizontal :size="18" /></summary>
                  <button type="button" class="shot-danger" :disabled="deleteBlocked" @click="remove(detail.shot.shot_id)">删除镜头</button>
                </details>
              </div>
            </div>
            <div class="book-meta">
              <span class="badge">{{ sources[detail.shot.visual_source] }}</span>
              <span>{{ time(detail.shot.start_ms) }} – {{ time(detail.shot.end_ms) }}</span>
              <span>{{ detail.shot.duration_ms / 1000 }} 秒</span>
            </div>
          </header>

          <div class="shot-detail-grid">
            <div class="shot-edit">
              <div class="subnav" role="group" aria-label="镜头信息">
                <button :aria-pressed="shotTab === 'prompts'" @click="shotTab = 'prompts'">提示词与描述<span v-if="dirty" class="dirty-dot" title="有未保存修改"></span></button>
                <button :aria-pressed="shotTab === 'context'" @click="shotTab = 'context'">字幕与参考<span v-if="shotIssues.length" class="warning-text"> · {{ shotIssues.length }} 条提醒</span></button>
              </div>
              <form v-show="shotTab === 'prompts'" id="shot-editor" @submit.prevent="save">
                <label v-for="field in promptFields" :key="field.key" class="editor">
                  {{ field.label }}
                  <textarea v-model="draft[field.key]" :rows="field.rows" :placeholder="field.empty"
                    maxlength="32767" :disabled="saving || deleting" />
                </label>
                <details :key="detail.shot.shot_id" class="editor-note" :open="!!detail.shot.review_note">
                  <summary>审核备注</summary>
                  <label class="editor">
                    <textarea v-model="draft.review_note" aria-label="审核备注" rows="3" maxlength="32767" :disabled="saving || deleting" />
                  </label>
                </details>
              </form>
              <div v-show="shotTab === 'context'" class="shot-context">
                <button v-if="detail.shot.reuse_shot_id" :disabled="saving || loading" @click="openShot(detail.shot.reuse_shot_id)">
                  打开复用镜头 {{ detail.shot.reuse_shot_id }}
                </button>
                <h3>关联字幕（{{ detail.cues.length }}）</h3>
                <p v-if="!detail.cues.length" class="muted">没有关联字幕</p>
                <ul v-else class="issue-list cues"><li v-for="cue in detail.cues" :key="cue.cue_id"><small>{{ time(cue.start_ms) }}</small>{{ cue.text_original }}</li></ul>
                <h3>参考资产（{{ detail.references.length }}）</h3>
                <p v-if="!detail.references.length" class="muted">没有关联参考资产</p>
                <ul v-else class="reference-list">
                  <li v-for="asset in detail.references" :key="asset.asset_id">
                    <a v-if="asset.image_status !== 'missing'" :href="referenceImageUrl(book.book.id, asset)" target="_blank" rel="noopener">
                      <img class="reference-thumb" :src="referenceImageUrl(book.book.id, asset)" :alt="asset.display_name" loading="lazy">
                    </a>
                    <div><strong>{{ asset.display_name }} · {{ asset.variant_key }}</strong>
                      <p class="muted">{{ assetStatus[asset.image_status] }}{{ asset.usage_note ? ' · ' + asset.usage_note : '' }}</p>
                      <div class="links">
                        <button type="button" :aria-pressed="asset.required" :disabled="assetBusy || deleting" @click="toggleRequired(asset)">
                          {{ asset.required ? '必需参考 · 改为可选' : '可选参考 · 改为必需' }}
                        </button>
                        <button type="button" :disabled="assetBusy" @click="showAsset(asset.asset_id)">查看资产</button>
                      </div>
                    </div>
                  </li>
                </ul>
                <template v-if="shotIssues.length">
                  <h3>审核提醒（{{ shotIssues.length }}）</h3>
                  <ul class="issue-list"><li v-for="issue in shotIssues" :key="issue.issue_order">{{ issue.detail }}</li></ul>
                </template>
              </div>
            </div>

            <ShotCloudTest :key="`${book.book.id}/${selected}`" :book-id="book.book.id" :shot-id="selected"
              :reuse-shot-id="detail.shot.visual_source === 'reuse_shot' ? detail.shot.reuse_shot_id : ''"
              :disabled="dirty || saving || loading || assetBusy || batchBusy || deleting" :references="detail.references" :visible="view === 'shots'"
              @references-changed="refreshReferences" @open-reference="showAsset" />
          </div>
          <footer v-show="shotTab === 'prompts' || dirty" class="save-bar">
            <span role="status" :class="{ 'warning-text': dirty }">{{ dirty ? '有未保存的修改' : feedback }}</span>
            <div class="links">
              <button type="button" :disabled="!dirty || saving || deleting" @click="resetDraft">撤销修改</button>
              <button form="shot-editor" class="shot-primary" :disabled="!dirty || saving || loading || deleting">{{ saving ? '保存中…' : '保存更改' }}</button>
            </div>
          </footer>
        </template>
      </section>
    </div>
  </div>
</template>
<style scoped>
.shot-workspace { --storyboard-preview-width: 210px; max-width: 1560px; margin: 0 auto; color: var(--ink); font-size: 13px; container-type: inline-size; }
.shot-workspace.taf-list-view { width: 100%; }
.heading, .links, .book-meta, .save-bar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.heading { justify-content: space-between; }
.page-heading { margin-bottom: 10px; }
.book-heading { display: flex; align-items: flex-start; gap: 8px; flex: 1 1 240px; min-width: 0; }
.book-workspace-heading > .book-heading { flex-basis: 170px; }
.book-heading-text { min-width: 0; overflow-wrap: anywhere; }
.page-heading h1 { margin: 0 0 2px; font-size: 19px; }
h2 { margin: 0; font-size: 16px; }
h3 { font-size: 13.5px; }
p { line-height: 1.5; }
.page-heading p, .muted, small, .book-meta { color: var(--ink-soft); }
.page-heading p { margin: 0; }
.panel { min-width: 0; padding: 12px 14px; background: var(--surface); border: 1px solid var(--line); border-radius: 10px; }
.editor { font-weight: 600; }
.book-back { display: inline-flex; align-items: center; gap: 3px; min-height: 20px; margin-bottom: 2px; color: var(--primary); font-size: 12px; font-weight: 650; text-decoration: none; }
.book-back:hover { text-decoration: underline; }
.book-meta { gap: 4px 10px; font-size: 11.5px; }
button, .shot-primary, summary { cursor: pointer; }
button, .shot-primary { display: inline-flex; justify-content: center; align-items: center; gap: 5px; min-height: 30px; padding: 4px 9px; border: 1px solid var(--line); border-radius: 7px; background: var(--surface); color: inherit; font-size: 12.5px; }
button:hover:not(:disabled) { background: var(--surface-soft); border-color: var(--line-strong); }
button:disabled { opacity: .52; cursor: default; }
.shot-primary { background: var(--primary); border-color: var(--primary); color: #fff; text-decoration: none; font-weight: 650; }
.shot-primary:hover:not(:disabled) { background: var(--primary-hover); border-color: var(--primary-hover); color: #fff; }
.shot-danger { color: #a42335; }
.document-actions { position: relative; }
.resolution-link { font: inherit; color: var(--ink); background: var(--surface); border: 1px solid var(--line); border-radius: 6px; padding: 3px 8px; cursor: pointer; }
.resolution-size { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.resolution-size input, .rename-dialog select { box-sizing: border-box; width: 100%; padding: 8px; }
.rename-dialog {
  width: min(420px, calc(100% - 32px));
  box-sizing: border-box;
  padding: 24px;
  border: 1px solid var(--line);
  border-radius: 16px;
  background: var(--surface);
  color: var(--ink);
  box-shadow: 0 24px 64px rgba(15, 23, 42, 0.22);
}
.rename-dialog::backdrop {
  background: rgba(15, 23, 42, 0.4);
  backdrop-filter: blur(3px);
  -webkit-backdrop-filter: blur(3px);
}
.rename-dialog form { display: grid; gap: 12px; }
.rename-dialog h2 { margin: 0 0 4px; font-size: 20px; }
.rename-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 4px; }
.document-actions .action-trigger { display: grid; place-items: center; width: 36px; height: 36px; border: 1px solid var(--line); border-radius: 8px; color: var(--ink-soft); list-style: none; }
.document-actions[open] .action-trigger, .document-actions .action-trigger:hover { background: var(--surface-soft); }
.document-menu { position: absolute; right: 0; top: calc(100% + 4px); z-index: 3; width: min(320px, 66vw); padding: 12px; background: var(--surface); border: 1px solid var(--line); border-radius: 8px; box-shadow: var(--shadow-card); }
.document-menu dl { margin: 8px 0 12px; font-size: 13px; }
.document-menu dl > div + div { margin-top: 6px; }
.document-menu dt { color: var(--ink-soft); }
.document-menu dd { margin: 0; overflow-wrap: anywhere; }
.workspace-toolbar { display: flex; flex: 0 0 100%; align-items: center; gap: 8px; min-width: 0; }
.workspace-toolbar > button { flex: none; white-space: nowrap; }
.workspace-nav { display: flex; flex: 1; gap: 4px; min-width: 0; overflow-x: auto; scrollbar-width: thin; }
.workspace-nav button { flex: none; min-height: 30px; padding: 3px 9px; border: 0; border-radius: 7px; background: transparent; color: var(--ink-soft); font-size: 12.5px; font-weight: 600; white-space: nowrap; transition: background-color .14s ease, color .14s ease; }
.workspace-nav button:hover:not([aria-selected=true]) { background: var(--surface-soft); color: var(--ink); }
.workspace-nav button[aria-selected=true] { background: var(--primary-soft); color: var(--primary); }
.workspace-nav button:focus-visible { outline-offset: -2px; }
.subnav button[aria-pressed=true] { background: var(--primary-soft); border-color: #bdd1ff; color: #1747a7; }
.workspace-nav small { color: inherit; padding: 1px 5px; background: var(--surface-soft); border-radius: 6px; }
[role=tabpanel]:focus-visible { outline: 2px solid var(--primary); outline-offset: 2px; }
.workspace-grid { display: grid; grid-template-columns: minmax(200px, 250px) minmax(0, 1fr); gap: 10px; align-items: start; }
.shot-list { display: flex; flex-direction: column; gap: 8px; padding: 10px; }
.filters { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.filters select, .shot-search { flex: 1 1 130px; min-width: 0; }
select:not(.taf-release-filter), input:not([type=checkbox]), textarea { color: inherit; border: 1px solid var(--line-strong); border-radius: 8px; background: var(--surface); padding: 8px 10px; width: 100%; min-width: 0; font: inherit; }
:where(button, a, select, input, textarea, summary):focus-visible { outline: 2px solid var(--primary); outline-offset: 2px; }
.check { display: inline-flex; gap: 5px; align-items: center; font-size: 12px; }
.shot-rows { display: flex; flex-direction: column; overflow: auto; padding: 2px; }
.shot-row { flex: none; line-height: 1.3; width: 100%; display: grid; justify-content: stretch; gap: 2px; text-align: left; padding: 6px 9px; border-color: transparent; border-bottom-color: var(--line); }
.shot-row.selected { box-shadow: inset 3px 0 var(--primary); border-color: #bdd1ff; background: var(--primary-soft); }
.shot-description { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 1; overflow: hidden; overflow-wrap: anywhere; color: #39465a; font-size: 13px; }
.badge { border-radius: 5px; padding: 2px 5px; background: var(--surface-soft); color: var(--ink-soft); }
.warning-text { color: #87580e; }
.pagination { font-size: 12px; }
.details-panel { overflow-wrap: anywhere; container-type: inline-size; padding-bottom: 0; }
.shot-detail-header { padding-bottom: 13px; border-bottom: 1px solid var(--line); margin-bottom: 14px; }
.back-to-list { display: none; }
.shot-detail-header h2 { font-size: 22px; }
.shot-detail-grid { display: grid; grid-template-columns: minmax(0, 1fr); gap: 16px; align-items: start; }
.subnav { display: flex; flex-wrap: wrap; gap: 6px; }
.subnav button { font-size: 13px; }
.dirty-dot { width: 7px; height: 7px; border-radius: 50%; background: #ad6a00; }
.editor { display: grid; gap: 6px; margin-top: 12px; font-size: 13px; }
.editor-note { margin-top: 12px; color: var(--ink-soft); font-size: 13px; }
.editor textarea { resize: vertical; line-height: 1.5; font-weight: 400; background: var(--surface-soft); }
.save-bar { justify-content: space-between; margin: 14px -18px 0; padding: 10px 18px; border-top: 1px solid var(--line); border-radius: 0 0 12px 12px; background: var(--surface); position: sticky; bottom: 0; z-index: 3; }
.shot-context { padding-top: 12px; }
.reference-list, .issue-list { list-style: none; padding: 0; margin: 10px 0 0; }
.reference-list li, .issue-list li { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; border-top: 1px solid var(--line); padding: 10px 0; overflow-wrap: anywhere; }
.cues { max-height: 280px; overflow: auto; }
.reference-thumb { display: block; width: 100px; aspect-ratio: 16 / 10; object-fit: contain; background: var(--surface-soft); border-radius: 6px; }
.status-success, .workspace-nav .status-success { color: #17684f; background: #e8f5ee; }
.status-warning, .workspace-nav .status-warning { color: #89500a; background: #fff2db; }
.asset-layout, .batch-layout { display: grid; gap: 14px; align-items: start; }
.asset-list, .batch-library { padding: 14px; }
.asset-filters { display: grid; grid-template-columns: minmax(0, 1fr) minmax(116px, .55fr); align-items: center; gap: 8px; }
.asset-rows, .batch-history { list-style: none; padding: 0; margin: 12px 0 0; max-height: min(64vh, 620px); overflow: auto; }
.asset-row { width: 100%; display: flex; justify-content: start; gap: 10px; text-align: left; border-color: transparent; border-bottom-color: var(--line); padding: 9px 7px; }
.asset-row[aria-pressed=true] { background: var(--primary-soft); color: var(--primary); border-color: #bdd1ff; }
.asset-thumb { display: grid; place-items: center; flex: 0 0 52px; height: 52px; border-radius: 7px; background: var(--surface-soft); color: var(--ink-soft); overflow: hidden; }
.asset-thumb img { width: 100%; height: 100%; object-fit: cover; }
.asset-row-text { display: grid; flex: 1; gap: 2px; min-width: 0; overflow-wrap: anywhere; }
.asset-row-meta { display: flex; align-items: center; justify-content: space-between; gap: 3px 6px; flex-wrap: wrap; }
.asset-detail h3 { margin: 0 0 3px; font-size: 20px; overflow-wrap: anywhere; }
.asset-content { display: grid; grid-template-columns: minmax(0, 1.45fr) minmax(0, 1fr); align-items: start; gap: 16px; margin-top: 14px; }
.asset-info { overflow-wrap: anywhere; }
.asset-info p { margin: 6px 0 10px; color: var(--ink-soft); white-space: pre-wrap; }
.asset-preview { display: block; width: 100%; aspect-ratio: 16 / 9; object-fit: contain; background: #182131; border-radius: 8px; }
.empty-media { display: grid; place-content: center; justify-items: center; gap: 7px; color: var(--ink-soft); background: var(--surface-soft); }
.asset-upload { position: relative; }
.asset-upload:focus-within { outline: 2px solid var(--primary); outline-offset: 2px; }
.asset-upload input[type=file] { position: absolute; opacity: 0; inset: 0; cursor: inherit; }
.asset-upload:has(input:disabled) { opacity: .52; cursor: default; }
.disclosure { padding: 12px; border: 1px solid var(--line); border-radius: 8px; margin: 12px 0; }
.disclosure .links { margin-top: 8px; }
.issue-toolbar { margin-bottom: 12px; }
.issue-toolbar .shot-search { flex: 0 1 350px; }
.review-group { border: 1px solid var(--line); border-radius: 8px; margin-top: 9px; overflow: hidden; }
.review-group summary { padding: 11px 13px; background: var(--surface-soft); font-weight: 650; }
.review-list { padding: 0; margin: 0; list-style: none; }
.review-list li { display: grid; grid-template-columns: minmax(100px, .24fr) minmax(0, 1fr) auto; align-items: start; gap: 12px; padding: 13px; border-top: 1px solid var(--line); overflow-wrap: anywhere; }
.review-list span { white-space: pre-wrap; }
.batch-library h3, .batch-table-title { margin: 0; font-size: 16px; }
.batch-panel { display: flex; flex-direction: column; scrollbar-gutter: auto; }
.batch-panel > .batch-result { flex: none; margin: 0 0 8px; }
.batch-layout { flex: 1 0 0; align-items: stretch; grid-template-rows: auto minmax(auto, 1fr); }
.batch-library { display: flex; flex-direction: column; min-height: 0; max-height: 156px; }
.batch-library > .heading { flex: none; }
.batch-history { min-height: 0; max-height: none; margin-top: 8px; }
.batch-history li { display: flex; align-items: end; border: 1px solid var(--line); border-radius: 8px; }
.batch-history li.selected { background: var(--primary-soft); color: var(--primary); border-color: #bdd1ff; }
.batch-history li > button:first-child { display: grid; flex: 1; min-width: 0; justify-items: start; justify-content: stretch; text-align: left; gap: 4px; padding: 7px 9px; border-color: transparent; background: transparent; overflow-wrap: anywhere; }
.batch-history li > button:first-child:hover:not(:disabled) { background: var(--surface-soft); }
.batch-queue-action { flex: none; min-height: 28px; margin: 0 6px 6px 0; padding: 3px 8px; font-size: 12px; }
.batch-history li + li { margin-top: 5px; }
.batch-monitor { display: flex; flex-direction: column; gap: 8px; padding: 14px; }
.batch-monitor > :not(.batch-table) { flex: none; }
.batch-monitor > button { align-self: flex-start; }
.batch-monitor > p { margin: 0; overflow-wrap: anywhere; }
.batch-progress { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; }
.batch-progress > div { display: grid; align-content: space-between; gap: 5px; padding: 7px 9px; background: var(--surface-soft); border: 1px solid var(--line); border-radius: 8px; min-width: 0; }
.batch-progress > .current { background: var(--primary-soft); border-color: #bdd1ff; }
.batch-stage-summary, .batch-stage-summary > span:first-child { display: flex; align-items: baseline; flex-wrap: wrap; gap: 2px 6px; font-variant-numeric: tabular-nums; }
.batch-stage-summary { justify-content: space-between; font-size: 13px; }
.batch-stage-summary > span:last-child { white-space: nowrap; }
progress { width: 100%; height: 8px; accent-color: var(--primary); }
progress.complete { accent-color: #218162; }
.batch-delivery { padding: 8px 10px; background: var(--primary-soft); border: 1px solid #d6e4ff; border-radius: 8px; }
.delivery-heading small { display: block; margin-top: 4px; }
.merge-options { margin-top: 8px; }
.merge-options summary { width: fit-content; color: var(--primary); }
.merge-options label { display: block; margin: 9px 0; }
.merge-options input[type=file] { display: block; margin-top: 4px; }
.batch-table-title small { margin-inline-start: 4px; font-weight: 400; }
.batch-table-heading > .badge { overflow-wrap: anywhere; }
.batch-table { flex: 1 1 0; min-height: 112px; overflow: auto; overscroll-behavior: contain; border: 1px solid var(--line); border-radius: 8px; }
.batch-table table { width: 100%; min-width: 470px; border-spacing: 0; text-align: left; }
.batch-table th, .batch-table td { border-bottom: 1px solid var(--line); padding: 6px 9px; vertical-align: top; }
.batch-table tr:last-child td { border-bottom: 0; }
.batch-table th { position: sticky; top: 0; z-index: 1; background: var(--surface-soft); }
.batch-table small { display: block; overflow-wrap: anywhere; }
.batch-table td button { color: var(--primary); border-color: transparent; padding: 0; min-height: 24px; }
.batch-monitor .pagination, .batch-monitor .pagination .links { gap: 4px 8px; }
.batch-monitor .pagination button { min-height: 30px; padding: 3px 8px; }
.batch-monitor .pagination input { box-sizing: border-box; width: 44px; min-height: 30px; padding: 3px; border: 1px solid var(--line); border-radius: 6px; background: var(--surface); color: inherit; text-align: center; }
@container (min-width: 810px) {
  .asset-layout { grid-template-columns: minmax(270px, 1fr) minmax(0, 1.95fr); }
  .batch-layout { grid-template-columns: minmax(225px, .33fr) minmax(0, 1fr); grid-template-rows: minmax(auto, 1fr); }
  .batch-library { align-self: start; max-height: 100%; }
}
.notice, .shot-error, .batch-result { padding: 10px 12px; border-radius: 8px; overflow-wrap: anywhere; white-space: pre-wrap; }
.notice { background: var(--primary-soft); }
.shot-error, .batch-result { color: #a42335; background: #fff0f2; }
.empty { padding: 10px; color: var(--ink-soft); }
@container (min-width: 730px) {
  .shot-detail-grid { grid-template-columns: minmax(0, 1.08fr) minmax(0, 1fr); }
  .shot-detail-grid > :last-child { border-left: 1px solid var(--line); padding-left: 16px; }
}
@container (min-width: 691px) {
  .workspace-grid {
    grid-template-rows: minmax(0, 1fr);
    align-items: stretch;
    overflow: clip;
    scrollbar-gutter: auto;
  }
  .shot-list, .details-panel { min-height: 0; min-width: 0; }
  .details-panel { display: flex; flex-direction: column; }
  .shot-list > :not(.shot-rows), .details-panel > :not(.shot-detail-grid) { flex-shrink: 0; }
  .shot-rows, .shot-detail-grid {
    min-height: 0;
    overflow: auto;
    overscroll-behavior: contain;
    scrollbar-gutter: stable;
  }
  .shot-detail-grid { margin: -3px; padding: 3px; }
  .save-bar { position: static; }
}
@container (max-width: 690px) {
  .workspace-grid, .asset-content { grid-template-columns: minmax(0, 1fr); }
  .shot-rows { max-height: 230px; }
  .review-list li { grid-template-columns: minmax(0, 1fr); gap: 5px; }
  .review-list button { justify-self: start; }
  .back-to-list { display: inline-flex; }
}
@container (max-width: 420px) {
  .asset-filters { grid-template-columns: minmax(0, 1fr); }
  .batch-progress { grid-template-columns: minmax(0, 1fr); }
}
.ai-generate-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--primary-soft);
  color: var(--primary);
  font-size: 11px;
  font-weight: 700;
  line-height: 1;
}
</style>
