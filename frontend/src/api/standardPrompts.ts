import { apiClient, unwrap } from './client'

export const TRANSCRIPT_PROMPT_KEY = 'transcript_segmentation'

export interface StandardPrompt {
  key: string
  title: string
  content: string
  updated_at: string
}

export async function listStandardPrompts() {
  return unwrap<StandardPrompt[]>(await apiClient.get('/standard-prompts'))
}

export async function updateStandardPrompt(key: string, content: string) {
  return unwrap<StandardPrompt>(await apiClient.put(`/standard-prompts/${key}`, { content }))
}
