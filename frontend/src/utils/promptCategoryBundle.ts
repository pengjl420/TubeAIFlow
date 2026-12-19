import type { PromptCategoryBundle } from '../api/standardPrompts'

export const PROMPT_CATEGORY_BUNDLE_FORMAT = 'tubeaiflow-prompt-categories'
export const PROMPT_CATEGORY_BUNDLE_VERSION = 1

const RESERVED_CATEGORY_NAMES = new Set(['全部', '未分类'])

export function sanitizeFilenameSegment(name: string): string {
  const cleaned = name
    .replace(/[\\/:*?"<>|]/g, '_')
    .replace(/\s+/g, ' ')
    .trim()
    .replace(/[. ]+$/g, '')
  return cleaned || '未命名'
}

export function buildExportFilename(categoryNames: string[], now = new Date()): string {
  const year = String(now.getFullYear())
  const month = String(now.getMonth() + 1).padStart(2, '0')
  const day = String(now.getDate()).padStart(2, '0')
  const datePart = `${year}${month}${day}`
  const first = sanitizeFilenameSegment(categoryNames[0] ?? '分类')
  const label = categoryNames.length > 1 ? `${first}等${categoryNames.length}个分类` : first
  return `TubeAiFolw-提示词分类-${label}-${datePart}.json`
}

export function parsePromptCategoryBundle(text: string): PromptCategoryBundle {
  let raw: unknown
  try {
    raw = JSON.parse(text)
  } catch {
    throw new Error('文件不是有效的 JSON 格式，请选择通过本系统导出的分类文件。')
  }

  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    throw new Error('导入文件格式不受支持，请选择有效的分类导出文件。')
  }

  const record = raw as Record<string, unknown>
  if (record.format !== PROMPT_CATEGORY_BUNDLE_FORMAT || record.version !== PROMPT_CATEGORY_BUNDLE_VERSION) {
    throw new Error('导入文件格式或版本不受支持，请选择有效的分类导出文件。')
  }

  if (!Array.isArray(record.categories) || record.categories.length === 0) {
    throw new Error('导入文件中不包含可导入的分类。')
  }

  const categories = record.categories.map((entry, categoryIndex) => {
    if (!entry || typeof entry !== 'object' || Array.isArray(entry)) {
      throw new Error(`第 ${categoryIndex + 1} 个分类数据格式无效。`)
    }
    const categoryRecord = entry as Record<string, unknown>
    const name = typeof categoryRecord.name === 'string' ? categoryRecord.name.trim() : ''
    if (!name || name.length > 30 || RESERVED_CATEGORY_NAMES.has(name)) {
      throw new Error(`第 ${categoryIndex + 1} 个分类名称无效。`)
    }
    if (!Array.isArray(categoryRecord.prompts)) {
      throw new Error(`分类「${name}」的提示词列表格式无效。`)
    }
    const prompts = categoryRecord.prompts.map((promptEntry, promptIndex) => {
      if (!promptEntry || typeof promptEntry !== 'object' || Array.isArray(promptEntry)) {
        throw new Error(`分类「${name}」第 ${promptIndex + 1} 条提示词格式无效。`)
      }
      const promptRecord = promptEntry as Record<string, unknown>
      const title = typeof promptRecord.title === 'string' ? promptRecord.title.trim() : ''
      const content = typeof promptRecord.content === 'string' ? promptRecord.content : ''
      const usageNotes = typeof promptRecord.usage_notes === 'string' ? promptRecord.usage_notes : ''
      if (!title || title.length > 80) {
        throw new Error(`分类「${name}」第 ${promptIndex + 1} 条提示词名称无效。`)
      }
      if (!content.trim()) {
        throw new Error(`分类「${name}」第 ${promptIndex + 1} 条提示词内容为空。`)
      }
      return {
        title,
        usage_notes: usageNotes,
        content,
      }
    })
    return { name, prompts }
  })

  return {
    format: PROMPT_CATEGORY_BUNDLE_FORMAT,
    version: PROMPT_CATEGORY_BUNDLE_VERSION,
    exported_at: typeof record.exported_at === 'string' ? record.exported_at : undefined,
    categories,
  }
}

export function downloadJsonFile(data: unknown, filename: string): void {
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.style.display = 'none'
  document.body.appendChild(link)
  try {
    link.click()
  } finally {
    document.body.removeChild(link)
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
}
