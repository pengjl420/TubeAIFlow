import { apiClient, unwrap } from './client'

export const TRANSCRIPT_PROMPT_KEY = 'transcript_segmentation'

export interface StandardPrompt {
  key: string
  title: string
  content: string
  usage_notes: string
  updated_at: string
  category_id: string | null
  position: number
}

export type PromptFields = Pick<StandardPrompt, 'title' | 'content' | 'usage_notes' | 'category_id'>

export interface PromptCategory {
  id: string
  name: string
  position: number
}

export interface CategoryFields {
  id: string | null
  name: string
}

export interface ExportedPromptItem {
  title: string
  usage_notes: string
  content: string
}

export interface ExportedCategoryItem {
  name: string
  prompts: ExportedPromptItem[]
}

export interface PromptCategoryBundle {
  format: string
  version: number
  exported_at?: string
  categories: ExportedCategoryItem[]
}

export interface ImportPromptCategoriesResult {
  categories: PromptCategory[]
  prompts: StandardPrompt[]
  renamed: Array<{ original: string; resolved: string }>
}

export async function listStandardPrompts() {
  return unwrap<StandardPrompt[]>(await apiClient.get('/standard-prompts'))
}

export async function updateStandardPromptOrder(categoryId: string, expected: string[], keys: string[]) {
  return unwrap<Array<Pick<StandardPrompt, 'key' | 'position'>>>(
    await apiClient.put('/standard-prompts/order', { category_id: categoryId, expected, keys }),
  )
}

export async function createStandardPrompt(fields: PromptFields) {
  return unwrap<StandardPrompt>(await apiClient.post('/standard-prompts', fields))
}

export async function updateStandardPrompt(key: string, fields: PromptFields | string) {
  const payload = typeof fields === 'string' ? { content: fields } : fields
  return unwrap<StandardPrompt>(await apiClient.put(`/standard-prompts/${encodeURIComponent(key)}`, payload))
}

export async function deleteStandardPrompt(key: string) {
  return unwrap<{ key: string }>(await apiClient.delete(`/standard-prompts/${encodeURIComponent(key)}`))
}

export async function listPromptCategories() {
  return unwrap<PromptCategory[]>(await apiClient.get('/standard-prompts/categories'))
}

export async function updatePromptCategories(expected: CategoryFields[], categories: CategoryFields[]) {
  return unwrap<PromptCategory[]>(await apiClient.put('/standard-prompts/categories', { expected, categories }))
}

export async function exportPromptCategories(categoryIds: string[]) {
  return unwrap<PromptCategoryBundle>(
    await apiClient.post('/standard-prompts/categories/export', { category_ids: categoryIds }),
  )
}

export async function importPromptCategories(bundle: PromptCategoryBundle) {
  return unwrap<ImportPromptCategoriesResult>(
    await apiClient.post('/standard-prompts/categories/import', bundle),
  )
}
