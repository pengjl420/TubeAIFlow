import { API_BASE_URL, apiClient, unwrap } from './client'

export interface ShotBook {
  id: string
  workbook_name: string
  project_title: string
  source_name: string
  aspect_ratio: string
  style_prompt: string
  style_negative_prompt: string
}

export interface ShotFields {
  visual_description: string
  image_prompt: string
  negative_prompt: string
  motion_prompt: string
  review_note: string
}

export interface Shot extends ShotFields {
  shot_id: string
  shot_order: number
  start_ms: number
  end_ms: number
  duration_ms: number
  visual_source: 'generate_image' | 'source_asset' | 'reuse_shot'
  reuse_shot_id: string
}

interface Issue { issue_order: number; object_id: string; code: string; detail: string }
interface Cue { cue_id: string; text_original: string; start_ms: number; end_ms: number }
interface Reference {
  asset_id: string
  display_name: string
  variant_key: string
  reference_mode: string
  reference_prompt: string
  source_note: string
  usage_note: string
}

export interface BookDetails { book: ShotBook; shots: Shot[]; issues: Issue[] }
export interface ShotDetails { shot: Shot; cues: Cue[]; references: Reference[] }
export interface ImportPreview {
  book: ShotBook
  shots: number
  cues: number
  assets: number
  warnings: number
  imported: boolean
}

const base = '/shot-books'
const bookPath = (id: string) => `${base}/${encodeURIComponent(id)}`
const shotPath = (id: string, shot: string) => `${bookPath(id)}/shots/${encodeURIComponent(shot)}`

async function upload<T>(file: File, action: 'preview' | 'import'): Promise<T> {
  const form = new FormData()
  form.append('file', file)
  return unwrap(await apiClient.post(`${base}/${action}`, form, { timeout: 60000 }))
}

export const previewBook = (file: File) => upload<ImportPreview>(file, 'preview')
export const importBook = (file: File) => upload<ShotBook>(file, 'import')
export const listBooks = async () => unwrap<ShotBook[]>(await apiClient.get(base))
export const getBook = async (id: string) => unwrap<BookDetails>(await apiClient.get(bookPath(id)))
export const getShot = async (id: string, shot: string) => unwrap<ShotDetails>(await apiClient.get(shotPath(id, shot)))
export const saveShot = async (id: string, shot: string, fields: ShotFields) =>
  unwrap<Shot>(await apiClient.put(shotPath(id, shot), fields))

export interface ShotImageJob {
  id: string
  port: number
  status: string
  error: string
  prompt_id: string
  created_at: string
  images: { filename: string; width: number; height: number; sha256: string }[]
}

interface ShotImageRequest {
  port: number
  request_id: string
  workflow?: string
  positive_node?: string
  negative_node?: string
  output_node?: string
}

const imageJobs = (book: string, shot: string) => `${shotPath(book, shot)}/image-jobs`
export interface ShotImageConnection {
  port: number
  ssh_host: string
  ssh_user: string
  ssh_port: number
  remote_port: number
  ssh_auth: 'key' | 'password'
}
export const listShotImageConnections = async () =>
  unwrap<ShotImageConnection[]>(await apiClient.get('/shot-image-connections'))
export const checkShotImageConnection = async (connection: ShotImageConnection, token: string, password: string) =>
  unwrap<{ devices: string[] }>(await apiClient.post('/shot-image-connections/check', {
    ...connection, token: token || undefined, ssh_password: password || undefined,
  }, { timeout: 60000 }))
export const listShotImageJobs = async (book: string, shot: string) =>
  unwrap<ShotImageJob[]>(await apiClient.get(imageJobs(book, shot)))
export const createShotImageJob = async (book: string, shot: string, input: ShotImageRequest) =>
  unwrap<ShotImageJob>(await apiClient.post(imageJobs(book, shot), input))
export const updateShotImageJob = async (book: string, shot: string, id: string, action: 'resume' | 'resolve-unknown') =>
  unwrap<ShotImageJob>(await apiClient.post(`${imageJobs(book, shot)}/${encodeURIComponent(id)}/${action}`))
export const shotImageUrl = (book: string, shot: string, id: string, filename: string) =>
  `${API_BASE_URL}${imageJobs(book, shot)}/${encodeURIComponent(id)}/images/${encodeURIComponent(filename)}`
