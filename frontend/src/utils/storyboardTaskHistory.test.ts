import { describe, expect, it } from 'vitest'
import type { StoryboardTask } from '../api/storyboardTasks'
import {
  countStoryboardTasksByCategory,
  filterStoryboardTasks,
  isStoryboardTaskActive,
  storyboardTaskBadge,
  storyboardTaskCategory,
  storyboardTaskSourceLabel,
} from './storyboardTaskHistory'

function makeTask(overrides: Partial<StoryboardTask> = {}): StoryboardTask {
  return {
    id: 'task-1',
    source_type: 'upload',
    source_filename: 'stage1_master.json',
    project_title: '默认项目',
    channel_id: null,
    channel_name: null,
    stage1_provider: 'upload',
    auto_continue_deepseek: false,
    stage1_attempts: 0,
    stage1_session_id: null,
    stage1_summary: null,
    stage1_exists: true,
    cli_log_exists: false,
    execution_view: null,
    voice_task_id: null,
    voice_title: null,
    book_id: null,
    has_srt: false,
    srt_name: null,
    status: 'succeeded',
    cancelling: false,
    auto_import: true,
    routing_mode: 'hybrid',
    batch_size: 15,
    concurrency: 1,
    max_repair_rounds: 2,
    resume: true,
    execution_mode: 'off_peak',
    waiting_for_off_peak: false,
    next_off_peak_at: null,
    options: {},
    shots_count: 12,
    cues_count: 20,
    assets_count: 4,
    hero_shots_count: 3,
    completed_batches: 2,
    total_batches: 2,
    checkpoint_batches: 2,
    error_count: 0,
    warning_count: 0,
    output_xlsx_exists: true,
    result: null,
    logs: [],
    error: null,
    created_at: '2026-12-21T01:00:00Z',
    updated_at: '2026-12-21T01:05:00Z',
    started_at: '2026-12-21T01:00:05Z',
    finished_at: '2026-12-21T01:05:00Z',
    ...overrides,
  }
}

describe('storyboardTaskHistory', () => {
  it('categorizes statuses and detects active tasks', () => {
    expect(isStoryboardTaskActive('stage1_running')).toBe(true)
    expect(isStoryboardTaskActive('queued')).toBe(true)
    expect(isStoryboardTaskActive('stage1_ready')).toBe(false)
    expect(isStoryboardTaskActive('succeeded')).toBe(false)

    expect(storyboardTaskCategory('stage1_queued')).toBe('active')
    expect(storyboardTaskCategory('running')).toBe('active')
    expect(storyboardTaskCategory('stage1_ready')).toBe('action_needed')
    expect(storyboardTaskCategory('needs_review')).toBe('action_needed')
    expect(storyboardTaskCategory('succeeded')).toBe('succeeded')
    expect(storyboardTaskCategory('failed')).toBe('ended')
    expect(storyboardTaskCategory('cancelled')).toBe('ended')
  })

  it('formats status badges and source labels', () => {
    expect(storyboardTaskBadge(makeTask({ status: 'succeeded', book_id: 'book-1' }))).toBe('已完成 · 已入库')
    expect(storyboardTaskBadge(makeTask({ status: 'succeeded', book_id: null }))).toBe('已完成')
    expect(storyboardTaskBadge(makeTask({ status: 'queued', waiting_for_off_peak: true }))).toBe('DeepSeek 等空闲')
    expect(storyboardTaskBadge(makeTask({ status: 'running', completed_batches: 3, total_batches: 10 }))).toBe('DeepSeek 3/10')
    expect(storyboardTaskBadge(makeTask({ status: 'needs_review', error_count: 2 }))).toBe('QA 异常 (2)')
    expect(storyboardTaskBadge(makeTask({ status: 'stage1_running', stage1_provider: 'codex' }))).toBe('Stage 1 策划中 · codex')

    expect(storyboardTaskSourceLabel(makeTask({ stage1_provider: 'codex' }))).toBe('Codex CLI')
    expect(storyboardTaskSourceLabel(makeTask({ stage1_provider: 'upload', source_type: 'upload' }))).toBe('手动上传')
  })

  it('counts and filters tasks by category and keyword', () => {
    const tasks = [
      makeTask({ id: '1', status: 'running', project_title: '斯多葛哲学 Ep01', channel_name: '哲学频道' }),
      makeTask({ id: '2', status: 'stage1_ready', project_title: '睡眠科学', voice_title: '睡眠口播' }),
      makeTask({ id: '3', status: 'succeeded', book_id: 'b1', project_title: '历史人物', source_filename: 'history.json' }),
      makeTask({ id: '4', status: 'failed', project_title: '失败测试', error: 'DeepSeek timeout' }),
      makeTask({ id: '5', status: 'cancelled', project_title: '已取消测试' }),
    ]

    expect(countStoryboardTasksByCategory(tasks)).toEqual({
      all: 5,
      active: 1,
      action_needed: 1,
      succeeded: 1,
      ended: 2,
    })

    expect(filterStoryboardTasks(tasks, 'ended').map(t => t.id)).toEqual(['4', '5'])
    expect(filterStoryboardTasks(tasks, 'all', '哲学频道').map(t => t.id)).toEqual(['1'])
    expect(filterStoryboardTasks(tasks, 'all', 'timeout').map(t => t.id)).toEqual(['4'])
    expect(filterStoryboardTasks(tasks, 'succeeded', 'history').map(t => t.id)).toEqual(['3'])
    expect(filterStoryboardTasks(tasks, 'active', 'history')).toEqual([])
  })
})
