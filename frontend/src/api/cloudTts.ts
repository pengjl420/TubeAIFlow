import { API_BASE_URL, apiClient, unwrap } from './client'

export interface NarrationConnection {
  connection_port: number
  local_port: number
}

export interface NarrationReadiness {
  devices: string[]
  cuda_visible: boolean
  engines: Record<string, boolean>
  alignment: boolean
}

export interface NarrationInput extends NarrationConnection {
  request_id: string
  voice_id: string
  text: string
  require_gpu: boolean
  align: boolean
}

export interface NarrationTest {
  id: string
  voice_name: string
  engine: string
  text: string
  status: string
  prompt_id: string
  device: string
  duration: number | null
  error: string
  created_at: number
  updated_at: number
  has_srt: boolean
  alignment: { text: string; start_time: number; end_time: number }[]
}

const path = '/cloud-tts-tests'

export async function checkNarration(input: NarrationConnection) {
  return unwrap<NarrationReadiness>(await apiClient.post(`${path}/check`, input, { timeout: 60000 }))
}

export async function createNarrationTest(input: NarrationInput) {
  return unwrap<NarrationTest>(await apiClient.post(path, input))
}

export async function listNarrationTests() {
  return unwrap<NarrationTest[]>(await apiClient.get(path))
}

export function narrationAudioUrl(id: string, download = false) {
  return `${API_BASE_URL}${path}/${encodeURIComponent(id)}/audio${download ? '?download=true' : ''}`
}

export function narrationSubtitleUrl(id: string) {
  return `${API_BASE_URL}${path}/${encodeURIComponent(id)}/subtitle`
}
