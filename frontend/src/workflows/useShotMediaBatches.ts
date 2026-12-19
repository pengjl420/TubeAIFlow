import { computed, onBeforeUnmount, ref, watch, type Ref } from 'vue'
import {
  clearExportCache, createMediaBatch, getDefaultShotConnection, getMediaBatch, listMediaBatches, updateMediaBatch,
  type BookDetails, type MediaBatch, type MediaBatchDetails, type ShotImageConnection,
} from '../api/shotBooks'

const batchLabels: Record<string, string> = {
  images: '生成图片', videos: '生成视频', merge_pending: '等待合并', merging: '正在合并',
  succeeded: '已完成', reused: '已复用', failed: '失败', merge_failed: '合并失败', batch_skipped: '已停止', cancelled: '已终止',
  queued: '排队中', pending: '排队中', waiting_references: '准备参考图', submitting: '提交中', remote: '云端生成中',
  downloading: '归档中', waiting_remote: '等待恢复查询', waiting_download: '等待恢复下载',
  submission_unknown: '提交状态未知', closed: '已人工结束',
}

export function batchStatus(batch: Pick<MediaBatch, 'status' | 'paused'> & Partial<Pick<MediaBatch, 'queue_position'>>) {
  if (batch.status === 'queued' && batch.queue_position) {
    return batch.paused ? `已暂停 · 第 ${batch.queue_position} 位` : `排队第 ${batch.queue_position} 位`
  }
  return batch.paused ? '已暂停' : batchLabels[batch.status] || batch.status
}

const mergeMethods = { copy: '极速直拼', transcode: '兼容转码', recovered: '复用已发布成片' }

export function mergeDescription(batch: MediaBatchDetails) {
  if (!batch.merge_method) return ''
  return [mergeMethods[batch.merge_method], batch.merge_reason].filter(Boolean).join(' · ')
}

export function downloadLabel(batch: MediaBatchDetails) {
  if (batch.status === 'merge_failed' && batch.video_available) return '下载上次成片'
  return batch.status === 'succeeded' && batch.video_available !== false ? '下载 MP4' : ''
}

export function canPauseBatch(batch: Pick<MediaBatch, 'status'>) {
  return ['queued', 'images', 'videos', 'merge_pending'].includes(batch.status)
}

export interface SubmitBatchInput {
  shotIds?: string[]
  lowCpu?: boolean
  useLinkedNarration?: boolean
  linkProduction?: boolean
}

export function useShotMediaBatches({ book, batchMode, dirty, assetBusy, deleting }: {
  book: Ref<BookDetails | undefined>
  batchMode: Ref<boolean>
  dirty: Ref<boolean>
  assetBusy: Ref<boolean>
  deleting: Ref<boolean>
}) {
  const batchBusy = ref(false)
  const batchConnection = ref<ShotImageConnection | null>(null)
  const batchConfigLoading = ref(false)
  const batchConfigError = ref('')
  let batchConfigRequest = 0
  const retryLowCpu = ref(false)
  const useLatestVideos = ref(false)
  const batchHistory = ref<MediaBatch[]>([])
  const batchHistoryError = ref(false)
  const batchId = ref('')
  const batchDetails = ref<MediaBatchDetails>()
  const batchRefreshError = ref('')
  const batchResult = ref('')
  const activeBatch = computed(() => batchHistory.value.find(item =>
    ['images', 'videos', 'merge_pending', 'merging'].includes(item.status)))
  const queuedBatches = computed(() => batchHistory.value.filter(item => item.status === 'queued')
    .sort((a, b) => (a.queue_position ?? Infinity) - (b.queue_position ?? Infinity)))
  const overviewBatch = computed(() => activeBatch.value || queuedBatches.value.find(item => !item.paused) ||
    queuedBatches.value[0] || batchHistory.value[0])
  const batchCompleted = computed(() => (batchDetails.value?.items || []).reduce((counts, item) => ({
    images: counts.images + Number(item.image?.status === 'succeeded' || item.image?.status === 'reused'),
    videos: counts.videos + Number(item.video?.status === 'succeeded'),
  }), { images: 0, videos: 0 }))
  const bookId = computed(() => book.value?.book.id)
  let batchRequestId = ''
  let batchRequestKey = ''
  let batchRefresh = 0
  let disposed = false

  function resetBatchState() {
    retryLowCpu.value = false
    batchHasLoaded.value = false
    batchHistory.value = []
    batchHistoryError.value = false
    batchDetails.value = undefined
    batchId.value = ''
    batchRequestId = ''
    batchRequestKey = ''
    batchRefreshError.value = ''
    batchResult.value = ''
  }

  function resetBatchRequest() {
    batchRequestId = ''
    batchRequestKey = ''
  }

  onBeforeUnmount(() => {
    disposed = true
  })

  watch(bookId, (id, _, onCleanup) => {
    if (!id) return
    let stopped = false
    let timer: number | undefined
    onCleanup(() => {
      stopped = true
      window.clearTimeout(timer)
    })
    async function poll() {
      if (!document.hidden) await refreshBatches()
      if (!stopped && !disposed) timer = window.setTimeout(() => void poll(), 3000)
    }
    void poll()
  })

  const batchConfigReady = computed(() =>
    !dirty.value && !batchConfigLoading.value && !batchConfigError.value
    && !!batchConnection.value?.image_workflow_path && !!batchConnection.value.video_configured)
  const batchHasLoaded = ref(false)
  watch(batchId, () => { useLatestVideos.value = false })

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
    let historyLoaded = false
    try {
      const history = await listMediaBatches(bookId)
      if (!current()) return
      historyLoaded = true
      batchHistory.value = history
      batchHistoryError.value = false
      const id = batchId.value || overviewBatch.value?.id
      batchHasLoaded.value = true
      batchRefreshError.value = ''
      if (id && batchMode.value) {
        batchId.value = id
        const result = await getMediaBatch(bookId, id)
        if (current() && batchId.value === id) {
          if (batchDetails.value?.id !== id || batchDetails.value.low_cpu !== result.low_cpu)
            retryLowCpu.value = !!result.low_cpu
          batchDetails.value = result
        }
      }
    } catch (reason) {
      if (current()) {
        batchHistoryError.value = !historyLoaded
        batchRefreshError.value = (reason as Error).message
      }
    }
  }

  async function submitBatch(input: SubmitBatchInput = {}) {
    const shotIds = input.shotIds
    const count = shotIds ? shotIds.length : book.value?.shots.length || 0
    if (!book.value || deleting.value || batchBusy.value || assetBusy.value
      || !batchHasLoaded.value || batchRefreshError.value || !batchConfigReady.value || !count) return false
    const bookId = book.value.book.id
    batchBusy.value = true
    batchResult.value = ''
    try {
      const requestKey = JSON.stringify([bookId, shotIds ?? null, !!input.lowCpu, !!input.useLinkedNarration, input.linkProduction ?? null])
      if (requestKey !== batchRequestKey || !batchRequestId) {
        batchRequestId = crypto.randomUUID()
        batchRequestKey = requestKey
      }
      const batch = await createMediaBatch(bookId, {
        request_id: batchRequestId,
        shot_ids: shotIds,
        low_cpu: !!input.lowCpu,
        use_linked_narration: !shotIds && !!input.useLinkedNarration,
        link_production: input.linkProduction,
      })
      if (book.value?.book.id !== bookId) return false
      batchRequestId = ''
      batchRequestKey = ''
      batchId.value = batch.id
      batchDetails.value = undefined
      await refreshBatches()
      return true
    } catch (reason) {
      batchResult.value = (reason as Error).message
      return false
    } finally {
      batchBusy.value = false
    }
  }

  async function changeBatch(action: 'pause' | 'resume' | 'merge' | 'clear-cache', id = batchDetails.value?.id) {
    if (!book.value || !id || batchBusy.value || deleting.value) return
    batchBusy.value = true
    batchResult.value = ''
    try {
      const bookId = book.value.book.id
      if (action === 'clear-cache') {
        if (!window.confirm('清理后重试需要重新转码。归档镜头和成片会保留。确定清理？')) return
        await clearExportCache(bookId, id)
        if (book.value?.book.id === bookId) await refreshBatches()
        return
      }
      const useLatest = useLatestVideos.value
      const input = action === 'merge' ? {
        use_latest_videos: useLatest, low_cpu: retryLowCpu.value,
      } : undefined
      const updated = await updateMediaBatch(bookId, id, action, input)
      if (book.value?.book.id !== bookId) return
      if (action === 'merge' && batchId.value === id) {
        useLatestVideos.value = false
      }
      batchHistory.value = batchHistory.value.map(item => item.id === updated.id ? updated : item)
      if (batchDetails.value?.id === updated.id) {
        batchDetails.value = { ...batchDetails.value, ...updated }
        if (action === 'merge') {
          batchDetails.value.merge_method = null
          batchDetails.value.merge_reason = null
          batchDetails.value.video_available = false
        }
      }
      await refreshBatches()
    } catch (reason) {
      batchResult.value = (reason as Error).message
    } finally {
      batchBusy.value = false
    }
  }

  function batchTime(ms: number | null) {
    if (ms == null) return '—'
    const clock = [Math.floor(ms / 3600000), Math.floor(ms / 60000) % 60, Math.floor(ms / 1000) % 60]
      .map(value => String(value).padStart(2, '0')).join(':')
    return clock + '.' + Math.floor(ms % 1000 / 100)
  }

  return {
    batchBusy, batchConnection, batchConfigLoading, batchConfigError, retryLowCpu,
    useLatestVideos, batchHistory, batchId,
    batchDetails, batchRefreshError, batchResult, activeBatch,
    batchHistoryError, overviewBatch, queuedBatches,
    batchCompleted, batchLabels,
    batchStatus, batchHasLoaded, refreshBatchConfig, refreshBatches,
    resetBatchState, resetBatchRequest, submitBatch, changeBatch,
    batchTime,
  }
}
