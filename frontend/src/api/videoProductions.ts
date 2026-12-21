import { apiClient, unwrap } from './client'

export type Stage = 'voice' | 'excel' | 'batch' | 'edit' | 'upload'
export type ProductionStatus = 'running' | 'waiting' | 'attention' | 'published'
export interface ProductionStage {
  status: string
  source: 'auto' | 'manual'
  started_at: string | null
  finished_at: string | null
  detail: string | null
  error: string | null
}
export interface ProductionLinks {
  title: string
  voice_task_id: string | null
  book_id: string | null
  batch_id: string | null
}
export interface Production extends ProductionLinks {
  id: string
  created_at: string
  updated_at: string
  published_at: string | null
  release_date: string | null
  youtube_url: string | null
  voice_available: boolean
  voice_duration: number | null
  book_available: boolean
  batch_available: boolean
  storyboard_task_id?: string | null
  storyboard_progress?: {
    completed: number
    total: number
    error_count: number
    warning_count: number
    status: string
  } | null
  active_stage: Stage
  status: ProductionStatus
  waiting_since: string | null
  stages: Record<Stage, ProductionStage>
}
export interface ProductionDetail extends Production {
  batch_progress: { total: number, images: number, videos: number } | null
  events: { id: number, stage: Stage | '', action: string, source: string, note: string, created_at: string }[]
}
export interface BatchDeleteFailure {
  id: string
  error: string
}
export interface BatchDeleteResult {
  deleted: string[]
  failed: BatchDeleteFailure[]
}
const base = '/video-productions'
export const listProductions = async () => unwrap<Production[]>(await apiClient.get(base))
export const deleteProduction = async (id: string) => { unwrap(await apiClient.delete(`${base}/${encodeURIComponent(id)}`)) }
export const batchDeleteProductions = async (ids: string[]) =>
  unwrap<BatchDeleteResult>(await apiClient.post(`${base}/batch-delete`, { ids }))
export const getProduction = async (id: string) => unwrap<ProductionDetail>(await apiClient.get(`${base}/${encodeURIComponent(id)}`))
export const saveProductionReleaseDate = async (id: string, releaseDate: string | null) =>
  unwrap<ProductionDetail>(await apiClient.patch(`${base}/${encodeURIComponent(id)}/release-date`, { release_date: releaseDate }))
export async function saveProductionLinks(input: ProductionLinks, id?: string) {
  const response = id ? await apiClient.put(`${base}/${encodeURIComponent(id)}/links`, input) : await apiClient.post(base, input)
  return unwrap<ProductionDetail>(response)
}
export async function saveProductionProgress(id: string, input: {
  stage: Stage, status: string, started_at?: string, finished_at?: string, note: string
}) {
  return unwrap<ProductionDetail>(await apiClient.patch(`${base}/${encodeURIComponent(id)}/progress`, input))
}
export const publishProduction = async (id: string, url: string) =>
  unwrap<ProductionDetail>(await apiClient.put(`${base}/${encodeURIComponent(id)}/publication`, { url }))
export const undoProductionPublication = async (id: string) =>
  unwrap<ProductionDetail>(await apiClient.delete(`${base}/${encodeURIComponent(id)}/publication`))

