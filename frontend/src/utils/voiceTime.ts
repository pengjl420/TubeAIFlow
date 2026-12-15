import type { VoiceGenerationTask } from '../api/voiceGeneration'
import { formatDuration } from './time'

type Timing = Pick<VoiceGenerationTask, 'status' | 'started_at' | 'finished_at' | 'duration_seconds'>

export function generationTime(task: Timing, now: Date) {
  if (task.status === 'running' && task.started_at) {
    return formatDuration((now.getTime() - Date.parse(task.started_at)) / 1000, '—')
  }
  return formatDuration(task.finished_at ? task.duration_seconds : null, '—')
}
