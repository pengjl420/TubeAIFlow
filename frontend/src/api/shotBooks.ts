import { API_BASE_URL, apiClient, unwrap, withApiAuthUrl } from './client'

export interface ProductionAssociation {
  id: string
  title: string
  book_id: string | null
  batch_id: string | null
  published: boolean
}

export interface ShotBook {
  id: string
  workbook_name: string
  project_title: string
  release_date?: string | null
  voice_duration?: number | null
  source_name: string
  video_resolution?: string
  aspect_ratio: string
  style_prompt: string
  style_negative_prompt: string
  batch_status?: Pick<MediaBatch, 'status' | 'paused'> | null
  queued_batches?: (Pick<MediaBatch, 'id' | 'paused'> & { queue_position: number })[]
}

export interface ShotFields {
  visual_description: string
  image_prompt: string
  negative_prompt: string
  motion_prompt: string
  review_note: string
}

export interface Shot extends ShotFields {
  shot_id: string
  shot_order: number
  start_ms: number
  end_ms: number
  duration_ms: number
  visual_source: 'generate_image' | 'source_asset' | 'reuse_shot'
  reuse_shot_id: string
}

interface Issue { issue_order: number; object_id: string; code: string; detail: string; is_cue?: boolean }
interface Cue { cue_id: string; text_original: string; start_ms: number; end_ms: number }
export interface BookAsset {
  asset_id: string
  display_name: string
  variant_key: string
  reference_mode: string
  reference_prompt: string
  source_note: string
  image_status: 'missing' | 'review' | 'approved'
  image_sha256: string
}
export interface Reference extends BookAsset { usage_note: string; required: boolean }
export interface AssetWithDependencies extends BookAsset { required_by: string[] }

export interface BookDetails {
  book: ShotBook
  shots: Shot[]
  issues: Issue[]
  voice_title?: string | null
  voice_duration: number | null
}
export interface ShotBookVoiceTask { id: string; title: string; production?: ProductionAssociation }
export interface ShotDetails { shot: Shot; cues: Cue[]; references: Reference[] }
export interface ImportPreview {
  book: ShotBook
  shots: number
  cues: number
  assets: number
  warnings: number
  imported: boolean
}

const base = '/shot-books'
const bookPath = (id: string) => `${base}/${encodeURIComponent(id)}`
const shotPath = (id: string, shot: string) => `${bookPath(id)}/shots/${encodeURIComponent(shot)}`
const assetsPath = (book: string) => `${bookPath(book)}/assets`
const assetPath = (book: string, asset: string) => `${assetsPath(book)}/${encodeURIComponent(asset)}`

async function upload<T>(file: File, action: 'preview' | 'import', projectTitle?: string, voiceTaskId?: string): Promise<T> {
  const form = new FormData()
  form.append('file', file)
  if (projectTitle !== undefined) form.append('project_title', projectTitle)
  if (voiceTaskId) form.append('voice_task_id', voiceTaskId)
  return unwrap(await apiClient.post(`${base}/${action}`, form, { timeout: 60000 }))
}

export const previewBook = (file: File) => upload<ImportPreview>(file, 'preview')
export const importBook = (file: File, projectTitle: string, voiceTaskId?: string) =>
  upload<ShotBook>(file, 'import', projectTitle, voiceTaskId)
export const listShotBookVoiceTasks = async () =>
  unwrap<ShotBookVoiceTask[]>(await apiClient.get(`${base}/voice-tasks`))
export const listBooks = async () => unwrap<ShotBook[]>(await apiClient.get(base))
export const getBook = async (id: string) => unwrap<BookDetails>(await apiClient.get(bookPath(id)))
export const saveBookResolution = async (id: string, video_resolution: string) =>
  unwrap<ShotBook>(await apiClient.patch(bookPath(id) + '/video-resolution', { video_resolution }))
export const renameBook = async (id: string, projectTitle: string) =>
  unwrap<ShotBook>(await apiClient.patch(bookPath(id), { project_title: projectTitle }))
export const saveBookReleaseDate = async (id: string, releaseDate: string | null) =>
  unwrap<{ release_date: string | null }>(await apiClient.patch(bookPath(id) + '/release-date', { release_date: releaseDate }))
export const getShot = async (id: string, shot: string) => unwrap<ShotDetails>(await apiClient.get(shotPath(id, shot)))
export const pendingExportCleanup = async () => unwrap<number>(await apiClient.get('/shot-books/export-cache/abandoned'))
export const retryExportCleanup = async () =>
  unwrap<number>(await apiClient.post('/shot-books/export-cache/abandoned/retry', undefined, { timeout: 120000 }))
interface DeleteResult { unconfirmed_remote: number, pending_cleanup?: number }
export interface BatchDeleteBooksResult {
  deleted: string[]
  failed: { id: string; error: string }[]
  unconfirmed_remote: number
  pending_cleanup: number
}
async function deleteContent(path: string, terminateTasks: boolean): Promise<DeleteResult> {
  const result = unwrap<true | DeleteResult>(await apiClient.delete(path, {
    params: { terminate_tasks: terminateTasks },
    timeout: 120000,
  }))
  return result === true ? { unconfirmed_remote: 0 } : result
}
export const deleteBook = (id: string, terminateTasks = false) => deleteContent(bookPath(id), terminateTasks)
export const batchDeleteBooks = async (ids: string[], terminateTasks = false) =>
  unwrap<BatchDeleteBooksResult>(await apiClient.post(`${base}/batch-delete`, {
    ids,
    terminate_tasks: terminateTasks,
  }, { timeout: 120000 }))
export const deleteShot = (id: string, shot: string, terminateTasks = false) =>
  deleteContent(shotPath(id, shot), terminateTasks)
export const saveShot = async (id: string, shot: string, fields: ShotFields) =>
  unwrap<Shot>(await apiClient.put(shotPath(id, shot), fields))
export const listBookAssets = async (book: string) =>
  unwrap<AssetWithDependencies[]>(await apiClient.get(assetsPath(book)))
export const referenceImageUrl = (book: string, asset: BookAsset) =>
  withApiAuthUrl(`${API_BASE_URL}${assetPath(book, asset.asset_id)}/image/${encodeURIComponent(asset.image_sha256)}`)
export const uploadReference = async (book: string, asset: string, file: File) => {
  const form = new FormData()
  form.append('file', file)
  return unwrap<BookAsset>(await apiClient.put(`${assetPath(book, asset)}/image`, form, { timeout: 60000 }))
}
export const selectGeneratedReference = async (book: string, asset: string, jobId: string, filename: string) =>
  unwrap<BookAsset>(await apiClient.post(`${assetPath(book, asset)}/image/from-job`, { job_id: jobId, filename }))
export const setReferenceRequirement = async (book: string, shot: string, asset: string, required: boolean) =>
  unwrap<boolean>(await apiClient.put(`${shotPath(book, shot)}/references/${encodeURIComponent(asset)}`, { required }))

export interface ShotImageJob {
  media_kind: 'image' | 'video'
  source_image_job_id: string | null
  videos: { filename: string; width: number; height: number; duration_ms: number }[]
  id: string
  port: number
  status: string
  error: string
  prompt_id: string
  created_at: string
  elapsed_ms: number | null
  images: { filename: string; width: number; height: number; sha256: string }[]
  references: { asset_id: string; display_name: string; variant_key: string; sha256: string; usage_note: string }[]
}

interface ShotImageRequest {
  generate_video?: boolean
  request_id: string
  skip_optional_assets?: string[]
}

const imageJobs = (book: string, subject: string, asset: boolean) =>
  `${asset ? assetPath(book, subject) : shotPath(book, subject)}/image-jobs`

const mediaBatches = (book: string) => `${bookPath(book)}/media-batches`
export interface MediaBatch {
  id: string
  port: number
  status: string
  paused: boolean
  queue_position: number | null
  error: string
  created_at: number
  elapsed_ms: number
  merge_progress?: string | null
  merge_elapsed_ms: number | null
  duration_ms: number | null
}
export interface MediaBatchQueue {
  queue_version: string
  items: {
    id: string
    book_id: string
    title: string
    created_at: number
    release_date: string | null
    paused: boolean
    queue_position: number
  }[]
}
interface BatchStage { status: string; error: string; elapsed_ms: number | null }
export interface MediaBatchDetails extends MediaBatch {
  low_cpu?: boolean
  has_cache?: boolean
  cache_bytes?: number | null
  merge_warning?: string | null
  merge_method?: 'copy' | 'transcode' | 'recovered' | null
  merge_reason?: string | null
  video_available?: boolean
  cleaning?: boolean
  image_elapsed_ms: number | null
  video_elapsed_ms: number | null
  items: { shot_id: string; reuse_shot_id?: string; image: BatchStage | null; video: BatchStage | null }[]
  has_recoverable_jobs: boolean
}
export const getBookProduction = async (book: string) =>
  unwrap<ProductionAssociation | null>(await apiClient.get(`${bookPath(book)}/production-link`))
export const createMediaBatch = async (book: string, input: ShotImageRequest & {
  shot_ids?: string[], low_cpu?: boolean, use_linked_narration?: boolean, link_production?: boolean
}) =>
  unwrap<MediaBatch>(await apiClient.post(mediaBatches(book), input, { timeout: 120000 }))
export const listMediaBatches = async (book: string) =>
  unwrap<MediaBatch[]>(await apiClient.get(mediaBatches(book)))
export const listMediaBatchQueue = async () =>
  unwrap<MediaBatchQueue>(await apiClient.get(`${base}/media-batches/queue`))
export const saveMediaBatchQueue = async (batchIds: string[], queueVersion: string) =>
  unwrap<boolean>(await apiClient.put(`${base}/media-batches/queue`, {
    batch_ids: batchIds, queue_version: queueVersion,
  }))
export const getMediaBatch = async (book: string, id: string) =>
  unwrap<MediaBatchDetails>(await apiClient.get(`${mediaBatches(book)}/${encodeURIComponent(id)}`))
export const updateMediaBatch = async (book: string, id: string, action: 'pause' | 'resume' | 'merge',
  input?: { use_latest_videos?: boolean, low_cpu?: boolean }) =>
  unwrap<MediaBatch>(await apiClient.post(`${mediaBatches(book)}/${encodeURIComponent(id)}/${action}`, input))
export const clearExportCache = async (book: string, id: string) =>
  unwrap<boolean>(await apiClient.delete(`${mediaBatches(book)}/${encodeURIComponent(id)}/export-cache`))
export const mediaBatchVideoUrl = (book: string, id: string) =>
  withApiAuthUrl(`${API_BASE_URL}${mediaBatches(book)}/${encodeURIComponent(id)}/video`)
export interface ShotImageConnection extends Partial<SavedImageWorkflow & SavedVideoWorkflow> {
  port: number
  ssh_host: string
  ssh_user: string
  ssh_port: number
  remote_port: number
  ssh_auth: 'key' | 'password'
}
export const listShotImageConnections = async () =>
  unwrap<ShotImageConnection[]>(await apiClient.get('/shot-image-connections'))
type VideoNodeMapping = { input_node: string; positive_node: string; output_node: string; duration_node?: string; width_node?: string; height_node?: string }
type SavedVideoWorkflow = {
  video_width_node?: string; video_height_node?: string
  video_configured: boolean; video_workflow_path: string; video_duration_node: string
  video_input_node: string; video_positive_node: string; video_output_node: string
  video_ltx23_compatibility?: boolean
}
interface VideoNode { id: string; label: string }
export type ImageSampling = { cfg: number; steps: number }
export type SavedImageWorkflow = {
  image_workflow_path: string; image_reference_nodes: string[]
  image_dynamic_reference_capacity?: number
  image_sampling: ImageSampling | null
  image_output_node: string; image_positive_node: string; image_negative_node: string
}
type ImageNodeMapping = { positive_node: string; negative_node: string; output_node: string; reference_nodes: string[] }
export const getDefaultShotConnection = async () =>
  unwrap<ShotImageConnection | null>(await apiClient.get('/shot-image-connections/default'))
export const saveDefaultShotConnection = async (port: number) =>
  unwrap<ShotImageConnection>(await apiClient.put('/shot-image-connections/default', { port }))
export const saveShotImageWorkflow = async (port: number, input: ImageNodeMapping & { workflow: string; filename: string }) =>
  unwrap<SavedImageWorkflow>(await apiClient.put(`/shot-image-connections/${port}/image-workflow`, input))
export const saveShotImageSampling = async (port: number, sampling: ImageSampling) =>
  unwrap<SavedImageWorkflow>(await apiClient.put(`/shot-image-connections/${port}/image-workflow/sampling`, sampling))
export interface ImageWorkflowPreview {
  sha256: string
  outputs: (VideoNode & { inputs: VideoNode[]; prompts: VideoNode[]; suggested_prompt: string | null; suggested_negative: string | null; dynamic_reference_capacity?: number })[]
}
export const previewComfyImageWorkflow = async (port: number, path: string) =>
  unwrap<ImageWorkflowPreview>(await apiClient.get(`/shot-image-connections/${port}/image-workflow/preview`, { params: { path } }))
export const selectComfyImageWorkflow = async (port: number, input: ImageNodeMapping & { path: string; sha256: string }) =>
  unwrap<SavedImageWorkflow>(await apiClient.put(`/shot-image-connections/${port}/image-workflow/select`, input))
export interface VideoWorkflowPreview {
  sha256: string
  outputs: (VideoNode & { inputs: VideoNode[]; prompts: VideoNode[]; durations: VideoNode[]; suggested_prompt: string | null; ltx23_compatibility?: boolean })[]
}
export const listComfyWorkflows = async (port: number) =>
  unwrap<string[]>(await apiClient.get(`/shot-image-connections/${port}/workflows`))
export const previewComfyVideoWorkflow = async (port: number, path: string) =>
  unwrap<VideoWorkflowPreview>(await apiClient.get(`/shot-image-connections/${port}/video-workflow/preview`, { params: { path } }))
export const selectComfyVideoWorkflow = async (port: number, input: VideoNodeMapping & { path: string; sha256: string }) =>
  unwrap<SavedVideoWorkflow>(await apiClient.put(`/shot-image-connections/${port}/video-workflow/select`, input))
export const saveShotVideoWorkflow = async (port: number, input: VideoNodeMapping & { workflow: string }) =>
  unwrap<SavedVideoWorkflow>(await apiClient.put(`/shot-image-connections/${port}/video-workflow`, input))
export const createShotVideoJob = async (book: string, shot: string, input: { request_id: string }) =>
  unwrap<ShotImageJob>(await apiClient.post(`${imageJobs(book, shot, false)}/video`, input))
export const shotVideoUrl = (book: string, shot: string, id: string, filename: string) =>
  withApiAuthUrl(`${API_BASE_URL}${imageJobs(book, shot, false)}/${encodeURIComponent(id)}/videos/${encodeURIComponent(filename)}`)
type HostCheck = { trusted: true } | {
  trusted: false
  algorithm: string
  fingerprint: string
  previous: string[]
  approval: string
}

export const checkHostKey = async (host: string, port: number, confirmation = '') =>
  unwrap<HostCheck>(await apiClient.post('/shot-image-connections/host-key', {
    host, port, confirmation,
  }))

export const checkShotImageConnection = async (connection: ShotImageConnection, token: string, password: string) =>
  unwrap<{ devices: string[] }>(await apiClient.post('/shot-image-connections/check', {
    ...connection, token: token || undefined, ssh_password: password || undefined,
  }, { timeout: 60000 }))
export const listShotImageJobs = async (book: string, subject: string, asset: boolean) =>
  unwrap<ShotImageJob[]>(await apiClient.get(imageJobs(book, subject, asset)))
export const createShotImageJob = async (book: string, subject: string, input: ShotImageRequest, asset: boolean) =>
  unwrap<ShotImageJob>(await apiClient.post(imageJobs(book, subject, asset), input))
export const updateShotImageJob = async (book: string, subject: string, id: string, action: 'resume' | 'resolve-unknown', asset: boolean) =>
  unwrap<ShotImageJob>(await apiClient.post(`${imageJobs(book, subject, asset)}/${encodeURIComponent(id)}/${action}`))
export const shotImageUrl = (book: string, subject: string, id: string, filename: string, asset: boolean) =>
  withApiAuthUrl(`${API_BASE_URL}${imageJobs(book, subject, asset)}/${encodeURIComponent(id)}/images/${encodeURIComponent(filename)}`)

export interface ComfyResources {
  used: number | null
  total: number | null
  container: boolean
  running: number
  pending: number
  requested_at: string | null
  devices: { name: string; vram_total: number | null; vram_free: number | null }[]
}

export const getComfyResources = async (port: number) =>
  unwrap<ComfyResources>(await apiClient.get(`/shot-image-connections/${port}/resources`))
