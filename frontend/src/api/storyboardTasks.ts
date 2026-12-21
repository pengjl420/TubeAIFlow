import { API_BASE_URL, apiClient, unwrap, withApiAuthUrl } from './client'
import type { ShotBook } from './shotBooks'

export type StoryboardRoutingMode = 'hybrid' | 'all_pro' | 'all_flash'
export type DeepSeekExecutionMode = 'off_peak' | 'immediate'
export type StoryboardTaskStatus =
  | 'stage1_queued'
  | 'stage1_running'
  | 'stage1_validating'
  | 'stage1_ready'
  | 'queued'
  | 'running'
  | 'needs_review'
  | 'succeeded'
  | 'failed'
  | 'cancelled'

export interface LocalCliProviderStatus {
  provider: string
  available: boolean
  binary_path: string
  version: string
  message: string
  supported: boolean
}

export interface LocalCliStatus {
  default_provider: string
  providers: Record<string, LocalCliProviderStatus>
}

export interface DeepSeekWindowStatus {
  is_off_peak: boolean
  beijing_time: string
  next_off_peak_at: string | null
  next_peak_at: string | null
  label: string
}

export interface StoryboardConfig {
  template_path: string
  template_exists: boolean
  deepseek_configured: boolean
  deepseek_base_url: string
  deepseek_pro_model: string
  deepseek_flash_model: string
  deepseek_window: DeepSeekWindowStatus
  local_ai_cli?: LocalCliStatus
}

export interface StoryboardBatchPlanItem {
  batch_id: string
  tier: 'pro' | 'flash'
  model: string
  is_hero_batch: boolean
  shot_count: number
  first_shot_id: string
  last_shot_id: string
  referenced_assets: number
  sequence_titles: string[]
}

export interface StoryboardPreviewResult {
  filename: string
  size_bytes: number
  project_metadata: Record<string, string>
  shots: number
  cues: number
  assets: number
  bound_asset_links: number
  hero_shots: number
  mini_sequences: number
  total_batches: number
  pro_batches: number
  flash_batches: number
  pro_model: string
  flash_model: string
  batches: StoryboardBatchPlanItem[]
}

export interface StoryboardTokenUsage {
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  prompt_cache_hit_tokens: number
  prompt_cache_miss_tokens: number
}

export interface StoryboardQAIssue {
  severity: string
  object_id: string
  code: string
  detail: string
}

export interface StoryboardTaskResultData {
  ready_for_import: boolean
  output_xlsx: string | null
  work_dir: string
  total_shots: number
  authored_shots: number
  total_batches: number
  completed_batches: number
  pro_batches: number
  flash_batches: number
  error_count: number
  warning_count: number
  pro_usage: StoryboardTokenUsage
  flash_usage: StoryboardTokenUsage
  issues: StoryboardQAIssue[]
}

export interface StoryboardExecutionEvent {
  id: string
  kind: 'milestone' | 'agent' | 'command' | 'warning' | 'error' | 'notice' | 'usage' | 'batch' | 'info'
  status: 'running' | 'done' | 'warning' | 'error' | 'info'
  title: string
  text: string
  output?: string
  exit_code?: number | null
  meta?: Record<string, unknown>
}

export interface StoryboardExecutionActivity {
  kind: string
  label: string
  detail: string
}

export interface StoryboardStage1Usage {
  input_tokens: number
  cached_input_tokens: number
  output_tokens: number
  reasoning_output_tokens: number
}

export interface StoryboardStage1Stats {
  command_count: number
  agent_message_count: number
  reconnect_count: number
  usage: StoryboardStage1Usage | null
}

export interface StoryboardActiveBatch {
  batch_id: string
  shot_range: string
  shot_count: number
  tier: string
  model: string
  status?: string
}

export interface StoryboardExecutionView {
  stage1: {
    events: StoryboardExecutionEvent[]
    stats: StoryboardStage1Stats
    current_activity: StoryboardExecutionActivity | null
  }
  deepseek: {
    events: StoryboardExecutionEvent[]
    active_batches: StoryboardActiveBatch[]
    current_activity: StoryboardExecutionActivity | null
  }
}

export interface StoryboardTask {
  id: string
  source_type: string
  source_filename: string
  project_title: string
  channel_id?: string | null
  channel_name?: string | null
  stage1_provider?: string
  auto_continue_deepseek?: boolean
  stage1_attempts?: number
  stage1_session_id?: string | null
  stage1_summary?: Record<string, unknown> | null
  stage1_exists?: boolean
  cli_log_exists?: boolean
  execution_view?: StoryboardExecutionView | null
  voice_task_id: string | null
  voice_title: string | null
  book_id: string | null
  has_srt: boolean
  srt_name: string | null
  status: StoryboardTaskStatus
  cancelling: boolean
  auto_import: boolean
  routing_mode: StoryboardRoutingMode
  batch_size: number
  concurrency: number
  max_repair_rounds: number
  resume: boolean
  execution_mode: DeepSeekExecutionMode
  waiting_for_off_peak: boolean
  next_off_peak_at: string | null
  options: Record<string, unknown>
  shots_count: number
  cues_count: number
  assets_count: number
  hero_shots_count: number
  completed_batches: number
  total_batches: number
  checkpoint_batches: number
  error_count: number
  warning_count: number
  output_xlsx_exists: boolean
  result: StoryboardTaskResultData | null
  logs: string[]
  error: string | null
  created_at: string
  updated_at: string
  started_at: string | null
  finished_at: string | null
}

export interface CreateStoryboardTaskPayload {
  file: File
  srtFile?: File | null
  voiceTaskId?: string | null
  projectTitle?: string | null
  autoImport?: boolean
  routingMode?: StoryboardRoutingMode
  batchSize?: number
  concurrency?: number
  maxRepairRounds?: number
  resume?: boolean
  maxBatches?: number | null
  executionMode?: DeepSeekExecutionMode
}

export async function getStoryboardConfig(): Promise<StoryboardConfig> {
  return unwrap<StoryboardConfig>(await apiClient.get('/storyboard-tasks/config'))
}

export async function previewStage1File(
  file: File,
  batchSize = 15,
  routingMode: StoryboardRoutingMode = 'hybrid',
): Promise<StoryboardPreviewResult> {
  const form = new FormData()
  form.append('file', file)
  form.append('batch_size', String(batchSize))
  form.append('routing_mode', routingMode)
  return unwrap<StoryboardPreviewResult>(
    await apiClient.post('/storyboard-tasks/preview', form, { timeout: 60000 }),
  )
}

export async function listStoryboardTasks(limit = 30): Promise<StoryboardTask[]> {
  return unwrap<StoryboardTask[]>(await apiClient.get('/storyboard-tasks', { params: { limit } }))
}

export async function getStoryboardTask(taskId: string): Promise<StoryboardTask> {
  return unwrap<StoryboardTask>(await apiClient.get(`/storyboard-tasks/${encodeURIComponent(taskId)}`))
}

export async function createStoryboardTask(payload: CreateStoryboardTaskPayload): Promise<StoryboardTask> {
  const form = new FormData()
  form.append('file', payload.file)
  if (payload.srtFile) form.append('srt_file', payload.srtFile)
  if (payload.voiceTaskId?.trim()) form.append('voice_task_id', payload.voiceTaskId.trim())
  if (payload.projectTitle?.trim()) form.append('project_title', payload.projectTitle.trim())
  form.append('auto_import', String(payload.autoImport ?? true))
  form.append('routing_mode', payload.routingMode ?? 'hybrid')
  form.append('batch_size', String(payload.batchSize ?? 15))
  form.append('concurrency', String(payload.concurrency ?? 3))
  form.append('max_repair_rounds', String(payload.maxRepairRounds ?? 2))
  form.append('resume', String(payload.resume ?? true))
  if (payload.maxBatches != null) form.append('max_batches', String(payload.maxBatches))
  if (payload.executionMode) form.append('execution_mode', payload.executionMode)
  return unwrap<StoryboardTask>(
    await apiClient.post('/storyboard-tasks', form, { timeout: 60000 }),
  )
}

export async function cancelStoryboardTask(taskId: string): Promise<StoryboardTask> {
  return unwrap<StoryboardTask>(await apiClient.post(`/storyboard-tasks/${encodeURIComponent(taskId)}/cancel`))
}

export async function retryStoryboardTask(
  taskId: string,
  options: { resume?: boolean; autoImport?: boolean; executionMode?: DeepSeekExecutionMode } = {},
): Promise<StoryboardTask> {
  return unwrap<StoryboardTask>(
    await apiClient.post(`/storyboard-tasks/${encodeURIComponent(taskId)}/retry`, {
      resume: options.resume ?? true,
      auto_import: options.autoImport ?? null,
      execution_mode: options.executionMode ?? null,
    }),
  )
}

export async function runStoryboardTaskNow(taskId: string): Promise<StoryboardTask> {
  return unwrap<StoryboardTask>(
    await apiClient.post(`/storyboard-tasks/${encodeURIComponent(taskId)}/run-now`),
  )
}

export async function importStoryboardTaskBook(
  taskId: string,
  options: { projectTitle?: string; voiceTaskId?: string | null; force?: boolean } = {},
): Promise<{ task: StoryboardTask; book: ShotBook }> {
  return unwrap<{ task: StoryboardTask; book: ShotBook }>(
    await apiClient.post(
      `/storyboard-tasks/${encodeURIComponent(taskId)}/import-book`,
      {
        project_title: options.projectTitle?.trim() || null,
        voice_task_id: options.voiceTaskId === undefined ? null : (options.voiceTaskId?.trim() || ''),
        force: options.force ?? false,
      },
      { timeout: 60000 },
    ),
  )
}

export async function deleteStoryboardTask(taskId: string): Promise<void> {
  unwrap(await apiClient.delete(`/storyboard-tasks/${encodeURIComponent(taskId)}`))
}

export async function cleanupStoryboardTasks(): Promise<{ deleted_count: number; deleted_ids: string[] }> {
  return unwrap<{ deleted_count: number; deleted_ids: string[] }>(
    await apiClient.post('/storyboard-tasks/cleanup'),
  )
}

export function storyboardTaskOutputUrl(taskId: string): string {
  return withApiAuthUrl(`${API_BASE_URL}/storyboard-tasks/${encodeURIComponent(taskId)}/output`)
}

export function storyboardTaskStage1Url(taskId: string): string {
  return withApiAuthUrl(`${API_BASE_URL}/storyboard-tasks/${encodeURIComponent(taskId)}/stage1`)
}

export function storyboardTaskCliLogUrl(taskId: string): string {
  return withApiAuthUrl(`${API_BASE_URL}/storyboard-tasks/${encodeURIComponent(taskId)}/cli-log`)
}

export async function getLocalCliStatus(): Promise<LocalCliStatus> {
  return unwrap<LocalCliStatus>(await apiClient.get('/storyboard-tasks/cli-status'))
}

export async function createStoryboardTaskFromVoice(payload: {
  voice_task_id: string
  channel_id: string
  cli_provider?: string | null
  auto_continue_deepseek?: boolean | null
  project_title?: string | null
  auto_import?: boolean | null
  routing_mode?: StoryboardRoutingMode | null
  execution_mode?: DeepSeekExecutionMode | null
}): Promise<StoryboardTask> {
  return unwrap<StoryboardTask>(await apiClient.post('/storyboard-tasks/from-voice', payload))
}

export interface CreateStoryboardTaskFromSrtPayload {
  srtFile: File
  channelId: string
  cliProvider?: string | null
  autoContinueDeepseek?: boolean | null
  projectTitle?: string | null
  autoImport?: boolean | null
  routingMode?: StoryboardRoutingMode | null
  executionMode?: DeepSeekExecutionMode | null
}

export async function createStoryboardTaskFromSrt(
  payload: CreateStoryboardTaskFromSrtPayload,
): Promise<StoryboardTask> {
  const form = new FormData()
  form.append('srt_file', payload.srtFile)
  form.append('channel_id', payload.channelId)
  if (payload.cliProvider) form.append('cli_provider', payload.cliProvider)
  if (payload.autoContinueDeepseek != null) {
    form.append('auto_continue_deepseek', String(payload.autoContinueDeepseek))
  }
  if (payload.projectTitle?.trim()) form.append('project_title', payload.projectTitle.trim())
  if (payload.autoImport != null) form.append('auto_import', String(payload.autoImport))
  if (payload.routingMode) form.append('routing_mode', payload.routingMode)
  if (payload.executionMode) form.append('execution_mode', payload.executionMode)
  return unwrap<StoryboardTask>(
    await apiClient.post('/storyboard-tasks/from-srt', form, { timeout: 60000 }),
  )
}

export async function continueStoryboardTaskDeepSeek(
  taskId: string,
  options: {
    auto_import?: boolean | null
    routing_mode?: StoryboardRoutingMode | null
    batch_size?: number | null
    concurrency?: number | null
    execution_mode?: DeepSeekExecutionMode | null
  } = {},
): Promise<StoryboardTask> {
  return unwrap<StoryboardTask>(
    await apiClient.post(`/storyboard-tasks/${encodeURIComponent(taskId)}/continue-deepseek`, options),
  )
}
