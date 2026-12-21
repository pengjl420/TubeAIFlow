import type {
  ChannelCliProvider,
  ChannelOutputContract,
  ChannelPromptRole,
  ChannelTopicStatus,
} from '../api/channels'
import type { DeepSeekExecutionMode, StoryboardRoutingMode } from '../api/storyboardTasks'

export interface SelectOption<T extends string | number = string> {
  value: T
  label: string
}

export const CHANNEL_LANGUAGE_OPTIONS: ReadonlyArray<SelectOption<string>> = [
  { value: 'en', label: '英语 (en)' },
  { value: 'zh', label: '简体中文 (zh)' },
  { value: 'zh-TW', label: '繁体中文 (zh-TW)' },
  { value: 'ja', label: '日语 (ja)' },
  { value: 'ko', label: '韩语 (ko)' },
  { value: 'es', label: '西班牙语 (es)' },
  { value: 'fr', label: '法语 (fr)' },
  { value: 'de', label: '德语 (de)' },
]

export const CHANNEL_ASPECT_RATIO_OPTIONS: ReadonlyArray<SelectOption<string>> = [
  { value: '16:9', label: '16:9 横屏（YouTube 长视频）' },
  { value: '9:16', label: '9:16 竖屏（Shorts）' },
  { value: '1:1', label: '1:1 方形' },
  { value: '4:3', label: '4:3 传统横屏' },
]

export const CHANNEL_CLI_PROVIDER_OPTIONS: ReadonlyArray<SelectOption<ChannelCliProvider>> = [
  { value: 'codex', label: 'Codex CLI（推荐）' },
  { value: 'antigravity', label: 'Antigravity CLI（预留）' },
  { value: 'inherit_global', label: '跟随系统设置默认' },
]

export const STORYBOARD_ROUTING_OPTIONS: ReadonlyArray<SelectOption<StoryboardRoutingMode>> = [
  { value: 'hybrid', label: '混合路由 (Hybrid · 推荐)' },
  { value: 'all_pro', label: '全量 Pro' },
  { value: 'all_flash', label: '全量 Flash' },
]

export const STORYBOARD_EXECUTION_OPTIONS: ReadonlyArray<SelectOption<DeepSeekExecutionMode>> = [
  { value: 'immediate', label: '立即执行' },
  { value: 'off_peak', label: '空闲时段自动执行' },
]

export const STORYBOARD_BATCH_SIZE_OPTIONS: ReadonlyArray<SelectOption<number>> = [
  { value: 5, label: '5 镜头 / 批' },
  { value: 10, label: '10 镜头 / 批' },
  { value: 12, label: '12 镜头 / 批' },
  { value: 15, label: '15 镜头 / 批（推荐）' },
  { value: 20, label: '20 镜头 / 批' },
  { value: 25, label: '25 镜头 / 批' },
  { value: 30, label: '30 镜头 / 批' },
]

export const STORYBOARD_CONCURRENCY_OPTIONS: ReadonlyArray<SelectOption<number>> = [
  { value: 1, label: '1 并发（最稳）' },
  { value: 2, label: '2 并发' },
  { value: 3, label: '3 并发（推荐）' },
  { value: 4, label: '4 并发' },
  { value: 5, label: '5 并发' },
  { value: 6, label: '6 并发' },
  { value: 7, label: '7 并发' },
  { value: 8, label: '8 并发（最高）' },
]

export const STORYBOARD_REPAIR_ROUND_OPTIONS: ReadonlyArray<SelectOption<number>> = [
  { value: 0, label: '0 轮（不自动修复）' },
  { value: 1, label: '1 轮' },
  { value: 2, label: '2 轮（推荐）' },
  { value: 3, label: '3 轮' },
  { value: 4, label: '4 轮' },
  { value: 5, label: '5 轮' },
]

export const OUTPUT_CONTRACT_LABELS: Record<ChannelOutputContract, string> = {
  stage1_master_json: 'Stage 1 分镜 JSON (stage1_master_json)',
  publish_kit_json: '发布套件 JSON (publish_kit_json)',
  markdown: 'Markdown 文档 (markdown)',
  plain_text: '纯文本脚本 (plain_text)',
  image: '图片产物 (image)',
  custom: '自定义格式 (custom)',
}

export const OUTPUT_CONTRACT_SHORT_LABELS: Record<ChannelOutputContract, string> = {
  stage1_master_json: 'Stage 1 JSON',
  publish_kit_json: '发布套件 JSON',
  markdown: 'Markdown',
  plain_text: '纯文本',
  image: '图片',
  custom: '自定义',
}

export const REQUIRED_INPUT_PRESETS: ReadonlyArray<SelectOption<string>> = [
  { value: 'srt_file', label: '字幕文件 (srt_file)' },
  { value: 'xlsx_template', label: '8 表分镜模板 (xlsx_template)' },
  { value: 'style_bible', label: '频道风格圣经 (style_bible)' },
  { value: 'episode_brief', label: '单集选题简报 (episode_brief)' },
  { value: 'script_txt', label: '剧本文本 (script_txt)' },
  { value: 'thumbnail_concept', label: '封面创意 (thumbnail_concept)' },
]

export const REQUIRED_INPUT_LABELS: Record<string, string> = Object.fromEntries(
  REQUIRED_INPUT_PRESETS.map(item => [item.value, item.label]),
)

export const PROMPT_ROLE_DEFAULTS: Record<
  ChannelPromptRole,
  { output_contract: ChannelOutputContract; required_inputs: string[] }
> = {
  outline_plan: { output_contract: 'markdown', required_inputs: ['style_bible', 'episode_brief'] },
  script_batch_1_3: { output_contract: 'plain_text', required_inputs: ['style_bible'] },
  script_batch_4_6: { output_contract: 'plain_text', required_inputs: [] },
  script_batch_7_9: { output_contract: 'plain_text', required_inputs: [] },
  spoken_polish: { output_contract: 'plain_text', required_inputs: ['script_txt'] },
  storyboard_stage1: { output_contract: 'stage1_master_json', required_inputs: ['srt_file', 'xlsx_template'] },
  publish_kit: { output_contract: 'publish_kit_json', required_inputs: ['style_bible', 'srt_file'] },
  thumbnail_gen: { output_contract: 'image', required_inputs: ['thumbnail_concept'] },
  custom: { output_contract: 'custom', required_inputs: [] },
}

export const TOPIC_STATUS_META: Record<
  ChannelTopicStatus,
  { label: string; tone: 'neutral' | 'info' | 'warning' | 'accent' | 'success' }
> = {
  planned: { label: '待策划', tone: 'neutral' },
  scripting: { label: '剧本中', tone: 'info' },
  voiced: { label: '已配音', tone: 'warning' },
  producing: { label: '制作中', tone: 'accent' },
  published: { label: '已发布', tone: 'success' },
}

export function withCurrentOption<T extends string | number>(
  options: ReadonlyArray<SelectOption<T>>,
  current: T | null | undefined,
  formatFallback?: (val: T) => string,
): SelectOption<T>[] {
  if (current === null || current === undefined || current === '') {
    return [...options]
  }
  if (options.some(opt => opt.value === current)) {
    return [...options]
  }
  return [
    ...options,
    {
      value: current,
      label: formatFallback ? formatFallback(current) : `${String(current)}（自定义）`,
    },
  ]
}

export function formatLanguageShort(code: string): string {
  const found = CHANNEL_LANGUAGE_OPTIONS.find(opt => opt.value === code)
  if (found) return found.label.split(' ')[0]
  return code || 'en'
}
