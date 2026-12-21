import type { StoryboardTask, StoryboardTaskStatus } from '../api/storyboardTasks'

export type StoryboardHistoryFilter = 'all' | 'active' | 'action_needed' | 'succeeded' | 'ended'

export const STORYBOARD_ACTIVE_STATUSES: readonly StoryboardTaskStatus[] = [
  'stage1_queued',
  'stage1_running',
  'stage1_validating',
  'queued',
  'running',
]

export function isStoryboardTaskActive(status?: StoryboardTaskStatus | null): boolean {
  return Boolean(status && STORYBOARD_ACTIVE_STATUSES.includes(status))
}

export function storyboardTaskCategory(
  status: StoryboardTaskStatus,
): Exclude<StoryboardHistoryFilter, 'all'> {
  if (isStoryboardTaskActive(status)) return 'active'
  if (status === 'stage1_ready' || status === 'needs_review') return 'action_needed'
  if (status === 'succeeded') return 'succeeded'
  return 'ended'
}

export function storyboardTaskBadge(task: Pick<
  StoryboardTask,
  'status' | 'stage1_provider' | 'waiting_for_off_peak' | 'completed_batches' | 'total_batches' | 'error_count' | 'book_id'
>): string {
  if (task.status === 'stage1_queued') return 'Stage 1 排队中'
  if (task.status === 'stage1_running') return `Stage 1 策划中 · ${task.stage1_provider || 'CLI'}`
  if (task.status === 'stage1_validating') return 'Stage 1 校验中'
  if (task.status === 'stage1_ready') return 'Stage 1 待确认'
  if (task.status === 'queued') return task.waiting_for_off_peak ? 'DeepSeek 等空闲' : 'DeepSeek 排队中'
  if (task.status === 'running') {
    return task.total_batches ? `DeepSeek ${task.completed_batches}/${task.total_batches}` : 'DeepSeek 生成中'
  }
  if (task.status === 'needs_review') return task.error_count > 0 ? `QA 异常 (${task.error_count})` : '待确认导入'
  if (task.status === 'cancelled') return '已取消'
  if (task.status === 'failed') return '生成失败'
  return task.book_id ? '已完成 · 已入库' : '已完成'
}

export function storyboardTaskSourceLabel(task: Pick<StoryboardTask, 'source_type' | 'stage1_provider'>): string {
  const provider = (task.stage1_provider || '').trim()
  if (provider && provider !== 'upload') {
    if (provider === 'codex') return 'Codex CLI'
    if (provider === 'antigravity') return 'Antigravity CLI'
    return provider
  }
  if (task.source_type === 'upload') return '手动上传'
  if (task.source_type === 'local_ai') return '本地 AI'
  return task.source_type || '手动上传'
}

export function countStoryboardTasksByCategory(
  tasks: readonly StoryboardTask[],
): Record<StoryboardHistoryFilter, number> {
  const counts: Record<StoryboardHistoryFilter, number> = {
    all: tasks.length,
    active: 0,
    action_needed: 0,
    succeeded: 0,
    ended: 0,
  }
  for (const task of tasks) {
    counts[storyboardTaskCategory(task.status)] += 1
  }
  return counts
}

export function filterStoryboardTasks(
  tasks: readonly StoryboardTask[],
  filter: StoryboardHistoryFilter,
  query = '',
): StoryboardTask[] {
  const term = query.trim().toLowerCase()
  return tasks.filter(task => {
    if (filter !== 'all' && storyboardTaskCategory(task.status) !== filter) return false
    if (!term) return true
    return [
      task.project_title,
      task.source_filename,
      task.channel_name,
      task.voice_title,
      task.stage1_provider,
      task.error,
    ].some(field => (field || '').toLowerCase().includes(term))
  })
}
