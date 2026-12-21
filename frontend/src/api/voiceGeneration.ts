import { API_BASE_URL, apiClient, unwrap, withApiAuthUrl } from './client'

export type VoiceGenerationStatus = 'queued' | 'running' | 'paused' | 'completed' | 'failed'

export interface VoiceGenerationTask {
  id: string
  plan_id?: string | null
  channel_id?: string | null
  channel_name?: string | null
  video_title?: string | null
  display_name: string
  release_date?: string | null
  execution?: 'local' | 'cloud'
  cloud_state?: string | null
  cloud_message?: string | null
  voice_profile_id: string
  voice_profile_name: string
  tts_engine: import('./voices').VoiceTtsEngine
  language: import('./voices').VoiceLanguage
  text: string
  output_filename: string
  output_path: string | null
  duration: number | null
  status: VoiceGenerationStatus
  queue_sequence: number
  queue_position: number | null
  attempt_count: number
  error_message: string | null
  audio_url: string | null
  subtitle_url: string | null
  subtitle_status: 'pending' | 'cloud_queued' | 'ready' | 'failed' | null
  subtitle_error: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
  duration_seconds: number | null
  segment_count: number
  completed_segments?: number | null
  segments: VoiceGenerationSegment[]
}

export interface VoiceGenerationSegment {
  index: number
  text: string
  filename: string
  duration: number | null
  audio_url: string | null
}

export async function searchTranscripts(query: string) {
  return unwrap<string[]>(await apiClient.post('/tools/voice-generation/transcript-search', { query }))
}

export async function cloudProgress() {
  return unwrap<Record<string, { size?: number, shared_total?: number, shared_size?: number, completed?: number, gpu?: number }>>(
    await apiClient.get('/tools/voice-generation/cloud-progress'),
  )
}

export async function activeProgress(includeWaiting: boolean) {
  return unwrap<Record<string, number | null>>(await apiClient.get('/tools/voice-generation/active-progress', { params: { include_waiting: includeWaiting } }))
}

export async function listVoiceGenerationTasks() {
  const rows = unwrap<Omit<VoiceGenerationTask, 'text' | 'segments' | 'output_path'>[]>(
    await apiClient.get('/tools/voice-generation/tasks', { params: { summary: true } }),
  )
  return rows.map(row => ({ ...row, text: '', segments: [] as VoiceGenerationSegment[], output_path: null as string | null }))
}

export async function getVoiceGenerationTask(taskId: string) {
  return unwrap<VoiceGenerationTask>(await apiClient.get(`/tools/voice-generation/tasks/${encodeURIComponent(taskId)}`))
}

export async function pauseVoiceGenerationTask(taskId: string) {
  return unwrap<VoiceGenerationTask>(await apiClient.post(`/tools/voice-generation/tasks/${taskId}/pause`))
}

export async function saveVoiceReleaseDate(taskId: string, releaseDate: string | null) {
  return unwrap<VoiceGenerationTask>(await apiClient.patch(
    `/tools/voice-generation/tasks/${encodeURIComponent(taskId)}/release-date`, { release_date: releaseDate },
  ))
}

export async function renameVoiceGenerationTask(taskId: string, displayName: string) {
  return unwrap<VoiceGenerationTask>(
    await apiClient.patch(`/tools/voice-generation/tasks/${taskId}`, { display_name: displayName }),
  )
}

export async function resumeVoiceGenerationTask(taskId: string) {
  return unwrap<VoiceGenerationTask>(await apiClient.post(`/tools/voice-generation/tasks/${taskId}/resume`))
}

export async function retryVoiceGenerationSubtitles(taskId: string) {
  return unwrap<VoiceGenerationTask>(await apiClient.post(`/tools/voice-generation/tasks/${taskId}/subtitles/retry`))
}

export async function reconcileVoiceCloudBatch(taskId: string) {
  return unwrap<VoiceGenerationTask>(await apiClient.post(`/tools/voice-generation/tasks/${taskId}/cloud/reconcile`))
}

export interface BatchDeleteFailure {
  id: string
  error: string
}

export interface BatchDeleteResult {
  deleted: string[]
  failed: BatchDeleteFailure[]
}

export async function deleteVoiceGenerationTask(taskId: string) {
  return unwrap<{ id: string; recycled_paths: string[] }>(
    await apiClient.delete(`/tools/voice-generation/tasks/${taskId}`),
  )
}

export async function batchDeleteVoiceGenerationTasks(ids: string[]) {
  return unwrap<BatchDeleteResult>(
    await apiClient.post('/tools/voice-generation/tasks/batch-delete', { ids }, { timeout: 120000 }),
  )
}

export function voiceGenerationAudioUrl(task: VoiceGenerationTask, download = false) {
  if (!task.audio_url) return ''

  const url = new URL(task.audio_url, `${API_BASE_URL}/`)
  if (download) url.searchParams.set('download', 'true')
  return withApiAuthUrl(url)
}

export function voiceGenerationSubtitleUrl(task: VoiceGenerationTask) {
  return task.subtitle_url ? withApiAuthUrl(new URL(task.subtitle_url, `${API_BASE_URL}/`)) : ''
}

export function voiceGenerationSegmentAudioUrl(segment: VoiceGenerationSegment, download = false) {
  if (!segment.audio_url) return ''
  const url = new URL(segment.audio_url, `${API_BASE_URL}/`)
  if (download) url.searchParams.set('download', 'true')
  return withApiAuthUrl(url)
}
