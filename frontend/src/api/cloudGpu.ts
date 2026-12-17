import { apiClient, unwrap } from './client'

export const groupNames = { narration: 'G1 配音', image: 'G2 图片', video: 'G3 视频' }
export type GpuGroup = keyof typeof groupNames

export const scheduleStates = {
  ready: '就绪', queued: '排队中', yielded: '自动让出', paused: '用户暂停',
  remote: '远端在途', waiting_remote: '等待远端核对', submitting: '正在提交',
  submission_unknown: '提交结果待核对', downloading: '下载归档中', waiting_download: '等待恢复下载',
  waiting_references: '等待参考图', same_book: '等待同一项目完成', retry: '等待下次检查',
  uploading: '准备提交中', waiting_turn: '等待同一连接的前序任务',
  preparing: '阶段准备中', power: '实例启停保护', configuration: '连接配置异常',
}

export interface ScheduleItem {
  id: string
  title: string
  kind: string
  phase: GpuGroup
  port: number | null
  state: keyof typeof scheduleStates
  position: number | null
  paused: boolean
  created_at: number
  sequence: number
}

export interface GpuSchedule {
  current: GpuGroup | null
  target: GpuGroup | null
  permit: GpuGroup | null
  port: number | null
  reason: string | null
  retry_at: number | null
  items: ScheduleItem[]
}

export async function getGpuBindings() {
  return unwrap<Array<{ visual_port: number, narration_remote_port: number }>>(
    await apiClient.get('/cloud-gpu-instances'),
  )
}

export async function ensureNarration(port: number) {
  return unwrap<{ message: string }>(await apiClient.post(`/cloud-gpu-instances/${port}/ensure-narration`))
}

export async function getGpuSchedule() {
  return unwrap<GpuSchedule>(await apiClient.get('/cloud-gpu-instances/schedule'))
}
