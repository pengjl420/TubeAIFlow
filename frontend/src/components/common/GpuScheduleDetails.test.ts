import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { expect, it } from 'vitest'
import type { GpuSchedule, ScheduleItem } from '../../api/cloudGpu'
import GpuScheduleDetails from './GpuScheduleDetails.vue'

const empty: GpuSchedule = {
  current: null, target: null, permit: null, port: null, reason: null, retry_at: null, items: [],
}

const row: ScheduleItem = {
  id: 'a', phase: 'video', title: '第一集', state: 'yielded', sequence: 1, position: 2,
  kind: '批次', port: 8189, created_at: 123, paused: false,
}

function render(schedule: GpuSchedule) {
  return renderToString(createSSRApp(GpuScheduleDetails, { schedule }))
}

it('keeps an idle permit separate from an in-flight workflow', async () => {
  const html = await render({ ...empty, permit: 'image', port: 8189 })
  expect(html).toMatch(/在途工作流<\/dt><dd[^>]*>无/)
  expect(html).toMatch(/当前许可<\/dt><dd[^>]*>G2 图片/)
  expect(html).toContain('暂无就绪任务')
  expect(html).toContain('当前没有云端生成任务')
})

it('shows reconciliation, automatic yield and user pause independently', async () => {
  const html = await render({
    ...empty, current: 'video', target: 'narration', reason: '等待核对', items: [
      { ...row, id: 'active', paused: true, position: null, state: 'submission_unknown' },
      { ...row, id: 'voice', kind: '配音', phase: 'narration', position: 1, state: 'ready' },
      row,
      { ...row, id: 'held', paused: true, position: null, state: 'paused' },
    ],
  })
  for (const text of ['G3 视频', 'G1 配音', '等待核对', '提交结果待核对', '已暂停后续提交', '自动让出', '用户暂停']) {
    expect(html).toContain(text)
  }
  expect(html.indexOf('就绪')).toBeLessThan(html.indexOf('自动让出'))
})
