<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ArrowDownToLine, ChevronLeft, ChevronRight, Clapperboard, FileSpreadsheet, Images, ListChecks, Plus, Search, Workflow } from 'lucide-vue-next'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router'
import ShotCloudTest from '../components/common/ShotCloudTest.vue'
import { ApiError } from '../api/client'
import { confirmAction } from '../services/feedback'
import {
  createMediaBatch, deleteBook, deleteShot, getBook, getDefaultShotConnection, getMediaBatch, getShot, listBookAssets, listBooks,
  listMediaBatches, mediaBatchVideoUrl, referenceImageUrl,
  saveShot, setReferenceRequirement, updateMediaBatch, uploadBatchNarration, uploadReference, type AssetWithDependencies, type BookAsset,
  type BookDetails, type MediaBatch, type MediaBatchDetails, type Reference, type ShotBook,
  type ShotDetails, type ShotFields, type ShotImageConnection,
} from '../api/shotBooks'

const sources = { generate_image: '生成图片', source_asset: '外部素材', reuse_shot: '复用镜头' }
const fields: { key: keyof ShotFields; label: string; rows: number; empty?: string }[] = [
  { key: 'image_prompt', label: '图片生成提示词', rows: 4, empty: '此镜头未填写图片生成提示词' },
  { key: 'motion_prompt', label: '视频生成提示词', rows: 4, empty: '此镜头未填写视频生成提示词' },
  { key: 'negative_prompt', label: '图片负向提示词', rows: 2, empty: '此镜头未填写图片负向提示词' },
  { key: 'visual_description', label: '画面描述', rows: 3 },
  { key: 'review_note', label: '审核备注', rows: 3 },
]
const route = useRoute()
const router = useRouter()
const books = ref<ShotBook[]>([])
const book = ref<BookDetails>()
const bookQuery = ref('')
const pageHeading = ref<HTMLElement>()
const bookId = computed(() => typeof route.query.book === 'string' ? route.query.book : '')
const matchingBooks = computed(() => {
  const term = bookQuery.value.trim().toLowerCase()
  return books.value.filter(item => [item.project_title, item.workbook_name, item.source_name]
    .some(value => value.toLowerCase().includes(term)))
})
const assets = ref<AssetWithDependencies[]>([])
const assetId = ref('')
const assetBusy = ref(false)
const assetError = ref('')
const currentAsset = computed(() => assets.value.find(asset => asset.asset_id === assetId.value))
const orderedAssets = computed(() => [...assets.value].sort((left, right) =>
  Number(left.image_status !== 'missing') - Number(right.image_status !== 'missing') ||
  right.required_by.length - left.required_by.length))
const availableCount = computed(() => assets.value.filter(asset => asset.image_status !== 'missing').length)
const assetStatus = { missing: '缺少参考图', review: '已有参考图', approved: '已有参考图' }
const view = ref<'shots' | 'assets' | 'batch' | 'issues'>('shots')
const shotTab = ref<'prompts' | 'context'>('prompts')
const batchMode = computed(() => view.value === 'batch')
const batchQuery = ref('')
const batchMatches = computed(() => {
  const term = batchQuery.value.trim().toLowerCase()
  return (book.value?.shots || []).filter(shot =>
    [shot.shot_id, shot.visual_description].some(value => value.toLowerCase().includes(term)))
})
const batchSelection = computed(() => new Set(batchShots.value))
const allBatchMatchesSelected = computed(() => !!batchMatches.value.length &&
  batchMatches.value.every(shot => batchSelection.value.has(shot.shot_id)))

function toggleBatchMatches() {
  const ids = batchMatches.value.map(shot => shot.shot_id)
  if (allBatchMatchesSelected.value) {
    const matches = new Set(ids)
    batchShots.value = batchShots.value.filter(id => !matches.has(id))
  } else {
    batchShots.value = [...new Set([...batchShots.value, ...ids])]
  }
}
const batchBusy = ref(false)
const batchConnection = ref<ShotImageConnection | null>(null)
const batchConfigLoading = ref(false)
const batchConfigError = ref('')
let batchConfigRequest = 0
const batchScope = ref<'all' | 'selected'>('all')
const batchShots = ref<string[]>([])
const batchNarrationFile = ref<File>()
const mergeNarrationFile = ref<File>()
const useLatestVideos = ref(false)
let uploadedNarration: { bookId: string; batchId?: string; file: File; id: string } | undefined
const batchHistory = ref<MediaBatch[]>([])
const batchId = ref('')
const batchDetails = ref<MediaBatchDetails>()
const batchRefreshError = ref('')
const batchResult = ref('')
const activeBatch = computed(() => batchHistory.value.find(item =>
  ['images', 'videos', 'merge_pending', 'merging'].includes(item.status)))
const canPauseBatch = computed(() => ['images', 'videos', 'merge_pending'].includes(batchDetails.value?.status || ''))
const batchCount = computed(() => batchScope.value === 'all' ? book.value?.shots.length || 0 : batchShots.value.length)
const canAddBatchNarration = computed(() => batchCount.value > 0 && batchCount.value === book.value?.shots.length)
const canAddMergeNarration = computed(() => !!batchDetails.value?.items.length &&
  batchDetails.value.items.length === book.value?.shots.length &&
  batchDetails.value.items.every(item => shotIds.value.has(item.shot_id)))
const batchCompleted = computed(() => (batchDetails.value?.items || []).reduce((counts, item) => ({
  images: counts.images + Number(item.image?.status === 'succeeded'),
  videos: counts.videos + Number(item.video?.status === 'succeeded'),
}), { images: 0, videos: 0 }))
const batchLabels: Record<string, string> = {
  images: '生成图片', videos: '生成视频', merge_pending: '等待合并', merging: '正在合并',
  succeeded: '已完成', failed: '失败', merge_failed: '合并失败', batch_skipped: '已停止', cancelled: '已终止',
  pending: '排队中', waiting_references: '准备参考图', submitting: '提交中', remote: '云端生成中',
  downloading: '归档中', waiting_remote: '等待恢复查询', waiting_download: '等待恢复下载',
  submission_unknown: '提交状态未知', closed: '已人工结束',
}
function batchStatus(batch: MediaBatch) {
  return batch.paused ? '已暂停' : batchLabels[batch.status]
}
let batchRequestId = ''
let batchTimer: number | undefined
let batchRefresh = 0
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
const deleteBlocked = computed(() => loading.value || fetchingShot.value || saving.value
  || assetBusy.value || batchBusy.value || deleting.value)
const deleteFeedback = ref('')
const feedback = ref('')
const error = ref('')
const pageSize = 25
const shotIndex = computed(() => filtered.value.findIndex(shot => shot.shot_id === selected.value))
const issueCounts = computed(() => {
  const counts = new Map<string, number>()
  for (const issue of book.value?.issues || []) counts.set(issue.object_id, (counts.get(issue.object_id) || 0) + 1)
  return counts
})
const issueFilter = ref(false)
const shotIds = computed(() => new Set(book.value?.shots.map(shot => shot.shot_id)))
const batchBlock = computed(() => {
  if (activeBatch.value) return activeBatch.value.paused
    ? '已有暂停的批次，可在生成记录中继续。'
    : '已有批次正在运行，请在生成记录中查看进度。'
  if (dirty.value) return '请先回到镜头工作台保存修改。'
  if (batchConfigLoading.value) return '正在读取云端生成配置…'
  if (batchConfigError.value) return '无法读取云端生成配置。'
  if (!batchConnection.value?.image_workflow_path || !batchConnection.value.video_configured)
    return '批量生成需要默认连接及其图片和视频工作流。'
  if (!batchCount.value) return '请选择要生成的镜头。'
  return ''
})
const batchHasLoaded = ref(false)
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
const shotIssues = computed(() => book.value?.issues.filter(issue => issue.object_id === selected.value) || [])

watch([query, source, issueFilter], () => { page.value = 1 }, { flush: 'sync' })
watch(pages, count => { page.value = Math.min(page.value, count) })
watch(canAddBatchNarration, allowed => { if (!allowed) batchNarrationFile.value = undefined })
watch(batchId, () => { mergeNarrationFile.value = undefined; useLatestVideos.value = false })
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
onBeforeRouteLeave(() => !saving.value && !assetBusy.value && !batchBusy.value && !deleting.value && confirmDiscard())
onBeforeRouteUpdate((to, from) => to.query.book === from.query.book || (!deleteBlocked.value && confirmDiscard()))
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
onMounted(async () => {
  await refresh()
  if (!disposed) void pollBatches()
})
onBeforeUnmount(() => {
  disposed = true
  window.clearTimeout(batchTimer)
})

function confirmDiscard() {
  return !dirty.value || confirmAction({
    title: '有未保存的镜头修改',
    description: '继续会丢弃当前镜头的修改。',
    confirmText: '放弃修改并继续',
    tone: 'warning',
  })
}

function time(ms: number) {
  return [Math.floor(ms / 3600000), Math.floor(ms / 60000) % 60, Math.floor(ms / 1000) % 60]
    .map(value => String(value).padStart(2, '0')).join(':') + '.' + String(ms % 1000).padStart(3, '0')
}

async function refresh() {
  loading.value = true
  error.value = ''
  try {
    books.value = await listBooks()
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
    if (disposed) return
    book.value = data
    assets.value = inventory
    assetId.value = orderedAssets.value[0]?.asset_id || ''
    assetError.value = ''
    view.value = 'shots'
    batchHasLoaded.value = false
    batchQuery.value = ''
    batchScope.value = 'all'
    batchShots.value = []
    batchNarrationFile.value = undefined
    uploadedNarration = undefined
    batchHistory.value = []
    batchDetails.value = undefined
    batchId.value = ''
    batchRequestId = ''
    batchRefreshError.value = ''
    batchResult.value = ''
    query.value = ''
    source.value = ''
    issueFilter.value = false
    page.value = 1
    await openShot(data.shots[0]?.shot_id || '', true)
  } catch (reason) {
    error.value = (reason as Error).message
  }
}

async function setView(next: typeof view.value) {
  view.value = next
  if (next === 'batch') await Promise.all([refreshBatchConfig(), refreshBatches()])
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

async function refreshBatchConfig() {
  const request = ++batchConfigRequest
  batchConfigLoading.value = true
  batchConfigError.value = ''
  try {
    const connection = await getDefaultShotConnection()
    if (!disposed && request === batchConfigRequest) batchConnection.value = connection
  } catch (reason) {
    if (!disposed && request === batchConfigRequest) batchConfigError.value = (reason as Error).message
  } finally {
    if (request === batchConfigRequest) batchConfigLoading.value = false
  }
}

async function refreshBatches() {
  const bookId = book.value?.book.id
  if (!bookId) return
  const request = ++batchRefresh
  const current = () => !disposed && request === batchRefresh && book.value?.book.id === bookId
  try {
    const history = await listMediaBatches(bookId)
    if (!current()) return
    batchHistory.value = history
    const id = batchId.value || history[0]?.id
    batchHasLoaded.value = true
    batchRefreshError.value = ''
    if (id && batchMode.value) {
      batchId.value = id
      const result = await getMediaBatch(bookId, id)
      if (current() && batchId.value === id) batchDetails.value = result
    }
  } catch (reason) {
    if (current()) batchRefreshError.value = (reason as Error).message
  }
}

async function pollBatches() {
  await refreshBatches()
  if (!disposed) batchTimer = window.setTimeout(() => void pollBatches(), 3000)
}

function selectedFile(event: Event) {
  return (event.target as HTMLInputElement).files?.[0]
}

async function narrationId(bookId: string, file?: File, batchId?: string) {
  if (!file) return undefined
  if (uploadedNarration?.bookId === bookId && uploadedNarration.file === file && uploadedNarration.batchId === batchId) {
    return uploadedNarration.id
  }
  const { id } = await uploadBatchNarration(bookId, file, batchId)
  uploadedNarration = { bookId, batchId, file, id }
  return id
}

async function submitBatch() {
  if (!book.value || deleting.value || batchBusy.value || assetBusy.value || !batchHasLoaded.value || batchRefreshError.value || batchBlock.value) return
  const bookId = book.value.book.id
  batchBusy.value = true
  batchResult.value = ''
  try {
    batchRequestId ||= crypto.randomUUID()
    const batch = await createMediaBatch(bookId, {
      request_id: batchRequestId,
      shot_ids: batchScope.value === 'selected' ? batchShots.value : undefined,
      narration_id: await narrationId(bookId, batchNarrationFile.value),
    })
    if (book.value?.book.id !== bookId) return
    batchRequestId = ''
    batchId.value = batch.id
    batchDetails.value = undefined
    await refreshBatches()
  } catch (reason) {
    batchResult.value = (reason as Error).message
  } finally {
    batchBusy.value = false
  }
}

async function changeBatch(action: 'pause' | 'resume' | 'merge') {
  if (!book.value || !batchDetails.value || batchBusy.value || deleting.value) return
  batchBusy.value = true
  batchResult.value = ''
  try {
    const bookId = book.value.book.id
    const id = batchDetails.value.id
    const useLatest = useLatestVideos.value
    const input = action === 'merge' ? {
      narration_id: await narrationId(bookId, mergeNarrationFile.value, id),
      use_latest_videos: useLatest,
    } : undefined
    const updated = await updateMediaBatch(bookId, id, action, input)
    if (book.value?.book.id !== bookId) return
    if (action === 'merge' && batchId.value === id) {
      mergeNarrationFile.value = undefined
      useLatestVideos.value = false
    }
    batchHistory.value = batchHistory.value.map(item => item.id === updated.id ? updated : item)
    if (batchDetails.value?.id === updated.id) batchDetails.value = { ...batchDetails.value, ...updated }
    await refreshBatches()
  } catch (reason) {
    batchResult.value = (reason as Error).message
  } finally {
    batchBusy.value = false
  }
}

function batchTime(ms: number | null) {
  return ms == null ? '—' : time(Math.floor(ms / 100) * 100).slice(0, -2)
}

function showAsset(id: string) {
  assetId.value = id
  assetError.value = ''
  view.value = 'assets'
}

function updateAsset(state: BookAsset) {
  const asset = assets.value.find(item => item.asset_id === state.asset_id)
  const reference = detail.value?.references.find(item => item.asset_id === state.asset_id)
  if (asset) Object.assign(asset, state)
  if (reference) Object.assign(reference, state)
}

async function pickReferenceFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file || !book.value || !currentAsset.value || assetBusy.value || deleting.value) return
  assetBusy.value = true
  assetError.value = ''
  try {
    const asset = await uploadReference(book.value.book.id, currentAsset.value.asset_id, file)
    inventoryRequest++
    updateAsset(asset)
  } catch (reason) {
    assetError.value = (reason as Error).message
  } finally {
    assetBusy.value = false
  }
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
  const bounds = heading?.getBoundingClientRect()
  if (bounds && (bounds.top < 0 || bounds.bottom > window.innerHeight - 64)) {
    heading?.focus({ preventScroll: true })
    heading?.scrollIntoView({ block: 'start' })
  }
}

async function openIssue(id: string) {
  await openShot(id)
  if (view.value === 'shots' && detail.value?.shot.shot_id === id) shotTab.value = 'context'
}

function returnToShotList() {
  shotListHeading.value?.focus()
  shotListHeading.value?.scrollIntoView({ block: 'start' })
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
    detail: `删除后无法撤销。本地文件会保留。${unsaved}`,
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
      batchShots.value = batchShots.value.filter(shot => shot !== shotId)
      detail.value = undefined
      draft.value = undefined
      selected.value = ''
      const next = book.value.shots[index] || book.value.shots[index - 1]
      await Promise.all([openShot(next?.shot_id || '', true), refreshReferences(), refreshBatches()])
    } else {
      books.value = books.value.filter(item => item.id !== id)
      book.value = undefined
      detail.value = undefined
      draft.value = undefined
      selected.value = ''
      removedBook = true
    }
    deleteFeedback.value = shotId ? `已删除镜头 ${shotId}` : '已删除分镜文档'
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
</script>

<template>
  <div class="shot-workspace">
    <RouterLink v-if="bookId" class="book-back" :to="{ path: '/shot-books' }">
      <ChevronLeft :size="17" /> 返回分镜文档列表
    </RouterLink>
    <header class="heading page-heading taf-view-heading">
      <div>
        <h1 ref="pageHeading" tabindex="-1">{{ book?.book.project_title || (bookId ? '分镜文档' : '分镜管理') }}</h1>
        <p v-if="!bookId">导入分镜工作簿，逐镜编辑提示词并生成素材。</p>
        <p v-if="book" class="book-meta">
          <span>{{ book.book.workbook_name }}</span>
          <span v-if="book.book.source_name">{{ book.book.source_name }}</span>
          <span v-if="book.book.aspect_ratio">{{ book.book.aspect_ratio }}</span>
          <span>{{ book.shots.length }} 镜</span>
        </p>
      </div>
      <RouterLink v-if="!bookId" class="shot-primary" :to="{ path: '/shot-books/import' }">
        <Plus :size="17" /> 导入分镜
      </RouterLink>
      <details v-if="book" class="document-actions">
        <summary>文档操作</summary>
        <button type="button" class="shot-danger" :disabled="deleteBlocked" @click="remove()">删除分镜文档</button>
      </details>
    </header>
    <p v-if="loading" class="notice" role="status">正在读取分镜…</p>
    <p v-if="deleting || deleteFeedback" class="notice" role="status">{{ deleting ? '正在删除…' : deleteFeedback }}</p>
    <p v-if="error" role="alert" class="shot-error">{{ error }}</p>
    <button v-if="error && !book && !loading" @click="refresh">重新读取</button>
    <section v-if="!bookId && !loading && !error && !books.length" class="panel empty-library">
      <FileSpreadsheet :size="32" />
      <h2>还没有分镜文档</h2>
      <p>导入 Excel 工作簿后，即可逐镜编辑提示词和生成素材。</p>
    </section>

    <section v-if="!bookId && books.length" class="panel book-library" aria-labelledby="book-library-title">
      <div class="heading">
        <h2 id="book-library-title">分镜文档 <small>{{ matchingBooks.length }} / {{ books.length }}</small></h2>
        <label class="book-search">
          <Search :size="16" aria-hidden="true" />
          <input v-model="bookQuery" type="search" aria-label="搜索分镜文档" placeholder="搜索标题、文件名或来源">
        </label>
      </div>
      <ul v-if="matchingBooks.length" class="book-list">
        <li v-for="item in matchingBooks" :key="item.id">
          <RouterLink class="book-row" :to="{ path: '/shot-books', query: { book: item.id } }">
            <FileSpreadsheet class="book-icon" :size="20" aria-hidden="true" />
            <span class="book-row-text">
              <strong>{{ item.project_title }}</strong>
              <small class="book-meta">
                <span>{{ item.workbook_name }}</span>
                <span v-if="item.source_name">{{ item.source_name }}</span>
                <span v-if="item.aspect_ratio">{{ item.aspect_ratio }}</span>
              </small>
            </span>
            <ChevronRight class="book-chevron" :size="18" aria-hidden="true" />
          </RouterLink>
        </li>
      </ul>
      <p v-else class="empty" role="status">没有匹配的分镜文档。</p>
    </section>

    <nav v-if="book" class="workspace-nav" aria-label="分镜工作区">
      <button :aria-pressed="view === 'shots'" @click="setView('shots')"><Clapperboard :size="17" /> 镜头工作台</button>
      <button :aria-pressed="view === 'assets'" @click="setView('assets')"><Images :size="17" /> 参考资产 <small>{{ availableCount }}/{{ assets.length }}</small></button>
      <button :aria-pressed="view === 'batch'" @click="setView('batch')"><Workflow :size="17" /> 批量生成 <small v-if="activeBatch">{{ activeBatch.paused ? '已暂停' : '运行中' }}</small></button>
      <button :aria-pressed="view === 'issues'" @click="setView('issues')"><ListChecks :size="17" /> 审核提醒 <small>{{ book.issues.length }}</small></button>
    </nav>

    <section v-if="book && view === 'assets'" class="panel asset-panel" aria-labelledby="asset-title">
      <h2 id="asset-title">参考资产</h2>
      <p v-if="assetError" class="shot-error" role="alert">{{ assetError }}</p>
      <p v-if="!assets.length" class="empty">此文档没有参考资产。</p>
      <template v-else>
        <label class="editor">资产版本
          <select v-model="assetId" :disabled="assetBusy || loading" @change="assetError = ''">
            <option v-for="asset in orderedAssets" :key="asset.asset_id" :value="asset.asset_id">
              {{ asset.display_name }} · {{ asset.variant_key }} · {{ assetStatus[asset.image_status] }} · {{ asset.required_by.length }} 镜必需
            </option>
          </select>
        </label>
        <div v-if="currentAsset" class="asset-content">
          <a v-if="currentAsset.image_status !== 'missing'" :href="referenceImageUrl(book.book.id, currentAsset)" target="_blank" rel="noopener">
            <img class="asset-preview" :src="referenceImageUrl(book.book.id, currentAsset)" :alt="currentAsset.display_name">
          </a>
          <div v-else class="asset-preview empty-media"><Images :size="28" /> 缺少参考图</div>
          <div>
            <h3>{{ currentAsset.display_name }} · {{ currentAsset.variant_key }}</h3>
            <p v-if="currentAsset.reference_prompt || currentAsset.source_note">{{ currentAsset.reference_prompt || currentAsset.source_note }}</p>
            <label class="editor">{{ currentAsset.image_status === 'missing' ? '导入参考图' : '替换参考图' }}
              <input type="file" accept="image/png,image/jpeg,image/webp" :disabled="assetBusy || loading || deleting" @change="pickReferenceFile">
            </label>
            <p v-if="assetBusy" role="status">正在处理参考图…</p>
            <details v-if="currentAsset.required_by.length" class="disclosure">
              <summary>必需参考的镜头（{{ currentAsset.required_by.length }}）</summary>
              <div class="links">
                <button v-for="id in currentAsset.required_by" :key="id" @click="openShot(id)">{{ id }}</button>
              </div>
            </details>
          </div>
        </div>
        <ShotCloudTest v-if="currentAsset" :key="`${book.book.id}/asset/${currentAsset.asset_id}`"
          :book-id="book.book.id" :shot-id="currentAsset.asset_id" :disabled="loading || assetBusy || deleting"
          asset @references-changed="refreshReferences" />
      </template>
    </section>

    <section v-if="book && view === 'issues'" class="panel" aria-labelledby="issues-title">
      <h2 id="issues-title">审核提醒</h2>
      <p v-if="!book.issues.length" class="empty">此文档没有审核提醒。</p>
      <ul v-else class="issue-list">
        <li v-for="issue in book.issues" :key="issue.issue_order">
          <button v-if="shotIds.has(issue.object_id)" :disabled="loading || saving || deleting"
            @click="openIssue(issue.object_id)">{{ issue.object_id }} <ChevronRight :size="14" /></button>
          <strong v-else>{{ issue.object_id }}</strong>
          <span>{{ issue.detail }}</span>
        </li>
      </ul>
    </section>

    <div v-if="book && batchMode" class="batch-layout" :class="{ 'batch-running': activeBatch }">
      <section class="panel batch-panel" aria-label="批量生成配置">
        <form class="batch-controls" @submit.prevent="submitBatch">
          <h2>创建批次</h2>
          <fieldset :disabled="batchBusy">
            <label>生成范围
              <select v-model="batchScope">
                <option value="all">全部分镜（{{ book.shots.length }} 镜）</option>
                <option value="selected">选择镜头（{{ batchShots.length }} 镜）</option>
              </select>
            </label>
          </fieldset>
          <div v-if="batchScope === 'selected'" class="batch-picker">
            <div class="filters">
              <input v-model="batchQuery" type="search" aria-label="搜索批次镜头" placeholder="搜索编号或画面描述">
              <button type="button" :disabled="batchBusy || !batchMatches.length" @click="toggleBatchMatches">
                {{ allBatchMatchesSelected ? '取消选择匹配镜头' : '选择全部匹配镜头' }}
              </button>
              <button type="button" :disabled="batchBusy || !batchShots.length" @click="batchShots = []">清空选择</button>
            </div>
            <p v-if="!batchMatches.length" class="empty">没有匹配的镜头</p>
            <div v-else class="batch-options">
              <label v-for="shot in batchMatches" :key="shot.shot_id">
                <input v-model="batchShots" type="checkbox" :value="shot.shot_id" :disabled="batchBusy">
                <strong>{{ shot.shot_id }}</strong><span>{{ shot.visual_description }}</span>
              </label>
            </div>
          </div>
          <label v-if="canAddBatchNarration">完整配音（可选）
            <input type="file" accept="audio/*,.wav,.mp3,.m4a,.flac,.ogg,.aac" :disabled="batchBusy"
              @change="batchNarrationFile = selectedFile($event)">
          </label>
          <p>图片全部归档后生成视频。合并时按分镜裁切至 30 fps，上传完整配音后用它作为成片音轨。</p>
          <p v-if="canAddBatchNarration">配音比末镜最多长 1 秒时，用末帧补齐片尾。</p>
          <p v-if="batchBlock" class="notice">
            {{ batchConfigError || batchBlock }}
            <button v-if="batchConfigError" type="button" @click="refreshBatchConfig">重试</button>
            <RouterLink v-else-if="!batchConfigLoading && (!batchConnection?.image_workflow_path || !batchConnection?.video_configured)"
              to="/cloud-gpu#comfyui">前往云 GPU 平台</RouterLink>
          </p>
          <button type="submit" class="shot-primary"
            :disabled="batchBusy || assetBusy || deleting || !batchHasLoaded || !!batchRefreshError || !!batchBlock">
            开始生成 {{ batchCount }} 镜
          </button>
        </form>
        <p v-if="batchResult || batchRefreshError" role="alert" class="batch-result">{{ batchResult || batchRefreshError }}</p>
      </section>
      <section class="panel batch-monitor" aria-label="批量生成记录">
        <h2>生成记录</h2>
        <p v-if="!batchHasLoaded && !batchRefreshError" role="status">正在读取批次…</p>
        <p v-else-if="!batchHistory.length && !batchRefreshError" class="empty">暂无批量生成记录</p>
        <label v-if="batchHistory.length" class="batch-history">批量生成记录
          <select v-model="batchId" @change="batchDetails = undefined; refreshBatches()">
            <option v-for="run in batchHistory" :key="run.id" :value="run.id">
              {{ new Date(run.created_at * 1000).toLocaleString('zh-CN') }} · {{ batchStatus(run) }}
            </option>
          </select>
        </label>
        <template v-if="batchDetails">
          <div class="batch-overview">
            <div class="heading"><strong role="status">{{ batchStatus(batchDetails) }}</strong>
              <small>总用时 {{ batchTime(batchDetails.elapsed_ms) }}
                <span v-if="batchDetails.merge_elapsed_ms != null"> · 合并 {{ batchTime(batchDetails.merge_elapsed_ms) }}</span>
              </small>
            </div>
            <div class="batch-progress">
              <label>图片 {{ batchCompleted.images }} / {{ batchDetails.items.length }}
                <progress :value="batchCompleted.images" :max="batchDetails.items.length || 1" />
              </label>
              <label>视频 {{ batchCompleted.videos }} / {{ batchDetails.items.length }}
                <progress :value="batchCompleted.videos" :max="batchDetails.items.length || 1" />
              </label>
            </div>
          </div>
          <button v-if="canPauseBatch" type="button" :disabled="batchBusy || deleting"
            @click="changeBatch(batchDetails.paused ? 'resume' : 'pause')">
            {{ batchDetails.paused ? '继续生成' : '暂停生成' }}
          </button>
          <p v-if="batchDetails.paused" class="notice">已开始提交或在云端运行的任务会继续处理并归档，剩余任务将在继续后执行。</p>
          <p v-if="batchDetails.error" role="alert">{{ batchDetails.error }}</p>
          <div v-if="['succeeded', 'merge_failed'].includes(batchDetails.status)" :key="batchDetails.id">
            <label v-if="canAddMergeNarration">{{ batchDetails.has_narration ? '替换完整配音（可选）' : '添加完整配音（可选）' }}
              <input type="file" accept="audio/*,.wav,.mp3,.m4a,.flac,.ogg,.aac" :disabled="batchBusy || !!activeBatch"
                @change="mergeNarrationFile = selectedFile($event)">
            </label>
            <label><input v-model="useLatestVideos" type="checkbox" :disabled="batchBusy || !!activeBatch"> 使用各镜头最新归档视频</label>
            <button type="button" :disabled="batchBusy || !!activeBatch || deleting" @click="changeBatch('merge')">
              {{ batchDetails.status === 'merge_failed' ? '重试合并' : '重新合并' }}
            </button>
          </div>
          <a v-if="batchDetails.status === 'succeeded'" class="shot-primary" :href="mediaBatchVideoUrl(book.book.id, batchDetails.id)" download>
            <ArrowDownToLine :size="16" /> 下载合并 MP4 · 片长 {{ batchTime(batchDetails.duration_ms) }}
          </a>
          <div class="batch-table">
            <table>
              <thead><tr><th scope="col">镜头</th><th scope="col">图片状态 / 用时</th><th scope="col">视频状态 / 用时</th></tr></thead>
              <tbody>
                <tr v-for="item in batchDetails.items" :key="item.shot_id">
                  <td>
                    <button v-if="shotIds.has(item.shot_id)" type="button"
                      :disabled="deleting || loading || saving || assetBusy" @click="openShot(item.shot_id)">{{ item.shot_id }}</button>
                    <span v-else>{{ item.shot_id }}（已删除）</span>
                  </td>
                  <td v-for="(stage, index) in [item.image, item.video]" :key="index">
                    {{ stage ? batchLabels[stage.status] || stage.status : '未开始' }} · {{ batchTime(stage?.elapsed_ms ?? null) }}
                    <small v-if="stage?.error">{{ stage.error }}</small>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>

      </section>
    </div>

    <div v-if="book" v-show="view === 'shots'" class="workspace-grid">
      <section class="panel shot-list" aria-labelledby="shot-list-title">
        <div class="heading"><h2 id="shot-list-title" ref="shotListHeading" tabindex="-1">镜头列表</h2><small>{{ filtered.length }} / {{ book.shots.length }} 镜</small></div>
        <div class="filters">
          <label class="shot-search"><Search :size="16" />
            <input v-model="query" type="search" aria-label="搜索镜头" placeholder="搜索编号或画面描述">
          </label>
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
        <footer v-if="pages > 1" class="heading pagination">
          <button aria-label="上一页" :disabled="page <= 1" @click="page--"><ChevronLeft :size="17" /></button>
          <span>第 {{ page }} / {{ pages }} 页</span>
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
                <button aria-label="下一镜" :disabled="shotIndex < 0 || shotIndex >= filtered.length - 1 || deleteBlocked" @click="moveShot(1)"><ChevronRight :size="17" /></button>
                <details class="document-actions">
                  <summary>镜头操作</summary>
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
              <form v-show="shotTab === 'prompts'" @submit.prevent="save">
                <label v-for="field in fields" :key="field.key" class="editor">
                  {{ field.label }}
                  <textarea v-model="draft[field.key]" :rows="field.rows" :placeholder="field.empty"
                    maxlength="32767" :disabled="saving || deleting" />
                </label>
                <div class="save-bar">
                  <button class="shot-primary" :disabled="!dirty || saving || loading || deleting">{{ saving ? '保存中…' : '保存更改' }}</button>
                  <span role="status" :class="{ 'warning-text': dirty }">{{ dirty ? '有未保存的修改' : feedback }}</span>
                </div>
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
              :disabled="dirty || saving || loading || assetBusy || batchBusy || deleting" :references="detail.references" :visible="view === 'shots'"
              @references-changed="refreshReferences" />
          </div>
        </template>
      </section>
    </div>
  </div>
</template>
<style scoped>
.shot-workspace { max-width: 1560px; margin: 0 auto; color: var(--ink); font-size: 14px; container-type: inline-size; }
.heading, .links, .book-meta, .save-bar { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.heading { justify-content: space-between; }
.page-heading { margin-bottom: 18px; }
.page-heading > div { flex: 1 1 260px; min-width: 0; overflow-wrap: anywhere; }
.page-heading h1 { margin: 0 0 5px; font-size: 28px; }
h2 { margin: 0; font-size: 18px; }
h3 { font-size: 14px; }
p { line-height: 1.6; }
.page-heading p, .muted, small, .book-meta { color: var(--ink-soft); }
.page-heading p { margin: 0; }
.panel { min-width: 0; padding: 18px; background: var(--surface); border: 1px solid var(--line); border-radius: 13px; box-shadow: var(--shadow-card); }
.editor, .batch-controls label, .batch-history { font-weight: 600; }
.book-back { display: inline-flex; align-items: center; gap: 4px; margin-bottom: 12px; color: var(--primary); text-decoration: none; }
.book-back:hover { text-decoration: underline; }
.book-meta { gap: 4px 12px; font-size: 12px; }
.book-library h2 small { margin-left: 5px; font-weight: 400; }
.book-search { display: flex; position: relative; align-items: center; flex: 0 1 280px; }
.book-search svg { position: absolute; left: 10px; color: var(--ink-soft); pointer-events: none; }
.book-search input[type=search] { padding-left: 33px; }
.book-list { list-style: none; padding: 0; margin: 12px 0 0; }
.book-list li { border-top: 1px solid var(--line); }
.book-row { display: flex; align-items: center; gap: 12px; padding: 12px 8px; border-radius: 8px; color: var(--ink); text-decoration: none; }
.book-row:hover { background: var(--surface-soft); }
.book-row-text { display: grid; gap: 4px; flex: 1; min-width: 0; overflow-wrap: anywhere; }
.book-icon, .book-chevron { flex: none; color: var(--ink-soft); }
.book-icon { color: var(--primary); }
button, .shot-primary, summary { cursor: pointer; }
button, .shot-primary { display: inline-flex; justify-content: center; align-items: center; gap: 6px; min-height: 36px; padding: 6px 11px; border: 1px solid var(--line); border-radius: 8px; background: var(--surface); color: inherit; }
button:hover:not(:disabled) { background: var(--surface-soft); border-color: var(--line-strong); }
button:disabled { opacity: .52; cursor: default; }
.shot-primary { background: var(--primary); border-color: var(--primary); color: #fff; text-decoration: none; font-weight: 650; }
.shot-primary:hover:not(:disabled) { background: var(--primary-hover); border-color: var(--primary-hover); color: #fff; }
.shot-danger { color: #a42335; }
.document-actions { position: relative; }
.document-actions summary { font-size: 13px; color: var(--ink-soft); white-space: nowrap; padding: 7px 2px; }
.document-actions button { position: absolute; right: 0; top: 100%; z-index: 3; white-space: nowrap; box-shadow: var(--shadow-card); }
.workspace-nav { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 16px; }
.workspace-nav button { padding: 8px 12px; font-weight: 600; }
.workspace-nav button[aria-pressed=true], .subnav button[aria-pressed=true] { background: var(--primary-soft); border-color: #bdd1ff; color: #1747a7; }
.workspace-nav small { color: inherit; padding: 1px 5px; background: var(--surface-soft); border-radius: 6px; }
.workspace-grid { display: grid; grid-template-columns: minmax(220px, 290px) minmax(0, 1fr); gap: 14px; align-items: start; }
.shot-list { display: flex; flex-direction: column; gap: 12px; padding: 14px; }
.filters { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.filters select, .shot-search { flex: 1 1 130px; min-width: 0; }
.shot-search { display: flex; position: relative; align-items: center; flex-basis: 100%; }
.shot-search svg { position: absolute; left: 10px; color: var(--ink-soft); pointer-events: none; }
.shot-search input[type=search] { padding-left: 33px; }
select, input:not([type=checkbox]), textarea { color: inherit; border: 1px solid var(--line-strong); border-radius: 8px; background: var(--surface); padding: 8px 10px; width: 100%; min-width: 0; font: inherit; }
:where(button, a, select, input, textarea, summary):focus-visible { outline: 2px solid var(--primary); outline-offset: 2px; }
.check { display: inline-flex; gap: 5px; align-items: center; font-size: 12px; }
.shot-rows { display: grid; gap: 5px; overflow: auto; max-height: min(58vh, 630px); padding: 2px; }
.shot-row { width: 100%; display: grid; justify-content: stretch; gap: 5px; text-align: left; padding: 9px; }
.shot-row.selected { box-shadow: inset 3px 0 var(--primary); border-color: #bdd1ff; background: var(--primary-soft); }
.shot-description { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; overflow-wrap: anywhere; color: #39465a; font-size: 13px; }
.badge { border-radius: 5px; padding: 2px 5px; background: var(--surface-soft); color: var(--ink-soft); }
.warning-text { color: #87580e; }
.pagination { font-size: 12px; }
.details-panel { overflow-wrap: anywhere; container-type: inline-size; }
.shot-detail-header { padding-bottom: 13px; border-bottom: 1px solid var(--line); margin-bottom: 14px; }
.back-to-list { display: none; }
#shot-list-title { scroll-margin-top: 12px; }
.shot-detail-header h2 { font-size: 22px; scroll-margin-top: 20px; }
.shot-detail-grid { display: grid; grid-template-columns: minmax(0, 1fr); gap: 16px; align-items: start; }
.subnav { display: flex; flex-wrap: wrap; gap: 6px; }
.subnav button { font-size: 13px; }
.dirty-dot { width: 7px; height: 7px; border-radius: 50%; background: #ad6a00; }
.editor { display: grid; gap: 6px; margin-top: 12px; font-size: 13px; }
.editor textarea { resize: vertical; line-height: 1.55; font-weight: 400; }
.save-bar { margin-top: 14px; padding: 9px 0; background: var(--surface); position: sticky; bottom: 0; z-index: 1; }
.shot-context { padding-top: 12px; }
.reference-list, .issue-list { list-style: none; padding: 0; margin: 10px 0 0; }
.reference-list li, .issue-list li { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; border-top: 1px solid var(--line); padding: 10px 0; overflow-wrap: anywhere; }
.cues { max-height: 280px; overflow: auto; }
.reference-thumb { display: block; width: 100px; aspect-ratio: 16 / 10; object-fit: contain; background: var(--surface-soft); border-radius: 6px; }
.asset-content { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); align-items: start; gap: 18px; margin-top: 14px; }
.asset-content h3 { margin-top: 0; overflow-wrap: anywhere; }
.asset-preview { display: block; width: 100%; aspect-ratio: 16 / 9; object-fit: contain; background: var(--surface-soft); border-radius: 10px; }
.empty-media { display: grid; place-content: center; justify-items: center; gap: 7px; color: var(--ink-soft); }
.disclosure, .batch-picker, .batch-overview { padding: 12px; border: 1px solid var(--line); border-radius: 9px; margin-top: 12px; }
.disclosure .links { margin-top: 8px; }
.batch-controls fieldset { border: 0; padding: 0; margin: 12px 0; display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 225px), 1fr)); gap: 12px; }
.batch-controls label, .batch-history, .batch-progress label { display: grid; gap: 5px; min-width: 0; }
.batch-picker .filters input { flex: 1 1 180px; }
.batch-options { max-height: 260px; overflow: auto; margin-top: 8px; }
.batch-options label { display: flex; align-items: baseline; gap: 8px; padding: 7px 2px; border-top: 1px solid var(--line); font-weight: 400; overflow-wrap: anywhere; }
.batch-options strong { flex-shrink: 0; }
.batch-layout { display: grid; gap: 14px; align-items: start; }
.batch-running .batch-monitor { grid-row: 1; }
@container (min-width: 1050px) {
  .batch-layout { grid-template-columns: minmax(320px, .9fr) minmax(0, 1.1fr); }
  .batch-running { grid-template-columns: minmax(0, 1.1fr) minmax(320px, .9fr); }
  .batch-running .batch-monitor { grid-column: 1; }
  .batch-running .batch-panel { grid-column: 2; grid-row: 1; }
}
.batch-history { max-width: 480px; margin-top: 12px; }
.batch-overview { margin-bottom: 10px; background: var(--surface-soft); }
.batch-progress { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; margin-top: 8px; }
progress { width: 100%; accent-color: var(--primary); }
.batch-table { overflow: auto; max-height: 380px; margin-top: 12px; border: 1px solid var(--line); border-radius: 9px; }
.batch-table table { width: 100%; min-width: 360px; border-collapse: collapse; text-align: left; }
.batch-table th, .batch-table td { border-bottom: 1px solid var(--line); padding: 8px; vertical-align: top; }
.batch-table th { position: sticky; top: 0; background: var(--surface-soft); }
.batch-table small { display: block; overflow-wrap: anywhere; }
.notice, .shot-error, .batch-result { padding: 10px 12px; border-radius: 8px; overflow-wrap: anywhere; white-space: pre-wrap; }
.notice { background: var(--primary-soft); }
.shot-error, .batch-result { color: #a42335; background: #fff0f2; }
.empty { padding: 10px; color: var(--ink-soft); }
.empty-library { display: grid; justify-items: center; text-align: center; padding: 40px 14px; gap: 12px; }
.empty-library > svg { color: var(--primary); }
.empty-library p { margin: 0; color: var(--ink-soft); }
@container (min-width: 740px) { .shot-detail-grid { grid-template-columns: minmax(0, 1.05fr) minmax(0, 1fr); } }
@container (min-width: 691px) { .shot-list { position: sticky; top: 12px; } }
@container (max-width: 690px) {
  .workspace-grid, .asset-content { grid-template-columns: minmax(0, 1fr); }
  .shot-rows { max-height: 230px; }
  .save-bar { position: static; }
  .back-to-list { display: inline-flex; }
}
</style>
