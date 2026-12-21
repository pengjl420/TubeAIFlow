import { apiClient, unwrap } from './client'

export interface Kit {
  schema_version: 1
  title: string
  tags: string[]
  description: string
  subscribe_cta: string
  chapters: { cue_order: number; start_ms: number; title: string }[]
  disclaimer: string
  pinned_comment: string
  thumbnail_concept: {
    core_visual_concept: string
    main_subject: string
    composition: string
    lighting_and_color: string
    typography: { text: string; font: string; color: string; placement: string }
    overall_visual_impact: string
    avoid: string[]
  }
}
export interface Summary {
  id: string
  title: string
  status: string
  role: string
  updated_at: string
}
export interface Publication extends Summary {
  run_id: string
  revision: number
  provider: string
  stale?: boolean
  error: string
  kit?: Kit
  images: { id: string; revision: number; width: number; height: number }[]
}

export async function history(channel_id: string, voice_id?: string) {
  return unwrap<Summary[]>(await apiClient.get('/publishing', { params: { channel_id, voice_id } }))
}
export async function start(channel: string, voice?: string, file?: File) {
  const form = new FormData()
  form.set('channel_id', channel)
  if (voice) form.set('voice_id', voice)
  if (file) form.set('file', file)
  return unwrap<Publication>(await apiClient.post('/publishing', form))
}
export async function detail(id: string) {
  return unwrap<Publication>(await apiClient.get('/publishing/' + id))
}
export async function act(task: Publication, op: string, kit?: Kit) {
  const { revision, run_id } = task
  return unwrap<Publication>(await apiClient.post('/publishing/' + task.id + '/' + op, kit, { params: { revision, run_id } }))
}
export async function preview(id: string, image: string) {
  const response = await apiClient.get<Blob>(`/publishing/${id}/images/${image}`, { responseType: 'blob' })
  return URL.createObjectURL(response.data)
}
export function timestamp(ms: number) {
  const seconds = Math.floor(ms / 1000)
  const pad = (n: number) => String(n).padStart(2, '0')
  const hours = Math.floor(seconds / 3600)
  return (hours ? hours + ':' : '') + pad(Math.floor(seconds / 60) % 60) + ':' + pad(seconds % 60)
}
export function chapterText(kit: Kit) {
  return kit.chapters.map(ch => timestamp(ch.start_ms) + ' ' + ch.title).join('\n')
}
export function description(kit: Kit) {
  return [kit.description, kit.subscribe_cta, chapterText(kit), kit.disclaimer].join('\n\n')
}
