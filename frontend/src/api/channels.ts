import { API_BASE_URL, apiClient, unwrap, withApiAuthUrl } from './client'
import type { DeepSeekExecutionMode, StoryboardRoutingMode } from './storyboardTasks'

export type ChannelPromptRole =
  | 'outline_plan'
  | 'script_batch_1_3'
  | 'script_batch_4_6'
  | 'script_batch_7_9'
  | 'spoken_polish'
  | 'storyboard_stage1'
  | 'publish_kit'
  | 'thumbnail_gen'
  | 'custom'

export type ChannelOutputContract =
  | 'stage1_master_json'
  | 'publish_kit_json'
  | 'markdown'
  | 'plain_text'
  | 'image'
  | 'custom'

export type ChannelTopicStatus = 'planned' | 'scripting' | 'voiced' | 'producing' | 'published'
export type ChannelCliProvider = 'codex' | 'antigravity' | 'inherit_global'
export type ChannelAssetKind = 'style_bible' | 'template_xlsx' | 'topic_file'

export interface ChannelStoryboardDefaults {
  routing_mode: StoryboardRoutingMode
  batch_size: number
  concurrency: number
  max_repair_rounds: number
  execution_mode: DeepSeekExecutionMode
  auto_import: boolean
}

export interface ChannelItem {
  id: string
  code: string
  name: string
  display_title: string
  description: string
  language: string
  aspect_ratio: string
  voice_profile_id: string | null
  voice_profile_name: string
  shared_voice_channel_count: number
  style_bible_filename: string
  has_style_bible: boolean
  topic_file_filename: string
  has_topic_file: boolean
  template_xlsx_filename: string
  has_template_xlsx: boolean
  cli_provider: ChannelCliProvider
  auto_trigger_stage1: boolean
  auto_continue_deepseek: boolean
  storyboard_defaults: ChannelStoryboardDefaults
  storyboard_prompt_ready: boolean
  prompts_count: number
  topics_count: number
  created_at: string
  updated_at: string
}

export interface ChannelPromptItem {
  id: string
  channel_id: string
  role: ChannelPromptRole
  title: string
  usage_notes: string
  content: string
  required_inputs: string[]
  output_contract: ChannelOutputContract
  is_enabled: boolean
  position: number
  updated_at: string
}

export interface ChannelTopicItem {
  id: string
  channel_id: string
  episode_code: string
  title: string
  target_keyword: string
  core_angle: string
  rationale: string
  outline_text: string
  status: ChannelTopicStatus
  voice_task_id: string | null
  position: number
  created_at: string
  updated_at: string
}

export interface ChannelMeta {
  prompt_roles: Array<{ value: ChannelPromptRole; label: string }>
  output_contracts: ChannelOutputContract[]
  topic_statuses: ChannelTopicStatus[]
  cli_providers: ChannelCliProvider[]
}

export interface ChannelImportPreview {
  source_format: 'channel_bundle_v2' | 'prompt_categories_v1'
  channels: Array<{
    code: string
    name: string
    display_title: string
    description: string
    language: string
    aspect_ratio: string
    cli_provider: ChannelCliProvider
    auto_trigger_stage1: boolean
    auto_continue_deepseek: boolean
    storyboard_defaults: ChannelStoryboardDefaults
    prompts: Array<{
      role: ChannelPromptRole
      title: string
      usage_notes: string
      required_inputs: string[]
      output_contract: ChannelOutputContract
      is_enabled: boolean
      content: string
    }>
    topics: Array<{
      episode_code: string
      title: string
      target_keyword: string
      core_angle: string
      rationale: string
      outline_text: string
      status: ChannelTopicStatus
    }>
  }>
}

export async function getChannelMeta(): Promise<ChannelMeta> {
  return unwrap<ChannelMeta>(await apiClient.get('/channels/meta'))
}

export async function listChannels(): Promise<ChannelItem[]> {
  return unwrap<ChannelItem[]>(await apiClient.get('/channels'))
}

export async function createChannel(payload: Partial<ChannelItem> & { name: string }): Promise<ChannelItem> {
  return unwrap<ChannelItem>(await apiClient.post('/channels', payload))
}

export async function updateChannel(channelId: string, payload: Partial<ChannelItem>): Promise<ChannelItem> {
  return unwrap<ChannelItem>(await apiClient.put(`/channels/${encodeURIComponent(channelId)}`, payload))
}

export async function deleteChannel(channelId: string): Promise<void> {
  unwrap(await apiClient.delete(`/channels/${encodeURIComponent(channelId)}`))
}

export async function exportChannelBundle(channelId: string): Promise<Record<string, unknown>> {
  return unwrap<Record<string, unknown>>(await apiClient.get(`/channels/${encodeURIComponent(channelId)}/export`))
}

export async function previewChannelImport(bundle: Record<string, unknown>): Promise<ChannelImportPreview> {
  return unwrap<ChannelImportPreview>(await apiClient.post('/channels/import-preview', { bundle }))
}

export async function importChannelBundle(
  bundle: Record<string, unknown>,
  options: { target_channel_id?: string | null; replace_prompts?: boolean } = {},
): Promise<{ source_format: string; channels: ChannelItem[]; renamed: Array<{ original: string; resolved: string }> }> {
  return unwrap(
    await apiClient.post('/channels/import', {
      bundle,
      target_channel_id: options.target_channel_id || null,
      replace_prompts: options.replace_prompts ?? false,
    }),
  )
}

export async function uploadChannelAsset(channelId: string, kind: ChannelAssetKind, file: File): Promise<ChannelItem> {
  const form = new FormData()
  form.append('file', file)
  return unwrap<ChannelItem>(
    await apiClient.post(`/channels/${encodeURIComponent(channelId)}/assets/${kind}`, form, { timeout: 60000 }),
  )
}

export async function previewChannelAsset(
  channelId: string,
  kind: ChannelAssetKind,
): Promise<{ filename: string; size_bytes: number; content: string; truncated: boolean }> {
  return unwrap(
    await apiClient.get(`/channels/${encodeURIComponent(channelId)}/assets/${kind}`, { params: { preview: true } }),
  )
}

export async function deleteChannelAsset(channelId: string, kind: ChannelAssetKind): Promise<ChannelItem> {
  return unwrap<ChannelItem>(await apiClient.delete(`/channels/${encodeURIComponent(channelId)}/assets/${kind}`))
}

export function channelAssetDownloadUrl(channelId: string, kind: ChannelAssetKind): string {
  return withApiAuthUrl(`${API_BASE_URL}/channels/${encodeURIComponent(channelId)}/assets/${kind}`)
}

export async function listChannelPrompts(channelId: string): Promise<ChannelPromptItem[]> {
  return unwrap<ChannelPromptItem[]>(await apiClient.get(`/channels/${encodeURIComponent(channelId)}/prompts`))
}

export async function createChannelPrompt(
  channelId: string,
  payload: Omit<ChannelPromptItem, 'id' | 'channel_id' | 'position' | 'updated_at'>,
): Promise<ChannelPromptItem> {
  return unwrap<ChannelPromptItem>(
    await apiClient.post(`/channels/${encodeURIComponent(channelId)}/prompts`, payload),
  )
}

export async function updateChannelPrompt(
  channelId: string,
  promptId: string,
  payload: Partial<Omit<ChannelPromptItem, 'id' | 'channel_id' | 'updated_at'>>,
): Promise<ChannelPromptItem> {
  return unwrap<ChannelPromptItem>(
    await apiClient.put(`/channels/${encodeURIComponent(channelId)}/prompts/${encodeURIComponent(promptId)}`, payload),
  )
}

export async function deleteChannelPrompt(channelId: string, promptId: string): Promise<void> {
  unwrap(
    await apiClient.delete(`/channels/${encodeURIComponent(channelId)}/prompts/${encodeURIComponent(promptId)}`),
  )
}

export async function listChannelTopics(channelId: string): Promise<ChannelTopicItem[]> {
  return unwrap<ChannelTopicItem[]>(await apiClient.get(`/channels/${encodeURIComponent(channelId)}/topics`))
}

export async function createChannelTopic(
  channelId: string,
  payload: Partial<ChannelTopicItem> & { title: string },
): Promise<ChannelTopicItem> {
  return unwrap<ChannelTopicItem>(
    await apiClient.post(`/channels/${encodeURIComponent(channelId)}/topics`, payload),
  )
}

export async function updateChannelTopic(
  channelId: string,
  topicId: string,
  payload: Partial<ChannelTopicItem>,
): Promise<ChannelTopicItem> {
  return unwrap<ChannelTopicItem>(
    await apiClient.put(`/channels/${encodeURIComponent(channelId)}/topics/${encodeURIComponent(topicId)}`, payload),
  )
}

export async function deleteChannelTopic(channelId: string, topicId: string): Promise<void> {
  unwrap(
    await apiClient.delete(`/channels/${encodeURIComponent(channelId)}/topics/${encodeURIComponent(topicId)}`),
  )
}
