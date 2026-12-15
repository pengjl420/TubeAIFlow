import { ref } from 'vue'
import { afterEach, expect, it, vi } from 'vitest'
import * as api from '../api/shotBooks'
import { downloadLabel, mergeDescription, useShotMediaBatches } from './useShotMediaBatches'

vi.mock('vue', async importOriginal => ({
  ...await importOriginal<typeof import('vue')>(), onBeforeUnmount: vi.fn(),
}))
vi.mock('../api/shotBooks', () => ({
  listMediaBatches: vi.fn(), getMediaBatch: vi.fn(), updateMediaBatch: vi.fn(), clearExportCache: vi.fn(),
}))

afterEach(() => {
  vi.unstubAllGlobals()
  vi.resetAllMocks()
})

async function setup() {
  const details = { id: 'batch', status: 'merge_failed', low_cpu: true, has_cache: true, cache_bytes: 0 } as api.MediaBatchDetails
  vi.mocked(api.listMediaBatches).mockResolvedValue([details])
  vi.mocked(api.getMediaBatch).mockResolvedValue(details)
  const state = useShotMediaBatches({
    book: ref({ book: { id: 'book' } } as api.BookDetails), batchMode: ref(true),
    dirty: ref(false), assetBusy: ref(false), deleting: ref(false),
  })
  state.batchId.value = details.id
  await state.refreshBatches()
  return { state, details }
}

it('preserves a CPU change across polls and sends it on retry', async () => {
  const { state, details } = await setup()
  expect(state.retryLowCpu.value).toBe(true)
  state.retryLowCpu.value = false
  await state.refreshBatches()
  vi.mocked(api.updateMediaBatch).mockResolvedValue(details)
  await state.changeBatch('merge')
  expect(api.updateMediaBatch).toHaveBeenCalledWith('book', 'batch', 'merge', {
    low_cpu: false, use_latest_videos: false,
  })
})

it('confirms cleanup of zero-byte remnants and refreshes without retrying', async () => {
  const { state, details } = await setup()
  vi.stubGlobal('window', { confirm: vi.fn().mockReturnValueOnce(false).mockReturnValueOnce(true) })
  await state.changeBatch('clear-cache')
  expect(api.clearExportCache).not.toHaveBeenCalled()
  expect(state.batchBusy.value).toBe(false)
  vi.mocked(api.getMediaBatch).mockResolvedValue({ ...details, has_cache: false })
  await state.changeBatch('clear-cache')
  expect(api.clearExportCache).toHaveBeenCalledWith('book', 'batch')
  expect(state.batchDetails.value?.has_cache).toBe(false)
  expect(api.updateMediaBatch).not.toHaveBeenCalled()
})

it('shows the actual export path and only offers an existing previous movie after failure', async () => {
  const { details } = await setup()
  expect(mergeDescription(details)).toBe('')
  expect(mergeDescription({ ...details, merge_method: 'copy' })).toBe('极速直拼')
  expect(mergeDescription({ ...details, merge_method: 'transcode', merge_reason: '含 B 帧' }))
    .toBe('兼容转码 · 含 B 帧')
  expect(downloadLabel(details)).toBe('')
  expect(downloadLabel({ ...details, video_available: true })).toBe('下载上次成片')
  expect(downloadLabel({ ...details, status: 'merging', video_available: true })).toBe('')
  expect(downloadLabel({ ...details, status: 'succeeded', video_available: false })).toBe('')
  expect(downloadLabel({ ...details, status: 'succeeded', video_available: true })).toBe('下载 MP4')
})
