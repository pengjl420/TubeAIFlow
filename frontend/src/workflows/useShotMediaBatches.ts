import { computed, onBeforeUnmount, ref, watch, type Ref } from 'vue'
import {
  createMediaBatch, getDefaultShotConnection, getMediaBatch, listMediaBatches, updateMediaBatch,
  uploadBatchNarration, type BookDetails, type MediaBatch, type MediaBatchDetails, type ShotImageConnection,
} from '../api/shotBooks'

const batchLabels: Record<string, string> = {
  images: '生成图片', videos: '生成视频', merge_pending: '等待合并', merging: '正在合并',
  succeeded: '已完成', failed: '失败', merge_failed: '合并失败', batch_skipped: '已停止', cancelled: '已终止',
  queued: '排队中', pending: '排队中', waiting_references: '准备参考图', submitting: '提交中', remote: '云端生成中',
  downloading: '归档中', waiting_remote: '等待恢复查询', waiting_download: '等待恢复下载',
  submission_unknown: '提交状态未知', closed: '已人工结束',
}

export function batchStatus(batch: Pick<MediaBatch, 'status' | 'paused'>) {
  return batch.paused ? '已暂停' : batchLabels[batch.status] || batch.status
}

export function useShotMediaBatches({ book, batchMode, dirty, assetBusy, deleting }: {
  book: Ref<BookDetails | undefined>
  batchMode: Ref<boolean>
  dirty: Ref<boolean>
  assetBusy: Ref<boolean>
  deleting: Ref<boolean>
}) {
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
  const batchHistoryError = ref(false)
  const batchId = ref('')
  const batchDetails = ref<MediaBatchDetails>()
  const batchRefreshError = ref('')
  const batchResult = ref('')
  const activeBatch = computed(() => batchHistory.value.find(item =>
    ['images', 'videos', 'merge_pending', 'merging'].includes(item.status)))
  const queuedBatches = computed(() => batchHistory.value.filter(item => item.status === 'queued'))
  const overviewBatch = computed(() => activeBatch.value || queuedBatches.value.find(item => !item.paused) ||
    queuedBatches.value[0] || batchHistory.value[0])
  const canPauseBatch = computed(() => ['queued', 'images', 'videos', 'merge_pending'].includes(batchDetails.value?.status || ''))
  const batchCount = computed(() => batchScope.value === 'all' ? book.value?.shots.length || 0 : batchShots.value.length)
  const canAddBatchNarration = computed(() => batchCount.value > 0 && batchCount.value === book.value?.shots.length)
  const canAddMergeNarration = computed(() => !!batchDetails.value?.items.length &&
    batchDetails.value.items.length === book.value?.shots.length &&
    batchDetails.value.items.every(item => shotIds.value.has(item.shot_id)))
  const batchCompleted = computed(() => (batchDetails.value?.items || []).reduce((counts, item) => ({
    images: counts.images + Number(item.image?.status === 'succeeded'),
    videos: counts.videos + Number(item.video?.status === 'succeeded'),
  }), { images: 0, videos: 0 }))
  const bookId = computed(() => book.value?.book.id)
  let batchRequestId = ''
  let batchRefresh = 0
  let disposed = false
  const shotIds = computed(() => new Set(book.value?.shots.map(shot => shot.shot_id)))

  function resetBatchState() {
    batchHasLoaded.value = false
    batchQuery.value = ''
    batchScope.value = 'all'
    batchShots.value = []
    batchNarrationFile.value = undefined
    uploadedNarration = undefined
    batchHistory.value = []
    batchHistoryError.value = false
    batchDetails.value = undefined
    batchId.value = ''
    batchRequestId = ''
    batchRefreshError.value = ''
    batchResult.value = ''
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
      await refreshBatches()
      if (!stopped && !disposed) timer = window.setTimeout(() => void poll(), 3000)
    }
    void poll()
  })

  const batchBlock = computed(() => {
    if (dirty.value) return '请先回到镜头工作台保存修改。'
    if (batchConfigLoading.value) return '正在读取云端生成配置…'
    if (batchConfigError.value) return '无法读取云端生成配置。'
    if (!batchConnection.value?.image_workflow_path || !batchConnection.value.video_configured)
      return '批量生成需要默认连接及其图片和视频工作流。'
    if (!batchCount.value) return '请选择要生成的镜头。'
    return ''
  })
  const batchHasLoaded = ref(false)
  watch(canAddBatchNarration, allowed => { if (!allowed) batchNarrationFile.value = undefined })
  watch(batchId, () => { mergeNarrationFile.value = undefined; useLatestVideos.value = false })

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
        if (current() && batchId.value === id) batchDetails.value = result
      }
    } catch (reason) {
      if (current()) {
        batchHistoryError.value = !historyLoaded
        batchRefreshError.value = (reason as Error).message
      }
    }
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
    if (!book.value || deleting.value || batchBusy.value || assetBusy.value || !batchHasLoaded.value || batchRefreshError.value || batchBlock.value) return false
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
      if (book.value?.book.id !== bookId) return false
      batchRequestId = ''
      batchNarrationFile.value = undefined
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
    if (ms == null) return '—'
    const clock = [Math.floor(ms / 3600000), Math.floor(ms / 60000) % 60, Math.floor(ms / 1000) % 60]
      .map(value => String(value).padStart(2, '0')).join(':')
    return clock + '.' + Math.floor(ms % 1000 / 100)
  }

  return {
    batchQuery, batchMatches, allBatchMatchesSelected, toggleBatchMatches, batchBusy,
    batchConnection, batchConfigLoading, batchConfigError, batchScope, batchShots,
    batchNarrationFile, mergeNarrationFile, useLatestVideos, batchHistory, batchId,
    batchDetails, batchRefreshError, batchResult, activeBatch, canPauseBatch,
    batchHistoryError, overviewBatch, queuedBatches,
    batchCount, canAddBatchNarration, canAddMergeNarration, batchCompleted, batchLabels,
    batchStatus, batchBlock, batchHasLoaded, refreshBatchConfig, refreshBatches,
    resetBatchState, selectedFile, submitBatch, changeBatch,
    batchTime,
  }
}
