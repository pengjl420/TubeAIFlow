<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import ShotCloudTest from '../components/common/ShotCloudTest.vue'
import { ApiError } from '../api/client'
import {
  createMediaBatch, deleteBook, deleteShot, getBook, getMediaBatch, getShot, listBookAssets, listBooks,
  listMediaBatches, listShotImageConnections, mediaBatchVideoUrl, referenceImageUrl, retryMediaMerge,
  saveShot, setReferenceRequirement, uploadReference, type AssetWithDependencies, type BookAsset,
  type BookDetails, type MediaBatch, type MediaBatchDetails, type Reference, type ShotBook,
  type ShotDetails, type ShotFields, type ShotImageConnection,
} from '../api/shotBooks'

const sources = { generate_image: '生成图片', source_asset: '外部素材', reuse_shot: '复用镜头' }
const fields: { key: keyof ShotFields; label: string; rows: number; empty?: string }[] = [
  { key: 'image_prompt', label: '图片生成提示词', rows: 5, empty: '此镜头未填写图片生成提示词' },
  { key: 'motion_prompt', label: '视频生成提示词', rows: 5, empty: '此镜头未填写视频生成提示词' },
  { key: 'negative_prompt', label: '图片负向提示词', rows: 2, empty: '此镜头未填写图片负向提示词' },
  { key: 'visual_description', label: '画面描述', rows: 3 },
  { key: 'review_note', label: '审核备注', rows: 3 },
]
const route = useRoute()
const router = useRouter()
const books = ref<ShotBook[]>([])
const book = ref<BookDetails>()
const assets = ref<AssetWithDependencies[]>([])
const assetPanel = ref<HTMLDetailsElement>()
const assetPanelOpen = ref(false)
const assetId = ref('')
const assetBusy = ref(false)
const assetError = ref('')
const currentAsset = computed(() => assets.value.find(asset => asset.asset_id === assetId.value))
const orderedAssets = computed(() => [...assets.value].sort((left, right) =>
  Number(left.image_status !== 'missing') - Number(right.image_status !== 'missing') ||
  right.required_by.length - left.required_by.length))
const availableCount = computed(() => assets.value.filter(asset => asset.image_status !== 'missing').length)
const assetStatus = { missing: '缺少参考图', review: '已有参考图', approved: '已有参考图' }
const batchMode = ref(false)
const batchBusy = ref(false)
const batchPort = ref(0)
const batchConnections = ref<ShotImageConnection[]>([])
const batchConnection = computed(() => batchConnections.value.find(item => item.port === batchPort.value))
const batchScope = ref<'all' | 'selected'>('all')
const batchShots = ref<string[]>([])
const batchImage = ref<'preset' | 'custom'>('preset')
const batchImageFile = ref<File>()
const batchPositive = ref('')
const batchNegative = ref('')
const batchOutput = ref('')
const batchReferences = ref('')
const batchHistory = ref<MediaBatch[]>([])
const batchId = ref('')
const batchDetails = ref<MediaBatchDetails>()
const batchRefreshError = ref('')
const batchResult = ref('')
const activeBatch = computed(() => batchHistory.value.find(item =>
  ['images', 'videos', 'merge_pending', 'merging'].includes(item.status)))
const batchCount = computed(() => batchScope.value === 'all' ? book.value?.shots.length || 0 : batchShots.value.length)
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
let batchRequestId = ''
let batchTimer: number | undefined
let batchRefresh = 0
let disposed = false
const detail = ref<ShotDetails>()
const draft = ref<ShotFields>()
const shotHeading = ref<HTMLElement>()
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
let detailRequest = 0
let inventoryRequest = 0

async function refreshReferences() {
  const id = book.value?.book.id
  if (!id) return
  const request = ++inventoryRequest
  try {
    const inventory = await listBookAssets(id)
    if (book.value?.book.id !== id || request !== inventoryRequest) return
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
    [shot.shot_id, String(shot.shot_order), shot.visual_description].some(value => value.toLowerCase().includes(term)),
  )
})
const pages = computed(() => Math.max(1, Math.ceil(filtered.value.length / pageSize)))
const visible = computed(() => filtered.value.slice((page.value - 1) * pageSize, page.value * pageSize))
const dirty = computed(() => fields.some(({ key }) => draft.value?.[key] !== detail.value?.shot[key]))
const shotIssues = computed(() => book.value?.issues.filter(issue => issue.object_id === selected.value) || [])

watch([query, source], () => { page.value = 1 })
watch(pages, count => { page.value = Math.min(page.value, count) })
onBeforeRouteLeave(() => !saving.value && !batchBusy.value && !deleting.value && confirmDiscard())
onMounted(async () => {
  await refresh()
  if (!disposed) void pollBatches()
})
onBeforeUnmount(() => {
  disposed = true
  window.clearTimeout(batchTimer)
})

function confirmDiscard() {
  return !dirty.value || window.confirm('当前镜头有未保存的更改，是否放弃？')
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
    const id = books.value.find(item => item.id === route.query.book)?.id || books.value[0]?.id
    if (id) await openBook(id)
  } catch (reason) {
    error.value = (reason as Error).message
  } finally {
    loading.value = false
  }
}

async function openBook(id: string) {
  error.value = ''
  try {
    const [data, inventory] = await Promise.all([getBook(id), listBookAssets(id)])
    detailRequest++
    detail.value = undefined
    draft.value = undefined
    selected.value = ''
    fetchingShot.value = false
    book.value = data
    assets.value = inventory
    assetId.value = orderedAssets.value[0]?.asset_id || ''
    assetError.value = ''
    batchMode.value = false
    batchScope.value = 'all'
    batchShots.value = []
    batchHistory.value = []
    batchDetails.value = undefined
    batchId.value = ''
    batchRequestId = ''
    batchRefreshError.value = ''
    batchResult.value = ''
    query.value = ''
    source.value = ''
    page.value = 1
    await router.replace({ query: { book: id } })
    await openShot(data.shots[0]?.shot_id || '', true)
  } catch (reason) {
    error.value = (reason as Error).message
  }
}

async function pickBook(event: Event) {
  const control = event.target as HTMLSelectElement
  const id = control.value
  if (deleting.value || saving.value || assetBusy.value || batchBusy.value || !confirmDiscard()) {
    control.value = book.value?.book.id || ''
    return
  }
  loading.value = true
  await openBook(id)
  control.value = book.value?.book.id || ''
  loading.value = false
}

async function openBatch() {
  batchMode.value = !batchMode.value
  if (!batchMode.value) return
  batchResult.value = ''
  await Promise.all([refreshBatchConnections(), refreshBatches()])
}

async function refreshBatchConnections(port?: number) {
  if (!batchMode.value) return
  try {
    batchConnections.value = (await listShotImageConnections()).filter(item => item.video_configured)
    if (port && batchConnections.value.some(item => item.port === port)) batchPort.value = port
    else if (!batchConnection.value) batchPort.value = batchConnections.value[0]?.port || 0
  } catch (reason) {
    batchResult.value = (reason as Error).message
  }
}

async function refreshBatches() {
  const bookId = book.value?.book.id
  if (!bookId || !batchMode.value) return
  const request = ++batchRefresh
  const current = () => !disposed && request === batchRefresh && book.value?.book.id === bookId && batchMode.value
  try {
    const history = await listMediaBatches(bookId)
    if (!current()) return
    batchHistory.value = history
    const id = batchId.value || history[0]?.id
    if (id) {
      batchId.value = id
      const result = await getMediaBatch(bookId, id)
      if (current() && batchId.value === id) batchDetails.value = result
    }
    if (current()) batchRefreshError.value = ''
  } catch (reason) {
    if (current()) batchRefreshError.value = (reason as Error).message
  }
}

async function pollBatches() {
  await refreshBatches()
  if (!disposed) batchTimer = window.setTimeout(() => void pollBatches(), 3000)
}

async function submitBatch() {
  if (!book.value || deleting.value || batchBusy.value || dirty.value || !batchPort.value || activeBatch.value || !batchCount.value) return
  const bookId = book.value.book.id
  batchBusy.value = true
  batchResult.value = ''
  try {
    const file = batchImageFile.value
    if (batchImage.value === 'custom' && (!file || file.size > 2 * 1024 * 1024)) {
      throw new Error('请选择不超过 2 MB 的图片 API 工作流 JSON。')
    }
    const image = batchImage.value === 'custom' && file ? {
      workflow: await file.text(), positive_node: batchPositive.value, negative_node: batchNegative.value,
      output_node: batchOutput.value, reference_nodes: batchReferences.value.split(/[\s,，]+/).filter(Boolean),
    } : {}
    batchRequestId ||= crypto.randomUUID()
    const batch = await createMediaBatch(bookId, {
      ...image, port: batchPort.value, request_id: batchRequestId,
      shot_ids: batchScope.value === 'selected' ? batchShots.value : undefined,
    })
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

async function retryBatchMerge() {
  if (!book.value || !batchDetails.value || batchBusy.value || deleting.value) return
  batchBusy.value = true
  batchResult.value = ''
  try {
    await retryMediaMerge(book.value.book.id, batchDetails.value.id)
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
  if (assetPanel.value) {
    assetPanel.value.open = true
    assetPanel.value.scrollIntoView({ block: 'nearest' })
  }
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
  if (!book.value || !id || saving.value || assetBusy.value || (!discard && (deleting.value || !confirmDiscard()))) return
  const request = ++detailRequest
  selected.value = id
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
      const heading = shotHeading.value
      const bounds = heading?.getBoundingClientRect()
      if (bounds && (bounds.top < 0 || bounds.bottom > window.innerHeight)) {
        heading?.scrollIntoView({ block: 'start' })
      }
    }
  } catch (reason) {
    if (request === detailRequest) error.value = (reason as Error).message
  } finally {
    if (request === detailRequest) fetchingShot.value = false
  }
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
  if (!window.confirm(`${message}\n\n删除后无法撤销。本地文件会保留。${unsaved}`)) return

  deleting.value = true
  deleteFeedback.value = ''
  error.value = ''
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
      if (!window.confirm(`要终止关联任务并继续删除吗？${batchNotice}\n\n如果无法确认云端任务已停止，删除仍会完成，并提示你在 ComfyUI 中核对。`)) return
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
      batchMode.value = false
      await router.replace({ query: {} })
      if (books.value.length) await openBook(books.value[0].id)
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
}
</script>

<template>
  <div class="shot-workspace">
    <header class="heading">
      <h1>分镜管理</h1>
      <RouterLink class="shot-primary" to="/shot-books/import">导入分镜</RouterLink>
    </header>
    <p v-if="loading" role="status">正在读取分镜…</p>
    <p v-if="deleting || deleteFeedback" role="status">{{ deleting ? '正在删除…' : deleteFeedback }}</p>
    <p v-if="error" role="alert" class="shot-error">{{ error }}</p>
    <button v-if="error && !book && !loading" @click="refresh">重新读取</button>
    <section v-if="!loading && !error && !books.length" class="panel">
      <h2>还没有分镜文档</h2>
      <p>导入一份 Excel 分镜生产文档，开始按视频管理镜头。</p>
    </section>
    <section v-if="books.length" class="panel book-header">
      <label>视频<select :value="book?.book.id || ''" :disabled="deleting || loading || saving || assetBusy || batchBusy" @change="pickBook">
        <option v-if="!book" value="" disabled>选择视频</option>
        <option v-for="item in books" :key="item.id" :value="item.id">{{ item.project_title }} · {{ item.workbook_name }}</option>
      </select></label>
      <template v-if="book">
        <button type="button" class="shot-danger" :disabled="deleteBlocked" @click="remove()">删除分镜文档</button>
        <p>{{ book.book.source_name }} · {{ book.book.aspect_ratio }} · {{ book.shots.length }} 个镜头 · {{ book.issues.length }} 条审核提醒</p>
        <details v-if="book.issues.length">
          <summary>查看全部审核提醒</summary>
          <ul class="issue-list"><li v-for="issue in book.issues" :key="issue.issue_order">
            <button v-if="book.shots.some(shot => shot.shot_id === issue.object_id)" :disabled="loading || saving" @click="openShot(issue.object_id)">{{ issue.object_id }}</button>
            <span v-else>{{ issue.object_id }}</span> · {{ issue.detail }}
          </li></ul>
        </details>
      </template>
    </section>
    <details v-if="book && assets.length" ref="assetPanel" class="panel asset-panel"
      @toggle="assetPanelOpen = ($event.target as HTMLDetailsElement).open">
      <summary>参考资产 · {{ availableCount }}/{{ assets.length }} 已有参考图</summary>
      <label class="editor">资产版本
        <select v-model="assetId" :disabled="assetBusy || loading" @change="assetError = ''">
          <option v-for="asset in orderedAssets" :key="asset.asset_id" :value="asset.asset_id">
            {{ asset.display_name }} · {{ asset.variant_key }} · {{ assetStatus[asset.image_status] }} · {{ asset.required_by.length }} 镜必需
          </option>
        </select>
      </label>
      <template v-if="currentAsset">
        <p v-if="currentAsset.reference_prompt || currentAsset.source_note">{{ currentAsset.reference_prompt || currentAsset.source_note }}</p>
        <a v-if="currentAsset.image_status !== 'missing'" :href="referenceImageUrl(book.book.id, currentAsset)" target="_blank" rel="noopener">
          <img class="reference-thumb" :src="referenceImageUrl(book.book.id, currentAsset)" :alt="currentAsset.display_name">
        </a>
        <label class="editor">导入参考图
          <input type="file" accept="image/png,image/jpeg,image/webp" :disabled="assetBusy || loading" @change="pickReferenceFile">
        </label>
        <p v-if="assetError" class="shot-error" role="alert">{{ assetError }}</p>
        <ShotCloudTest v-if="assetPanelOpen"
          :key="`${book.book.id}/asset/${currentAsset.asset_id}`" :book-id="book.book.id" :shot-id="currentAsset.asset_id"
          :disabled="loading || assetBusy" asset @references-changed="refreshReferences" />
      </template>
    </details>
    <section v-if="book" class="panel batch-panel" aria-label="分镜批量生成">
      <button type="button" :disabled="batchBusy" :aria-expanded="batchMode" @click="openBatch">批量生成图片和视频</button>
      <template v-if="batchMode">
        <form class="batch-controls" @submit.prevent="submitBatch">
          <fieldset :disabled="batchBusy">
            <label>生成范围
              <select v-model="batchScope">
                <option value="all">全部分镜（{{ book.shots.length }} 镜）</option>
                <option value="selected">从镜头列表勾选（{{ batchShots.length }} 镜）</option>
              </select>
            </label>
            <label>图片工作流
              <select v-model="batchImage">
                <option value="preset">FLUX.3 Klein · 1280 × 720</option>
                <option value="custom">自定义 API JSON</option>
              </select>
            </label>
            <template v-if="batchImage === 'custom'">
              <label>图片 API 工作流 JSON
                <input type="file" accept=".json,application/json" :required="!batchImageFile"
                  @change="batchImageFile = ($event.target as HTMLInputElement).files?.[0]">
                <small v-if="batchImageFile">{{ batchImageFile.name }}</small>
              </label>
              <label>图片正向提示词节点<input v-model.trim="batchPositive" required></label>
              <label>图片负向提示词节点（可选）<input v-model.trim="batchNegative"></label>
              <label>图片正式输出节点<input v-model.trim="batchOutput" required></label>
              <label>参考图 LoadImage 节点（可选）
                <input v-model.trim="batchReferences" placeholder="按参考图顺序填写，以逗号分隔">
              </label>
            </template>
            <label>云端连接及图生视频工作流
              <select v-model="batchPort">
                <option :value="0" disabled>选择已配置的连接</option>
                <option v-for="item in batchConnections" :key="item.port" :value="item.port">
                  {{ item.port }} · {{ item.video_workflow_path || '已保存的 API JSON' }}
                </option>
              </select>
            </label>
          </fieldset>
          <p v-if="batchConnection?.video_duration_node">视频时长按分镜向上取整至整秒。</p>
          <p>按镜头顺序生成图片。全部图片归档后按同一顺序生成视频，再合并成 MP4。</p>
          <button type="submit" :disabled="batchBusy || dirty || assetBusy || !batchConnection || !batchCount || !!activeBatch">
            开始生成 {{ batchCount }} 镜
          </button>
        </form>
        <details>
          <summary>配置 SSH 连接与图生视频工作流</summary>
          <ShotCloudTest :book-id="book.book.id" shot-id="" :disabled="batchBusy" configuration-only
            :configured-port="batchPort" @video-configured="refreshBatchConnections" />
        </details>
        <p v-if="batchResult || batchRefreshError" role="alert" class="batch-result">{{ batchResult || batchRefreshError }}</p>
        <label v-if="batchHistory.length" class="batch-history">批量生成记录
          <select v-model="batchId" @change="batchDetails = undefined; refreshBatches()">
            <option v-for="run in batchHistory" :key="run.id" :value="run.id">
              {{ new Date(run.created_at * 1000).toLocaleString('zh-CN') }} · {{ batchLabels[run.status] }}
            </option>
          </select>
        </label>
        <template v-if="batchDetails">
          <p role="status">
            {{ batchLabels[batchDetails.status] }} · 图片 {{ batchCompleted.images }}/{{ batchDetails.items.length }} ·
            视频 {{ batchCompleted.videos }}/{{ batchDetails.items.length }} · 总用时 {{ batchTime(batchDetails.elapsed_ms) }}
            <span v-if="batchDetails.merge_elapsed_ms != null"> · 合并用时 {{ batchTime(batchDetails.merge_elapsed_ms) }}</span>
          </p>
          <p v-if="batchDetails.error" role="alert">{{ batchDetails.error }}</p>
          <button v-if="batchDetails.status === 'merge_failed'" type="button" :disabled="batchBusy || !!activeBatch"
            @click="retryBatchMerge">重试合并</button>
          <a v-if="batchDetails.status === 'succeeded'" :href="mediaBatchVideoUrl(book.book.id, batchDetails.id)" download>
            下载合并 MP4 · 片长 {{ batchTime(batchDetails.duration_ms) }}
          </a>
          <div class="batch-table">
            <table>
              <thead><tr><th scope="col">镜头</th><th scope="col">图片状态 / 用时</th><th scope="col">视频状态 / 用时</th></tr></thead>
              <tbody>
                <tr v-for="item in batchDetails.items" :key="item.shot_id">
                  <td>
                    <button v-if="book.shots.some(shot => shot.shot_id === item.shot_id)" type="button"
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
      </template>
    </section>
    <div v-if="book" class="workspace-grid">
      <section class="panel shot-list" aria-label="镜头列表">
        <div class="filters">
          <input v-model="query" type="search" aria-label="搜索镜头" placeholder="搜索编号或画面描述">
          <select v-model="source" aria-label="视觉来源">
            <option value="">全部来源</option>
            <option v-for="(label, value) in sources" :key="value" :value="value">{{ label }}</option>
          </select>
        </div>
        <div v-if="!filtered.length" class="empty">没有匹配的镜头</div>
        <div v-for="shot in visible" :key="shot.shot_id" class="shot-list-entry">
          <button class="shot-row" :class="{ selected: selected === shot.shot_id }"
            :aria-pressed="selected === shot.shot_id" :disabled="loading || saving || assetBusy" @click="openShot(shot.shot_id)">
            <span><strong>{{ shot.shot_id }}</strong><small>{{ sources[shot.visual_source] }}</small></span>
            <span>{{ shot.visual_description }}</span>
            <small>{{ time(shot.start_ms) }} · {{ shot.duration_ms / 1000 }} 秒</small>
          </button>
          <label v-if="batchMode && batchScope === 'selected'" class="batch-pick">
            <input v-model="batchShots" type="checkbox" :value="shot.shot_id" :disabled="batchBusy"
              :aria-label="`批量生成选择 ${shot.shot_id}`">
            选入批次
          </label>
        </div>
        <footer v-if="filtered.length" class="pagination">
          <button :disabled="page <= 1" @click="page--">上一页</button>
          <span>{{ page }} / {{ pages }} · {{ filtered.length }} 镜</span>
          <button :disabled="page >= pages" @click="page++">下一页</button>
        </footer>
      </section>
      <section class="panel details-panel" aria-label="镜头详情">
        <p v-if="fetchingShot" role="status">正在读取镜头…</p>
        <template v-if="detail && draft">
          <div class="heading">
            <h2 ref="shotHeading">{{ detail.shot.shot_id }}</h2>
            <span>{{ sources[detail.shot.visual_source] }}</span>
            <button type="button" class="shot-danger" :disabled="deleteBlocked" @click="remove(detail.shot.shot_id)">删除镜头</button>
          </div>
          <p>{{ time(detail.shot.start_ms) }} – {{ time(detail.shot.end_ms) }} · {{ detail.shot.duration_ms / 1000 }} 秒</p>
          <button v-if="detail.shot.reuse_shot_id" :disabled="saving || loading" @click="openShot(detail.shot.reuse_shot_id)">打开复用镜头 {{ detail.shot.reuse_shot_id }}</button>
          <form @submit.prevent="save">
            <label v-for="field in fields" :key="field.key" class="editor">
              {{ field.label }}
              <textarea v-model="draft[field.key]" :rows="field.rows" :placeholder="field.empty"
                maxlength="32767" :disabled="saving || deleting" />
            </label>
            <button class="shot-primary" :disabled="!dirty || saving || loading || deleting">{{ saving ? '保存中…' : '保存更改' }}</button>
            <span v-if="feedback && !dirty" class="feedback" role="status">{{ feedback }}</span>
          </form>
          <details>
            <summary>关联字幕（{{ detail.cues.length }}）</summary>
            <ul class="issue-list"><li v-for="cue in detail.cues" :key="cue.cue_id">{{ time(cue.start_ms) }} · {{ cue.text_original }}</li></ul>
          </details>
          <details v-if="detail.references.length" open>
            <summary>参考资产（{{ detail.references.length }}）</summary>
            <ul><li v-for="asset in detail.references" :key="asset.asset_id">
              <strong>{{ asset.display_name }}</strong> · {{ asset.variant_key }} · {{ assetStatus[asset.image_status] }}
              <p v-if="asset.usage_note">{{ asset.usage_note }}</p>
              <a v-if="asset.image_status !== 'missing'" :href="referenceImageUrl(book.book.id, asset)" target="_blank" rel="noopener">
                <img class="reference-thumb" :src="referenceImageUrl(book.book.id, asset)" :alt="asset.display_name">
              </a>
              <button type="button" :aria-pressed="asset.required" :disabled="assetBusy" @click="toggleRequired(asset)">
                {{ asset.required ? '必需参考 · 改为可选' : '可选参考 · 改为必需' }}
              </button>
              <button type="button" :disabled="assetBusy" @click="showAsset(asset.asset_id)">查看资产</button>
            </li></ul>
          </details>
          <details v-if="shotIssues.length">
            <summary>审核提醒（{{ shotIssues.length }}）</summary>
            <ul><li v-for="issue in shotIssues" :key="issue.issue_order">{{ issue.detail }}</li></ul>
          </details>
        </template>
        <ShotCloudTest v-if="detail?.shot.shot_id === selected"
          :key="`${book.book.id}/${selected}`" :book-id="book.book.id" :shot-id="selected"
          :disabled="dirty || saving || loading || assetBusy || batchBusy || deleting" :references="detail.references"
          @references-changed="refreshReferences" @video-configured="refreshBatchConnections" />
      </section>
    </div>
  </div>
</template>

<style scoped>
.shot-workspace{padding:28px;max-width:1500px;margin:auto}
.heading,.pagination,.shot-row>span:first-child{display:flex;justify-content:space-between;align-items:center;gap:12px}
.heading h1{margin:0 0 14px}.heading h2{margin:0;font-size:22px}
.details-panel h2{scroll-margin-top:16px}
.panel{background:#fff;border:1px solid #e1e6ed;border-radius:12px;padding:16px;min-width:0}
.book-header{margin:12px 0}.book-header label{display:flex;align-items:center;gap:10px}
.book-header select{max-width:90%}.book-header p{margin:10px 0;color:#526078}
.asset-panel{margin-bottom:14px}.asset-panel select{max-width:100%}
.reference-thumb{display:block;width:160px;height:100px;object-fit:contain;background:#f2f5f9;border-radius:6px;margin:6px 0}
.workspace-grid{display:grid;grid-template-columns:minmax(260px, .85fr) minmax(360px, 1.5fr);gap:14px;align-items:start}
.filters{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:8px}.filters input{flex:1;min-width:130px}
select,.filters input,textarea{color:inherit;border:1px solid #cdd5e1;border-radius:6px;background:#fff;padding:8px;font:inherit}
.shot-row{width:100%;display:grid;gap:5px;background:#fff;text-align:left;border:0;border-bottom:1px solid #edf0f5;padding:10px;cursor:pointer;color:#263149}
.shot-row:hover,.shot-row.selected{background:#edf2ff}.shot-row.selected{box-shadow:inset 3px 0 #2448ba}
.shot-row small{color:#526078}.shot-row span{overflow-wrap:anywhere}
.shot-list-entry{display:flex;align-items:center;gap:8px}.shot-row{flex:1;min-width:0}
.batch-panel{margin-bottom:16px}.batch-pick{white-space:nowrap}.batch-controls{padding:8px 0}
.batch-controls fieldset{border:0;padding:0;display:grid;grid-template-columns:repeat(auto-fit,minmax(185px,1fr));gap:12px}
.batch-controls label,.batch-history{display:grid;gap:4px;min-width:0}
.batch-history{max-width:460px;margin-top:12px}
.batch-result{white-space:pre-wrap;overflow-wrap:anywhere}
.batch-table{overflow:auto;max-height:360px;margin-top:12px}
.batch-table table{width:100%;border-collapse:collapse;text-align:left}
.batch-table th,.batch-table td{border-bottom:1px solid #e1e6ed;padding:8px;vertical-align:top}
.batch-table th{position:sticky;top:0;background:#fff}
.batch-table small{display:block}
.pagination{margin-top:12px}.pagination button,.details-panel button:not(.shot-primary){cursor:pointer}
.editor{display:grid;gap:5px;margin-top:12px}.editor textarea{width:100%;box-sizing:border-box;resize:vertical}
.editor textarea[placeholder]{field-sizing:content;min-height:4.5em}
.details-panel{overflow-wrap:anywhere}.details-panel details{margin:8px 0}.issue-list{max-height:240px;overflow:auto}
summary{cursor:pointer}.details-panel form>.shot-primary{margin-top:12px}
.shot-primary,:deep(.shot-primary){display:inline-block;background:#2448ba;color:#fff;border:0;border-radius:7px;padding:9px 15px;text-decoration:none;cursor:pointer}
.shot-primary:disabled,:deep(.shot-primary:disabled){opacity:.5;cursor:default}
.shot-error,:deep(.shot-error){color:#a42335}.feedback{margin-left:10px;color:#21643c}.empty{padding:12px}
.shot-danger{color:#a42335;border:1px solid #e2b4bc;border-radius:7px;background:#fff;padding:7px 11px;margin-top:8px}
.shot-danger:disabled{opacity:.5}
@media(max-width:920px){.workspace-grid{grid-template-columns:1fr}.shot-workspace{padding:16px}}
@media(min-width:921px){.shot-list{position:sticky;top:16px;max-height:calc(100vh - 32px);overflow:auto}}
</style>
