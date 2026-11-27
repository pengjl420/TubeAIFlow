import { apiClient, unwrap } from './client'
import type { VoiceLanguage } from './voices'

export type SubtitleMode = 'original' | 'spoken'
export interface SubtitleFile {
  filename: string
  content: string
}

export const subtitleModes = [
  { id: 'original', label: '按原始分段', description: '每个非空行生成一条字幕，保留原稿分段。' },
  { id: 'spoken', label: '按口播拆分', description: '按原稿标点断句，导出的字幕正文去除标点。' },
] as const

export async function generateTaskSubtitles(taskId: string, mode: SubtitleMode) {
  return unwrap<SubtitleFile>(await apiClient.post(
    `/tools/voice-generation/tasks/${encodeURIComponent(taskId)}/subtitles`, { mode }, { timeout: 0 },
  ))
}

export async function testSubtitles(audio: File, text: string, language: VoiceLanguage, mode: SubtitleMode) {
  const form = new FormData()
  form.set('audio', audio)
  form.set('text', text)
  form.set('language', language)
  form.set('mode', mode)
  return unwrap<SubtitleFile>(await apiClient.post('/tools/voice-generation/subtitle-test', form, { timeout: 0 }))
}

export function downloadSubtitles(file: SubtitleFile) {
  const url = URL.createObjectURL(new Blob([file.content], { type: 'text/plain;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url
  link.download = file.filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}
