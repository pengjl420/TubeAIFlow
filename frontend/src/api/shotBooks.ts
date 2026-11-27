import { apiClient, unwrap } from './client'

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
